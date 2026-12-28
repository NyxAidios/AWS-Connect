"""Application diagnostics for the Help window's About tab."""

import copy
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

import boto3
import botocore
from PyQt6.QtCore import PYQT_VERSION_STR, qVersion
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import QApplication, QTextEdit, QVBoxLayout, QWidget

from ..__version__ import __version__
from ..constants import (
    DEFAULT_SETTINGS,
    default_log_file,
    emojis,
    log_path,
    settings_file,
    strings,
)
from ..settings_store import detect_cli_path, resolve_sftp_path, resolve_ssh_path
from ..workers import WorkerThread
from .appearance import action_button

_OPTIONAL_TOOLS = ("session-manager-plugin", "ssh")


def _tool_versions(paths):
    versions = {}
    for name, path in paths.items():
        if not path:
            versions[name] = "(not installed)" if name in _OPTIONAL_TOOLS else "(not configured)"
            continue
        arguments = {"kubectl": ["version", "--client"], "ssh": ["-V"]}.get(name, ["--version"])
        try:
            result = subprocess.run(
                [path, *arguments],
                capture_output=True,
                text=True,
                timeout=5,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            versions[name] = (result.stdout or result.stderr or "").strip() or "(no output)"
        except FileNotFoundError:
            versions[name] = "(not found)"
        except Exception as error:
            versions[name] = f"(error: {error})"
    return versions


def _kubectl_details(raw):
    if not raw or raw.startswith("("):
        return [("Version", raw or "(no output)")]
    details, extra_lines = [], []
    for line in raw.splitlines():
        stripped = line.strip()
        if stripped.startswith("Client Version:"):
            details.append(("Client", stripped.split(":", 1)[1].strip()))
        elif stripped.startswith("Kustomize Version:"):
            details.append(("Kustomize", stripped.split(":", 1)[1].strip()))
        elif stripped:
            extra_lines.append(stripped)
    if extra_lines:
        details.append(("Details", "\n".join(extra_lines)))
    return details or [("Version", raw)]


def _information(settings, context, paths, versions, sftp_path):
    try:
        import awscrt
    except ModuleNotFoundError as error:
        if error.name != "awscrt":
            raise
        awscrt_version = "(not installed)"
    else:
        awscrt_version = awscrt.__version__
    sections = [
        ("Application", [("aws-connect version", __version__)]),
        (
            "Operating system",
            [
                ("System", f"{platform.system()} {platform.release()}"),
                ("Version", platform.version()),
            ],
        ),
        ("Python", [("Version", sys.version), ("Executable", sys.executable)]),
        (
            "Python packages",
            [
                ("PyQt6", PYQT_VERSION_STR),
                ("Qt", qVersion()),
                ("boto3", boto3.__version__),
                ("botocore", botocore.__version__),
                ("awscrt", awscrt_version),
            ],
        ),
        ("AWS CLI", [("Path", paths["aws"] or "(not configured)"), ("Version", versions["aws"])]),
        (
            "session-manager-plugin",
            [
                ("Path", paths["session-manager-plugin"] or "(not installed)"),
                ("Version", versions["session-manager-plugin"]),
            ],
        ),
        ("kubectl", [("Path", paths["kubectl"] or "(not configured)"), *_kubectl_details(versions["kubectl"])]),
        (
            "OpenSSH",
            [
                ("Path", paths["ssh"] or "(not installed)"),
                ("Version", versions["ssh"]),
                ("SFTP path", sftp_path),
            ],
        ),
        (
            "Configuration",
            [
                ("Settings file", settings_file),
                ("Log file", settings.get("logging", {}).get("file", "") or default_log_file),
                ("Crash log file", str(log_path / "aws-connect-crash.log")),
            ],
        ),
    ]
    lines = []
    for section_name, items in sections:
        lines.append(f"\u2500\u2500 {section_name} \u2500\u2500")
        for key, value in items:
            value_lines = str(value).splitlines() or [""]
            lines.append(f"  {key}: {value_lines[0]}")
            lines.extend(f"    {continuation}" for continuation in value_lines[1:])
        lines.append("")
    return "\n".join(lines).strip()


class AboutWidget(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        self.browser = QTextEdit(self)
        self.browser.setReadOnly(True)
        self.browser.setFont(QFont("monospace"))
        layout.addWidget(self.browser)
        copy_button = action_button(emojis.CLIPBOARD, strings.COPY_INFO)
        copy_button.clicked.connect(lambda: QApplication.clipboard().setText(self.browser.toPlainText()))
        layout.addWidget(copy_button)
        self._workers = []
        self._requested_paths = None
        self._paths, self._versions = {}, {}
        self.set_context(DEFAULT_SETTINGS, (None, None))

    def set_context(self, settings, context):
        self._settings = copy.deepcopy(settings)
        self._context = context
        ssh = settings.get("ssh", {})
        ssh_path = resolve_ssh_path(ssh.get("ssh_path", ""))
        self._sftp_path = "(SSH disabled)"
        if ssh.get("enabled"):
            sftp_path = resolve_sftp_path(ssh_path, ssh.get("sftp_path", "")) if ssh_path else None
            self._sftp_path = sftp_path or "(not found)"
        paths = {
            "aws": settings.get("aws", {}).get("cli_path", "") or detect_cli_path("aws") or "",
            "kubectl": settings.get("eks", {}).get("kubectl_path", "") or detect_cli_path("kubectl") or "",
            "session-manager-plugin": shutil.which("session-manager-plugin") or "",
            "ssh": ssh_path or "",
        }
        if not paths["session-manager-plugin"] and paths["aws"]:
            candidate = Path(paths["aws"]).parent / "session-manager-plugin"
            if candidate.is_file() and os.access(candidate, os.X_OK):
                paths["session-manager-plugin"] = str(candidate)
        if paths != self._paths:
            self._paths = paths
            self._versions = {
                name: (
                    strings.VERSION_CHECKING
                    if path
                    else ("(not installed)" if name in _OPTIONAL_TOOLS else "(not configured)")
                )
                for name, path in paths.items()
            }
        self._render()
        if self.isVisible():
            self._load_versions()

    def showEvent(self, event):
        super().showEvent(event)
        self._load_versions()

    def _render(self):
        self.browser.setPlainText(
            _information(self._settings, self._context, self._paths, self._versions, self._sftp_path)
        )

    def _load_versions(self):
        if self._paths == self._requested_paths:
            return
        paths = self._paths.copy()
        self._requested_paths = paths
        if not any(paths.values()):
            return
        worker = WorkerThread(lambda: _tool_versions(paths))
        worker.setParent(self)
        worker.finished.connect(lambda versions: self._accept_versions(paths, versions))
        worker.error.connect(lambda error: self._accept_versions(paths, {name: f"(error: {error})" for name in paths}))
        self._workers.append(worker)
        worker.start()

    def _accept_versions(self, paths, versions):
        if paths == self._paths:
            self._versions = versions
            self._render()
