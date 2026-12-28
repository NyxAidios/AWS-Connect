import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from botocore.exceptions import ClientError
from botocore.session import get_session
from botocore.stub import Stubber

from aws_connect.aws.s3 import S3Client, friendly_s3_error
from aws_connect.aws.s3_listing import resolve_s3_location


class S3ClientTests(unittest.TestCase):
    def setUp(self):
        self.session = Mock()
        self.client = Mock()
        self.client.meta.service_model.operation_model.return_value.input_shape.members = {"BucketRegion": None}
        self.session.client.return_value = self.client
        patcher = patch("aws_connect.aws.s3.create_session", return_value=self.session)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.s3 = S3Client("profile", "us-east-1")
        self.s3._bucket_regions["bucket"] = "us-east-1"

    def test_session_factory_receives_configured_cli_path(self):
        with patch("aws_connect.aws.s3.create_session", return_value=self.session) as factory:
            S3Client("profile", "us-east-1", aws_bin="/configured/aws")
        factory.assert_called_once_with("profile", "us-east-1", aws_bin="/configured/aws")

    def test_bucket_region_normalization_and_cache(self):
        for constraint, expected in (
            (None, "us-east-1"),
            ("", "us-east-1"),
            ("EU", "eu-west-1"),
            ("ap-south-1", "ap-south-1"),
        ):
            with self.subTest(constraint=constraint):
                self.s3._bucket_regions.clear()
                self.client.get_bucket_location.return_value = {"LocationConstraint": constraint}
                self.assertEqual(self.s3.get_bucket_region("bucket"), expected)
                count = self.client.get_bucket_location.call_count
                self.assertEqual(self.s3.get_bucket_region("bucket"), expected)
                self.assertEqual(self.client.get_bucket_location.call_count, count)

    def test_redirect_header_selects_region_client_once(self):
        self.s3._bucket_regions.clear()
        self.client.get_bucket_location.side_effect = ClientError(
            {
                "Error": {"Code": "PermanentRedirect"},
                "ResponseMetadata": {"HTTPHeaders": {"x-amz-bucket-region": "eu-west-1"}},
            },
            "GetBucketLocation",
        )
        self.s3.client_for_bucket("bucket")
        self.s3.client_for_bucket("bucket")
        self.session.client.assert_called_with("s3", region_name="eu-west-1")
        self.assertEqual(self.session.client.call_count, 2)

    def test_filtered_buckets_follow_continuation_token(self):
        self.client.list_buckets.side_effect = [
            {"Buckets": [{"Name": "first"}], "ContinuationToken": "next"},
            {"Buckets": [{"Name": "second"}]},
        ]
        self.assertEqual([entry["Name"] for entry in self.s3.list_buckets_in_region()], ["first", "second"])
        self.assertEqual(self.client.list_buckets.call_args_list[0].kwargs, {"BucketRegion": "us-east-1"})
        self.assertEqual(
            self.client.list_buckets.call_args_list[1].kwargs,
            {"BucketRegion": "us-east-1", "ContinuationToken": "next"},
        )

    def test_old_sdk_filters_bucket_regions_locally(self):
        self.client.meta.service_model.operation_model.return_value.input_shape.members = {}
        self.client.list_buckets.return_value = {"Buckets": [{"Name": "europe"}, {"Name": "america"}]}
        self.client.get_bucket_location.side_effect = [{"LocationConstraint": "EU"}, {"LocationConstraint": None}]
        self.assertEqual([entry["Name"] for entry in self.s3.list_buckets_in_region("eu-west-1")], ["europe"])
        self.client.list_buckets.assert_called_once_with()

    def test_listing_request_matches_installed_sdk_model(self):
        environment = {key: value for key, value in os.environ.items() if not key.upper().startswith("AWS_")}
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.dict(
                os.environ,
                {
                    **environment,
                    "AWS_CONFIG_FILE": str(Path(temporary) / "config"),
                    "AWS_SHARED_CREDENTIALS_FILE": str(Path(temporary) / "credentials"),
                    "AWS_EC2_METADATA_DISABLED": "true",
                    "BOTO_CONFIG": str(Path(temporary) / "boto-config"),
                },
                clear=True,
            ),
        ):
            sdk = get_session()
            sdk.set_config_variable("profile", None)
            client = sdk.create_client(
                "s3", region_name="us-east-1", aws_access_key_id="test", aws_secret_access_key="test"
            )
        close = getattr(client, "close", None)
        if close is not None:
            self.addCleanup(close)
        self.s3._default_client = client
        self.s3._region_clients["us-east-1"] = client
        shape = client.meta.service_model.operation_model("ListBuckets").input_shape
        members = shape.members if shape is not None else {}
        modern = "BucketRegion" in members
        with Stubber(client) as stubber:
            stubber.add_response(
                "list_buckets", {"Buckets": [{"Name": "europe"}]}, {"BucketRegion": "eu-west-1"} if modern else {}
            )
            if not modern:
                stubber.add_response("get_bucket_location", {"LocationConstraint": "EU"}, {"Bucket": "europe"})
            self.assertEqual(self.s3.list_buckets_in_region("eu-west-1")[0]["Name"], "europe")
            stubber.add_response(
                "list_objects_v2",
                {"Contents": [{"Key": "folder/file", "Size": 0}]},
                {
                    "Bucket": "bucket",
                    "Prefix": "folder/file",
                    "MaxKeys": 1,
                },
            )
            stubber.add_response(
                "list_objects_v2",
                {
                    "Contents": [{"Key": "folder/alpha", "Size": 2}],
                    "IsTruncated": True,
                    "NextContinuationToken": "next-page",
                },
                {"Bucket": "bucket", "Prefix": "folder/", "Delimiter": "/"},
            )
            stubber.add_response(
                "list_objects_v2",
                {
                    "Contents": [{"Key": "folder/file", "Size": 0}],
                    "IsTruncated": False,
                },
                {"Bucket": "bucket", "Prefix": "folder/", "Delimiter": "/", "ContinuationToken": "next-page"},
            )
            result = resolve_s3_location(self.s3, "bucket", "folder/file")
            self.assertEqual(result["selected_key"], "folder/file")
            self.assertEqual([entry["Key"] for entry in result["items"][1]], ["folder/alpha", "folder/file"])
            stubber.assert_no_pending_responses()

    def test_sdk_fixture_preserves_platform_environment_and_isolates_aws(self):
        original_get_session = get_session
        platform_environment = {
            "SystemRoot": r"C:\Windows",
            "WINDIR": r"C:\Windows",
            "PATH": os.environ.get("PATH", ""),
        }

        def isolated_session():
            for name, value in platform_environment.items():
                self.assertEqual(os.environ.get(name), value)
            for name in ("AWS_PROFILE", "AWS_DEFAULT_PROFILE", "AWS_ACCESS_KEY_ID", "AWS_ROLE_ARN"):
                self.assertNotIn(name, os.environ)
            return original_get_session()

        with (
            patch.dict(
                os.environ,
                {
                    **platform_environment,
                    "AWS_PROFILE": "missing-test-profile",
                    "AWS_DEFAULT_PROFILE": "missing-test-profile",
                    "AWS_ACCESS_KEY_ID": "ambient-test-key",
                    "AWS_ROLE_ARN": "ambient-test-role",
                },
            ),
            patch(f"{__name__}.get_session", side_effect=isolated_session),
        ):
            self.test_listing_request_matches_installed_sdk_model()

    def test_prefix_listing_paginates_and_excludes_parent_marker(self):
        paginator = self.client.get_paginator.return_value
        paginator.paginate.return_value = [
            {
                "CommonPrefixes": [{"Prefix": "folder/child/"}],
                "Contents": [{"Key": "folder/"}, {"Key": "folder/one", "Size": 2}],
            },
            {"Contents": [{"Key": "folder/two", "Size": 5}], "CommonPrefixes": None},
        ]
        folders, files = self.s3.list_prefix("bucket", "folder/")
        self.assertEqual(folders, [{"Name": "child", "Prefix": "folder/child/"}])
        self.assertEqual([entry["Key"] for entry in files], ["folder/one", "folder/two"])
        self.assertEqual(files[1]["StorageClass"], "STANDARD")
        paginator.paginate.assert_called_once_with(Bucket="bucket", Prefix="folder/", Delimiter="/")

    def test_exact_object_location_uses_list_permission_and_preserves_key(self):
        for key in ("repo/noarch/repodata/repomd.xml", "extensionless", "folder//a%2F#? "):
            with self.subTest(key=key):
                self.client.list_objects_v2.reset_mock()
                self.client.get_paginator.reset_mock()
                self.client.list_objects_v2.return_value = {"Contents": [{"Key": key, "Size": 0}]}
                parent, separator, name = key.rpartition("/")
                sibling = parent + separator + "sibling"
                self.client.get_paginator.return_value.paginate.return_value = [
                    {
                        "Contents": [
                            {"Key": key, "Size": 0},
                            {"Key": sibling, "Size": 2},
                        ]
                    }
                ]
                result = resolve_s3_location(self.s3, "bucket", key)
                self.assertEqual(result["prefix"], parent + separator)
                self.assertEqual(result["selected_key"], key)
                folders, files = result["items"]
                self.assertEqual(folders, [])
                self.assertEqual([entry["Key"] for entry in files], [key, sibling])
                self.assertEqual(
                    files[0],
                    {
                        "Name": name,
                        "Key": key,
                        "Size": 0,
                        "LastModified": None,
                        "StorageClass": "STANDARD",
                    },
                )
                self.client.list_objects_v2.assert_called_once_with(Bucket="bucket", Prefix=key, MaxKeys=1)
                self.client.get_paginator.return_value.paginate.assert_called_once_with(
                    Bucket="bucket",
                    Prefix=parent + separator,
                    Delimiter="/",
                )
                self.client.head_object.assert_not_called()
                self.client.get_object.assert_not_called()

    def test_object_location_returns_paginated_parent_listing(self):
        key = "folder/target.xml"
        self.client.list_objects_v2.return_value = {"Contents": [{"Key": key, "Size": 1}]}
        self.client.get_paginator.return_value.paginate.return_value = [
            {
                "CommonPrefixes": [{"Prefix": "folder/child/"}],
                "Contents": [
                    {"Key": "folder/alpha", "Size": 2},
                    {"Key": key, "Size": 3},
                ],
            },
            {"Contents": [{"Key": "folder/zeta", "Size": 4}]},
        ]
        result = resolve_s3_location(self.s3, "bucket", key)
        self.assertEqual(result["prefix"], "folder/")
        self.assertEqual(result["selected_key"], key)
        folders, files = result["items"]
        self.assertEqual(folders, [{"Name": "child", "Prefix": "folder/child/"}])
        self.assertEqual([entry["Key"] for entry in files], ["folder/alpha", key, "folder/zeta"])
        self.assertEqual(files[1]["Size"], 3)
        self.client.get_paginator.return_value.paginate.assert_called_once_with(
            Bucket="bucket",
            Prefix="folder/",
            Delimiter="/",
        )

    def test_non_object_location_falls_back_to_slash_terminated_folder(self):
        self.client.list_objects_v2.return_value = {"Contents": [{"Key": "folder-other"}]}
        self.client.get_paginator.return_value.paginate.return_value = [
            {"Contents": [{"Key": "folder/file", "Size": 5}]},
        ]
        result = resolve_s3_location(self.s3, "bucket", "folder")
        self.assertEqual(result["prefix"], "folder/")
        self.assertNotIn("selected_key", result)
        self.assertEqual(result["items"][1][0]["Name"], "file")
        self.client.get_paginator.return_value.paginate.assert_called_once_with(
            Bucket="bucket",
            Prefix="folder/",
            Delimiter="/",
        )

    def test_missing_object_and_folder_returns_empty_listing(self):
        self.client.list_objects_v2.return_value = {"Contents": None}
        self.client.get_paginator.return_value.paginate.return_value = [{}]
        self.assertEqual(
            resolve_s3_location(self.s3, "bucket", "missing"),
            {
                "prefix": "missing/",
                "items": ([], []),
            },
        )

    def test_object_resolution_propagates_auth_and_permission_errors(self):
        for code in ("ExpiredToken", "AccessDenied", "NoSuchBucket"):
            with self.subTest(code=code):
                error = ClientError({"Error": {"Code": code}}, "ListObjectsV2")
                self.client.list_objects_v2.side_effect = error
                with self.assertRaises(ClientError) as captured:
                    resolve_s3_location(self.s3, "bucket", "folder/file")
                self.assertIs(captured.exception, error)
                self.client.get_paginator.assert_not_called()

    def test_parent_listing_errors_are_not_replaced_with_partial_object_view(self):
        self.client.list_objects_v2.return_value = {"Contents": [{"Key": "folder/file"}]}
        for code in ("ExpiredToken", "AccessDenied"):
            with self.subTest(code=code):
                error = ClientError({"Error": {"Code": code}}, "ListObjectsV2")
                self.client.get_paginator.return_value.paginate.side_effect = error
                with self.assertRaises(ClientError) as captured:
                    resolve_s3_location(self.s3, "bucket", "folder/file")
                self.assertIs(captured.exception, error)

    def test_recursive_listing_excludes_folder_markers(self):
        self.client.get_paginator.return_value.paginate.return_value = [
            {"Contents": [{"Key": "folder/"}, {"Key": "folder/child/"}, {"Key": "folder/file", "Size": 3}]},
            {"Contents": None},
        ]
        self.assertEqual([entry["Key"] for entry in self.s3.list_all_objects("bucket", "folder/")], ["folder/file"])

    def test_create_folder_adds_exactly_one_separator(self):
        self.assertEqual(self.s3.create_folder("bucket", "folder"), "folder/")
        self.assertEqual(self.s3.create_folder("bucket", "folder/"), "folder/")
        self.client.put_object.assert_called_with(Bucket="bucket", Key="folder/", Body=b"")

    def test_delete_batches_and_empty_selection(self):
        self.client.delete_objects.return_value = {}
        self.assertEqual(self.s3.delete_keys("bucket", []), 0)
        self.client.delete_objects.assert_not_called()
        self.assertEqual(self.s3.delete_keys("bucket", (f"key-{index}" for index in range(2001))), 2001)
        sizes = [len(call.kwargs["Delete"]["Objects"]) for call in self.client.delete_objects.call_args_list]
        self.assertEqual(sizes, [1000, 1000, 1])
        for size in (1, 999, 1000, 1001, 2000):
            with self.subTest(size=size):
                self.client.delete_objects.reset_mock()
                keys = [f"key-{index}" for index in range(size)]
                self.assertEqual(self.s3.delete_keys("bucket", iter(keys)), size)
                requests = [call.kwargs for call in self.client.delete_objects.call_args_list]
                self.assertEqual(
                    [len(request["Delete"]["Objects"]) for request in requests],
                    [min(1000, size - start) for start in range(0, size, 1000)],
                )
                self.assertEqual([item["Key"] for request in requests for item in request["Delete"]["Objects"]], keys)
                self.assertTrue(
                    all(request["Bucket"] == "bucket" and request["Delete"]["Quiet"] for request in requests)
                )

    def test_delete_stops_after_a_failed_batch(self):
        self.client.delete_objects.side_effect = [{}, {"Errors": [{"Code": "AccessDenied", "Message": "denied"}]}]
        with self.assertRaises(ClientError) as captured:
            self.s3.delete_keys("bucket", (f"key-{index}" for index in range(2001)))
        self.assertEqual(captured.exception.response["Error"]["Code"], "AccessDenied")
        self.assertEqual(self.client.delete_objects.call_count, 2)

    def test_partial_delete_error_is_not_reported_as_success(self):
        self.client.delete_objects.return_value = {"Errors": [{"Code": "AccessDenied", "Message": "denied"}]}
        with self.assertRaises(ClientError) as captured:
            self.s3.delete_keys("bucket", ["key"])
        self.assertEqual(captured.exception.response["Error"]["Code"], "AccessDenied")

    def test_delete_prefix_removes_nested_markers(self):
        self.client.get_paginator.return_value.paginate.return_value = [
            {
                "Contents": [
                    {"Key": "folder/"},
                    {"Key": "folder/child/"},
                    {"Key": "folder/file"},
                ]
            }
        ]
        self.client.delete_objects.return_value = {}
        self.s3.delete_prefix("bucket", "folder")
        keys = [entry["Key"] for entry in self.client.delete_objects.call_args.kwargs["Delete"]["Objects"]]
        self.assertEqual(set(keys), {"folder/", "folder/child/", "folder/file"})
        self.assertEqual(len(keys), 3)

    def test_friendly_errors_keep_unknown_details(self):
        self.assertIn("Access denied", friendly_s3_error(ClientError({"Error": {"Code": "AccessDenied"}}, "Get")))
        self.assertEqual(
            friendly_s3_error(ClientError({"Error": {"Code": "Custom", "Message": "detail"}}, "Get")), "Custom: detail"
        )
        self.assertEqual(friendly_s3_error(ValueError("bad")), "bad")
