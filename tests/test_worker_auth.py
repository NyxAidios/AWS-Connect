import os
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import botocore.exceptions as exceptions
from botocore.exceptions import ClientError, UnauthorizedSSOTokenError
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QComboBox, QDialog, QMessageBox

from aws_connect.aws.login_credentials import LoginRequiredError
from aws_connect.aws.session import CredentialVerification
from qt_test_helpers import AppHarness, FakeWorker, QtTestCase, WindowHarness


class WorkerAuthTests(QtTestCase):
    def setUp(self):
        self.app = WindowHarness()
        self.addCleanup(self.app.close)
        self.app._threads = []
        self.app._pending_auth_operations = []
        self.app._auth_prompt_active = False
        self.app._auth_prompt_dialog = None
        self.app._auth_required = False
        self.app._login_running = False
        self.app._is_shutting_down = False
        self.app._set_status_message = Mock()
        self.app._show_non_modal_message = Mock()
        self.app._run_aws_login_async = Mock()
        self.app.get_profile_region = Mock(return_value=("profile", "region"))
        FakeWorker.instances = []
        patcher = patch("aws_connect.app.WorkerThread", FakeWorker)
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.close_prompt)

    def close_prompt(self):
        dialog = self.app._auth_prompt_dialog
        if dialog is not None:
            dialog.reject()

    def error(self, code="ExpiredToken"):
        return ClientError({"Error": {"Code": code, "Message": "expired"}}, "Describe")

    def test_auth_classification_includes_expired_token_exception(self):
        self.assertTrue(self.app._is_auth_error(self.error("ExpiredTokenException")))
        self.assertTrue(self.app._is_auth_error(UnauthorizedSSOTokenError()))
        self.assertTrue(self.app._is_auth_error(RuntimeError("ExpiredTokenException")))
        self.assertFalse(self.app._is_auth_error(self.error("AccessDenied")))

    def test_auth_prompt_is_usable_above_a_modal_picker_and_preserves_ownership(self):
        picker = QDialog(self.app)
        self.addCleanup(picker.close)
        picker.setModal(True)
        picker.show()
        context = ("profile", "region")
        operation = Mock(side_effect=[self.error(), "started"])
        finished = Mock()
        self.app._start_worker(operation, finished, "Error", "Failed", context=context)
        FakeWorker.instances[-1].complete()
        prompt = self.app._auth_prompt_dialog
        self.assertIs(prompt.parentWidget(), self.app)
        self.assertFalse(prompt.isModal())
        self.qt_app.processEvents()
        button = prompt.button(QMessageBox.StandardButton.Yes)
        window = prompt.windowHandle()
        self.assertIsNotNone(window)
        position = window.mapFromGlobal(button.mapToGlobal(button.rect().center()))
        QTest.mouseClick(window, Qt.MouseButton.LeftButton, pos=position)
        self.qt_app.processEvents()
        self.app._run_aws_login_async.assert_called_once_with(context=context)
        with patch("aws_connect.app.QTimer.singleShot", side_effect=lambda delay, callback: callback()):
            self.app._finish_auth_operations(True, context=context)
        FakeWorker.instances[-1].complete()
        self.assertEqual(operation.call_count, 2)
        finished.assert_called_once_with("started")
        self.assertEqual(self.app._pending_auth_operations, [])

    def test_console_login_required_error_enters_standard_auth_recovery(self):
        error = LoginRequiredError(profile="profile")
        self.assertTrue(self.app._is_auth_error(error))
        retry = Mock()
        self.assertTrue(self.app._handle_auth_error(error, retry=retry))
        self.assertEqual(len(self.app._pending_auth_operations), 1)
        self.assertFalse(self.app._auth_prompt_dialog.isModal())

    def test_console_cli_expiry_stderr_is_recognized_for_port_forward_recovery(self):
        for message in (
            "Your session has expired. Please reauthenticate using 'aws login'.",
            "Your session has expired or credentials have changed. Please reauthenticate using 'aws login'.",
        ):
            with self.subTest(message=message):
                self.assertTrue(self.app._is_auth_error(RuntimeError(message)))
        self.assertFalse(self.app._is_auth_error(RuntimeError("Access denied; ask an administrator about aws login")))

    def test_unrelated_error_is_not_suppressed_while_prompting(self):
        self.app._auth_prompt_active = True
        self.assertFalse(self.app._handle_auth_error(ValueError("not auth")))

    def test_worker_success_and_failure_clean_up_threads(self):
        finished, failed = Mock(), Mock()
        self.app._start_worker(lambda: 42, finished, "Error", "Failed", on_error=failed)
        FakeWorker.instances[-1].complete()
        finished.assert_called_once_with(42)
        self.assertEqual(self.app._threads, [])
        error = ValueError("broken")
        self.app._start_worker(Mock(side_effect=error), finished, "Error", "Failed", on_error=failed)
        FakeWorker.instances[-1].complete()
        failed.assert_called_once_with(error)
        self.app._show_non_modal_message.assert_called_once()
        self.assertEqual(self.app._threads, [])

    def test_two_auth_failures_share_nonmodal_prompt_and_both_retry(self):
        callbacks = [Mock(side_effect=[self.error(), "one"]), Mock(side_effect=[self.error(), "two"])]
        completions = [Mock(), Mock()]
        final_error = Mock()
        for callback, complete in zip(callbacks, completions):
            self.app._start_worker(callback, complete, "Error", "Failed", on_error=final_error)
            FakeWorker.instances[-1].complete()
        self.assertEqual(len(self.app._pending_auth_operations), 2)
        dialog = self.app._auth_prompt_dialog
        self.assertIsNotNone(dialog)
        self.assertFalse(dialog.isModal())
        final_error.assert_not_called()
        with patch("aws_connect.app.QTimer.singleShot", side_effect=lambda delay, callback: callback()):
            self.app._finish_auth_operations(True)
        for worker in FakeWorker.instances[2:]:
            worker.complete()
        for callback in callbacks:
            self.assertEqual(callback.call_count, 2)
        completions[0].assert_called_once_with("one")
        completions[1].assert_called_once_with("two")
        self.assertEqual(self.app._pending_auth_operations, [])

    def test_retry_failure_cannot_start_another_login(self):
        callback = Mock(side_effect=self.error())
        failed = Mock()
        self.app._start_worker(callback, Mock(), "Error", "Failed", on_error=failed)
        FakeWorker.instances[-1].complete()
        with patch("aws_connect.app.QTimer.singleShot", side_effect=lambda delay, callback: callback()):
            self.app._finish_auth_operations(True)
        FakeWorker.instances[-1].complete()
        self.assertEqual(callback.call_count, 2)
        self.assertEqual(self.app._pending_auth_operations, [])
        failed.assert_called_once()
        self.app._show_non_modal_message.assert_called_once()

    def test_another_profiles_login_never_resumes_a_bookmark_operation(self):
        first_context = ("saved-profile", "eu-west-1")
        second_context = ("other-profile", "us-east-1")
        cli_expiry = subprocess.CalledProcessError(1, ["kubectl", "get"], stderr=b"ExpiredToken")
        first, second = Mock(side_effect=[cli_expiry, "ready"]), Mock(side_effect=self.error())
        finished, rejected = Mock(), Mock()
        self.app._start_worker(first, finished, "Error", "Failed", context=first_context)
        FakeWorker.instances[-1].complete()
        self.assertIn(first_context[0], self.app._auth_prompt_dialog.informativeText())
        self.app._start_worker(second, Mock(), "Error", "Failed", context=second_context, on_error=rejected)
        FakeWorker.instances[-1].complete()
        self.assertEqual(self.app._auth_context, first_context)
        self.assertEqual(len(self.app._pending_auth_operations), 1)
        self.assertIn("Another AWS profile", str(rejected.call_args.args[0]))
        with patch("aws_connect.app.QTimer.singleShot", side_effect=lambda delay, callback: callback()):
            self.app._finish_auth_operations(True, context=first_context)
        FakeWorker.instances[-1].complete()
        finished.assert_called_once_with("ready")
        self.assertEqual(first.call_count, 2)
        self.assertEqual(second.call_count, 1)

    def test_cancelled_login_reports_terminal_error_and_does_not_retry(self):
        callback, failed = Mock(side_effect=self.error()), Mock()
        self.app._start_worker(callback, Mock(), "Error", "Failed", on_error=failed)
        FakeWorker.instances[-1].complete()
        self.app._finish_auth_operations(False, RuntimeError("Login cancelled"))
        self.assertEqual(callback.call_count, 1)
        failed.assert_called_once()
        self.assertEqual(self.app._pending_auth_operations, [])

    def test_automatic_load_summary_survives_auth_retry_or_cancellation(self):
        self.app._setup_load_error_notifications()
        for success in (True, False):
            with self.subTest(login_success=success):
                context = self.app._begin_automatic_load(("profile", "region"))
                operations = []
                final_errors = []
                first = len(FakeWorker.instances)
                for resource in ("ec2", "rds"):
                    operation = Mock(side_effect=[self.error(), RuntimeError(f"{resource} network failure")])
                    failed = Mock()
                    operations.append(operation)
                    final_errors.append(failed)
                    self.app._start_worker(
                        operation,
                        Mock(),
                        f"{resource} Error",
                        f"Error loading {resource}",
                        on_error=failed,
                        notify_error=self.app._load_error_notifier(resource, context),
                    )
                for worker in FakeWorker.instances[first:]:
                    worker.complete()
                self.assertEqual(len(self.app._pending_auth_operations), 2)
                self.assertEqual(self.app._load_errors, {})
                with patch("aws_connect.app.QTimer.singleShot", side_effect=lambda delay, callback: callback()):
                    self.app._finish_auth_operations(success, None if success else RuntimeError("Login cancelled"))
                if success:
                    for worker in FakeWorker.instances[first + 2 :]:
                        worker.complete()
                self.assertEqual(set(self.app._load_errors), {"ec2", "rds"})
                for operation, failed in zip(operations, final_errors):
                    self.assertEqual(operation.call_count, 2 if success else 1)
                    failed.assert_called_once()
                self.assertEqual(self.app._pending_auth_operations, [])
                self.assertEqual(self.app._threads, [])
                self.app._show_non_modal_message.assert_not_called()

    def test_manual_errors_still_open_a_dialog_while_an_automatic_load_is_pending(self):
        self.app._setup_load_error_notifications()
        context = self.app._begin_automatic_load(("profile", "region"))
        self.app._start_worker(
            Mock(side_effect=RuntimeError("automatic load failed")),
            Mock(),
            "EC2 Error",
            "Error loading EC2",
            notify_error=self.app._load_error_notifier("ec2", context),
        )
        automatic_worker = FakeWorker.instances[-1]
        self.app._start_worker(Mock(side_effect=RuntimeError("explicit action failed")), Mock(), "Error", "Failed")
        FakeWorker.instances[-1].complete()
        self.app._show_non_modal_message.assert_called_once()
        automatic_worker.complete()
        self.assertEqual(set(self.app._load_errors), {"ec2"})
        self.app._show_non_modal_message.assert_called_once()

    def test_auth_while_login_running_queues_without_new_prompt(self):
        self.app._login_running = True
        retry = Mock()
        self.assertTrue(self.app._handle_auth_error(self.error(), retry=retry))
        self.assertIsNone(self.app._auth_prompt_dialog)
        self.assertEqual(len(self.app._pending_auth_operations), 1)

    def test_silent_worker_still_performs_final_cleanup(self):
        failed = Mock()
        self.app._start_worker(
            Mock(side_effect=ValueError("failure")), Mock(), "Error", "Failed", on_error=failed, silent=True
        )
        FakeWorker.instances[-1].complete()
        failed.assert_called_once()
        self.app._show_non_modal_message.assert_not_called()

    def test_terminal_worker_auth_error_updates_its_original_context(self):
        self.app.account_combo = QComboBox(self.app)
        self.app._start_worker(Mock(side_effect=self.error()), Mock(), "Error", "Failed", handle_auth=False)
        self.app.get_profile_region.return_value = ("other", "other-region")
        FakeWorker.instances[-1].complete()
        self.assertEqual(self.app._credential_status[("profile", "region")]["status"], "failed")
        self.assertNotIn(("other", "other-region"), self.app._credential_status)

    def test_credential_preflight_runs_off_ui_thread_and_resumes_once(self):
        self.app._verify_credentials = Mock(return_value=(True, False))
        resume = Mock()
        self.assertFalse(self.app._ensure_authenticated(on_verified=resume))
        self.app._verify_credentials.assert_not_called()
        self.assertFalse(self.app._ensure_authenticated(on_verified=resume))
        self.assertEqual(len(FakeWorker.instances), 1)
        with patch("aws_connect.app.QTimer.singleShot", side_effect=lambda delay, callback: callback()):
            FakeWorker.instances[-1].complete()
        resume.assert_called_once()
        self.assertTrue(self.app._ensure_authenticated())
        self.app._verify_credentials.assert_called_once_with(("profile", "region"))

    def test_credential_preflight_auth_failure_queues_original_continuation(self):
        self.app._verify_credentials = Mock(return_value=(False, True))
        resume = Mock()
        self.app._ensure_authenticated(on_verified=resume)
        FakeWorker.instances[-1].complete()
        self.assertEqual(len(self.app._pending_auth_operations), 1)
        self.assertIs(self.app._pending_auth_operations[0][0], resume)

    def test_preflight_accepts_expiry_metadata_only_after_successful_completion(self):
        expiration = datetime.now(timezone.utc) + timedelta(hours=1)
        self.app._credential_status = {}
        self.app._verify_credentials = Mock(
            return_value=CredentialVerification(
                True,
                False,
                {"method": "login", "expiration": expiration},
            )
        )
        self.app._ensure_authenticated(on_verified=Mock())
        self.assertEqual(self.app._credential_status, {})
        with patch("aws_connect.app.QTimer.singleShot", side_effect=lambda delay, callback: callback()):
            FakeWorker.instances[-1].complete()
        self.assertEqual(
            self.app._credential_status[("profile", "region")],
            {
                "status": "known",
                "method": "login",
                "expiration": expiration,
            },
        )

    def test_changed_selection_rejects_preflight_expiry_metadata(self):
        self.app._credential_status = {}
        self.app._verify_credentials = Mock(
            return_value=CredentialVerification(
                True,
                False,
                {"method": "login", "expiration": datetime.now(timezone.utc)},
            )
        )
        self.app._ensure_authenticated(on_verified=Mock())
        self.app.get_profile_region.return_value = ("other", "other-region")
        with patch("aws_connect.app.QTimer.singleShot"):
            FakeWorker.instances[-1].complete()
        self.assertEqual(self.app._credential_status, {})
        self.assertIsNone(getattr(self.app, "_credential_verified_context", None))

    def _use_real_status_bar(self):
        self.app._set_status_message = AppHarness.__getattr__(self.app, "_set_status_message")
        self.app._current_tab_key = Mock(return_value="ec2")
        self.app._idle_status_message = Mock(return_value="IAM profile ready")
        self.app._global_status_message = ""
        self.app._transient_status_message = ""

    def test_stored_sso_status_is_not_restored_for_another_account_or_region(self):
        self._use_real_status_bar()
        for selected in (("iam", "us-east-1"), ("sso", "us-west-2")):
            with self.subTest(selected=selected):
                self.app.get_profile_region.return_value = ("sso", "us-east-1")
                self.app._set_status_message("Checking AWS credentials...", context=("sso", "us-east-1"))
                self.app.get_profile_region.return_value = selected
                self.app._refresh_status_message()
                self.assertEqual(self.app.statusBar().currentMessage(), "IAM profile ready")
                self.assertEqual(self.app._global_status_message, "")

    def test_refresh_does_not_claim_to_check_iam_while_an_sso_check_is_running(self):
        self._use_real_status_bar()
        self.app._initializing = False
        self.app._loading_tabs = set()
        self.app._credential_check_context = ("sso", "us-east-1")
        self.app.get_profile_region.return_value = ("iam", "us-west-2")
        self.app._set_status_message("")
        self.app.refresh_active_tab(force_single=True)
        self.assertEqual(self.app.statusBar().currentMessage(), "IAM profile ready")
        self.assertEqual(FakeWorker.instances, [])

    def test_old_transient_timer_cannot_restore_sso_text_or_clear_iam_messages(self):
        self._use_real_status_bar()
        self.app.get_profile_region.return_value = ("sso", "us-east-1")
        self.app._set_status_message("Checking AWS credentials...")
        with patch("aws_connect.app.QTimer.singleShot") as timer:
            self.app._show_transient_status_message("SSO code copied", 1000)
        old_timeout = timer.call_args.args[1]
        self.app.get_profile_region.return_value = ("iam", "us-west-2")
        self.app._refresh_status_message()
        self.assertEqual(self.app.statusBar().currentMessage(), "IAM profile ready")
        with patch("aws_connect.app.QTimer.singleShot"):
            self.app._show_transient_status_message("IAM value copied", 1000)
        old_timeout()
        self.assertEqual(self.app.statusBar().currentMessage(), "IAM value copied")

    def test_returning_to_account_with_active_check_restores_its_own_progress(self):
        self._use_real_status_bar()
        self.app.get_profile_region.return_value = ("sso", "us-east-1")
        self.app._ensure_authenticated(on_verified=Mock())
        self.app.get_profile_region.return_value = ("iam", "us-west-2")
        self.app._refresh_status_message()
        self.assertEqual(self.app.statusBar().currentMessage(), "IAM profile ready")
        self.app.get_profile_region.return_value = ("sso", "us-east-1")
        self.app._ensure_authenticated(on_verified=Mock())
        self.assertEqual(self.app.statusBar().currentMessage(), "Checking AWS credentials...")
        self.assertEqual(len(FakeWorker.instances), 1)

    def test_stale_sso_preflight_error_does_not_replace_selected_iam_status(self):
        self._use_real_status_bar()
        self.app.get_profile_region.return_value = ("sso", "us-east-1")
        self.app._verify_credentials = Mock(side_effect=RuntimeError("SSO credential check failed"))
        self.app._ensure_authenticated(on_verified=Mock())
        self.app.get_profile_region.return_value = ("iam", "us-west-2")
        self.app._set_status_message("")
        FakeWorker.instances[-1].complete()
        self.assertEqual(self.app.statusBar().currentMessage(), "IAM profile ready")
        self.assertNotEqual(self.app._global_status_message, "SSO credential check failed")

    def test_cancelling_sso_auth_prompt_preserves_selected_iam_status(self):
        self._use_real_status_bar()
        self.app.get_profile_region.return_value = ("sso", "us-east-1")
        self.app._verify_credentials = Mock(return_value=(False, True))
        self.app._ensure_authenticated(on_verified=Mock())
        FakeWorker.instances[-1].complete()
        dialog = self.app._auth_prompt_dialog
        self.app.get_profile_region.return_value = ("iam", "us-west-2")
        self.app._set_status_message("")
        dialog.reject()
        self.assertEqual(self.app.statusBar().currentMessage(), "IAM profile ready")
        self.assertEqual(self.app._pending_auth_operations, [])

    def test_accepting_sso_auth_prompt_uses_its_original_account_after_switch(self):
        self._use_real_status_bar()
        self.app.get_profile_region.return_value = ("sso", "us-east-1")
        self.app._handle_auth_error(self.error(), retry=Mock())
        dialog = self.app._auth_prompt_dialog
        self.app.get_profile_region.return_value = ("iam", "us-west-2")
        self.app._set_status_message("")
        dialog.button(QMessageBox.StandardButton.Yes).click()
        self.app._run_aws_login_async.assert_called_once_with(context=("sso", "us-east-1"))
        self.assertEqual(self.app.statusBar().currentMessage(), "IAM profile ready")

    def test_auth_failure_removes_previously_accepted_expiry(self):
        context = ("profile", "region")
        self.app._record_credential_status(
            context,
            "known",
            CredentialVerification(
                True,
                False,
                {"method": "login", "expiration": datetime.now(timezone.utc)},
            ),
        )
        self.app._verify_credentials = Mock(return_value=(False, True))
        self.app._ensure_authenticated(on_verified=Mock())
        FakeWorker.instances[-1].complete()
        self.assertEqual(self.app._credential_status[context]["status"], "failed")
        self.assertIsNone(self.app._credential_status[context]["expiration"])

    def test_missing_cli_finishes_pending_auth_operations(self):
        self.app._run_aws_login_async = AppHarness.__getattr__(self.app, "_run_aws_login_async")
        self.app._ensure_login_log_dialog = Mock()
        self.app.login_log_text = Mock()
        self.app.login_log_dialog = Mock()
        self.app._append_login_log = Mock()
        self.app._ensure_aws_cli_path = Mock(return_value="")
        failed = Mock()
        self.app._handle_auth_error(self.error(), retry=Mock(), on_error=failed)
        self.app._run_aws_login_async()
        failed.assert_called_once()
        self.assertEqual(self.app._pending_auth_operations, [])

    def test_login_failure_drains_pending_work(self):
        self.app._run_aws_login_async = AppHarness.__getattr__(self.app, "_run_aws_login_async")
        self.app._ensure_login_log_dialog = Mock()
        self.app.login_log_text = Mock()
        self.app.login_log_dialog = Mock()
        self.app._append_login_log = Mock()
        self.app._ensure_aws_cli_path = Mock(return_value="aws")
        self.app._login_proc_holder = []
        self.app._current_profile_name = Mock(return_value="profile")
        self.app.settings = {"aws": {"sso_max_workers": 2}}
        self.app.login_log_signal = Mock()
        self.app._verify_credentials = Mock(return_value=(False, True))
        failed = Mock()
        self.app._handle_auth_error(self.error(), retry=Mock(), on_error=failed)
        self.app._run_aws_login_async()
        with patch("aws_connect.app.run_aws_login", return_value=(False, "login failed", [], [])):
            FakeWorker.instances[-1].complete()
        failed.assert_called_once()
        self.assertFalse(self.app._login_running)
        self.assertEqual(self.app._pending_auth_operations, [])

    def test_login_success_drains_all_work_without_duplicate_refresh(self):
        self.app._run_aws_login_async = AppHarness.__getattr__(self.app, "_run_aws_login_async")
        for name in (
            "_ensure_login_log_dialog",
            "_append_login_log",
            "_update_profile_statuses",
            "_mark_profile_known",
            "refresh_views",
        ):
            setattr(self.app, name, Mock())
        self.app.login_log_text = Mock()
        self.app.login_log_dialog = Mock()
        self.app.login_log_signal = Mock()
        self.app._ensure_aws_cli_path = Mock(return_value="aws")
        self.app._login_proc_holder = []
        self.app._current_profile_name = Mock(return_value="profile")
        self.app._profiles_with_expired_credentials = Mock(return_value=([], []))
        self.app._verify_credentials = Mock(return_value=(True, False))
        self.app.settings = {"aws": {}}
        self.app._resource_cache = {"ec2": {"cached": []}}
        self.app._ecs_drill_cache = {}
        self.app._eks_drill_cache = {}
        self.app._port_forwards = []
        retries = [Mock(), Mock()]
        self.app._login_running = True
        for retry in retries:
            self.app._handle_auth_error(self.error(), retry=retry)
        self.app._login_running = False
        self.app._run_aws_login_async()
        with (
            patch("aws_connect.app.run_aws_login", return_value=(True, "", [], ["profile"])),
            patch("aws_connect.app.botocore.session.Session") as session,
            patch("aws_connect.app.QTimer.singleShot", side_effect=lambda delay, callback: callback()),
        ):
            session.return_value.get_config_variable.return_value = "missing-test-credentials"
            FakeWorker.instances[-1].complete()
        for retry in retries:
            retry.assert_called_once()
        self.app.refresh_views.assert_not_called()
        self.app._verify_credentials.assert_called_once_with(("profile", "region"))
        self.assertEqual(self.app._resource_cache, {})

    def _prepare_login(self):
        self.app._run_aws_login_async = AppHarness.__getattr__(self.app, "_run_aws_login_async")
        for name in (
            "_ensure_login_log_dialog",
            "_append_login_log",
            "_update_profile_statuses",
            "_mark_profile_known",
            "refresh_views",
        ):
            setattr(self.app, name, Mock())
        self.app.login_log_text = Mock()
        self.app.login_log_dialog = Mock()
        self.app.login_log_signal = Mock()
        self.app._ensure_aws_cli_path = Mock(return_value="/configured/aws")
        self.app._profiles_with_expired_credentials = Mock(return_value=([], []))
        self.app._verify_credentials = Mock(return_value=(True, False))
        self.app.settings = {"aws": {}}
        self.app._resource_cache = {"ec2": {"cached": []}}
        self.app._ecs_drill_cache = {}
        self.app._eks_drill_cache = {}
        self.app._port_forwards = []

    def test_login_captures_profile_region_and_prevents_duplicate_attempts(self):
        self._prepare_login()
        expiration = datetime.now(timezone.utc) + timedelta(hours=1)
        self.app._verify_credentials.return_value = CredentialVerification(
            True,
            False,
            {"method": "login", "expiration": expiration},
        )
        self.app._run_aws_login_async()
        self.app.get_profile_region.return_value = ("other", "other-region")
        self.app._run_aws_login_async()
        self.assertEqual(len(FakeWorker.instances), 1)
        with patch("aws_connect.app.run_aws_login", return_value=(True, "", [], ["profile"])) as login:
            FakeWorker.instances[-1].complete()
        self.assertEqual(login.call_args.kwargs["profile"], "profile")
        self.assertEqual(login.call_args.kwargs["region"], "region")
        self.assertEqual(login.call_args.kwargs["aws_bin"], "/configured/aws")
        self.app._verify_credentials.assert_called_once_with(("profile", "region"))
        self.assertEqual(self.app._credential_verified_context, ("profile", "region"))
        self.assertEqual(self.app._credential_status[("profile", "region")]["expiration"], expiration)
        self.assertNotIn(("other", "other-region"), self.app._credential_status)

    def test_verified_login_does_not_require_selected_credentials_file_section(self):
        self._prepare_login()
        with tempfile.TemporaryDirectory() as temporary:
            credentials_path = Path(temporary) / "credentials"
            credentials_path.write_text("[unrelated]\naws_access_key_id=existing\n", encoding="utf-8")
            with (
                patch.dict(os.environ, {"AWS_SHARED_CREDENTIALS_FILE": str(credentials_path)}),
                patch("aws_connect.app.run_aws_login", return_value=(True, "", [], ["profile"])),
            ):
                self.app._run_aws_login_async()
                FakeWorker.instances[-1].complete()
        self.app._update_profile_statuses.assert_called_once_with([], ["profile"], [])
        self.app._mark_profile_known.assert_called_once_with("profile")
        self.assertFalse(self.app._auth_required)

    def test_cancelled_attempt_skips_verification_and_ignores_late_success(self):
        self._prepare_login()
        self.app._run_aws_login_async()
        self.app._login_cancel_event.set()
        self.app._run_aws_login_async()
        self.assertEqual(len(FakeWorker.instances), 1)
        with patch("aws_connect.app.run_aws_login", return_value=(True, "", [], ["profile"])) as login:
            FakeWorker.instances[-1].complete()
        login.assert_not_called()
        self.app._verify_credentials.assert_not_called()
        self.app._update_profile_statuses.assert_not_called()
        self.assertFalse(self.app._login_running)

    def test_cancelled_sso_login_does_not_replace_selected_iam_status(self):
        self._prepare_login()
        self._use_real_status_bar()
        self.app.get_profile_region.return_value = ("sso", "us-east-1")
        self.app._run_aws_login_async()
        self.app.get_profile_region.return_value = ("iam", "us-west-2")
        self.app._set_status_message("")
        self.app._login_cancel_event.set()
        FakeWorker.instances[-1].complete()
        self.assertEqual(self.app.statusBar().currentMessage(), "IAM profile ready")
        self.assertNotEqual(self.app._global_status_message, "AWS login cancelled.")

    def test_late_sso_login_failure_or_sync_warning_preserves_selected_iam_status(self):
        for login_result in (
            (False, "SSO login failed", [], []),
            (True, "", [("sso-other", "sync failed")], ["sso", "sso-other"]),
        ):
            with self.subTest(result=login_result):
                self._prepare_login()
                self._use_real_status_bar()
                self.app.get_profile_region.return_value = ("sso", "us-east-1")
                self.app._run_aws_login_async()
                self.app.get_profile_region.return_value = ("iam", "us-west-2")
                self.app._set_status_message("")
                with patch("aws_connect.app.run_aws_login", return_value=login_result):
                    FakeWorker.instances[-1].complete()
                self.assertEqual(self.app.statusBar().currentMessage(), "IAM profile ready")

    def test_starting_login_invalidates_late_preflight_success(self):
        self._prepare_login()
        self.app._verify_credentials.return_value = CredentialVerification(
            True,
            False,
            {"method": "login", "expiration": datetime.now(timezone.utc)},
        )
        resume = Mock()
        self.app._ensure_authenticated(on_verified=resume)
        preflight = FakeWorker.instances[-1]
        self.app._run_aws_login_async()
        preflight.complete()
        self.assertEqual(self.app._credential_status[("profile", "region")]["status"], "unknown")
        self.assertIsNone(self.app._credential_status[("profile", "region")]["expiration"])
        self.assertIsNone(self.app._credential_verified_context)
        resume.assert_not_called()
        self.app._login_cancel_event.set()
        FakeWorker.instances[-1].complete()

    def test_cancellation_after_verification_cannot_publish_expiry(self):
        self._prepare_login()
        self.app._run_aws_login_async()

        def verify(context):
            self.app._login_cancel_event.set()
            return CredentialVerification(
                True,
                False,
                {
                    "method": "login",
                    "expiration": datetime.now(timezone.utc) + timedelta(hours=1),
                },
            )

        self.app._verify_credentials.side_effect = verify
        with patch("aws_connect.app.run_aws_login", return_value=(True, "", [], ["profile"])):
            FakeWorker.instances[-1].complete()
        self.assertEqual(self.app._credential_status[("profile", "region")]["status"], "unknown")
        self.assertIsNone(self.app._credential_status[("profile", "region")]["expiration"])
        self.assertIsNone(self.app._credential_verified_context)

    def test_verification_preserves_console_login_required_and_terminal_failures(self):
        errors = [
            LoginRequiredError(profile="profile"),
            exceptions.CredentialRetrievalError(provider="test", error_msg="denied"),
        ]
        refresh_error = getattr(exceptions, "LoginRefreshRequired", None)
        if refresh_error is not None:
            errors.append(refresh_error())
        for error in errors:
            with self.subTest(error=type(error)), patch.object(self.app, "_create_aws_session", side_effect=error):
                self.assertEqual(
                    self.app._verify_credentials(("profile", "region")), (False, self.app._is_auth_error(error))
                )
                self.assertIs(self.app._credential_verification_error[1], error)

    def test_verification_returns_only_non_secret_metadata_from_its_own_session(self):
        expiration = datetime.now(timezone.utc) + timedelta(hours=1)
        credentials = Mock(method="login", expiry_time=None, _expiry_time=expiration)
        session = Mock()
        session.get_credentials.return_value = credentials
        session.client.return_value.get_caller_identity.return_value = {"Account": "123456789012"}
        with patch.object(self.app, "_create_aws_session", return_value=session):
            result = self.app._verify_credentials(("profile", "region"))
        self.assertEqual(result, (True, False))
        self.assertEqual(result.metadata, {"method": "login", "expiration": expiration})
        session.get_credentials.assert_called_once_with()
        credentials.get_frozen_credentials.assert_not_called()

    def test_missing_or_unreadable_expiry_does_not_turn_successful_sts_into_failure(self):
        for credentials in (
            Mock(method="shared-credentials-file", expiry_time=None, _expiry_time=None),
            Mock(method="login", expiry_time=None, _expiry_time=datetime(2026, 10, 20)),
        ):
            session = Mock()
            session.get_credentials.return_value = credentials
            with (
                self.subTest(method=credentials.method),
                patch.object(self.app, "_create_aws_session", return_value=session),
            ):
                result = self.app._verify_credentials(("profile", "region"))
                self.assertEqual(result, (True, False))
                self.assertIsNone(result.metadata["expiration"])
        session.get_credentials.side_effect = RuntimeError("Metadata unavailable")
        with patch.object(self.app, "_create_aws_session", return_value=session):
            result = self.app._verify_credentials(("profile", "region"))
        self.assertEqual(result, (True, False))
        self.assertEqual(result.metadata, {"method": "", "expiration": None})

    def test_failed_post_login_verification_reports_original_diagnostic(self):
        self._prepare_login()
        error = exceptions.CredentialRetrievalError(provider="test", error_msg="denied")
        self.app._verify_credentials.return_value = (False, False)
        self.app._credential_verification_error = (("profile", "region"), error)
        self.app._run_aws_login_async()
        with patch("aws_connect.app.run_aws_login", return_value=(True, "", [], ["profile"])):
            FakeWorker.instances[-1].complete()
        self.app._set_status_message.assert_called_with(str(error), context=("profile", "region"))
        self.app.refresh_views.assert_not_called()
