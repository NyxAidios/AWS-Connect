"""Profile-aware AWS CLI login and SSO credential synchronization."""

import os
import re
import shutil
import subprocess
from collections import deque

import botocore.session

from .aws.sso import sync_sso_profiles
from .constants import default_region, strings
from .logging_utils import logger
from .settings_store import is_valid_aws_cli_path, normalize_aws_cli_path


def stop_login_process(process):
    """Stop an owned login process with bounded termination and kill waits."""
    try:
        process.terminate()
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)
    except OSError:
        return


def _run_cli_login(command, options, progress, process_holder, cancel_event):
    try:
        process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **options)
    except OSError as error:
        return False, f"Failed to run AWS login: {error}"
    if process_holder is not None:
        process_holder.append(process)
    output = deque(maxlen=20)
    try:
        if cancel_event is not None and cancel_event.is_set():
            stop_login_process(process)
            return False, strings.LOGIN_CANCELLED
        if process.stdout is not None:
            for line in process.stdout:
                message = line.strip()
                if message:
                    output.append(message)
                    progress(message)
        if process.wait() != 0:
            return False, "\n".join(output) or strings.LOGIN_FAILED
        if cancel_event is not None and cancel_event.is_set():
            return False, strings.LOGIN_CANCELLED
        return True, ""
    except (OSError, subprocess.SubprocessError) as error:
        stop_login_process(process)
        return False, f"Failed to run AWS login: {error}"
    finally:
        if process.stdout is not None:
            process.stdout.close()


def run_aws_login(
    profile=None,
    max_workers=8,
    log_callback=None,
    aws_bin=None,
    process_holder=None,
    login_confirmed_callback=None,
    *,
    region=None,
    cancel_event=None,
):
    """Log in, returning success, message, sync errors, and attempted profiles.

    Publish the process immediately for cancellation. Confirm CLI login before
    SSO synchronization; the caller must verify credentials before resuming work.
    """
    if cancel_event is not None and cancel_event.is_set():
        return False, strings.LOGIN_CANCELLED, [], []
    try:
        session = botocore.session.Session(profile=profile)
        selected = session.profile or "default"
        profiles = session.full_config.get("profiles", {})
        config = profiles.get(selected, {})
    except Exception as error:
        return False, f"Cannot read AWS profile configuration: {error}", [], []
    sso = any(key.startswith("sso_") for key in config)
    aws_bin = normalize_aws_cli_path(aws_bin) or "aws"
    if os.path.dirname(aws_bin):
        if not is_valid_aws_cli_path(aws_bin):
            return False, f"Cannot find AWS CLI at '{aws_bin}'.", [], []
    elif shutil.which(aws_bin) is None:
        return False, f"Cannot find AWS CLI v2 '{aws_bin}' in PATH.", [], []
    options = {
        "stdin": subprocess.DEVNULL,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "env": {**os.environ, "AWS_CLI_AUTO_PROMPT": "off", "AWS_PAGER": ""},
    }
    if os.name == "nt":
        options["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if not sso:
        try:
            version = subprocess.run(
                [aws_bin, "--version"],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=10,
                **options,
            )
        except (OSError, subprocess.SubprocessError) as error:
            return False, f"Cannot check AWS CLI version: {error}", [], []
        match = re.search(r"aws-cli/(\d+)\.(\d+)\.(\d+)", version.stdout or "")
        if version.returncode or not match or tuple(map(int, match.groups())) < (2, 32, 0):
            return False, "AWS console login requires AWS CLI 2.32.0 or newer.", [], []
    if cancel_event is not None and cancel_event.is_set():
        return False, strings.LOGIN_CANCELLED, [], []
    command = [aws_bin, *(["sso"] if sso else []), "login", "--profile", selected]
    if not sso:
        command.extend(["--region", region or config.get("region") or default_region])
    progress = log_callback or logger.info
    success, message = _run_cli_login(command, options, progress, process_holder, cancel_event)
    if not success:
        return False, message, [], []
    if login_confirmed_callback is not None:
        login_confirmed_callback()
    errors, attempted = (
        sync_sso_profiles(
            profiles,
            max_workers=max_workers,
            progress_callback=progress,
            cancel_event=cancel_event,
        )
        if sso
        else ([], [selected])
    )
    if cancel_event is not None and cancel_event.is_set():
        return False, strings.LOGIN_CANCELLED, errors, attempted
    if errors:
        progress(strings.LOGIN_SYNC_WARNING.format(count=len(errors)))
    return True, "", errors, attempted
