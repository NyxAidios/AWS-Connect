import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from PyQt6.QtTest import QSignalSpy

from aws_connect.aws.s3_transfer import S3TransferWorker, TransferCancelled, _norm_mtime
from qt_test_helpers import QtTestCase


class S3TransferTests(QtTestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.s3 = Mock()
        self.s3.list_all_objects.return_value = []
        self.client = self.s3.client_for_bucket.return_value

    def worker(self, **op):
        return S3TransferWorker(self.s3, {"bucket": "bucket", **op}, threads=1)

    def test_progress_names_are_captured_per_callback(self):
        worker = self.worker(type="download")
        progress = QSignalSpy(worker.progress)
        worker._total_bytes = 2**33
        first = worker._make_callback("first")
        second = worker._make_callback("second")
        first(2**32)
        second(7)
        self.assertEqual([event[2] for event in progress], ["first", "second"])
        self.assertEqual(progress[1][0], 2**32 + 7)

    def test_cancelled_callback_stops_progress(self):
        worker = self.worker(type="download")
        callback = worker._make_callback("file")
        worker.cancel()
        with self.assertRaises(TransferCancelled):
            callback(5)
        self.assertEqual(worker._done_bytes, 0)

    def test_folder_download_plan_preserves_relative_structure(self):
        self.s3.list_all_objects.return_value = [{"Key": "base/folder/file", "Size": 12}]
        worker = self.worker(
            type="download",
            base_prefix="base/",
            dest_dir=str(self.root),
            selections=[{"type": "folder", "prefix": "base/folder/"}],
        )
        worker._execute_downloads = Mock(return_value={"files": 1})
        worker._run_download()
        plan = worker._execute_downloads.call_args.args[1]
        self.assertEqual(Path(plan[0][1]), (self.root / "folder" / "file").resolve())

    def test_unsafe_download_keys_are_rejected_before_transfers(self):
        for key in (
            "../outside",
            "/absolute",
            "C:/outside",
            "C:relative",
            "folder/../../outside",
            "folder\\..\\outside",
        ):
            with self.subTest(key=key):
                worker = self.worker(
                    type="download", dest_dir=str(self.root), selections=[{"type": "file", "key": key}]
                )
                worker._execute_downloads = Mock()
                with self.assertRaises(ValueError):
                    worker._run_download()
                worker._execute_downloads.assert_not_called()

    def test_symlink_escape_is_rejected(self):
        worker = self.worker(
            type="download", dest_dir=str(self.root), selections=[{"type": "file", "key": "link/file"}]
        )
        worker._execute_downloads = Mock()
        canonical_root = self.root.resolve()
        original_resolve = Path.resolve

        def resolve(path, *args, **kwargs):
            if path == canonical_root / "link" / "file":
                return canonical_root.parent / "outside" / "file"
            return original_resolve(path, *args, **kwargs)

        with patch.object(Path, "resolve", resolve), self.assertRaises(ValueError):
            worker._run_download()
        worker._execute_downloads.assert_not_called()

    def test_download_fixtures_handle_resolved_directory_aliases(self):
        canonical_root = self.root.resolve()
        alias_root = self.root.parent / "short-path-alias"
        self.root = alias_root
        original_resolve = Path.resolve

        def resolve(path, *args, **kwargs):
            try:
                relative = path.relative_to(alias_root)
            except ValueError:
                return original_resolve(path, *args, **kwargs)
            return canonical_root / relative

        with patch.object(Path, "resolve", resolve):
            self.test_folder_download_plan_preserves_relative_structure()
            self.test_symlink_escape_is_rejected()

    def test_upload_same_size_newer_local_file_is_not_skipped(self):
        local = self.root / "file"
        local.write_bytes(b"new")
        os.utime(local, (200, 200))
        self.s3.list_all_objects.return_value = [
            {"Key": "file", "Size": 3, "LastModified": datetime.fromtimestamp(100, timezone.utc)}
        ]
        worker = self.worker(type="upload")
        summary = worker._execute_uploads("bucket", [(str(local), "file", 3)], True)
        self.assertEqual(summary["files"], 1)
        self.client.upload_file.assert_called_once()

    def test_upload_current_file_is_skipped(self):
        local = self.root / "file"
        local.write_bytes(b"same")
        os.utime(local, (100, 100))
        self.s3.list_all_objects.return_value = [
            {"Key": "file", "Size": 4, "LastModified": datetime.fromtimestamp(200, timezone.utc)}
        ]
        summary = self.worker(type="upload")._execute_uploads("bucket", [(str(local), "file", 4)], True)
        self.assertEqual(summary["skipped"], 1)
        self.client.upload_file.assert_not_called()

    def test_download_skip_requires_size_and_time(self):
        local = self.root / "file"
        local.write_bytes(b"same")
        os.utime(local, (200, 200))
        worker = self.worker(type="download")
        older = datetime.fromtimestamp(100, timezone.utc)
        self.assertTrue(worker._local_is_current(str(local), 4, older))
        self.assertFalse(worker._local_is_current(str(local), 3, older))
        self.assertFalse(worker._local_is_current(str(local), 4, datetime.fromtimestamp(300, timezone.utc)))
        self.assertFalse(worker._local_is_current(str(self.root / "missing"), 4, older))

    def test_partial_download_is_removed_after_cancellation(self):
        local = self.root / "partial"

        def download(bucket, key, filename, **kwargs):
            Path(filename).write_bytes(b"partial")
            raise TransferCancelled()

        self.client.download_file.side_effect = download
        summary = self.worker(type="download")._execute_downloads("bucket", [("key", str(local), 10, None)], False)
        self.assertFalse(local.exists())
        self.assertLessEqual(summary["files"], 0)

    def test_failed_sync_does_not_delete_destination_files(self):
        local = self.root / "extra"
        local.write_text("preserve")
        worker = self.worker(type="sync")
        worker._run_pool = Mock(side_effect=OSError("failed"))
        with self.assertRaises(OSError):
            worker._sync_download("bucket", "", str(self.root), {}, {"extra": str(local)}, True)
        self.assertTrue(local.exists())

    def test_sync_upload_deletes_only_extraneous_keys(self):
        local = self.root / "file"
        local.write_bytes(b"data")
        worker = self.worker(type="sync")
        worker._run_pool = Mock(return_value={"files": 1})
        self.s3.delete_keys.return_value = 1
        summary = worker._sync_upload(
            "bucket", "prefix/", str(self.root), {"extra": {"Size": 2}}, {"file": str(local)}, True
        )
        self.s3.delete_keys.assert_called_once_with("bucket", ["prefix/extra"])
        self.assertEqual(summary["deleted"], 1)

    def test_invalid_operation_emits_failure_and_cancel_emits_summary(self):
        worker = self.worker(type="unknown")
        completed, failed = QSignalSpy(worker.completed), QSignalSpy(worker.failed)
        worker.run()
        self.assertEqual(len(completed), 0)
        self.assertIsInstance(failed[0][0], ValueError)
        worker = self.worker(type="download", dest_dir=str(self.root), selections=[{"type": "file", "key": "key"}])
        worker.cancel()
        completed, failed = QSignalSpy(worker.completed), QSignalSpy(worker.failed)
        worker.run()
        self.assertTrue(completed[0][0]["cancelled"])
        self.assertEqual(len(failed), 0)

    def test_invalid_sync_direction_is_rejected(self):
        worker = self.worker(type="sync", direction="invalid", local_dir=str(self.root))
        with self.assertRaises(ValueError):
            worker._run_sync()

    def test_empty_download_and_timestamp_fallback(self):
        summary = self.worker(type="download", dest_dir=str(self.root))._run_download()
        self.assertEqual(summary, {"files": 0, "bytes": 0, "skipped": 0, "cancelled": False})
        self.assertEqual(_norm_mtime(None), 0)
        self.assertEqual(_norm_mtime(Mock(timestamp=Mock(side_effect=OverflowError))), 0)
