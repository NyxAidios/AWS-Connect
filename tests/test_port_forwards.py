import io
import json
import os
import subprocess
from contextlib import ExitStack
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from botocore.exceptions import ClientError, NoCredentialsError
from PyQt6 import sip
from PyQt6.QtCore import QCoreApplication, QEvent, QThread, QTimer, pyqtSignal
from PyQt6.QtTest import QSignalSpy

from aws_connect.constants import strings
from aws_connect.port_forwarding import PortForwardProcess, start_port_forward_process
from aws_connect.qt.port_forwarding import PortForwardJobs
from aws_connect.workers import WorkerThread
from qt_test_helpers import AppHarness, FakeWorker, QtTestCase


class PortForwardWorker(QThread):
    finished = pyqtSignal(object)
    error = pyqtSignal(object)

    def __init__(self, func):
        super().__init__()
        self.func = func
        self.started = False
        FakeWorker.instances.append(self)

    def start(self):
        self.started = True

    def complete(self):
        try:
            result = self.func()
        except Exception as error:
            self.error.emit(error)
        else:
            self.finished.emit(result)
        QThread.finished.__get__(self, type(self)).emit()


class PortForwardTests(QtTestCase):
    def setUp(self):
        self.app = AppHarness()
        self.app._threads = []
        self.app._auth_required = False
        self.app._auth_prompt_active = False
        self.app._login_running = False
        self.app._handle_auth_error = Mock(return_value=True)
        self.app._refresh_port_forward_manager = Mock()
        self.app._show_non_modal_message = Mock()
        self.app._set_status_message = Mock()
        self.app._ensure_aws_cli_path = Mock(return_value="aws")
        self.app._log_aws_cli_command = Mock()
        self.app._subprocess_creationflags = Mock(return_value=0)
        self.app._port_forward_jobs = PortForwardJobs()
        self.entry = {
            "instance_id": "i-one",
            "profile": "profile",
            "region": "region",
            "local_port": 1234,
            "remote_port": 5432,
            "remote_host": "db.host",
            "keep_alive": True,
            "process": Mock(poll=Mock(return_value=1), stderr=Mock(read=Mock(return_value=""))),
        }
        self.app._port_forwards = [self.entry]
        FakeWorker.instances = []
        patcher = patch("aws_connect.app.WorkerThread", FakeWorker)
        patcher.start()
        self.addCleanup(patcher.stop)
        jobs_patcher = patch("aws_connect.qt.port_forwarding.WorkerThread", PortForwardWorker)
        jobs_patcher.start()
        self.addCleanup(jobs_patcher.stop)
        self.addCleanup(QCoreApplication.sendPostedEvents, None, QEvent.Type.DeferredDelete)

    def test_jobs_retain_workers_until_native_thread_completion(self):
        jobs = PortForwardJobs()
        completed = Mock()
        with patch("aws_connect.qt.port_forwarding.WorkerThread", PortForwardWorker):
            jobs.submit(lambda: "result", completed, self.fail)
        worker = FakeWorker.instances[-1]
        worker.finished.emit("result")
        completed.assert_called_once_with("result")
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertFalse(sip.isdeleted(worker))
        self.assertTrue(jobs.busy)
        QThread.finished.__get__(worker, type(worker)).emit()
        self.assertFalse(jobs.busy)
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertTrue(sip.isdeleted(worker))

    def test_real_worker_keeps_event_loop_responsive(self):
        from threading import Event

        released = Event()
        jobs = PortForwardJobs()
        settled = QSignalSpy(jobs.settled)
        completed = Mock()
        with patch("aws_connect.qt.port_forwarding.WorkerThread", WorkerThread):
            jobs.submit(lambda: released.wait(3), completed, self.fail)
        workers = list(jobs._workers)
        try:
            self.assertTrue(jobs.busy)
            QTimer.singleShot(0, released.set)
            if not settled:
                self.assertTrue(settled.wait(3000))
            self.assertFalse(jobs.busy)
            completed.assert_called_once_with(True)
        finally:
            released.set()
            for worker in workers:
                worker.wait(3000)

    def test_port_forward_command_uses_remote_host_document(self):
        client = Mock()
        client.meta.endpoint_url = "https://ssm.region.amazonaws.com"
        client.start_session.return_value = {
            "SessionId": "owned-session",
            "StreamUrl": "wss://ssm.example",
            "TokenValue": "secret-token",
        }
        with (
            patch(
                "aws_connect.port_forwarding.create_session",
                return_value=Mock(
                    client=Mock(return_value=client),
                ),
            ),
            patch("aws_connect.port_forwarding.shutil.which", return_value="session-manager-plugin"),
            patch(
                "aws_connect.port_forwarding.subprocess.run",
                return_value=Mock(stdout="1.2.764.0"),
            ),
            patch("aws_connect.port_forwarding.subprocess.Popen") as launch,
        ):
            launch.return_value.stdout = None
            launch.return_value.stderr = None
            process = self.app._start_port_forward_process("i-one", "profile", "region", 1234, 5432, "db.host")
        request = client.start_session.call_args.kwargs
        self.assertEqual(request["Target"], "i-one")
        self.assertEqual(request["DocumentName"], "AWS-StartPortForwardingSessionToRemoteHost")
        self.assertEqual(
            request["Parameters"], {"host": ["db.host"], "portNumber": ["5432"], "localPortNumber": ["1234"]}
        )
        self.assertEqual(process.context["session_id"], "owned-session")
        self.assertEqual(process.context["reason"], request["Reason"])
        args = launch.call_args.args[0]
        self.assertEqual(
            args[0:5], ["session-manager-plugin", "AWS_SSM_START_SESSION_RESPONSE", "region", "StartSession", "profile"]
        )
        self.assertNotIn("secret-token", " ".join(args))
        payload = json.loads(launch.call_args.kwargs["env"]["AWS_SSM_START_SESSION_RESPONSE"])
        self.assertEqual(payload["SessionId"], "owned-session")
        self.assertTrue(launch.call_args.kwargs["start_new_session"])

    def test_busy_port_cannot_start_process(self):
        self.app._is_local_port_free = Mock(return_value=False)
        self.app._start_port_forward_process = Mock()
        with self.assertRaisesRegex(RuntimeError, "already in use"):
            self.app._start_port_forward("name", "id", "profile", "region", 1234, 5432)
        self.app._start_port_forward_process.assert_not_called()

    def test_initial_start_is_background_and_records_session_id(self):
        self.app._is_local_port_free = Mock(return_value=True)
        process = PortForwardProcess(
            Mock(stdout=None, stderr=None),
            {
                "session_id": "new-session",
                "reason": "owned",
                "profile": "profile",
                "region": "region",
            },
        )
        self.app._start_port_forward_process = Mock(return_value=process)
        entry = self.app._start_port_forward("name", "i-two", "profile", "region", 2345, 5432)
        self.app._start_port_forward_process.assert_not_called()
        self.assertTrue(entry["_restarting"])
        self.assertIsNone(entry["process"])
        FakeWorker.instances[-1].complete()
        self.assertIs(entry["process"], process)
        self.assertEqual(entry["session_id"], "new-session")
        self.assertFalse(entry["_restarting"])

    def test_pending_start_reserves_local_port(self):
        self.app._is_local_port_free = Mock(return_value=True)
        self.app._start_port_forward_process = Mock()
        self.app._start_port_forward("name", "i-two", "profile", "region", 2345, 5432)
        with self.assertRaisesRegex(RuntimeError, "already in use"):
            self.app._start_port_forward("other", "i-three", "profile", "region", 2345, 5432)
        self.assertEqual(len(FakeWorker.instances), 1)

    def test_dead_process_restart_is_background_and_not_duplicated(self):
        new_process = Mock()
        self.app._start_port_forward_process = Mock(return_value=new_process)
        self.app._auto_restart_port_forwards()
        self.app._auto_restart_port_forwards()
        self.assertEqual(len(FakeWorker.instances), 1)
        self.app._start_port_forward_process.assert_not_called()
        FakeWorker.instances[-1].complete()
        self.assertIs(self.entry["process"], new_process)
        self.app._start_port_forward_process.assert_called_once_with(
            "i-one", "profile", "region", 1234, 5432, "db.host"
        )

    def test_expired_process_queues_one_restart_after_login(self):
        self.entry["process"].stderr.read.return_value = "ExpiredTokenException"
        self.app._start_port_forward_process = Mock(return_value=Mock())
        self.app._auto_restart_port_forwards()
        self.app._auto_restart_port_forwards()
        self.app._handle_auth_error.assert_called_once()
        self.assertEqual(self.app._handle_auth_error.call_args.kwargs["context"], ("profile", "region"))
        self.app._handle_auth_error.call_args.kwargs["retry"]()
        FakeWorker.instances[-1].complete()
        self.app._start_port_forward_process.assert_called_once()

    def test_cancelled_recovery_pauses_entry_until_new_login(self):
        self.entry["process"].stderr.read.return_value = "ExpiredToken"
        self.app._auto_restart_port_forwards()
        self.app._handle_auth_error.call_args.kwargs["on_error"](RuntimeError("cancelled"))
        self.app._auto_restart_port_forwards()
        self.assertEqual(self.app._handle_auth_error.call_count, 1)
        self.assertTrue(self.entry["_auth_retry_paused"])

    def test_non_auth_restart_failure_remains_retryable(self):
        self.app._handle_auth_error.side_effect = lambda error, **kwargs: self.app._is_auth_error(error)
        self.app._start_port_forward_process = Mock(side_effect=RuntimeError("temporary process failure"))
        self.app._auto_restart_port_forwards()
        FakeWorker.instances[-1].complete()
        self.assertFalse(self.entry.get("_auth_retry_paused", False))
        self.app._auto_restart_port_forwards()
        self.assertEqual(len(FakeWorker.instances), 2)

    def test_startup_error_reports_unconfirmed_cleanup_in_captured_context(self):
        error = RuntimeError("startup failed")
        error.port_forward_cleanup_unconfirmed = True
        self.app._handle_auth_error.return_value = False
        self.app._start_port_forward_process = Mock(side_effect=error)
        self.app._restart_port_forward_entry(self.entry)
        FakeWorker.instances[-1].complete()
        message = self.app._set_status_message.call_args.args[0]
        self.assertIn("startup failed", message)
        self.assertIn(strings.PORT_FORWARD_CLEANUP_UNCONFIRMED, message)
        self.assertEqual(self.app._set_status_message.call_args.kwargs["context"], ("profile", "region"))

    def test_session_cleanup_permissions_are_documented(self):
        guide = (Path(__file__).resolve().parents[1] / "AWS_PERMISSIONS.md").read_text(encoding="utf-8")
        operator_section = guide.split("### Operator Policy", 1)[1]
        policy_text = operator_section.split("```json\n", 1)[1].split("```", 1)[0]
        policy = json.loads(policy_text)
        resources_by_action = {}
        for statement in policy["Statement"]:
            if statement["Effect"] != "Allow":
                continue
            actions = statement["Action"]
            if isinstance(actions, str):
                actions = [actions]
            for action in actions:
                resources_by_action[action] = statement["Resource"]
        self.assertNotIn("ssm:DescribeSessions", resources_by_action)
        self.assertEqual(
            resources_by_action["ssm:TerminateSession"],
            "arn:aws:ssm:us-east-1:111122223333:session/${aws:userid}-*",
        )
        optional_text = operator_section.split("```json\n", 2)[2].split("```", 1)[0]
        optional_policy = json.loads(optional_text)
        self.assertEqual(
            optional_policy["Statement"],
            [
                {
                    "Sid": "OptionalPortForwardCleanupDiscovery",
                    "Effect": "Allow",
                    "Action": "ssm:DescribeSessions",
                    "Resource": "*",
                }
            ],
        )

    def test_session_cleanup_uses_exact_id_without_discovery(self):
        self.entry["session_id"] = "owned-session"
        with patch(
            "aws_connect.app.subprocess.run",
            return_value=Mock(
                returncode=0,
                stdout="{}",
            ),
        ) as execute:
            self.app._terminate_port_forward_session(self.entry)
        execute.assert_called_once()
        command = execute.call_args.args[0]
        self.assertEqual(command[1:3], ["ssm", "terminate-session"])
        self.assertEqual(command[command.index("--session-id") + 1], "owned-session")
        self.assertEqual(command[command.index("--profile") + 1], "profile")
        self.assertEqual(command[command.index("--region") + 1], "region")
        self.assertEqual(execute.call_args.kwargs["timeout"], 10)

    def test_discovery_unavailable_is_non_fatal(self):
        self.entry["reason"] = "aws-connect-port-forward:owned"
        failures = [
            Mock(returncode=254, stdout="", stderr="AccessDeniedException"),
            FileNotFoundError("aws"),
            subprocess.TimeoutExpired("aws", 10),
        ]
        for failure in failures:
            with self.subTest(failure=failure):
                kwargs = {"side_effect": failure} if isinstance(failure, Exception) else {"return_value": failure}
                with patch("aws_connect.app.subprocess.run", **kwargs) as execute:
                    self.assertFalse(self.app._terminate_port_forward_session(self.entry))
                execute.assert_called_once()
                self.assertEqual(execute.call_args.args[0][1:3], ["ssm", "describe-sessions"])
                self.app._handle_auth_error.assert_not_called()

    def test_exact_termination_failure_does_not_fall_back_to_discovery(self):
        self.entry["session_id"] = "owned-session"
        for failure in [Mock(returncode=254), OSError("unavailable"), subprocess.TimeoutExpired("aws", 10)]:
            with self.subTest(failure=failure):
                kwargs = {"side_effect": failure} if isinstance(failure, Exception) else {"return_value": failure}
                with patch("aws_connect.app.subprocess.run", **kwargs) as execute:
                    self.assertFalse(self.app._terminate_port_forward_session(self.entry))
                execute.assert_called_once()
                self.assertEqual(execute.call_args.args[0][1:3], ["ssm", "terminate-session"])

    def test_unidentified_session_does_not_guess_by_timestamp(self):
        self.entry["started"] = datetime.now(timezone.utc)
        with patch("aws_connect.app.subprocess.run") as execute:
            self.assertFalse(self.app._terminate_port_forward_session(self.entry))
        execute.assert_not_called()

    def test_malformed_discovery_output_is_non_fatal(self):
        self.entry["reason"] = "aws-connect-port-forward:owned"
        for output in ["broken-json", "[]", '{"Sessions": {}}', '{"Sessions": [null, 1, {}]}']:
            with (
                self.subTest(output=output),
                patch(
                    "aws_connect.app.subprocess.run",
                    return_value=Mock(
                        returncode=0,
                        stdout=output,
                    ),
                ) as execute,
            ):
                self.assertFalse(self.app._terminate_port_forward_session(self.entry))
                execute.assert_called_once()

    def test_session_cleanup_matches_closest_native_iso_timestamp(self):
        self.entry["started"] = datetime(2026, 9, 30, 10, tzinfo=timezone.utc)
        self.entry["reason"] = "aws-connect-port-forward:owned"
        document = "AWS-StartPortForwardingSessionToRemoteHost"
        closest = "2026-09-30T10:00:02Z"
        sessions = [
            {
                "SessionId": "wrong-document",
                "DocumentName": "AWS-StartInteractiveCommand",
                "StartDate": closest,
                "Reason": self.entry["reason"],
            },
            {"SessionId": "invalid", "DocumentName": document, "StartDate": "broken", "Reason": self.entry["reason"]},
            {
                "SessionId": "farther",
                "DocumentName": document,
                "StartDate": "2026-09-30T10:04:00+0000",
                "Reason": "another-forward",
            },
            {"SessionId": "closest", "DocumentName": document, "StartDate": closest, "Reason": self.entry["reason"]},
        ]
        with (
            patch(
                "aws_connect.app.subprocess.run",
                side_effect=[
                    Mock(returncode=0, stdout=json.dumps({"Sessions": sessions})),
                    Mock(returncode=0),
                ],
            ) as execute,
            patch("aws_connect.app.datetime", wraps=datetime) as parser,
        ):
            self.app._terminate_port_forward_session(self.entry)
        self.assertEqual(execute.call_count, 2)
        command = execute.call_args.args[0]
        self.assertEqual(command[1:3], ["ssm", "terminate-session"])
        self.assertEqual(command[command.index("--session-id") + 1], "closest")
        parser.fromisoformat.assert_any_call(closest)

    def test_session_cleanup_does_not_terminate_outside_time_window(self):
        self.entry["started"] = datetime(2026, 9, 30, 10, tzinfo=timezone.utc)
        self.entry["reason"] = "aws-connect-port-forward:owned"
        sessions = [
            {
                "SessionId": "old-session",
                "DocumentName": "AWS-StartPortForwardingSession",
                "StartDate": "2026-09-30T09:49:00Z",
                "Reason": self.entry["reason"],
            }
        ]
        with patch(
            "aws_connect.app.subprocess.run",
            return_value=Mock(
                returncode=0,
                stdout=json.dumps({"Sessions": sessions}),
            ),
        ) as execute:
            self.app._terminate_port_forward_session(self.entry)
        self.assertEqual(execute.call_count, 1)

    def test_ambiguous_marker_does_not_terminate_either_session(self):
        self.entry["reason"] = "aws-connect-port-forward:owned"
        sessions = [
            {
                "SessionId": session_id,
                "DocumentName": "AWS-StartPortForwardingSession",
                "StartDate": "2026-09-30T10:00:00Z",
                "Reason": self.entry["reason"],
            }
            for session_id in ("one", "two")
        ]
        with patch(
            "aws_connect.app.subprocess.run",
            return_value=Mock(
                returncode=0,
                stdout=json.dumps({"Sessions": sessions}),
            ),
        ) as execute:
            self.assertFalse(self.app._terminate_port_forward_session(self.entry))
        execute.assert_called_once()

    def test_concurrent_tunnels_cleanup_only_their_recorded_ids(self):
        entries = []
        for session_id in ("one", "two"):
            process = PortForwardProcess(
                Mock(stdout=None, stderr=None, poll=Mock(return_value=1)),
                {
                    "session_id": session_id,
                    "profile": "original",
                    "region": "original-region",
                    "instance_id": "i-one",
                    "aws_bin": "captured-aws",
                },
            )
            entries.append(dict(self.entry, process=process, session_id="stale-id"))
        self.app._port_forwards = entries.copy()
        self.app.get_profile_region = Mock(return_value=("different", "different-region"))
        with patch("aws_connect.app.subprocess.run", return_value=Mock(returncode=0)) as execute:
            for entry in entries:
                self.app._stop_port_forward(entry)
                FakeWorker.instances[-1].complete()
        commands = [invocation.args[0] for invocation in execute.call_args_list]
        self.assertEqual([command[command.index("--session-id") + 1] for command in commands], ["one", "two"])
        for command in commands:
            self.assertEqual(command[0:3], ["captured-aws", "ssm", "terminate-session"])
            self.assertEqual(command[command.index("--profile") + 1], "original")
            self.assertEqual(command[command.index("--region") + 1], "original-region")
        self.app.get_profile_region.assert_not_called()

    def test_shutdown_waits_for_pending_launch_and_its_cleanup(self):
        self.entry["process"] = None
        process = PortForwardProcess(
            Mock(stdout=None, stderr=None, poll=Mock(return_value=1)),
            {
                "session_id": "late-session",
                "profile": "profile",
                "region": "region",
                "instance_id": "i-one",
            },
        )
        self.app._start_port_forward_process = Mock(return_value=process)
        self.app._terminate_port_forward_session = Mock(return_value=True)
        self.app._is_shutting_down = False
        self.app._tray_icon = None
        self.app.save_settings = Mock()
        self.app._restart_port_forward_entry(self.entry)
        launch_worker = FakeWorker.instances[-1]
        with patch("aws_connect.app.QApplication.instance", return_value=Mock()) as qt_app:
            self.assertFalse(self.app._exit_application())
            qt_app.return_value.quit.assert_not_called()
            launch_worker.complete()
            cleanup_worker = FakeWorker.instances[-1]
            self.assertIsNot(cleanup_worker, launch_worker)
            qt_app.return_value.quit.assert_not_called()
            cleanup_worker.complete()
            qt_app.return_value.quit.assert_called_once()
        self.assertTrue(self.app._is_shutting_down)
        self.assertEqual(self.app._terminate_port_forward_session.call_args.args[0]["session_id"], "late-session")

    def test_windows_stop_uses_process_methods_and_timeout_escalation(self):
        self.entry["process"].poll.return_value = None
        self.entry["process"].wait.side_effect = [subprocess.TimeoutExpired("aws", 5), None]
        self.app._terminate_port_forward_session = Mock()
        with (
            patch("aws_connect.app.sys.platform", "win32"),
            patch("aws_connect.app.os.killpg", create=True) as kill_group,
        ):
            self.app._stop_port_forward(self.entry)
            self.entry["process"].terminate.assert_not_called()
            FakeWorker.instances[-1].complete()
        kill_group.assert_not_called()
        self.entry["process"].terminate.assert_called_once()
        self.entry["process"].kill.assert_called_once()
        self.assertEqual(self.app._port_forwards, [])


