import json
import logging
import os
import tempfile
import unittest
from configparser import ConfigParser, MissingSectionHeaderError
from datetime import UTC, datetime, timedelta
from hashlib import sha1
from io import StringIO
from pathlib import Path
from threading import Barrier, Event, Thread
from unittest.mock import Mock, patch

import botocore.session
from botocore import UNSIGNED
from botocore.awsrequest import AWSResponse
from botocore.config import Config
from botocore.credentials import ReadOnlyCredentials

from aws_connect import aws_login
from aws_connect.aws import sso


class AwsLoginTests(unittest.TestCase):
    def setUp(self):
        self.which = patch.object(aws_login.shutil, "which", return_value="aws").start()
        self.version = patch.object(
            aws_login.subprocess, "run", return_value=Mock(returncode=0, stdout="aws-cli/2.32.0")
        ).start()
        self.process = Mock(stdout=StringIO("Login complete\n"), wait=Mock(return_value=0))
        self.launch = patch.object(aws_login.subprocess, "Popen", return_value=self.process).start()
        self.sync = patch.object(aws_login, "sync_sso_profiles", return_value=([], ["account"])).start()
        self.session = patch.object(aws_login.botocore.session, "Session").start()
        self.session.return_value = Mock(profile="account", full_config={"profiles": {"account": {}}})
        self.addCleanup(patch.stopall)

    def test_profile_fields_choose_login_provider_without_falling_back_from_sso(self):
        for fields, sso_profile in (
            ({}, False),
            ({"aws_access_key_id": "existing", "aws_secret_access_key": "existing"}, False),
            ({"login_session": "arn:aws:iam::123456789012:user/test"}, False),
            ({"sso_start_url": "https://example"}, True),
            ({"sso_session": "work"}, True),
            ({"sso_session": "missing"}, True),
            ({"sso_start_url": ""}, True),
            ({"sso_region": "us-east-1"}, True),
        ):
            with self.subTest(fields=fields):
                self.process.stdout = StringIO("Login complete\n")
                self.sync.reset_mock()
                self.version.reset_mock()
                profiles = {"account": fields, "other": {"sso_session": "work"}}
                self.session.return_value.full_config = {"profiles": profiles}
                holder, confirmed = [], Mock()
                result = aws_login.run_aws_login(
                    profile="account",
                    region="us-west-2",
                    process_holder=holder,
                    login_confirmed_callback=confirmed,
                )
                expected = ["aws", *(["sso"] if sso_profile else []), "login", "--profile", "account"]
                if not sso_profile:
                    expected.extend(["--region", "us-west-2"])
                self.assertEqual(self.launch.call_args.args[0], expected)
                self.assertEqual(self.launch.call_args.kwargs["stdin"], aws_login.subprocess.DEVNULL)
                self.assertEqual(self.launch.call_args.kwargs["stderr"], aws_login.subprocess.STDOUT)
                self.assertEqual(result, (True, "", [], ["account"]))
                self.assertEqual(holder, [self.process])
                confirmed.assert_called_once_with()
                self.assertEqual(self.sync.call_count, int(sso_profile))
                self.assertEqual(self.version.call_count, int(not sso_profile))
                if sso_profile:
                    self.assertEqual(self.sync.call_args.args[0], profiles)

    def test_default_profile_and_configured_region_are_used(self):
        self.session.return_value = Mock(profile=None, full_config={"profiles": {"default": {"region": "eu-west-1"}}})
        self.assertEqual(aws_login.run_aws_login(), (True, "", [], ["default"]))
        self.assertEqual(
            self.launch.call_args.args[0], ["aws", "login", "--profile", "default", "--region", "eu-west-1"]
        )

    def test_console_login_requires_recent_cli_and_valid_version_command(self):
        for version, returncode in (
            ("aws-cli/1.40.0", 0),
            ("aws-cli/2.31.9", 0),
            ("unknown", 0),
            ("aws-cli/2.32.0", 1),
        ):
            with self.subTest(version=version, returncode=returncode):
                self.version.return_value = Mock(returncode=returncode, stdout=version)
                result = aws_login.run_aws_login()
                self.assertFalse(result[0])
                self.assertIn("2.32.0", result[1])
                self.launch.assert_not_called()

    def test_console_login_version_failure_never_launches(self):
        self.version.side_effect = OSError("missing")
        self.assertIn("Cannot check AWS CLI version", aws_login.run_aws_login()[1])
        self.launch.assert_not_called()

    def test_login_failure_preserves_bounded_output_without_confirming_or_syncing(self):
        lines = [f"line {number}" for number in range(25)]
        self.process.stdout = StringIO("\n".join(lines))
        self.process.wait.return_value = 1
        confirmed, progress = Mock(), Mock()
        result = aws_login.run_aws_login(login_confirmed_callback=confirmed, log_callback=progress)
        self.assertEqual(result, (False, "\n".join(lines[-20:]), [], []))
        self.assertEqual(progress.call_count, 25)
        self.assertTrue(self.process.stdout.closed)
        confirmed.assert_not_called()
        self.sync.assert_not_called()

    def test_login_does_not_change_logger_handlers_or_configuration(self):
        handlers = list(aws_login.logger.handlers)
        level, propagate = aws_login.logger.level, aws_login.logger.propagate
        self.session.return_value.full_config = {"profiles": {"account": {"sso_session": "work"}}}
        self.sync.side_effect = RuntimeError("sync failed")
        with self.assertRaises(RuntimeError):
            aws_login.run_aws_login(log_callback=Mock())
        self.assertEqual(aws_login.logger.handlers, handlers)
        self.assertEqual((aws_login.logger.level, aws_login.logger.propagate), (level, propagate))

    def test_launch_failure_is_reported_without_confirming_or_syncing(self):
        self.launch.side_effect = OSError("missing")
        confirmed = Mock()
        self.assertFalse(aws_login.run_aws_login(login_confirmed_callback=confirmed)[0])
        confirmed.assert_not_called()
        self.sync.assert_not_called()

    def test_cancel_before_login_does_not_launch(self):
        cancelled = Event()
        cancelled.set()
        self.assertFalse(aws_login.run_aws_login(cancel_event=cancelled)[0])
        self.version.assert_not_called()
        self.launch.assert_not_called()

    def test_cancel_before_process_publication_terminates_without_confirming(self):
        cancelled, holder, confirmed = Event(), [], Mock()

        def launch(*args, **kwargs):
            cancelled.set()
            return self.process

        self.launch.side_effect = launch
        result = aws_login.run_aws_login(
            process_holder=holder, cancel_event=cancelled, login_confirmed_callback=confirmed
        )
        self.assertFalse(result[0])
        self.assertEqual(holder, [self.process])
        self.process.terminate.assert_called_once_with()
        self.process.wait.assert_called_once_with(timeout=3)
        self.assertTrue(self.process.stdout.closed)
        confirmed.assert_not_called()

    def test_login_process_termination_escalates_after_bounded_wait(self):
        self.process.wait.side_effect = [aws_login.subprocess.TimeoutExpired("aws login", 3), 0]
        aws_login.stop_login_process(self.process)
        self.process.terminate.assert_called_once_with()
        self.process.kill.assert_called_once_with()
        self.assertEqual(self.process.wait.call_count, 2)
        self.assertTrue(all(call.kwargs == {"timeout": 3} for call in self.process.wait.call_args_list))

    def test_sso_sync_errors_are_warnings_after_confirmed_login(self):
        self.session.return_value.full_config = {"profiles": {"account": {"sso_session": "work"}}}
        self.sync.return_value = ([("other", "denied")], ["account", "other"])
        confirmed, progress = Mock(), Mock()
        result = aws_login.run_aws_login(max_workers=2, login_confirmed_callback=confirmed, log_callback=progress)
        self.assertEqual(result, (True, "", [("other", "denied")], ["account", "other"]))
        confirmed.assert_called_once_with()
        self.assertEqual(self.sync.call_args.kwargs["max_workers"], 2)
        self.assertIn("1", progress.call_args.args[0])

    def test_explicit_cli_path_and_platform_environment_are_preserved(self):
        with (
            patch.object(aws_login, "is_valid_aws_cli_path", return_value=True),
            patch.dict(
                os.environ, {"AWS_CONFIG_FILE": "custom-config", "AWS_PAGER": "pager", "SystemRoot": "system-root"}
            ),
        ):
            aws_login.run_aws_login(aws_bin="/custom path/aws")
        self.assertEqual(self.launch.call_args.args[0][0], "/custom path/aws")
        environment = {key.upper(): value for key, value in self.launch.call_args.kwargs["env"].items()}
        self.assertEqual(environment["AWS_CONFIG_FILE"], "custom-config")
        self.assertEqual(environment["SYSTEMROOT"], "system-root")
        self.assertEqual(environment["AWS_PAGER"], "")
        self.assertEqual(environment["AWS_CLI_AUTO_PROMPT"], "off")

    def test_windows_login_and_version_check_do_not_create_console_windows(self):
        with (
            patch.object(aws_login.os, "name", "nt"),
            patch.object(aws_login.subprocess, "CREATE_NO_WINDOW", 0x08000000, create=True),
        ):
            self.assertTrue(aws_login.run_aws_login()[0])
        self.assertEqual(self.version.call_args.kwargs["creationflags"], 0x08000000)
        self.assertEqual(self.launch.call_args.kwargs["creationflags"], 0x08000000)


