import json
import os
import subprocess
import tempfile
import unittest
from collections import UserDict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

import botocore.exceptions as exceptions

from aws_connect.aws import login_credentials, session


class LoginCredentialTests(unittest.TestCase):
    def _export(self, **overrides):
        return {
            "Version": 1,
            "AccessKeyId": "test-access",
            "SecretAccessKey": "test-secret",
            "SessionToken": "test-token",
            "Expiration": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
            **overrides,
        }

    def _result(self, data=None, **overrides):
        return Mock(returncode=0, stdout=json.dumps(self._export() if data is None else data), stderr="", **overrides)

    def test_load_is_lazy_and_export_preserves_context_environment_and_argv(self):
        provider = login_credentials.CliLoginProvider("work account", "us-west-2", "/some folder/aws")
        with (
            patch.dict(os.environ, {"AWS_LOGIN_CACHE_DIRECTORY": "/cache", "SystemRoot": "C:\\Windows"}),
            patch.object(login_credentials.subprocess, "run", return_value=self._result()) as run,
        ):
            credentials = provider.load()
            run.assert_not_called()
            self.assertIsNone(credentials.account_id)
            frozen = credentials.get_frozen_credentials()
        self.assertEqual(
            (frozen.access_key, frozen.secret_key, frozen.token), ("test-access", "test-secret", "test-token")
        )
        self.assertEqual(
            run.call_args.args[0],
            [
                "/some folder/aws",
                "configure",
                "export-credentials",
                "--profile",
                "work account",
                "--format",
                "process",
                "--region",
                "us-west-2",
            ],
        )
        self.assertEqual(run.call_args.kwargs["stdin"], subprocess.DEVNULL)
        environment = {name.upper(): value for name, value in run.call_args.kwargs["env"].items()}
        self.assertEqual(environment["AWS_LOGIN_CACHE_DIRECTORY"], "/cache")
        self.assertEqual(environment["SYSTEMROOT"], "C:\\Windows")
        self.assertEqual(environment["AWS_CLI_AUTO_PROMPT"], "off")
        self.assertEqual(run.call_args.kwargs["timeout"], 30)

    def test_export_environment_assertions_support_windows_key_normalization(self):
        class WindowsEnvironment(UserDict):
            def __getitem__(self, key):
                return super().__getitem__(key.upper())

            def __setitem__(self, key, value):
                super().__setitem__(key.upper(), value)

            def __delitem__(self, key):
                super().__delitem__(key.upper())

            def __contains__(self, key):
                return super().__contains__(key.upper())

        with patch.object(login_credentials.os, "environ", WindowsEnvironment(os.environ)):
            self.test_load_is_lazy_and_export_preserves_context_environment_and_argv()

    def test_static_credentials_do_not_need_expiration_or_session_token(self):
        data = {"Version": 1, "AccessKeyId": "static", "SecretAccessKey": "secret"}
        with patch.object(login_credentials.subprocess, "run", return_value=self._result(data)) as run:
            credentials = login_credentials.CliLoginProvider("account", None, "aws").load()
            self.assertEqual(credentials.get_frozen_credentials().access_key, "static")
            self.assertIsNone(credentials.token)
            self.assertIsNone(credentials.expiry_time)
            credentials.get_frozen_credentials()
        run.assert_called_once()

    def test_recorded_expiry_is_available_without_acquiring_or_refreshing_credentials(self):
        data = self._export()
        with patch.object(login_credentials.subprocess, "run", return_value=self._result(data)) as run:
            credentials = login_credentials.CliLoginProvider("account", None, "aws").load()
            self.assertIsNone(credentials.expiry_time)
            run.assert_not_called()
            credentials.get_frozen_credentials()
            self.assertEqual(credentials.expiry_time, datetime.fromisoformat(data["Expiration"]))
            self.assertEqual(credentials.expiry_time, datetime.fromisoformat(data["Expiration"]))
            run.assert_called_once()

    def test_first_acquisition_is_thread_safe_and_expiring_credentials_refresh(self):
        first = self._result()
        second = self._result(
            self._export(
                AccessKeyId="refreshed",
                Expiration=(datetime.now(timezone.utc) + timedelta(hours=4)).isoformat(),
            )
        )
        with patch.object(login_credentials.subprocess, "run", side_effect=[first, second]) as run:
            credentials = login_credentials.CliLoginProvider("account", None, "aws").load()
            with ThreadPoolExecutor(max_workers=4) as executor:
                keys = list(executor.map(lambda _: credentials.get_frozen_credentials().access_key, range(8)))
            self.assertEqual(keys, ["test-access"] * 8)
            self.assertEqual(run.call_count, 1)
            with patch.object(
                credentials._delegate, "_time_fetcher", return_value=datetime.now(timezone.utc) + timedelta(hours=2)
            ):
                self.assertEqual(credentials.get_frozen_credentials().access_key, "refreshed")
            self.assertGreater(credentials.expiry_time, datetime.now(timezone.utc) + timedelta(hours=3))
            self.assertEqual(run.call_count, 2)

    def test_invalid_export_warns_without_logging_secrets(self):
        bad_values = [
            "{broken-test-secret",
            [],
            {},
            self._export(Version=True),
            self._export(Version=2),
            self._export(AccessKeyId=""),
            self._export(SessionToken=12),
            self._export(Expiration="invalid"),
            self._export(Expiration="2020-01-01T00:00:00Z"),
            self._export(Expiration="2099-01-01T00:00:00"),
        ]
        for value in bad_values:
            output = value if isinstance(value, str) else json.dumps(value)
            with (
                self.subTest(value=value),
                patch.object(login_credentials.subprocess, "run", return_value=Mock(returncode=0, stdout=output)),
                self.assertLogs(login_credentials.logger.name, level="WARNING") as captured,
            ):
                with self.assertRaises(exceptions.CredentialRetrievalError):
                    login_credentials.CliLoginProvider("account", None, "aws").load().get_frozen_credentials()
            self.assertIn("account", " ".join(captured.output))
            self.assertNotIn("test-secret", " ".join(captured.output))

    def test_known_expiry_and_missing_login_errors_request_login_but_other_failures_do_not(self):
        messages = [
            "Your session has expired. Please reauthenticate using 'aws login'.",
            "Your session has expired or credentials have changed. Please reauthenticate using 'aws login'.",
            "Unable to refresh login credentials because of a change in your password. Please reauthenticate with your new password using 'aws login'.",
            "Error loading login session token: Unable to load a existing login session for session arn:test, Please reauthenticate with 'aws login'.",
            "Error loading login session token: Unable to load a existing login session for session arn:test. Please reauthenticate with 'aws login'.",
        ]
        for message in messages:
            with (
                self.subTest(message=message),
                patch.object(
                    login_credentials.subprocess,
                    "run",
                    return_value=Mock(returncode=1, stderr=f"Unable to retrieve credentials: {message}"),
                ),
            ):
                with self.assertRaises(login_credentials.LoginRequiredError) as captured:
                    login_credentials.CliLoginProvider("account", None, "aws").load().get_frozen_credentials()
                self.assertTrue(login_credentials.login_required(captured.exception))
                self.assertTrue(
                    login_credentials.login_required(
                        subprocess.CalledProcessError(1, ["aws"], stderr=message.encode("utf-8")),
                    )
                )
        for message in (
            "AccessDenied",
            "Could not connect to endpoint",
            "Run aws login to configure another profile",
            "Invalid response",
        ):
            with (
                self.subTest(message=message),
                patch.object(login_credentials.subprocess, "run", return_value=Mock(returncode=1, stderr=message)),
                self.assertRaises(exceptions.CredentialRetrievalError),
            ):
                login_credentials.CliLoginProvider("account", None, "aws").load().get_frozen_credentials()

    def test_process_errors_do_not_expose_output_or_trigger_login(self):
        for error in (OSError("test-secret"), subprocess.TimeoutExpired("aws", 30, output="test-secret")):
            with self.subTest(error=type(error)), patch.object(login_credentials.subprocess, "run", side_effect=error):
                with self.assertRaises(exceptions.CredentialRetrievalError) as captured:
                    login_credentials.CliLoginProvider("account", None, "aws").load().get_frozen_credentials()
                self.assertNotIn("test-secret", str(captured.exception))
                self.assertFalse(login_credentials.login_required(captured.exception))

    def test_factory_falls_back_only_for_login_profiles_and_preserves_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            config_path = Path(temporary) / "config"
            original = "[profile account]\nregion=us-east-1\nlogin_session=arn:aws:iam::123456789012:user/test\n"
            config_path.write_text(original, encoding="utf-8")
            with (
                patch.dict(os.environ, {"AWS_CONFIG_FILE": str(config_path)}),
                patch.object(session, "native_login_available", return_value=False),
                patch.object(login_credentials.subprocess, "run", return_value=self._result()) as run,
            ):
                aws_session = session.create_session("account", "us-west-2", aws_bin="/custom/aws")
                client = aws_session.client("sts")
                self.assertEqual(aws_session.region_name, "us-west-2")
                run.assert_not_called()
                self.assertEqual(aws_session.get_credentials().get_frozen_credentials().access_key, "test-access")
                self.assertEqual(run.call_args.args[0][0], "/custom/aws")
                client.close()
            self.assertEqual(config_path.read_text(encoding="utf-8"), original)

    def test_source_profile_walk_is_cycle_safe_and_cli_resolves_the_selected_role(self):
        config = {
            "profiles": {
                "role": {"source_profile": "middle"},
                "middle": {"source_profile": "login"},
                "login": {"login_session": "arn:test"},
                "cycle": {"source_profile": "cycle"},
                "plain": {"region": "us-east-1"},
            }
        }
        aws_session = Mock(full_config=config)
        self.assertTrue(login_credentials.uses_login_profile(aws_session, "role"))
        for profile in ("cycle", "missing", "plain"):
            self.assertFalse(login_credentials.uses_login_profile(aws_session, profile))
        with (
            patch.object(
                session.botocore.session, "Session", return_value=Mock(profile="role", full_config=config)
            ) as core,
            patch.object(session, "native_login_available", return_value=False),
            patch.object(session.boto3, "Session") as boto,
        ):
            session.create_session("role", "us-west-2")
            resolver = core.return_value.register_component.call_args.args[1]
            self.assertEqual(resolver.providers[0].profile, "role")
            boto.assert_called_once_with(botocore_session=core.return_value)

    def test_factory_prefers_native_sdk_and_does_not_recover_by_downgrading(self):
        config = {"profiles": {"account": {"login_session": "arn:test"}}}
        with (
            patch.object(session.botocore.session, "Session", return_value=Mock(profile="account", full_config=config)),
            patch.object(session, "native_login_available", return_value=True),
            patch.object(session.boto3, "Session") as boto,
            patch.object(login_credentials.subprocess, "run") as run,
        ):
            self.assertIs(session.create_session("account", "us-west-2"), boto.return_value)
            boto.assert_called_once_with(profile_name="account", region_name="us-west-2")
            run.assert_not_called()

    def test_actual_sdk_uses_native_missing_cache_error_or_lazy_cli_fallback(self):
        with tempfile.TemporaryDirectory() as temporary:
            config_path = Path(temporary) / "config"
            config_path.write_text(
                "[profile account]\nlogin_session=arn:aws:iam::123456789012:user/test\nregion=us-east-1\n",
                encoding="utf-8",
            )
            with (
                patch.dict(os.environ, {"AWS_CONFIG_FILE": str(config_path)}),
                patch.object(login_credentials.subprocess, "run", return_value=self._result()) as run,
            ):
                aws_session = session.create_session("account", "us-east-1")
                if login_credentials.native_login_available():
                    with self.assertRaises(exceptions.BotoCoreError) as captured:
                        aws_session.client("sts")
                    self.assertTrue(login_credentials.login_required(captured.exception), str(captured.exception))
                    run.assert_not_called()
                else:
                    client = aws_session.client("sts")
                    run.assert_not_called()
                    self.assertEqual(aws_session.get_credentials().get_frozen_credentials().access_key, "test-access")
                    run.assert_called_once()
                    close = getattr(client, "close", None)
                    if close is not None:
                        close()

    def test_capability_requires_both_login_provider_and_usable_crypto(self):
        with (
            patch.object(login_credentials.credentials, "LoginProvider", object(), create=True),
            patch.object(login_credentials.credentials, "EC", object(), create=True),
            patch.dict(os.environ, {"BOTO_DISABLE_CRT": "false"}),
        ):
            self.assertTrue(login_credentials.native_login_available())
            with patch.object(login_credentials.credentials, "EC", None):
                self.assertFalse(login_credentials.native_login_available())
            with patch.dict(os.environ, {"BOTO_DISABLE_CRT": "true"}):
                self.assertFalse(login_credentials.native_login_available())
