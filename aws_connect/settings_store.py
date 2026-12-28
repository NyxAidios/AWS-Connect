"""Settings persistence and command-line tool path helpers."""

import json
import logging
import os
import shutil
from functools import cache
from pathlib import Path
from tempfile import NamedTemporaryFile

from PyQt6.QtWidgets import QFileDialog, QLineEdit, QMessageBox

from .bookmarks import read_bookmarks
from .constants import (
    DEFAULT_SETTINGS,
    DEFAULT_TERMINAL_CONFIGS,
    DEFAULT_TERMINAL_PRIORITY,
    priority_to_terminal_configs,
    settings_file,
    settings_path,
    strings,
)

logger = logging.getLogger(__name__)


def _deep_update(base, updates):
    for key, value in (updates or {}).items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _deep_update(base[key], value)
        else:
            base[key] = value


def load_raw_settings():
    """Load raw settings from disk without applying defaults."""
    if os.path.exists(settings_file):
        try:
            with open(settings_file, encoding="utf-8") as handle:
                settings = json.load(handle)
            if not isinstance(settings, dict):
                raise ValueError("Settings must contain a JSON object")
            return settings
        except (OSError, ValueError) as error:
            logger.warning("Failed to read settings file %s: %s", settings_file, error)
            return {}
    return {}


def write_settings(settings, path, *, sort_keys=False):
    """Replace the settings only after a complete JSON write."""
    path = Path(path)
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(settings, handle, indent=2, sort_keys=sort_keys)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def update_raw_settings(updates):
    """Persist selected settings updates to disk."""
    if not os.path.exists(settings_path):
        os.makedirs(settings_path, 0o770)
    settings = load_raw_settings()
    _deep_update(settings, updates)
    write_settings(settings, settings_file)


def normalize_bookmark_settings(raw) -> dict:
    defaults = DEFAULT_SETTINGS["bookmarks"]
    if not isinstance(raw, dict):
        logger.warning("Invalid bookmarks section in settings: expected an object")
        return defaults.copy()
    confirm_removal = raw.get("confirm_removal", defaults["confirm_removal"])
    if not isinstance(confirm_removal, bool):
        logger.warning("Invalid bookmarks.confirm_removal in settings: expected a boolean")
        confirm_removal = defaults["confirm_removal"]
    return {
        "connect_on_double_click": raw.get("connect_on_double_click") is True,
        "allow_ephemeral": raw.get("allow_ephemeral") is True,
        "confirm_removal": confirm_removal,
        "items": [entry.record() for entry in read_bookmarks(raw.get("items", []))],
    }


def normalize_aws_cli_path(path):
    """Return a normalized AWS CLI path string."""
    if not path:
        return ""
    return os.path.expanduser(str(path).strip())


def is_valid_aws_cli_path(path):
    """Return True if the AWS CLI path points to an existing file."""
    return bool(path) and os.path.isfile(path)


@cache
def detect_cli_path(executable: str) -> str | None:
    """Keep PATH discovery results, including misses, for the app session."""
    name = f"{executable}.exe" if executable in ("ssh", "sftp") and os.name == "nt" else executable
    found = shutil.which(name)
    return os.path.abspath(found) if found else None


def set_cli_path_hint(field: QLineEdit, path: str | None, *, help_text: str = strings.CLI_PATH_HINT_HELP) -> None:
    hint = strings.CLI_PATH_DETECTED.format(path=path) if path else strings.CLI_PATH_NOT_FOUND
    field.setPlaceholderText(hint)
    field.setToolTip(f"{hint}\n{help_text}")


def _resolve_openssh_executable(path: str) -> str | None:
    path = os.path.expanduser(path)
    if os.name == "nt" and not path.lower().endswith(".exe"):
        return None
    try:
        return os.path.abspath(path) if os.path.isfile(path) and os.access(path, os.X_OK) else None
    except OSError:
        return None


