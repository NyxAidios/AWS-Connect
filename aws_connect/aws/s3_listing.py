"""Resolve literal S3 addresses to complete folder listings and selections."""

import re

from ..constants import strings


def split_s3_address(address: str) -> tuple[str | None, str]:
    """Split an S3 breadcrumb without decoding or normalizing its prefix."""
    scheme, separator, location = address.partition("://")
    bucket, _, prefix = location.partition("/")
    if (
        scheme != "s3"
        or not separator
        or "\0" in prefix
        or (not bucket and prefix)
        or (bucket and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", bucket))
    ):
        raise ValueError(strings.INVALID_ADDRESS)
    return bucket or None, prefix


def s3_row(kind, entry):
    """Return the explorer payload for a row in a bucket or prefix listing."""
    common = {"type": kind, "name": entry["Name"]}
    if kind == "bucket":
        return {**common, "creation_date": entry.get("CreationDate")}
    if kind == "folder":
        return {**common, "prefix": entry["Prefix"]}
    return {
        **common,
        "key": entry["Key"],
        "size": entry.get("Size", 0),
        "last_modified": entry.get("LastModified"),
        "storage_class": entry.get("StorageClass", ""),
    }


def resolve_s3_location(s3, bucket, key):
    """Prefer an exact object over a same-named folder without downloading it."""
    response = s3.client_for_bucket(bucket).list_objects_v2(Bucket=bucket, Prefix=key, MaxKeys=1)
    exact = next((entry for entry in response.get("Contents", []) or [] if entry.get("Key") == key), None)
    if exact is not None:
        prefix = key[: key.rfind("/") + 1]
        return {"prefix": prefix, "items": s3.list_prefix(bucket, prefix), "selected_key": key}
    prefix = key + "/"
    return {"prefix": prefix, "items": s3.list_prefix(bucket, prefix)}
