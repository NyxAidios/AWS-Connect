from unittest.mock import Mock, patch

from botocore.exceptions import ClientError
from PyQt6.QtCore import QObject, pyqtSignal
from PyQt6.QtTest import QTest

from aws_connect.qt import s3_explorer
from qt_test_helpers import QtTestCase


class FakeTransfer(QObject):
    progress = pyqtSignal("qlonglong", "qlonglong", str)
    file_done = pyqtSignal(str)
    completed = pyqtSignal(dict)
    failed = pyqtSignal(object)
    finished = pyqtSignal()
    instances = []

    def __init__(self, client, op, threads=8):
        super().__init__()
        self.client, self.op, self.threads = client, op, threads
        self.cancel = Mock()
        self.instances.append(self)

    def start(self):
        pass


class S3RecoveryTests(QtTestCase):
    def setUp(self):
        self.app = Mock()
        self.app.settings = {"s3": {}}
        self.app._resource_trees = {}
        self.app._resource_base_columns = {}
        self.app._resource_tag_columns = {}
        self.app._resource_cache = {}
        self.app._resource_cache_key.side_effect = lambda profile, region: f"{profile}:{region}"
        self.app._handle_auth_error.return_value = True
        with patch.object(s3_explorer, "_cleanup_stale_drag_temp_dirs"):
            self.widget = s3_explorer.S3ExplorerWidget(self.app)
        self.addCleanup(self.widget.close)
        self.widget._profile, self.widget._region = "profile", "region"
        self.widget._s3 = Mock()
        FakeTransfer.instances = []
        patcher = patch.object(s3_explorer, "S3TransferWorker", FakeTransfer)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_transfer_starts_nonmodal_and_completes_through_callback(self):
        completed = Mock()
        self.widget._run_transfer({"type": "download"}, "Download", on_finished=completed)
        dialogs = self.widget.findChildren(s3_explorer.TransferProgressDialog)
        self.assertEqual(len(dialogs), 1)
        self.assertFalse(dialogs[0].isModal())
        worker = FakeTransfer.instances[-1]
        worker.completed.emit({"files": 1})
        worker.finished.emit()
        completed.assert_called_once_with({"files": 1})
        self.assertEqual(self.widget._workers, [])

    def test_transfer_retry_uses_new_client_and_original_context_once(self):
        completed = Mock()
        op = {"type": "upload", "bucket": "original", "paths": ["chosen"]}
        self.widget._aws_bin = "/original/aws"
        self.widget._run_transfer(op, "Upload", on_finished=completed)
        self.widget._profile, self.widget._region = "other", "other-region"
        self.widget._aws_bin = "/other/aws"
        error = ClientError({"Error": {"Code": "ExpiredToken"}}, "Upload")
        FakeTransfer.instances[-1].failed.emit(error)
        FakeTransfer.instances[-1].finished.emit()
        retry = self.app._handle_auth_error.call_args.kwargs["retry"]
        self.assertEqual(self.app._handle_auth_error.call_args.kwargs["context"], ("profile", "region"))
        with patch.object(s3_explorer, "S3Client") as factory:
            retry()
            factory.assert_called_once_with("profile", "region", aws_bin="/original/aws")
            self.assertIs(FakeTransfer.instances[-1].client, factory.return_value)
        self.assertEqual(FakeTransfer.instances[-1].op, op)
        FakeTransfer.instances[-1].failed.emit(error)
        FakeTransfer.instances[-1].finished.emit()
        self.app._handle_auth_error.assert_called_once()
        self.app._show_non_modal_message.assert_called_once()
        completed.assert_called_once_with(None)

    def test_list_error_has_one_auth_owner(self):
        self.widget._on_list_error(ValueError("failed"))
        self.app._handle_auth_error.assert_not_called()
        self.app._show_non_modal_message.assert_called_once()

    def test_automatic_listing_notifier_preserves_details_without_changing_manual_errors(self):
        context = ("profile", "region", 1)
        notify = Mock()
        self.app._load_error_notifier.return_value = notify
        self.widget.reload(force=False, load_context=context)
        failure = self.app._start_worker.call_args.kwargs["on_error"]
        error = ClientError({"Error": {"Code": "AccessDenied", "Message": "raw denied detail"}}, "ListBuckets")
        with patch.object(s3_explorer, "friendly_s3_error", return_value="friendly denied explanation"):
            failure(error)
        self.app._show_non_modal_message.assert_not_called()
        notify.assert_called_once()
        self.assertEqual(notify.call_args.args, ("S3 Error", "friendly denied explanation"))
        self.assertEqual(notify.call_args.kwargs["detailed_text"], str(error))
        self.app._load_error_notifier.assert_called_once_with("s3", context)
        self.widget.reload()
        self.app._start_worker.call_args.kwargs["on_error"](error)
        self.app._show_non_modal_message.assert_called_once()
        notify.assert_called_once()

    def test_first_navigation_preserves_target_during_client_initialization(self):
        self.widget._s3 = None
        self.app.get_profile_region.return_value = ("profile", "region")
        with patch.object(s3_explorer, "S3Client") as factory:
            self.widget.navigate_to("requested-bucket", "deep/prefix/")
            self.app._start_worker.call_args.args[0]()
        factory.return_value.list_prefix.assert_called_once_with("requested-bucket", "deep/prefix/")
        factory.return_value.list_buckets_in_region.assert_not_called()
        self.assertEqual((self.widget._bucket, self.widget._prefix), ("requested-bucket", "deep/prefix/"))

    def test_failed_client_initialization_keeps_requested_address(self):
        self.widget._s3 = None
        self.app.get_profile_region.return_value = ("profile", "region")
        with patch.object(s3_explorer, "S3Client", side_effect=ValueError("unavailable")):
            self.widget.navigate_to("requested-bucket", "deep/prefix/")
        self.assertEqual(self.widget._address_bar.address, "s3://requested-bucket/deep/prefix/")
        self.app._start_worker.assert_not_called()

    def test_pasted_object_address_shows_and_selects_exact_object(self):
        key = "repo/noarch/repodata/repomd.xml"
        result = {
            "prefix": "repo/noarch/repodata/",
            "items": (
                [{"Name": "child", "Prefix": "repo/noarch/repodata/child/"}],
                [
                    {"Name": "repomd.xml", "Key": key, "Size": 1024},
                    {"Name": "alpha.xml", "Key": "repo/noarch/repodata/alpha.xml", "Size": 20},
                    {"Name": "zeta.xml", "Key": "repo/noarch/repodata/zeta.xml", "Size": 30},
                ],
            ),
            "selected_key": key,
        }
        bar = self.widget._address_bar
        bar.set_editable(True)
        bar._editor.setText(f"s3://bucket/{key}")
        QTest.keyClick(bar._editor, s3_explorer.Qt.Key.Key_Return)
        worker = self.app._start_worker.call_args
        with patch.object(s3_explorer, "resolve_s3_location", return_value=result) as resolve:
            worker.args[1](worker.args[0]())
        resolve.assert_called_once_with(self.widget._s3, "bucket", key)
        self.assertEqual(self.widget._prefix, "repo/noarch/repodata/")
        self.assertEqual(bar.address, "s3://bucket/repo/noarch/repodata/")
        self.assertEqual(self.widget._tree.topLevelItemCount(), 4)
        self.assertEqual(
            {
                self.widget._tree.topLevelItem(index).data(0, s3_explorer.Qt.ItemDataRole.UserRole)["name"]
                for index in range(self.widget._tree.topLevelItemCount())
            },
            {"child", "alpha.xml", "repomd.xml", "zeta.xml"},
        )
        selected = self.widget._selected_data()
        self.assertEqual(len(selected), 1)
        self.assertEqual(selected[0]["key"], key)
        self.assertEqual(self.widget._count_label.text(), "4 items")
        self.assertTrue(self.widget._download_button.isEnabled())
        cached = self.app._resource_cache["s3"]["profile:region"]
        self.assertIn(("bucket", key), cached)
        self.assertNotIn(("bucket", "repo/noarch/repodata/"), cached)
        self.widget.navigate_to("bucket", "elsewhere/")
        self.app._start_worker.reset_mock()
        self.widget.navigate_to("bucket", key)
        self.app._start_worker.assert_not_called()
        self.assertEqual(self.widget._tree.topLevelItemCount(), 4)
        self.assertEqual(self.widget._selected_data()[0]["key"], key)

    def test_object_removed_during_parent_listing_is_not_injected_or_selected(self):
        self.widget.navigate_to("bucket", "folder/file")
        result = {
            "prefix": "folder/",
            "items": ([], [{"Name": "sibling", "Key": "folder/sibling"}]),
            "selected_key": "folder/file",
        }
        self.app._start_worker.call_args.args[1](result)
        self.assertEqual(self.widget._address_bar.address, "s3://bucket/folder/")
        self.assertEqual(self.widget._tree.topLevelItemCount(), 1)
        self.assertEqual(self.widget._selected_data(), [])
        self.assertFalse(self.widget._download_button.isEnabled())

    def test_address_without_object_resolves_to_existing_folder(self):
        self.widget.navigate_to("bucket", "folder")
        worker = self.app._start_worker.call_args
        result = {"prefix": "folder/", "items": ([], [{"Name": "file", "Key": "folder/file"}])}
        with patch.object(s3_explorer, "resolve_s3_location", return_value=result):
            worker.args[1](worker.args[0]())
        self.assertEqual(self.widget._prefix, "folder/")
        self.assertEqual(self.widget._address_bar.address, "s3://bucket/folder/")
        self.assertEqual(self.widget._tree.topLevelItemCount(), 1)
        self.assertEqual(self.widget._selected_data(), [])

    def test_object_resolution_retry_preserves_key_and_ignores_stale_result(self):
        key = "folder/file"
        self.widget.navigate_to("bucket", key)
        worker = self.app._start_worker.call_args
        result = {"prefix": "folder/", "items": ([], [{"Name": "file", "Key": key}]), "selected_key": key}
        with patch.object(s3_explorer, "S3Client") as factory:
            worker.kwargs["before_retry"]()
            with patch.object(s3_explorer, "resolve_s3_location", return_value=result) as resolve:
                self.assertIs(worker.args[0](), result)
            resolve.assert_called_once_with(factory.return_value, "bucket", key)
        self.widget.navigate_to("bucket", "new/")
        worker.args[1](result)
        self.assertEqual(self.widget._prefix, "new/")
        self.assertEqual(self.widget._tree.topLevelItemCount(), 0)

    def test_direct_prefix_cache_and_duplicate_submission(self):
        self.widget.navigate_to("bucket", "prefix/")
        self.widget.navigate_to("bucket", "prefix/")
        self.app._start_worker.assert_called_once()
        self.app._start_worker.call_args.args[1](([], [{"Name": "file", "Key": "prefix/file"}]))
        self.widget.navigate_to("bucket", "elsewhere/")
        self.app._start_worker.reset_mock()
        self.widget.navigate_to("bucket", "prefix/")
        self.app._start_worker.assert_not_called()
        self.assertEqual(self.widget._tree.topLevelItemCount(), 1)
        self.assertEqual(self.widget._address_bar.address, "s3://bucket/prefix/")

    def test_direct_prefix_retry_keeps_target_and_rejects_stale_results(self):
        self.widget.navigate_to("bucket", "prefix/")
        previous = self.app._start_worker.call_args
        with patch.object(s3_explorer, "S3Client") as factory:
            previous.kwargs["before_retry"]()
            previous.args[0]()
        factory.assert_called_once_with("profile", "region", aws_bin=None)
        factory.return_value.list_prefix.assert_called_once_with("bucket", "prefix/")
        factory.return_value.list_buckets_in_region.assert_not_called()
        self.widget.navigate_to("bucket", "new/")
        previous.args[1](([], [{"Name": "old", "Key": "prefix/old"}]))
        self.assertEqual(self.widget._tree.topLevelItemCount(), 0)
        self.assertEqual(self.widget._address_bar.address, "s3://bucket/new/")

    def test_list_retry_rebuilds_session_and_ignores_old_account_result(self):
        self.widget.reload()
        worker_args = self.app._start_worker.call_args
        before_retry = worker_args.kwargs["before_retry"]
        with patch.object(s3_explorer, "S3Client") as factory:
            before_retry()
            self.assertIs(self.widget._s3, factory.return_value)
        self.widget._profile = "other"
        worker_args.args[1]([{"Name": "old-account"}])
        self.assertEqual(self.widget._tree.topLevelItemCount(), 0)

    def test_bucket_cache_is_restored_across_account_switches(self):
        self.widget.reload(force=False)
        self.app._start_worker.call_args.args[1]([{"Name": "cached"}])
        with patch.object(s3_explorer, "S3Client"):
            self.widget.set_session("other", "region")
            self.widget.set_session("profile", "region")
        self.app._start_worker.reset_mock()
        self.widget.reload(force=False)
        self.app._start_worker.assert_not_called()
        self.assertEqual(
            self.widget._tree.topLevelItem(0).data(0, s3_explorer.Qt.ItemDataRole.UserRole)["name"], "cached"
        )

    def test_explicit_refresh_invalidates_whole_context_cache(self):
        self.widget.reload(force=False)
        self.app._start_worker.call_args.args[1]([{"Name": "cached"}])
        self.widget.reload()
        self.assertEqual(self.app._start_worker.call_count, 2)

    def test_repeated_same_listing_does_not_start_duplicate_worker(self):
        self.widget.reload()
        self.widget.reload()
        self.app._start_worker.assert_called_once()

    def test_completed_upload_invalidates_original_not_new_account_cache(self):
        self.app._resource_cache = {"s3": {"profile:region": {"old": []}, "other:region": {"new": []}}}
        self.widget._profile = "other"
        self.widget.reload = Mock()
        self.widget._transfer_completed({"files": 1}, reload=True, context=("profile", "region"))
        self.assertEqual(self.app._set_status_message.call_args.kwargs["context"], ("profile", "region"))
        self.assertNotIn("profile:region", self.app._resource_cache["s3"])
        self.assertIn("other:region", self.app._resource_cache["s3"])
        self.widget.reload.assert_not_called()
