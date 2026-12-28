"""Local path pickers and confirmation for EC2 SFTP transfers."""

from collections.abc import Sequence
from pathlib import Path

from PyQt6.QtCore import QEvent, Qt, pyqtSignal
from PyQt6.QtGui import QDropEvent, QPalette
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QVBoxLayout,
)

from ..constants import emojis, strings
from ..sftp_over_ssm import SFTPTransfer, make_sftp_download, make_sftp_upload
from .appearance import action_button, set_button_label
from .sftp_upload_picker import SFTPUploadPicker


class _UploadSourcesList(QListWidget):
    localPathsDropped = pyqtSignal(list)

    def __init__(self):
        super().__init__()
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DropOnly)
        self.setAccessibleDescription(strings.SFTP_DROP_SOURCES_HINT)

        viewport = self.viewport()
        self._hint = QLabel(strings.SFTP_DROP_SOURCES_HINT, viewport)
        self._hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._hint.setWordWrap(True)
        self._hint.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        self._hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout = QVBoxLayout(viewport)
        layout.addWidget(self._hint)

        model = self.model()
        for signal in (model.rowsInserted, model.rowsRemoved, model.modelReset):
            signal.connect(self._update_hint)

    def _update_hint(self):
        self._hint.setVisible(self.count() == 0)

    def dragEnterEvent(self, event):
        self._handle_local_drop(event)

    def dragMoveEvent(self, event):
        self._handle_local_drop(event)

    def dropEvent(self, event):
        self._handle_local_drop(event)

    def _handle_local_drop(self, event: QDropEvent) -> None:
        mime = event.mimeData()
        paths = [url.toLocalFile() for url in mime.urls() if url.isLocalFile()] if mime else []
        if not any(paths) or not (event.possibleActions() & Qt.DropAction.CopyAction):
            event.ignore()
            return

        event.setDropAction(Qt.DropAction.CopyAction)
        event.accept()
        if event.type() == QEvent.Type.Drop:
            self.localPathsDropped.emit(paths)


