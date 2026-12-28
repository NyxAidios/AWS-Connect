"""Editable settings for EC2 SSH over Session Manager."""

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QCheckBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..constants import emojis, strings
from ..settings_store import detect_cli_path, detect_sftp_path, resolve_sftp_path, resolve_ssh_path, set_cli_path_hint
from ..ssh_over_ssm import ssh_login_arguments
from .appearance import action_button


class SSHSettingsTab(QWidget):
    def __init__(self, settings):
        super().__init__()
        layout = QVBoxLayout(self)
        self.enabled = QCheckBox(strings.SSH_ENABLE)
        layout.addWidget(self.enabled)
        fields = QWidget(self)
        form = QFormLayout(fields)
        self.primary = QCheckBox(strings.SSH_PRIMARY)
        form.addRow(self.primary)

        self.ssh_path = self._path_input(form, strings.SSH_CLIENT_PATH, strings.SSH_CHOOSE_CLIENT)
        set_cli_path_hint(self.ssh_path, detect_cli_path("ssh"))
        self.user = QLineEdit()
        self.user.setPlaceholderText(strings.SSH_USE_DEFAULT)
        form.addRow(strings.SSH_USER, self.user)
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        form.addRow(strings.SSH_PORT, self.port)
        self.identity_file = self._path_input(form, strings.SSH_IDENTITY_FILE, strings.SSH_CHOOSE_IDENTITY)
        self.identity_file.setPlaceholderText(strings.SSH_USE_DEFAULT)
        self.extra_options = QLineEdit()
        self.extra_options.setPlaceholderText(strings.SSH_EXTRA_OPTIONS_HINT)
        form.addRow(strings.SSH_EXTRA_OPTIONS, self.extra_options)
        self.sftp_path = self._path_input(form, strings.SFTP_CLIENT_PATH, strings.SFTP_CHOOSE_CLIENT)
        self.skip_transfer_warning = QCheckBox(strings.SFTP_SKIP_TRANSFER_WARNING)
        self.skip_transfer_warning.setToolTip(strings.SFTP_SKIP_TRANSFER_WARNING_HELP)
        form.addRow(self.skip_transfer_warning)
        layout.addWidget(fields)

        self.error = QLabel()
        self.error.setTextFormat(Qt.TextFormat.PlainText)
        self.error.setWordWrap(True)
        layout.addWidget(self.error)
        layout.addStretch()
        self.enabled.toggled.connect(fields.setEnabled)
        self.set_settings(settings)
        fields.setEnabled(self.enabled.isChecked())
        self.enabled.toggled.connect(self._update_sftp_hint)
        self.ssh_path.textChanged.connect(self._update_sftp_hint)
        self._update_sftp_hint()

    def _update_sftp_hint(self):
        if self.enabled.isChecked():
            detected = detect_sftp_path(resolve_ssh_path(self.ssh_path.text()))
            set_cli_path_hint(self.sftp_path, detected, help_text=strings.SFTP_CLIENT_PATH_HELP)
        else:
            self.sftp_path.setPlaceholderText(strings.SFTP_DETECTION_DISABLED)
            self.sftp_path.setToolTip(strings.SFTP_CLIENT_PATH_HELP)

    def _path_input(self, form, label, title):
        row = QHBoxLayout()
        field = QLineEdit()
        browse = action_button(emojis.BROWSE, strings.BROWSE)

        def select():
            filename, _ = QFileDialog.getOpenFileName(self, title, field.text())
            if filename:
                field.setText(filename)

        browse.clicked.connect(select)
        row.addWidget(field)
        row.addWidget(browse)
        form.addRow(label, row)
        return field

    def set_settings(self, settings):
        self.enabled.setChecked(settings["enabled"])
        self.primary.setChecked(settings["use_by_default"])
        self.ssh_path.setText(settings["ssh_path"])
        self.sftp_path.setText(settings["sftp_path"])
        self.skip_transfer_warning.setChecked(settings["sftp_skip_transfer_warning"])
        self.user.setText(settings["user"])
        self.port.setValue(settings["port"])
        self.identity_file.setText(settings["identity_file"])
        self.extra_options.setText(settings["extra_options"])
        self.error.hide()

    def validated_settings(self):
        self.error.hide()
        settings = {
            "enabled": self.enabled.isChecked(),
            "use_by_default": self.primary.isChecked(),
            "ssh_path": self.ssh_path.text().strip(),
            "sftp_path": self.sftp_path.text().strip(),
            "sftp_skip_transfer_warning": self.skip_transfer_warning.isChecked(),
            "user": self.user.text().strip(),
            "port": self.port.value(),
            "identity_file": self.identity_file.text().strip(),
            "extra_options": self.extra_options.text().strip(),
        }
        if settings["enabled"]:
            try:
                if not (ssh_bin := resolve_ssh_path(settings["ssh_path"])):
                    raise ValueError(strings.SSH_CLIENT_NOT_FOUND)
                if settings["sftp_path"] and not resolve_sftp_path(ssh_bin, settings["sftp_path"]):
                    raise ValueError(strings.SFTP_CLIENT_INVALID)
                ssh_login_arguments(settings["user"], settings["identity_file"], settings["extra_options"])
            except ValueError as error:
                self.error.setText(str(error))
                self.error.show()
                return None
        return settings
