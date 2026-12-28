"""Application entrypoints."""

import os
import sys
import traceback
from datetime import datetime
from pathlib import Path


def _ts():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _crash_log_dir():
    if sys.platform.startswith("win"):
        base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or str(Path.home())
        return Path(base) / "aws-connect" / "logs"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Logs" / "aws-connect"
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "aws-connect"


def _install_crash_logger():
    """Log unhandled exceptions to a file for packaged apps."""
    log_dir = _crash_log_dir()
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "aws-connect-crash.log"

    def _excepthook(exc_type, exc, tb):
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(f"\n--- Unhandled exception  [{_ts()}] ---\n")
            traceback.print_exception(exc_type, exc, tb, file=handle)

    sys.excepthook = _excepthook


def _log_startup():
    """Write a startup marker to help diagnose silent exits."""
    log_dir = _crash_log_dir()
    log_path = log_dir / "aws-connect-crash.log"
    try:
        with log_path.open("w", encoding="utf-8") as handle:
            handle.write(f"--- App start  [{_ts()}] ---\n")
    except OSError:
        pass


def _redirect_output():
    """Redirect stdout/stderr to the crash log in frozen builds."""
    if not getattr(sys, "frozen", False):
        return
    log_dir = _crash_log_dir()
    log_path = log_dir / "aws-connect-crash.log"
    try:
        handle = log_path.open("a", encoding="utf-8", buffering=1)
        sys.stdout = handle
        sys.stderr = handle
        if os.getenv("AWS_CONNECT_DEBUG_QT") == "1":
            os.environ.setdefault("QT_DEBUG_PLUGINS", "1")
    except OSError:
        pass


if __name__ == "__main__" or getattr(sys, "frozen", False):
    _install_crash_logger()
    _log_startup()
    _redirect_output()

if __package__ in (None, ""):
    bundle_root = getattr(sys, "_MEIPASS", None)
    if bundle_root and bundle_root not in sys.path:
        sys.path.insert(0, bundle_root)
    package_root = Path(__file__).resolve().parents[1]
    repo_root = package_root.parent
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))

import botocore
from botocore.exceptions import ClientError
from PyQt6.QtWidgets import QMessageBox

from aws_connect.app import AWSConnectAppQt
from aws_connect.aws.session import create_session
from aws_connect.aws_login import run_aws_login
from aws_connect.constants import default_profile, default_region, log_path, strings
from aws_connect.locking import acquire_single_instance_lock
from aws_connect.qt_utils import ensure_qt_app
from aws_connect.settings_store import (
    load_raw_settings,
    load_sso_max_workers,
    resolve_aws_cli_path,
)

_instance_lock_handle = None


def check_aws_login():
    """Ensure valid AWS login, prompting to authenticate when needed."""
    ensure_qt_app()

    def try_login():
        try:
            aws_bin = load_raw_settings().get("aws", {}).get("cli_path") or None
            session = create_session(default_profile, default_region, aws_bin=aws_bin)
            sts = session.client("sts")
            sts.get_caller_identity()
            return True
        except botocore.exceptions.ProfileNotFound:
            QMessageBox.critical(
                None,
                "Profile Not Found",
                f"AWS profile '{default_profile}' not found. Please run 'aws configure' to set up your AWS credentials.",
            )
            sys.exit(1)
        except (botocore.exceptions.BotoCoreError, ClientError):
            return False

    if try_login():
        return

    while True:
        result = QMessageBox.question(
            None,
            strings.LOGIN_REQUIRED,
            strings.LOGIN_REQUIRED_DETAIL,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        result = result == QMessageBox.StandardButton.Yes

        if result:
            try:
                max_workers = load_sso_max_workers()
                settings = load_raw_settings()
                aws_bin = resolve_aws_cli_path(None, settings=settings, persist=True)
                if not aws_bin:
                    QMessageBox.critical(None, strings.LOGIN, strings.LOGIN_CLI_REQUIRED)
                    continue
                success, message, _, _ = run_aws_login(
                    profile=default_profile,
                    region=default_region,
                    max_workers=max_workers,
                    aws_bin=aws_bin,
                )
            except Exception as e:
                error_msg = f"{strings.LOGIN_FAILED} {e}"
                QMessageBox.critical(None, strings.LOGIN, error_msg)
                continue
            if success and try_login():
                return
            error_msg = message or strings.LOGIN_FAILED
            QMessageBox.critical(None, strings.LOGIN, error_msg)
        else:
            sys.exit(2)


def main():
    """App entry point that enforces single-instance behavior."""
    if __name__ != "__main__" and not getattr(sys, "frozen", False):
        _install_crash_logger()
        _log_startup()
        _redirect_output()
    app = ensure_qt_app()
    settings = load_raw_settings()
    window_settings = settings.get("window", {}) if isinstance(settings, dict) else {}
    if bool(window_settings.get("single_instance", True)):
        lock_file = os.path.join(log_path, "aws-connect.lock")
        lock_handle = acquire_single_instance_lock(lock_file)
        if lock_handle is None:
            message_box = QMessageBox()
            message_box.setIcon(QMessageBox.Icon.Warning)
            message_box.setWindowTitle("Already Running")
            message_box.setText("AWS Connect is already running.")
            message_box.setInformativeText(
                "Running a second instance can corrupt S3 drag-and-drop downloads. "
                "Staged download files are cleaned up on the assumption that only one "
                "instance runs, so a second instance may delete files the other "
                "instance is still transferring. Continue only if you do not need "
                "S3 drag-and-drop."
            )
            exit_button = message_box.addButton("Exit", QMessageBox.ButtonRole.RejectRole)
            message_box.addButton("Continue", QMessageBox.ButtonRole.AcceptRole)
            message_box.setDefaultButton(exit_button)
            message_box.exec()
            if message_box.clickedButton() == exit_button:
                sys.exit(1)
        global _instance_lock_handle
        _instance_lock_handle = lock_handle
    window = AWSConnectAppQt()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