class PortForwardProcessTests(QtTestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.client = Mock()
        self.client.meta.endpoint_url = "https://ssm.region.amazonaws.com"
        self.client.start_session.return_value = {
            "SessionId": "owned-session",
            "StreamUrl": "wss://ssm.example",
            "TokenValue": "secret-token",
        }
        self.create_session = self.stack.enter_context(
            patch(
                "aws_connect.port_forwarding.create_session",
                return_value=Mock(
                    client=Mock(return_value=self.client),
                ),
            )
        )
        self.which = self.stack.enter_context(
            patch("aws_connect.port_forwarding.shutil.which", return_value="session-manager-plugin")
        )
        self.version = self.stack.enter_context(
            patch("aws_connect.port_forwarding.subprocess.run", return_value=Mock(stdout="1.2.764.0"))
        )
        self.launch = self.stack.enter_context(
            patch("aws_connect.port_forwarding.subprocess.Popen", return_value=Mock(stdout=None, stderr=None))
        )
        self.cleanup = Mock(return_value=True)

    def start(self):
        return start_port_forward_process(
            "i-one", "profile", "region", 1234, 5432, aws_bin="custom-aws", cleanup=self.cleanup
        )

    def test_start_preserves_context_and_disables_request_retries(self):
        process = self.start()
        self.create_session.assert_called_once_with("profile", "region", aws_bin="custom-aws")
        config = self.create_session.return_value.client.call_args.kwargs["config"]
        self.assertEqual(config.connect_timeout, 5)
        self.assertEqual(config.read_timeout, 10)
        self.assertEqual(config.retries, {"total_max_attempts": 1})
        request = self.client.start_session.call_args.kwargs
        self.assertEqual(request["DocumentName"], "AWS-StartPortForwardingSession")
        self.assertEqual(request["Parameters"], {"portNumber": ["5432"], "localPortNumber": ["1234"]})
        self.assertTrue(request["Reason"].startswith("aws-connect-port-forward:"))
        self.assertEqual(process.context["reason"], request["Reason"])
        self.assertEqual(process.context["aws_bin"], "custom-aws")
        self.assertEqual(self.launch.call_args.args[0][-1], self.client.meta.endpoint_url)
        self.client.close.assert_called_once()
        self.cleanup.assert_not_called()

    def test_start_parameters_validate_against_real_sdk_model(self):
        import botocore.session
        from botocore.stub import ANY, Stubber

        client = botocore.session.get_session().create_client(
            "ssm",
            region_name="us-east-1",
            aws_access_key_id="testing",
            aws_secret_access_key="testing",
        )
        self.addCleanup(client.close)
        self.create_session.return_value.client.return_value = client
        with Stubber(client) as stubber:
            stubber.add_response(
                "start_session",
                self.client.start_session.return_value,
                {
                    "Target": "i-one",
                    "DocumentName": "AWS-StartPortForwardingSession",
                    "Parameters": {"portNumber": ["5432"], "localPortNumber": ["1234"]},
                    "Reason": ANY,
                },
            )
            managed = self.start()
            stubber.assert_no_pending_responses()
        self.assertEqual(managed.context["session_id"], "owned-session")

    def test_sdk_debug_logs_do_not_expose_session_response(self):
        import logging
        from threading import Thread

        import botocore.session
        from botocore.awsrequest import AWSResponse

        client = botocore.session.get_session().create_client(
            "ssm",
            region_name="us-east-1",
            aws_access_key_id="testing",
            aws_secret_access_key="testing",
        )
        self.addCleanup(client.close)
        self.create_session.return_value.client.return_value = client
        raw = Mock()
        raw.stream.return_value = [json.dumps(self.client.start_session.return_value).encode("utf-8")]
        response = AWSResponse(client.meta.endpoint_url, 200, {"content-type": "application/x-amz-json-1.1"}, raw)

        def respond(_request):
            concurrent = Thread(target=logging.getLogger("botocore.parsers").debug, args=("public-concurrent",))
            concurrent.start()
            concurrent.join(1)
            self.assertFalse(concurrent.is_alive())
            return response

        with (
            patch.object(client._endpoint.http_session, "send", side_effect=respond),
            self.assertLogs(
                "botocore",
                level="DEBUG",
            ) as captured,
        ):
            self.start()
            logging.getLogger("botocore.parsers").debug("public-after")
        output = "\n".join(captured.output)
        self.assertNotIn("secret-token", output)
        self.assertNotIn("wss://ssm.example", output)
        self.assertIn("public-concurrent", output)
        self.assertIn("public-after", output)

    def test_legacy_plugin_uses_compatible_response_argument(self):
        self.version.return_value.stdout = "1.2.497.0"
        self.start()
        payload = json.loads(self.launch.call_args.args[0][1])
        self.assertEqual(payload, self.client.start_session.return_value)
        self.assertEqual(self.launch.call_args.args[0][2:5], ["region", "StartSession", "profile"])

    def test_plugin_not_found_does_not_create_session(self):
        self.which.return_value = None
        with self.assertRaisesRegex(RuntimeError, "Session Manager plugin"):
            self.start()
        self.create_session.assert_not_called()
        self.cleanup.assert_not_called()

    def test_version_timeout_does_not_create_session(self):
        self.version.side_effect = subprocess.TimeoutExpired("plugin", 5)
        with self.assertRaises(subprocess.TimeoutExpired):
            self.start()
        self.create_session.assert_not_called()

    def test_missing_credentials_remain_an_auth_error(self):
        self.create_session.return_value = None
        with self.assertRaises(NoCredentialsError):
            self.start()
        self.cleanup.assert_not_called()

    def test_start_failure_preserves_original_error_if_cleanup_is_denied(self):
        error = ClientError({"Error": {"Code": "AccessDeniedException", "Message": "denied"}}, "StartSession")
        self.client.start_session.side_effect = error
        self.cleanup.side_effect = RuntimeError("discovery denied")
        with self.assertRaises(ClientError) as raised:
            self.start()
        self.assertIs(raised.exception, error)
        self.assertTrue(raised.exception.port_forward_cleanup_unconfirmed)
        context = self.cleanup.call_args.args[0]
        self.assertNotIn("session_id", context)
        self.assertTrue(context["reason"].startswith("aws-connect-port-forward:"))
        self.launch.assert_not_called()

    def test_incomplete_response_retains_id_for_cleanup(self):
        self.client.start_session.return_value = {"SessionId": "owned-session"}
        with self.assertRaisesRegex(RuntimeError, "incomplete"):
            self.start()
        self.assertEqual(self.cleanup.call_args.args[0]["session_id"], "owned-session")
        self.launch.assert_not_called()

    def test_plugin_launch_failure_cleans_exact_session(self):
        self.launch.side_effect = OSError("launch failed")
        with self.assertRaises(OSError):
            self.start()
        self.assertEqual(self.cleanup.call_args.args[0]["session_id"], "owned-session")
        self.client.close.assert_called_once()

    def test_reader_setup_failure_stops_process_and_cleans_session(self):
        with (
            patch("aws_connect.port_forwarding.PortForwardProcess", side_effect=RuntimeError("reader failed")),
            patch(
                "aws_connect.port_forwarding.stop_process",
            ) as stop,
        ):
            with self.assertRaisesRegex(RuntimeError, "reader failed"):
                self.start()
        stop.assert_called_once_with(self.launch.return_value)
        self.assertEqual(self.cleanup.call_args.args[0]["session_id"], "owned-session")

    def test_output_is_drained_with_bounded_error_storage(self):
        process = Mock(stdout=io.StringIO("output" * 10000), stderr=io.StringIO("error" * 100000 + "ExpiredToken"))
        managed = PortForwardProcess(process, {})
        managed.join_readers(timeout=3)
        self.assertTrue(process.stdout.closed)
        self.assertTrue(process.stderr.closed)
        self.assertLessEqual(len(managed.error_text()), 32 * 4096)
        self.assertTrue(managed.error_text().endswith("ExpiredToken"))

    def test_successful_cleanup_is_idempotent_and_failed_cleanup_can_retry(self):
        managed = PortForwardProcess(Mock(stdout=None, stderr=None), {})
        action = Mock(side_effect=[False, True])
        self.assertFalse(managed.cleanup(action))
        self.assertTrue(managed.cleanup(action))
        self.assertTrue(managed.cleanup(action))
        self.assertEqual(action.call_count, 2)

    def test_plugin_environment_preserves_platform_variables(self):
        with patch.dict(os.environ, {"SystemRoot": "system-root", "WINDIR": "windows", "CUSTOM_ENV": "kept"}):
            self.start()
        environment = {key.upper(): value for key, value in self.launch.call_args.kwargs["env"].items()}
        self.assertEqual(environment["SYSTEMROOT"], "system-root")
        self.assertEqual(environment["WINDIR"], "windows")
        self.assertEqual(environment["CUSTOM_ENV"], "kept")
