"""S3 data-access helpers: bucket/prefix listing, folder and delete operations.

All transfers are performed with boto3 (no AWS CLI). A single :class:`S3Client`
wraps a boto3 session and lazily creates region-correct clients per bucket so
operations work across regions without redirect errors.
"""

import logging
from itertools import batched

from botocore.exceptions import ClientError

from .session import create_session

logger = logging.getLogger(__name__)

# Region returned by get_bucket_location for buckets created in the legacy
# "EU" location constraint.
_LEGACY_LOCATIONS = {"EU": "eu-west-1", "": "us-east-1", None: "us-east-1"}

# Maximum number of keys deletable in a single delete_objects request.
_DELETE_BATCH = 1000


def friendly_s3_error(error):
    """Return a human-readable message for an S3/boto3 error."""
    if isinstance(error, ClientError):
        code = error.response.get("Error", {}).get("Code", "")
        message = error.response.get("Error", {}).get("Message", "") or str(error)
        mapping = {
            "AccessDenied": "Access denied. Your credentials lack permission for this operation.",
            "AllAccessDisabled": "Access to this bucket is disabled.",
            "NoSuchBucket": "The bucket does not exist.",
            "NoSuchKey": "The object does not exist.",
            "InvalidAccessKeyId": "The AWS access key is invalid.",
            "SignatureDoesNotMatch": "Request signature mismatch — credentials may be invalid.",
            "ExpiredToken": "Your AWS session token has expired. Please log in again.",
            "RequestTimeTooSkewed": "Your computer clock is out of sync with AWS.",
            "PermanentRedirect": "The bucket is in a different region than expected.",
            "BucketRegionError": "The bucket is in a different region than expected.",
        }
        if code in mapping:
            return mapping[code]
        if code:
            return f"{code}: {message}"
        return message
    return str(error)


