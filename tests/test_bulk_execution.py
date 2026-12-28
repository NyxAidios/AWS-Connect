from unittest.mock import Mock, patch

from botocore.exceptions import ClientError

from qt_test_helpers import AppHarness, FakeWorker, QtTestCase


class BulkExecutionTests(QtTestCase):
    def setUp(self):
        self.app = AppHarness()
        self.app._threads = []
        self.app._bulk_actions_in_progress = set()
        self.app.update_ec2_action_buttons = Mock()
        self.app._set_status_message = Mock()
        self.app._show_transient_status_message = Mock()
        self.app._show_non_modal_message = Mock()
        self.app._handle_auth_error = Mock(return_value=True)
        FakeWorker.instances = []
        patcher = patch("aws_connect.app.WorkerThread", FakeWorker)
        patcher.start()
        self.addCleanup(patcher.stop)

    def error(self, code):
        return ClientError({"Error": {"Code": code, "Message": code}}, "Start")

    def test_service_specific_state_errors_ignored_other_failures_aggregated(self):
        operation = Mock(side_effect=[None, self.error("IncorrectState"), self.error("AccessDenied"), None])
        result = self.app._execute_bulk_calls(["one", "two", "three", "four"], Mock(), operation, {"IncorrectState"})
        self.assertEqual(result["succeeded"], ["one", "four"])
        self.assertEqual(result["ignored"], ["two"])
        self.assertEqual(result["failed"][0][0], "three")
        self.assertEqual(operation.call_count, 4)

    def test_auth_interruption_preserves_completed_and_remaining_targets(self):
        operation = Mock(side_effect=[None, self.error("ExpiredTokenException")])
        result = self.app._execute_bulk_calls(["one", "two", "three"], Mock(), operation, set())
        self.assertEqual(result["succeeded"], ["one"])
        self.assertEqual(result["remaining"], ["two", "three"])
        self.assertTrue(self.app._is_auth_error(result["auth_error"]))

    def test_bulk_retry_only_calls_remaining_targets_and_polls_once(self):
        operation = Mock(side_effect=[None, self.error("ExpiredToken"), None, None])
        client = Mock()

        def worker(targets):
            return self.app._execute_bulk_calls(targets, lambda: client, operation, set())

        poll, refresh = Mock(), Mock()
        self.app._start_bulk_resource_action("ec2", "start", ["one", "two", "three"], worker, poll, refresh)
        FakeWorker.instances[-1].complete()
        self.assertIn("ec2", self.app._bulk_actions_in_progress)
        retry = self.app._handle_auth_error.call_args.kwargs["retry"]
        retry()
        FakeWorker.instances[-1].complete()
        self.assertEqual([call.args[1] for call in operation.call_args_list], ["one", "two", "two", "three"])
        poll.assert_called_once_with(["one", "two", "three"])
        refresh.assert_called_once()
        self.assertEqual(self.app._bulk_actions_in_progress, set())

    def test_bulk_second_auth_error_is_terminal(self):
        operation = Mock(side_effect=self.error("ExpiredToken"))

        def worker(targets):
            return self.app._execute_bulk_calls(targets, Mock(), operation, set())

        self.app._start_bulk_resource_action("ec2", "start", ["one"], worker, Mock(), Mock())
        FakeWorker.instances[-1].complete()
        self.app._handle_auth_error.call_args.kwargs["retry"]()
        FakeWorker.instances[-1].complete()
        self.assertEqual(self.app._handle_auth_error.call_count, 1)
        self.assertEqual(operation.call_count, 2)
        self.assertEqual(self.app._bulk_actions_in_progress, set())
        self.app._show_non_modal_message.assert_called_once()

    def test_bulk_login_cancel_reports_remaining_and_clears_busy(self):
        worker = Mock(side_effect=self.error("ExpiredToken"))
        self.app._start_bulk_resource_action("ec2", "start", ["one"], worker, Mock(), Mock())
        FakeWorker.instances[-1].complete()
        self.app._handle_auth_error.call_args.kwargs["on_error"](RuntimeError("cancelled"))
        self.assertEqual(worker.call_count, 1)
        self.assertEqual(self.app._bulk_actions_in_progress, set())
        self.app._show_non_modal_message.assert_called_once()

    def test_bulk_recovery_and_completion_preserve_original_account_context(self):
        context = ("sso", "us-east-1")
        self.app.account_combo = Mock()
        self.app.get_profile_region = Mock(return_value=context)
        operation = Mock(side_effect=[self.error("ExpiredToken"), None])

        def worker(targets):
            return self.app._execute_bulk_calls(targets, Mock(), operation, set())

        self.app._start_bulk_resource_action("ec2", "start", ["one"], worker, Mock(), Mock())
        self.app.get_profile_region.return_value = ("iam", "us-west-2")
        FakeWorker.instances[-1].complete()
        self.assertEqual(self.app._handle_auth_error.call_args.kwargs["context"], context)
        self.app._handle_auth_error.call_args.kwargs["retry"]()
        FakeWorker.instances[-1].complete()
        self.assertEqual(self.app._show_transient_status_message.call_args.kwargs["context"], context)
