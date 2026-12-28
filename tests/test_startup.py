import importlib
from pathlib import Path
from unittest.mock import Mock, patch

from botocore.exceptions import NoCredentialsError, ProfileNotFound
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QComboBox

from aws_connect import entrypoint
from qt_test_helpers import AppHarness, QtTestCase


class StartupTests(QtTestCase):
    def test_initial_session_can_be_missing_before_opening_help(self):
        window = AppHarness()
        window._create_aws_session = Mock(side_effect=ProfileNotFound(profile="default"))
        self.assertIsNone(window.new_aws_session())
        self.assertIsNone(window.aws_session)

    def test_profile_discovery_does_not_require_an_active_credential_session(self):
        window = AppHarness()
        window.settings = {"aws": {}}
        window._credential_status = {("old", "region"): {"status": "known", "expiration": "old"}}
        window._credential_verified_context = ("old", "region")
        window._credential_status_generation = 4
        window.account_combo = QComboBox()
        window.get_aws_session = Mock(side_effect=AssertionError("No authenticated session yet"))
        window._load_account_ids = Mock()
        window._profiles_with_expired_credentials = Mock(return_value=([], []))
        window._update_profile_statuses = Mock()
        with patch("aws_connect.app.botocore.session.Session", return_value=Mock(available_profiles=["development"])):
            window.load_profiles()
        self.assertEqual(window.account_combo.itemData(0, Qt.ItemDataRole.UserRole), "development")
        window.get_aws_session.assert_not_called()
        self.assertEqual(window._credential_status, {})
        self.assertIsNone(window._credential_verified_context)
        self.assertEqual(window._credential_status_generation, 5)

    def test_exported_login_helper_uses_explicit_profile_region_and_configured_cli(self):
        session = Mock()
        session.client.return_value.get_caller_identity.side_effect = [
            NoCredentialsError(),
            {"Account": "123456789012"},
        ]
        with (
            patch.object(entrypoint, "ensure_qt_app"),
            patch.object(entrypoint, "create_session", return_value=session) as factory,
            patch.object(entrypoint, "load_raw_settings", return_value={"aws": {"cli_path": "/configured/aws"}}),
            patch.object(entrypoint, "load_sso_max_workers", return_value=2),
            patch.object(entrypoint, "resolve_aws_cli_path", return_value="/configured/aws"),
            patch.object(entrypoint.QMessageBox, "question", return_value=entrypoint.QMessageBox.StandardButton.Yes),
            patch.object(entrypoint.QMessageBox, "critical") as critical,
            patch.object(entrypoint, "run_aws_login", return_value=(True, "", [], ["default"])) as login,
        ):
            entrypoint.check_aws_login()
        login.assert_called_once_with(
            profile=entrypoint.default_profile,
            region=entrypoint.default_region,
            max_workers=2,
            aws_bin="/configured/aws",
        )
        self.assertEqual(factory.call_count, 2)
        factory.assert_called_with(entrypoint.default_profile, entrypoint.default_region, aws_bin="/configured/aws")
        critical.assert_not_called()

    def test_import_does_not_create_or_truncate_user_logs(self):
        with patch.object(Path, "mkdir") as mkdir, patch.object(Path, "open") as open_file:
            importlib.reload(entrypoint)
        mkdir.assert_not_called()
        open_file.assert_not_called()

    def test_main_shows_window_before_entering_event_loop(self):
        calls = []
        app = Mock()
        app.exec.side_effect = lambda: calls.append("event-loop") or 0
        window = Mock()
        window.show.side_effect = lambda: calls.append("show")
        with (
            patch.object(entrypoint, "_install_crash_logger"),
            patch.object(entrypoint, "_log_startup"),
            patch.object(entrypoint, "_redirect_output"),
            patch.object(entrypoint, "ensure_qt_app", return_value=app),
            patch.object(entrypoint, "load_raw_settings", return_value={"window": {"single_instance": False}}),
            patch.object(entrypoint, "AWSConnectAppQt", return_value=window),
            self.assertRaises(SystemExit) as result,
        ):
            entrypoint.main()
        self.assertEqual(result.exception.code, 0)
        self.assertEqual(calls, ["show", "event-loop"])