class S3Client:
    """Convenience wrapper around boto3 S3 clients with per-bucket region handling."""

    def __init__(self, profile, region, *, aws_bin=None):
        """Create a session for the given profile and default region."""
        self.profile = profile
        self.region = region
        self.session = create_session(profile, region, aws_bin=aws_bin)
        self._default_client = self.session.client("s3")
        self._region_clients = {region: self._default_client}
        self._bucket_regions = {}

    # -- client / region resolution ------------------------------------

    def _client_for_region(self, region):
        region = region or self.region
        client = self._region_clients.get(region)
        if client is None:
            client = self.session.client("s3", region_name=region)
            self._region_clients[region] = client
        return client

    def get_bucket_region(self, bucket):
        """Return the region a bucket lives in (cached)."""
        if bucket in self._bucket_regions:
            return self._bucket_regions[bucket]
        try:
            resp = self._default_client.get_bucket_location(Bucket=bucket)
            constraint = resp.get("LocationConstraint")
            region = _LEGACY_LOCATIONS.get(constraint, constraint) or self.region
        except ClientError as e:
            # Fall back to the region reported in the redirect header, if any.
            headers = e.response.get("ResponseMetadata", {}).get("HTTPHeaders", {})
            region = headers.get("x-amz-bucket-region") or self.region
        self._bucket_regions[bucket] = region
        return region

    def client_for_bucket(self, bucket):
        """Return a boto3 S3 client in the bucket's own region."""
        return self._client_for_region(self.get_bucket_region(bucket))

    # -- listing -------------------------------------------------------

    def list_buckets(self):
        """Return a list of {Name, CreationDate} for all buckets in the account."""
        buckets = []
        kwargs = {}
        while True:
            resp = self._default_client.list_buckets(**kwargs)
            for entry in resp.get("Buckets", []):
                buckets.append({"Name": entry.get("Name", ""), "CreationDate": entry.get("CreationDate")})
            token = resp.get("ContinuationToken")
            if not token:
                break
            kwargs = {"ContinuationToken": token}
        return buckets

    def list_buckets_in_region(self, region=None):
        """Return {Name, CreationDate} for buckets located in ``region``.

        Uses the S3 ``ListBuckets`` ``BucketRegion`` server-side filter and
        paginates via ``ContinuationToken`` so only buckets in the requested
        region are returned.
        """
        region = region or self.region
        shape = self._default_client.meta.service_model.operation_model("ListBuckets").input_shape
        if shape is None or "BucketRegion" not in shape.members:
            return [entry for entry in self.list_buckets() if self.get_bucket_region(entry["Name"]) == region]
        buckets = []
        token = None
        while True:
            kwargs = {"BucketRegion": region}
            if token:
                kwargs["ContinuationToken"] = token
            resp = self._default_client.list_buckets(**kwargs)
            for entry in resp.get("Buckets", []):
                buckets.append(
                    {
                        "Name": entry.get("Name", ""),
                        "CreationDate": entry.get("CreationDate"),
                    }
                )
            token = resp.get("ContinuationToken")
            if not token:
                break
        return buckets

    def list_prefix(self, bucket, prefix=""):
        """List a single prefix level (non-recursive).

        Returns ``(folders, files)`` where ``folders`` is a list of
        ``{Name, Prefix}`` and ``files`` is a list of
        ``{Name, Key, Size, LastModified, StorageClass}``.
        """
        client = self.client_for_bucket(bucket)
        paginator = client.get_paginator("list_objects_v2")
        folders = []
        files = []
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix, Delimiter="/"):
            for cp in page.get("CommonPrefixes", []) or []:
                full = cp.get("Prefix", "")
                name = full[len(prefix) :].rstrip("/")
                if name:
                    folders.append({"Name": name, "Prefix": full})
            for obj in page.get("Contents", []) or []:
                key = obj.get("Key", "")
                if key == prefix:
                    # The folder marker object itself — skip in the listing.
                    continue
                name = key[len(prefix) :]
                if not name:
                    continue
                files.append(
                    {
                        "Name": name,
                        "Key": key,
                        "Size": obj.get("Size", 0),
                        "LastModified": obj.get("LastModified"),
                        "StorageClass": obj.get("StorageClass", "STANDARD"),
                    }
                )
        return folders, files

    def list_all_objects(self, bucket, prefix="", include_markers=False):
        """Recursively list every object under ``prefix``.

        Returns a list of ``{Key, Size, LastModified}``. Zero-byte folder
        marker keys (ending in ``/``) are excluded unless requested for deletion.
        """
        client = self.client_for_bucket(bucket)
        paginator = client.get_paginator("list_objects_v2")
        objects = []
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
            for obj in page.get("Contents", []) or []:
                key = obj.get("Key", "")
                if key.endswith("/") and not include_markers:
                    continue
                objects.append(
                    {
                        "Key": key,
                        "Size": obj.get("Size", 0),
                        "LastModified": obj.get("LastModified"),
                    }
                )
        return objects

    # -- mutations -----------------------------------------------------

    def create_folder(self, bucket, prefix):
        """Create an empty folder by writing a zero-byte ``<prefix>/`` marker."""
        if not prefix.endswith("/"):
            prefix += "/"
        client = self.client_for_bucket(bucket)
        client.put_object(Bucket=bucket, Key=prefix, Body=b"")
        return prefix

    def delete_keys(self, bucket, keys):
        """Delete the given object keys in batches; returns the number deleted."""
        client = self.client_for_bucket(bucket)
        deleted = 0
        keys = list(keys)
        for batch in batched(keys, _DELETE_BATCH):
            resp = client.delete_objects(
                Bucket=bucket,
                Delete={"Objects": [{"Key": k} for k in batch], "Quiet": True},
            )
            errors = resp.get("Errors", []) or []
            if errors:
                first = errors[0]
                raise ClientError(
                    {
                        "Error": {
                            "Code": first.get("Code", "DeleteError"),
                            "Message": first.get("Message", "Failed to delete object."),
                        }
                    },
                    "DeleteObjects",
                )
            deleted += len(batch)
        return deleted

    def delete_prefix(self, bucket, prefix):
        """Delete every object under a prefix (the folder and its contents)."""
        if not prefix.endswith("/"):
            prefix += "/"
        objects = self.list_all_objects(bucket, prefix, include_markers=True)
        keys = [obj["Key"] for obj in objects]
        if prefix not in keys:
            keys.append(prefix)
        return self.delete_keys(bucket, keys)
