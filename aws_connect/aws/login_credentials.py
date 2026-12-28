"""Lazy AWS CLI credentials for SDKs without console-login support."""

import json
import os
import re
import subprocess
from datetime import datetime, timezone
from threading import Lock

import botocore.credentials as credentials
import botocore.exceptions as exceptions

from ..logging_utils import logger


class LoginRequiredError(exceptions.BotoCoreError):
    fmt = "AWS console login is required for profile '{profile}'."


def native_login_available():
    return (
        hasattr(credentials, "LoginProvider")
        and getattr(credentials, "EC", None) is not None
        and os.environ.get("BOTO_DISABLE_CRT", "").lower() != "true"
    )


def uses_login_profile(session, profile):
    profiles = session.full_config.get("profiles", {})
    visited = set()
    while profile and profile not in visited:
        visited.add(profile)
        config = profiles.get(profile, {})
        if "login_session" in config:
            return True
        profile = config.get("source_profile")
    return False


def _requires_login(message):
    if isinstance(message, bytes):
        message = message.decode("utf-8", errors="replace")
    if not isinstance(message, str):
        return False
    message = " ".join(message.split()).removeprefix("Unable to retrieve credentials: ")
    if message in {
        "Your session has expired. Please reauthenticate using 'aws login'.",
        "Your session has expired or credentials have changed. Please reauthenticate using 'aws login'.",
        "Unable to refresh login credentials because of a change in your password. "
        "Please reauthenticate with your new password using 'aws login'.",
    }:
        return True
    return (
        re.fullmatch(
            r"Error loading login session token: Unable to load (?:a|an) existing login session "
            r"for session .+[,.] Please reauthenticate with 'aws login'\.",
            message,
        )
        is not None
    )


def login_required(error):
    if isinstance(error, LoginRequiredError):
        return True
    refresh_error = getattr(exceptions, "LoginRefreshRequired", None)
    if refresh_error is not None and isinstance(error, refresh_error):
        return True
    message = error.stderr if isinstance(error, subprocess.CalledProcessError) else str(error)
    return _requires_login(message)


def _failure(profile, message):
    logger.warning("AWS CLI credential export for profile %s: %s", profile, message)
    return exceptions.CredentialRetrievalError(provider="aws-login-cli", error_msg=message)


class CliLoginProvider(credentials.CredentialProvider):
    METHOD = "custom-process"
    CANONICAL_NAME = "custom-aws-login-cli"

    def __init__(self, profile, region, aws_bin):
        self.profile, self.region, self.aws_bin = profile, region, aws_bin

    def load(self):
        return _LazyCredentials(self._export, self.METHOD)

    def _export(self):
        command = [self.aws_bin, "configure", "export-credentials", "--profile", self.profile, "--format", "process"]
        if self.region:
            command.extend(["--region", self.region])
        options = (
            {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
            if os.name == "nt"
            else {"start_new_session": True}
        )
        try:
            result = subprocess.run(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                timeout=30,
                env={**os.environ, "AWS_CLI_AUTO_PROMPT": "off", "AWS_PAGER": ""},
                **options,
            )
        except (OSError, subprocess.SubprocessError, UnicodeError) as error:
            raise _failure(
                self.profile, f"Cannot export credentials ({type(error).__name__}); check the AWS CLI installation."
            ) from None
        if result.returncode:
            if _requires_login(result.stderr or ""):
                raise LoginRequiredError(profile=self.profile)
            raise _failure(
                self.profile,
                f"AWS CLI credential export failed (exit {result.returncode}); check profile configuration and permissions.",
            )
        try:
            data = json.loads(result.stdout)
        except (ValueError, TypeError):
            raise _failure(self.profile, "Invalid JSON returned by AWS CLI credential export.") from None
        if not isinstance(data, dict) or type(data.get("Version")) is not int or data["Version"] != 1:
            raise _failure(self.profile, "Unsupported AWS CLI credential export format.")
        if any(not isinstance(data.get(key), str) or not data[key] for key in ("AccessKeyId", "SecretAccessKey")):
            raise _failure(self.profile, "AWS CLI credential export is missing access keys.")
        token = data.get("SessionToken")
        if token is not None and (not isinstance(token, str) or not token):
            raise _failure(self.profile, "AWS CLI credential export has an invalid session token.")
        metadata = {"access_key": data["AccessKeyId"], "secret_key": data["SecretAccessKey"], "token": token}
        if "Expiration" in data:
            try:
                expiration = datetime.fromisoformat(data["Expiration"])
                if expiration.tzinfo is None or expiration <= datetime.now(timezone.utc) or not token:
                    raise ValueError("Invalid temporary credentials")
            except (ValueError, TypeError):
                raise _failure(
                    self.profile, "AWS CLI credential export has invalid or expired temporary credentials."
                ) from None
            metadata["expiry_time"] = expiration.isoformat()
        return metadata


class _LazyCredentials:
    def __init__(self, export, method):
        self.method, self._export = method, export
        self._delegate = None
        self._lock = Lock()

    def _credentials(self):
        if self._delegate is None:
            with self._lock:
                if self._delegate is None:
                    metadata = self._export()
                    if "expiry_time" in metadata:
                        self._delegate = credentials.RefreshableCredentials.create_from_metadata(
                            metadata,
                            self._refresh,
                            self.method,
                        )
                    else:
                        self._delegate = credentials.Credentials(
                            metadata["access_key"],
                            metadata["secret_key"],
                            metadata["token"],
                            method=self.method,
                        )
        return self._delegate

    def _refresh(self):
        metadata = self._export()
        if "expiry_time" not in metadata:
            raise exceptions.CredentialRetrievalError(
                provider=self.method,
                error_msg="Refreshed AWS CLI credentials have no expiration; recreate the session.",
            )
        return metadata

    def get_frozen_credentials(self):
        return self._credentials().get_frozen_credentials()

    def get_deferred_property(self, name):
        return lambda: getattr(self._credentials(), name, None)

    @property
    def account_id(self):
        return getattr(self._delegate, "account_id", None)

    @property
    def expiry_time(self):
        return getattr(self._delegate, "_expiry_time", None)

    @property
    def access_key(self):
        return self.get_frozen_credentials().access_key

    @property
    def secret_key(self):
        return self.get_frozen_credentials().secret_key

    @property
    def token(self):
        return self.get_frozen_credentials().token
