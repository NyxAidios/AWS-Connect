"""Owned SSM port-forward sessions and their local plugin processes."""

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from collections import deque
from datetime import datetime, timezone
from threading import Lock, Thread
from uuid import uuid4

from botocore.config import Config
from botocore.exceptions import NoCredentialsError

from .aws.session import create_session
from .logging_utils import hide_sensitive_sdk_logs, logger


class PortForwardProcess:
    def __init__(self, process, context):
        self.process = process
        self.context = context
        self._errors = deque(maxlen=32)
        self._lock = Lock()
        self._cleanup_lock = Lock()
        self._cleanup_result = None
        self._readers = []
        for stream, is_error in ((process.stdout, False), (process.stderr, True)):
            if stream is not None:
                reader = Thread(target=self._drain, args=(stream, is_error), daemon=True)
                self._readers.append(reader)
                reader.start()

    def _drain(self, stream, is_error):
        try:
            while chunk := stream.read(4096):
                if is_error:
                    with self._lock:
                        self._errors.append(chunk)
        except (OSError, ValueError):
            logger.warning("Failed to read port-forward plugin output")
        finally:
            stream.close()

    @property
    def pid(self):
        return self.process.pid

    def poll(self):
        return self.process.poll()

    def wait(self, timeout=None):
        return self.process.wait(timeout=timeout)

    def terminate(self):
        self.process.terminate()

    def kill(self):
        self.process.kill()

    def error_text(self):
        with self._lock:
            return "".join(self._errors)

    def cleanup(self, action):
        with self._cleanup_lock:
            if self._cleanup_result is not True:
                self._cleanup_result = action()
            return self._cleanup_result

    def join_readers(self, timeout=1):
        deadline = time.monotonic() + timeout
        for reader in self._readers:
            reader.join(max(0, deadline - time.monotonic()))


def start_port_forward_process(
    instance_id,
    profile,
    region,
    local_port,
    remote_port,
    remote_host=None,
    *,
    aws_bin="aws",
    creationflags=0,
    cleanup=None,
):
    plugin = shutil.which("session-manager-plugin")
    if not plugin:
        raise RuntimeError("Session Manager plugin is not installed or is not on PATH.")
    version = subprocess.run(
        [plugin, "--version"],
        capture_output=True,
        text=True,
        check=True,
        timeout=5,
        creationflags=creationflags,
    ).stdout.strip()
    document = "AWS-StartPortForwardingSessionToRemoteHost" if remote_host else "AWS-StartPortForwardingSession"
    parameters = {"portNumber": [str(remote_port)], "localPortNumber": [str(local_port)]}
    if remote_host:
        parameters["host"] = [remote_host]
    context = {
        "aws_bin": aws_bin,
        "instance_id": instance_id,
        "profile": profile,
        "region": region,
        "started": datetime.now(timezone.utc),
        "reason": f"aws-connect-port-forward:{uuid4().hex}",
        "document": document,
    }
    request = {"Target": instance_id, "DocumentName": document, "Parameters": parameters, "Reason": context["reason"]}
    session = create_session(profile, region, aws_bin=aws_bin)
    if session is None:
        raise NoCredentialsError()
    client = session.client(
        "ssm",
        config=Config(
            connect_timeout=5,
            read_timeout=10,
            retries={"total_max_attempts": 1},
        ),
    )
    process = None
    try:
        with hide_sensitive_sdk_logs():
            response = client.start_session(**request)
        if not isinstance(response, dict):
            raise RuntimeError("SSM returned an incomplete session response.")
        session_id = response.get("SessionId")
        context["session_id"] = session_id if isinstance(session_id, str) and session_id else None
        if not all(
            isinstance(response.get(key), str) and response[key]
            for key in (
                "SessionId",
                "StreamUrl",
                "TokenValue",
            )
        ):
            raise RuntimeError("SSM returned an incomplete session response.")
        payload = json.dumps({key: response[key] for key in ("SessionId", "StreamUrl", "TokenValue")})
        environment = os.environ.copy()
        if re.fullmatch(r"\d+(?:\.\d+){0,3}", version) and tuple(map(int, version.split("."))) > (1, 2, 497, 0):
            environment["AWS_SSM_START_SESSION_RESPONSE"] = payload
            payload = "AWS_SSM_START_SESSION_RESPONSE"
        process = subprocess.Popen(
            [plugin, payload, region, "StartSession", profile, json.dumps(request), client.meta.endpoint_url],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=environment,
            start_new_session=True,
            creationflags=creationflags,
        )
        return PortForwardProcess(process, context)
    except Exception as failure:
        confirmed = False
        if process is not None:
            try:
                stop_process(process)
            except Exception as error:
                logger.warning("Failed to stop port-forward startup (%s)", type(error).__name__)
        if cleanup is not None:
            try:
                confirmed = cleanup(context)
            except Exception as error:
                logger.warning("Failed to clean up port-forward startup (%s)", type(error).__name__)
        if not confirmed:
            failure.port_forward_cleanup_unconfirmed = True
        raise
    finally:
        try:
            client.close()
        except Exception as error:
            logger.warning("Failed to close SSM client (%s)", type(error).__name__)


def stop_process(process):
    if process is None:
        return
    try:
        if process.poll() is None:
            try:
                if sys.platform.startswith("win"):
                    process.terminate()
                else:
                    os.killpg(process.pid, signal.SIGTERM)
            except OSError:
                process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                try:
                    if sys.platform.startswith("win"):
                        process.kill()
                    else:
                        os.killpg(process.pid, signal.SIGKILL)
                except OSError:
                    process.kill()
                process.wait(timeout=5)
    finally:
        if isinstance(process, PortForwardProcess):
            process.join_readers()