class SsoSyncTests(unittest.TestCase):
    def credentials(self, name="new"):
        return {
            "aws_access_key_id": name,
            "aws_secret_access_key": "secret%value",
            "aws_session_token": "token",
            "aws_security_token": "token",
            "aws_session_expiration": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        }

    def test_sync_reports_missing_credentials_as_profile_failure(self):
        with (
            patch.object(sso, "_fetch_sso_credentials", return_value=None),
            patch.object(sso, "_write_sso_credentials") as write,
        ):
            errors, attempted = sso.sync_sso_profiles(
                {"one": {"sso_start_url": "https://example/start"}}, max_workers=1
            )
        self.assertEqual([name for name, message in errors], ["one"])
        self.assertEqual(attempted, ["one"])
        write.assert_not_called()

    def test_sync_is_parallel_and_preserves_every_profile_and_custom_option(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "credentials"
            path.write_text(
                "[existing]\naws_access_key_id = keep\n[one]\nregion = eu-west-1\ncustom = keep%value\n",
                encoding="utf-8",
            )
            ready = Barrier(2)
            credentials = {name: self.credentials(name) for name in ("one", "two")}

            def fetch(name):
                ready.wait(timeout=5)
                return credentials[name]

            progress = Mock()
            with (
                patch.object(sso, "aws_shared_credentials_file", str(path)),
                patch.object(sso, "_fetch_sso_credentials", side_effect=fetch),
            ):
                errors, attempted = sso.sync_sso_profiles(
                    {"one": {"sso_start_url": "https://example"}, "two": {"sso_session": "work"}, "iam": {}},
                    max_workers=2,
                    progress_callback=progress,
                )
            config = ConfigParser(interpolation=None)
            config.read(path, encoding="utf-8")
            self.assertEqual(errors, [])
            self.assertEqual(attempted, ["one", "two"])
            self.assertEqual(config.get("existing", "aws_access_key_id"), "keep")
            self.assertEqual(config.get("one", "region"), "eu-west-1")
            self.assertEqual(config.get("one", "custom"), "keep%value")
            for name in attempted:
                self.assertEqual(dict(config[name]) | credentials[name], dict(config[name]))
                self.assertEqual(config.get(name, "aws_access_key_id"), name)
                self.assertEqual(config.get(name, "aws_secret_access_key"), "secret%value")
            self.assertFalse(config.has_section("iam"))
            self.assertEqual(progress.call_count, 2)
            self.assertEqual(list(path.parent.glob(".credentials.*")), [])
            if os.name != "nt":
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_failed_profile_does_not_prevent_other_profiles_syncing(self):
        def fetch(name):
            if name == "two":
                raise RuntimeError("denied")
            return self.credentials(name)

        progress = Mock()
        with (
            patch.object(sso, "_fetch_sso_credentials", side_effect=fetch),
            patch.object(sso, "_write_sso_credentials") as write,
        ):
            errors, attempted = sso.sync_sso_profiles(
                {"one": {"sso_start_url": "https://one"}, "two": {"sso_session": "work"}, "default": {}},
                max_workers=2,
                progress_callback=progress,
            )
        self.assertEqual(errors, [("two", "denied")])
        self.assertEqual(attempted, ["one", "two"])
        self.assertEqual(write.call_args.args[0], "one")
        self.assertEqual(progress.call_count, 2)
        self.assertTrue(any("Failed to sync profile two" in call.args[0] for call in progress.call_args_list))
        self.assertFalse(any("Synced profile two" in call.args[0] for call in progress.call_args_list))

    def test_cancel_before_sync_does_not_fetch_or_write(self):
        cancelled = Event()
        cancelled.set()
        with patch.object(sso, "_fetch_sso_credentials") as fetch, patch.object(sso, "_write_sso_credentials") as write:
            errors, attempted = sso.sync_sso_profiles({"default": {"sso_session": "work"}}, cancel_event=cancelled)
        self.assertEqual((errors, attempted), ([], ["default"]))
        fetch.assert_not_called()
        write.assert_not_called()

    def test_cancel_during_fetch_leaves_credentials_unchanged(self):
        cancelled = Event()
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "credentials"
            original = "[one]\naws_access_key_id = keep\n"
            path.write_text(original, encoding="utf-8")

            def fetch(name):
                cancelled.set()
                return self.credentials()

            with (
                patch.object(sso, "aws_shared_credentials_file", str(path)),
                patch.object(sso, "_fetch_sso_credentials", side_effect=fetch),
            ):
                sso.sync_sso_profiles({"one": {"sso_session": "work"}}, cancel_event=cancelled)
            self.assertEqual(path.read_text(encoding="utf-8"), original)

    def test_invalid_credentials_file_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "credentials"
            path.write_text("broken credentials file", encoding="utf-8")
            with (
                patch.object(sso, "aws_shared_credentials_file", str(path)),
                self.assertRaises(MissingSectionHeaderError),
            ):
                sso._write_sso_credentials("one", self.credentials())
            self.assertEqual(path.read_text(encoding="utf-8"), "broken credentials file")

    def test_failed_atomic_replace_keeps_original_and_cleans_temporary(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "credentials"
            original = "[one]\naws_access_key_id = keep\n"
            path.write_text(original, encoding="utf-8")
            with (
                patch.object(sso, "aws_shared_credentials_file", str(path)),
                patch.object(sso.os, "replace", side_effect=OSError("denied")),
                self.assertRaises(OSError),
            ):
                sso._write_sso_credentials("one", self.credentials())
            self.assertEqual(path.read_text(encoding="utf-8"), original)
            self.assertEqual(list(path.parent.glob(".credentials.*")), [])

    def test_corrupt_or_non_mapping_cache_warns_with_source(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "token.json"
            for contents in ("{broken", "[]", "\xff"):
                with self.subTest(contents=contents):
                    path.write_bytes(contents.encode("latin-1"))
                    with self.assertLogs(sso.logger.name, level="WARNING") as captured:
                        self.assertEqual(sso._TokenCache(temporary)["token"], {})
                    self.assertIn(str(path), " ".join(captured.output))

    def test_native_provider_supports_legacy_and_named_sessions_with_custom_cache(self):
        for modern, refresh in ((False, False), (True, False), (True, True)):
            with self.subTest(modern=modern, refresh=refresh), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                config_path, credentials_path, cache_path = root / "config", root / "credentials", root / "cache"
                cache_path.mkdir()
                profile = {"sso_account_id": "123456789012", "sso_role_name": "Role with spaces", "region": "eu-west-1"}
                settings = {"sso_start_url": "https://example.awsapps.com/start", "sso_region": "us-east-1"}
                config = ConfigParser(interpolation=None)
                config.read_dict({"profile account": profile | ({"sso_session": "work"} if modern else settings)})
                if modern:
                    config.read_dict({"sso-session work": settings})
                with config_path.open("w", encoding="utf-8") as stream:
                    config.write(stream)
                credentials_path.write_text(
                    "[account]\naws_access_key_id = stale\naws_secret_access_key = stale\n", encoding="utf-8"
                )
                expiration = datetime.now(UTC) + timedelta(hours=1)
                cache_key = sha1(("work" if modern else settings["sso_start_url"]).encode("utf-8")).hexdigest()
                cached = {
                    "accessToken": "private-token",
                    "startUrl": settings["sso_start_url"],
                    "expiresAt": ((datetime.now(UTC) - timedelta(minutes=1)) if refresh else expiration).isoformat(),
                    "clientId": "client",
                    "clientSecret": "secret",
                    "refreshToken": "refresh-token",
                    "registrationExpiresAt": expiration.isoformat(),
                }
                token_path = cache_path / f"{cache_key}.json"
                token_path.write_text(json.dumps(cached), encoding="utf-8")
                client = Mock()
                client.get_role_credentials.return_value = {
                    "roleCredentials": {
                        "accessKeyId": "fresh",
                        "secretAccessKey": "secret",
                        "sessionToken": "session-token",
                        "expiration": int(expiration.timestamp() * 1000),
                    }
                }
                oidc = Mock()
                oidc.create_token.return_value = {
                    "accessToken": "refreshed-token",
                    "expiresIn": 3600,
                    "refreshToken": "new-refresh",
                }
                with (
                    patch.dict(
                        os.environ,
                        {"AWS_CONFIG_FILE": str(config_path), "AWS_SHARED_CREDENTIALS_FILE": str(credentials_path)},
                    ),
                    patch.object(sso, "aws_sso_cache_path", str(cache_path)),
                    patch.object(
                        sso.botocore.session.Session,
                        "create_client",
                        side_effect=lambda service, **options: client if service == "sso" else oidc,
                    ) as create,
                ):
                    result = sso._fetch_sso_credentials("account")
                self.assertEqual(result["aws_access_key_id"], "fresh")
                self.assertEqual(result["aws_session_token"], "session-token")
                client.get_role_credentials.assert_called_once_with(
                    roleName="Role with spaces",
                    accountId="123456789012",
                    accessToken="refreshed-token" if refresh else "private-token",
                )
                sso_call = next(call for call in create.call_args_list if call.args[0] == "sso")
                self.assertEqual(sso_call.kwargs["config"].region_name, "us-east-1")
                if refresh:
                    oidc.create_token.assert_called_once_with(
                        grantType="refresh_token",
                        clientId="client",
                        clientSecret="secret",
                        refreshToken="refresh-token",
                    )
                    saved = sso._TokenCache(str(cache_path))[cache_key]
                    self.assertEqual(saved["accessToken"], "refreshed-token")
                    self.assertGreater(datetime.fromisoformat(saved["expiresAt"]), datetime.now(UTC))

    def test_missing_or_invalid_role_credentials_fail(self):
        for resolved in (
            None,
            Mock(
                get_frozen_credentials=Mock(return_value=ReadOnlyCredentials("", "secret", "token")),
                _expiry_time=datetime.now(UTC),
            ),
        ):
            with self.subTest(resolved=resolved), patch.object(sso, "SSOProvider") as provider:
                provider.return_value.load.return_value = resolved
                with self.assertRaises(RuntimeError):
                    sso._fetch_sso_credentials("default")

    def test_sdk_debug_logs_do_not_expose_sso_tokens_or_role_credentials(self):
        client = botocore.session.get_session().create_client(
            "sso",
            region_name="us-east-1",
            config=Config(signature_version=UNSIGNED),
            aws_access_key_id="testing",
            aws_secret_access_key="testing",
        )
        self.addCleanup(client.close)
        expiration = datetime.now(UTC) + timedelta(hours=1)
        raw = Mock()
        raw.stream.return_value = [
            json.dumps(
                {
                    "roleCredentials": {
                        "accessKeyId": "private-access-key",
                        "secretAccessKey": "private-secret-key",
                        "sessionToken": "private-session-token",
                        "expiration": int(expiration.timestamp() * 1000),
                    }
                }
            ).encode("utf-8")
        ]
        response = AWSResponse(client.meta.endpoint_url, 200, {"content-type": "application/json"}, raw)

        def respond(_request):
            concurrent = Thread(target=logging.getLogger("botocore.parsers").debug, args=("public-concurrent",))
            concurrent.start()
            concurrent.join(1)
            self.assertFalse(concurrent.is_alive())
            return response

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = root / "config"
            url = "https://example.awsapps.com/start"
            config.write_text(
                f"[profile account]\nsso_start_url = {url}\nsso_region = us-east-1\nsso_account_id = 123456789012\nsso_role_name = Role\n",
                encoding="utf-8",
            )
            key = sha1(url.encode("utf-8")).hexdigest()
            (root / f"{key}.json").write_text(
                json.dumps(
                    {
                        "accessToken": "private-access-token",
                        "expiresAt": expiration.isoformat(),
                    }
                ),
                encoding="utf-8",
            )
            with (
                patch.dict(os.environ, {"AWS_CONFIG_FILE": str(config)}),
                patch.object(sso, "aws_sso_cache_path", str(root)),
                patch.object(sso.botocore.session.Session, "create_client", return_value=client),
                patch.object(client._endpoint.http_session, "send", side_effect=respond),
                self.assertLogs("botocore", level="DEBUG") as captured,
            ):
                sso._fetch_sso_credentials("account")
                logging.getLogger("botocore.parsers").debug("public-after")
        output = "\n".join(captured.output)
        for secret in ("private-access-token", "private-access-key", "private-secret-key", "private-session-token"):
            self.assertNotIn(secret, output)
        self.assertIn("public-concurrent", output)
        self.assertIn("public-after", output)