def resolve_ssh_path(configured: str = "") -> str | None:
    """Prefer an explicit executable. An invalid explicit path is not a PATH opt-in."""
    configured = configured.strip()
    return _resolve_openssh_executable(configured) if configured else detect_cli_path("ssh")


@cache
def detect_sftp_path(ssh_bin: str | None) -> str | None:
    """Prefer the companion client from the same OpenSSH installation."""
    if ssh_bin:
        candidate = os.path.join(os.path.dirname(ssh_bin), "sftp.exe" if os.name == "nt" else "sftp")
        if path := _resolve_openssh_executable(candidate):
            return path
    return detect_cli_path("sftp")


def resolve_sftp_path(ssh_bin: str, configured: str = "") -> str | None:
    """Validate a custom client or reuse cached SFTP discovery."""
    configured = configured.strip()
    return _resolve_openssh_executable(configured) if configured else detect_sftp_path(ssh_bin)


def prompt_for_aws_cli_path(parent=None, initial_path=""):
    """Prompt the user to select the AWS CLI binary."""
    QMessageBox.information(
        parent,
        "AWS CLI Not Found",
        "AWS CLI was not found in PATH. Please locate the AWS CLI executable.",
    )
    filename, _ = QFileDialog.getOpenFileName(parent, "Select AWS CLI", initial_path)
    if filename and is_valid_aws_cli_path(filename):
        return filename
    if filename:
        QMessageBox.warning(parent, "Invalid AWS CLI", "Selected path is not a valid file.")
    return ""


def prompt_for_kubectl_path(parent=None, initial_path=""):
    """Prompt the user to select the kubectl binary."""
    QMessageBox.information(
        parent,
        "kubectl Not Found",
        "kubectl was not found in PATH. Please locate the kubectl executable.",
    )
    filename, _ = QFileDialog.getOpenFileName(parent, "Select kubectl", initial_path)
    if filename and is_valid_aws_cli_path(filename):
        return filename
    if filename:
        QMessageBox.warning(parent, "Invalid kubectl", "Selected path is not a valid file.")
    return ""


def resolve_aws_cli_path(parent=None, settings=None, persist=False):
    """Resolve the AWS CLI binary path, prompting if missing."""
    configured = ""
    if settings is not None:
        configured = normalize_aws_cli_path(settings.get("aws", {}).get("cli_path", ""))
    if configured and is_valid_aws_cli_path(configured):
        return configured

    found = detect_cli_path("aws")
    if found:
        return found

    selected = prompt_for_aws_cli_path(parent, configured)
    if selected and settings is not None and persist:
        update_raw_settings({"aws": {"cli_path": selected}})
    return selected


def load_terminal_priority():
    """Load terminal priority list from settings or return defaults."""
    terminal = load_raw_settings().get("terminal", {})
    if isinstance(terminal, dict) and isinstance(terminal.get("priority"), list) and terminal["priority"]:
        return terminal["priority"]
    return DEFAULT_TERMINAL_PRIORITY


def load_terminal_configs():
    """Load terminal configs from settings or return defaults.

    Handles backward compatibility: if only 'priority' (list of strings) is
    stored, converts it to the new config format.
    """
    terminal = load_raw_settings().get("terminal", {})
    if isinstance(terminal, dict):
        configs = terminal.get("configs")
        if isinstance(configs, list) and configs:
            return configs
        priority = terminal.get("priority")
        if isinstance(priority, list) and priority:
            return priority_to_terminal_configs(priority)
    return DEFAULT_TERMINAL_CONFIGS


def load_sso_max_workers():
    """Load the max worker count for SSO profile synchronization."""
    aws = load_raw_settings().get("aws", {})
    if isinstance(aws, dict):
        try:
            return max(1, int(aws.get("sso_max_workers", DEFAULT_SETTINGS["aws"]["sso_max_workers"])))
        except (TypeError, ValueError):
            logger.warning("Invalid sso_max_workers in settings file %s", settings_file)
    return DEFAULT_SETTINGS["aws"]["sso_max_workers"]