class SFTPTransferDialog(QDialog):
    def __init__(self, parent, target: str, *, upload: bool, skip_warning: bool = False):
        super().__init__(parent)
        self.transfer: SFTPTransfer | None = None
        self.upload = upload
        self.skip_warning = skip_warning
        title = strings.SFTP_UPLOAD if upload else strings.SFTP_DOWNLOAD
        self.setWindowTitle(title)
        self.setMinimumWidth(520)
        form = QFormLayout(self)

        target_label = QLabel(target)
        target_label.setTextFormat(Qt.TextFormat.PlainText)
        target_label.setWordWrap(True)
        form.addRow(strings.SFTP_TARGET, target_label)

        self.remote_path = QLineEdit()
        if upload:
            form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
            self.remote_path.setText(".")
            self.remote_path.setToolTip(strings.SFTP_FOLDER_HINT)
            form.addRow(strings.SFTP_LOCAL_SOURCES, self._upload_picker())
            form.addRow(strings.SFTP_REMOTE_DESTINATION, self.remote_path)
        else:
            self.remote_path.setToolTip(strings.SFTP_DOWNLOAD_RECURSION)
            form.addRow(strings.SFTP_REMOTE_SOURCE, self.remote_path)
            form.addRow(strings.SFTP_LOCAL_DESTINATION, self._download_picker())

        self.error = QLabel()
        self.error.setTextFormat(Qt.TextFormat.PlainText)
        self.error.setWordWrap(True)
        self.error.hide()
        form.addRow(self.error)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        symbol, action = (emojis.UPLOAD, strings.UPLOAD) if upload else (emojis.DOWNLOAD, strings.DOWNLOAD)
        set_button_label(buttons.button(QDialogButtonBox.StandardButton.Ok), symbol, action)
        set_button_label(buttons.button(QDialogButtonBox.StandardButton.Cancel), emojis.CANCEL, strings.CANCEL)
        buttons.accepted.connect(self._confirm_transfer)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def _upload_picker(self):
        self.upload_sources = _UploadSourcesList()
        self.upload_sources.localPathsDropped.connect(self._add_sources)
        layout = QVBoxLayout()
        layout.addWidget(self.upload_sources)
        controls = QHBoxLayout()
        add = action_button(emojis.BROWSE, strings.SFTP_ADD_SOURCES)
        add.clicked.connect(self._browse_sources)
        remove = action_button(emojis.REMOVE, strings.REMOVE)
        remove.setEnabled(False)
        remove.clicked.connect(self._remove_sources)
        self.upload_sources.itemSelectionChanged.connect(
            lambda: remove.setEnabled(bool(self.upload_sources.selectedItems()))
        )
        for button in (add, remove):
            controls.addWidget(button)
        controls.addStretch()
        layout.addLayout(controls)
        return layout

    def _source_paths(self) -> list[str]:
        return [self.upload_sources.item(row).text() for row in range(self.upload_sources.count())]

    def _add_sources(self, paths: Sequence[str]) -> None:
        known = set(self._source_paths())
        for path in paths:
            if path and path not in known:
                self.upload_sources.addItem(path)
                known.add(path)

    def _browse_sources(self):
        picker = SFTPUploadPicker(self, Path.home())
        if picker.exec() == QDialog.DialogCode.Accepted:
            self._add_sources(picker.selected_paths())
        picker.deleteLater()

    def _remove_sources(self):
        for item in self.upload_sources.selectedItems():
            self.upload_sources.takeItem(self.upload_sources.row(item))

    def _download_picker(self):
        self.local_path = QLineEdit()
        self.local_path.setReadOnly(True)
        browse = action_button(emojis.BROWSE, strings.BROWSE)
        browse.clicked.connect(self._choose_destination)
        layout = QHBoxLayout()
        layout.addWidget(self.local_path)
        layout.addWidget(browse)
        return layout

    def _choose_destination(self):
        start = self.local_path.text() or str(Path.home())
        path = QFileDialog.getExistingDirectory(self, strings.SFTP_CHOOSE_DESTINATION, start)
        if path:
            self.local_path.setText(path)

    def _confirm_transfer(self):
        self.error.hide()
        try:
            remote = self.remote_path.text()
            if self.upload:
                transfer = make_sftp_upload([Path(path) for path in self._source_paths()], remote)
            else:
                local = self.local_path.text()
                if not local:
                    raise ValueError(strings.SFTP_INVALID_LOCAL_DESTINATION)
                transfer = make_sftp_download(Path(local), remote)
        except (OSError, ValueError) as error:
            self.error.setText(str(error))
            self.error.show()
            return

        if not self.skip_warning and not self._confirm_overwrite(transfer):
            return
        self.transfer = transfer
        self.accept()

    def _confirm_overwrite(self, transfer: SFTPTransfer) -> bool:
        multiple = len(transfer.sources) > 1
        source = strings.SFTP_SELECTED_ITEMS.format(count=len(transfer.sources)) if multiple else transfer.sources[0]
        warning = strings.SFTP_OVERWRITE_WARNING
        if not self.upload:
            warning = f"{strings.SFTP_DOWNLOAD_RECURSION}\n{warning}"
        text = strings.SFTP_TRANSFER_DETAILS.format(source=source, destination=transfer.destination, warning=warning)
        confirm = QMessageBox(
            QMessageBox.Icon.Warning,
            self.windowTitle(),
            text,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            self,
        )
        confirm.setTextFormat(Qt.TextFormat.PlainText)
        if multiple:
            confirm.setDetailedText("\n".join(transfer.sources))
        confirm.setDefaultButton(QMessageBox.StandardButton.Cancel)
        skip_warning = QCheckBox(strings.SFTP_SKIP_TRANSFER_WARNING)
        confirm.setCheckBox(skip_warning)
        if confirm.exec() != QMessageBox.StandardButton.Yes:
            return False
        self.skip_warning = skip_warning.isChecked()
        return True
