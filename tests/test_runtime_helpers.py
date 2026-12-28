import logging
import os
import tempfile
from importlib.resources import as_file, files
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from botocore.exceptions import ClientError, NoCredentialsError
from PyQt6.QtCore import QThread
from PyQt6.QtTest import QSignalSpy

from aws_connect import locking, logging_utils, qt_utils
from aws_connect.aws import session, tags
from aws_connect.signal_handler import SignalHandler
from aws_connect.workers import WorkerThread
from qt_test_helpers import QtTestCase


class RuntimeHelperTests(QtTestCase):
    def test_worker_start_executes_off_gui_thread_and_finishes(self):
        worker = WorkerThread(lambda: QThread.currentThread() != self.qt_app.thread())
        completed = QSignalSpy(worker.finished)
        worker.start()
        if not completed:
            self.assertTrue(completed.wait(2000))
        self.assertTrue(worker.wait(2000))
        self.assertEqual(list(completed), [[True]])
        self.assertTrue(worker.isFinished())

    def test_worker_success_emits_result_once(self):
        worker = WorkerThread(lambda value, extra: value + extra, 3, extra=4)
        completed, failed = QSignalSpy(worker.finished), QSignalSpy(worker.error)
        worker.run()
        self.assertEqual(list(completed), [[7]])
        self.assertEqual(len(failed), 0)

    def test_worker_failure_preserves_exception(self):
        error = ValueError("failed")
        worker = WorkerThread(Mock(side_effect=error))
        completed, failed = QSignalSpy(worker.finished), QSignalSpy(worker.error)
        worker.run()
        self.assertEqual(len(completed), 0)
        self.assertIs(failed[0][0], error)

    def test_qt_application_is_reused(self):
        with patch.object(qt_utils, "get_app_icon", return_value=Mock(isNull=lambda: True)):
            self.assertIs(qt_utils.ensure_qt_app(), self.qt_app)

    def test_icon_fallback_uses_current_frozen_and_source_assets(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            module = root / "aws_connect/qt_utils.py"
            bundle = root / "bundle"
            for platform in ("linux", "darwin", "win32"):
                for frozen in (True, False):
                    name = "aws-connect.ico" if platform == "win32" else "aws-connect.png"
                    directory = bundle if frozen else module.parent / "project/assets/icons"
                    if not frozen and name == "aws-connect.png":
                        directory = directory / "hicolor" / "1024x1024" / "apps"
                    expected = directory / name
                    with (
                        self.subTest(platform=platform, frozen=frozen),
                        patch.object(qt_utils.sys, "platform", platform),
                        patch.object(qt_utils.sys, "_MEIPASS", str(bundle), create=True),
                        patch.object(qt_utils, "__file__", str(module)),
                        patch.object(qt_utils.Path, "exists", lambda candidate: candidate == expected),
                        patch.object(qt_utils, "QIcon") as icon,
                    ):
                        icon.fromTheme.return_value.isNull.return_value = True
                        self.assertIs(qt_utils.get_app_icon(), icon.return_value)
                        icon.assert_called_once_with(str(expected))

    def test_rpm_check_imports_the_installed_buildroot_package(self):
        import aws_connect

        buildroot = os.environ.get("AWS_CONNECT_RPM_BUILDROOT")
        if buildroot:
            self.assertTrue(Path(aws_connect.__file__).resolve().is_relative_to(Path(buildroot).resolve()))
            self.assertFalse((Path(aws_connect.__file__).resolve().parent / "project").exists())
            for name in ("README.md", "INSTALLATION.md", "CONFIGURATION.md", "AWS_PERMISSIONS.md", "LICENSE.md"):
                resource = files("aws_connect").joinpath("docs", *name.split("/"))
                self.assertTrue(resource.is_file(), name)
                self.assertTrue(resource.read_text(encoding="utf-8"))
                with as_file(resource) as path:
                    self.assertTrue(path.resolve().is_relative_to(Path(buildroot).resolve()))

    def test_signal_registration_without_sigquit_and_singleton(self):
        fake_signal = SimpleNamespace(SIGINT=2, SIGTERM=15, signal=Mock(), strsignal=Mock(return_value="Terminated"))
        with patch("aws_connect.signal_handler.signal", fake_signal), patch.object(SignalHandler, "_instance", None):
            handler = SignalHandler()
            self.assertIs(SignalHandler(), handler)
            self.assertEqual(fake_signal.signal.call_count, 2)
            handler.exit_gracefully(15, None)
            self.assertTrue(handler.stop)
            self.assertEqual((handler.name, handler.number), ("Terminated", 15))

    def test_lock_writes_pid_and_closes_on_contention(self):
        with tempfile.TemporaryDirectory() as temporary:
            file = Path(temporary) / "state" / "lock"
            native = SimpleNamespace(LOCK_EX=2, LOCK_NB=4, lockf=Mock())
            with patch.object(locking.sys, "platform", "linux"), patch.object(locking, "fcntl", native):
                handle = locking.acquire_single_instance_lock(file)
                self.assertEqual(file.read_text(), str(os.getpid()))
                handle.close()
                native.lockf.side_effect = OSError("held")
                self.assertIsNone(locking.acquire_single_instance_lock(file))

    def test_windows_lock_uses_nonblocking_byte_lock(self):
        with tempfile.TemporaryDirectory() as temporary:
            native = SimpleNamespace(LK_NBLCK=1, locking=Mock())
            with patch.object(locking.sys, "platform", "win32"), patch.object(locking, "msvcrt", native):
                handle = locking.acquire_single_instance_lock(Path(temporary) / "lock")
                self.assertEqual(native.locking.call_args.args[1:], (1, 1))
                handle.close()

    def test_log_rotation_and_zero_backups(self):
        with tempfile.TemporaryDirectory() as temporary:
            file = Path(temporary) / "app.log"
            file.write_text("new")
            Path(f"{file}.1").write_text("old")
            logging_utils.rotate_log_file(str(file), 2)
            self.assertEqual(Path(f"{file}.1").read_text(), "new")
            self.assertEqual(Path(f"{file}.2").read_text(), "old")
            self.assertFalse(file.exists())
            file.write_text("truncate")
            logging_utils.rotate_log_file(str(file), 0)
            self.assertEqual(file.read_text(), "")
            logging_utils.rotate_log_file(str(file.parent / "missing"), 3)

    def test_logging_configuration_uses_requested_limits(self):
        root, credentials = Mock(handlers=[]), Mock()
        original_level = logging_utils.logger.level
        self.addCleanup(logging_utils.logger.setLevel, original_level)
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(
                logging_utils.logging, "getLogger", side_effect=lambda name=None: root if name is None else credentials
            ),
            patch.object(logging_utils, "RotatingFileHandler") as factory,
        ):
            file = str(Path(temporary) / "log")
            logging_utils.configure_root_logging(
                {"logging": {"file": file, "debug": True, "max_bytes": 100, "backup_count": 2}}
            )
            factory.assert_called_once_with(file, maxBytes=100, backupCount=2)
            root.setLevel.assert_called_once_with(logging.DEBUG)
            credentials.setLevel.assert_called_once_with(logging.WARNING)
            for call in root.addHandler.call_args_list:
                call.args[0].close()

    def test_tag_formats_missing_values_and_response_keys(self):
        values = [{"Key": "Name", "Value": "one"}, {"key": "lower", "value": 12}, {"Key": "empty"}, {"Value": "skip"}]
        expected = {"Name": "one", "lower": "12", "empty": ""}
        self.assertEqual(tags.tags_to_dict(values), expected)
        self.assertEqual(tags.tags_to_dict(None), {})
        for key in ("Tags", "tags", "TagList"):
            self.assertEqual(tags.parse_tags_response({key: values}), expected)

    def test_tag_permission_errors_have_safe_empty_result(self):
        client = Mock()
        client.list_tags_for_resource.side_effect = ClientError({"Error": {"Code": "AccessDenied"}}, "ListTags")
        self.assertEqual(tags.fetch_rds_tags(client, "arn"), {})
        self.assertEqual(tags.fetch_ecs_tags(client, "arn"), {})

    def test_session_factory_preserves_context_and_handles_missing_credentials(self):
        with patch.object(session.boto3, "Session") as factory:
            self.assertIs(session.create_session("profile", "region"), factory.return_value)
            factory.assert_called_once_with(profile_name="profile", region_name="region")
            factory.side_effect = NoCredentialsError()
            with patch("builtins.print"):
                self.assertIsNone(session.create_session("profile", "region"))
