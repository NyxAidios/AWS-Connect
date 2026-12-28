"""Read-only local filesystem picker for mixed SFTP upload selections."""

from pathlib import Path

from PyQt6.QtCore import QDir, QFileInfo, Qt
from PyQt6.QtGui import QFileSystemModel
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QTreeView,
    QVBoxLayout,
    QWidget,
)

from ..constants import emojis, strings
from .appearance import action_button, set_button_label


class SFTPUploadPicker(QDialog):
    def __init__(self, parent: QWidget, directory: Path):
        super().__init__(parent)
        self.setWindowTitle(strings.SFTP_CHOOSE_SOURCES)
        self.resize(640, 440)
        layout = QVBoxLayout(self)

        self._location = QLineEdit()
        self._location.setAccessibleName(strings.SFTP_LOCAL_FOLDER_PATH)
        self._location.setToolTip(strings.SFTP_FOLDER_PATH_HINT)
        self._location.returnPressed.connect(self._open_location)
        self._up = action_button(emojis.UP, strings.UP)
        self._up.setAutoDefault(False)
        self._up.clicked.connect(self._open_parent)
        location_row = QHBoxLayout()
        location_row.addWidget(self._location)
        location_row.addWidget(self._up)
        layout.addLayout(location_row)

        self._error = QLabel(strings.SFTP_FOLDER_PATH_INVALID)
        self._error.setWordWrap(True)
        self._error.hide()
        layout.addWidget(self._error)

        self._model = QFileSystemModel(self)
        self._model.setReadOnly(True)
        self._model.setOption(QFileSystemModel.Option.DontResolveSymlinks)
        self._model.setOption(QFileSystemModel.Option.DontUseCustomDirectoryIcons)
        self._set_show_hidden(False)
        self._view = QTreeView()
        self._view.setModel(self._model)
        self._view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._view.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._view.setUniformRowHeights(True)
        self._view.setSortingEnabled(True)
        self._view.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        for column in range(1, self._model.columnCount()):
            self._view.hideColumn(column)
        layout.addWidget(self._view)

        hidden = QCheckBox(strings.SHOW_HIDDEN_FILES)
        hidden.toggled.connect(self._set_show_hidden)
        layout.addWidget(hidden)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        add = buttons.button(QDialogButtonBox.StandardButton.Ok)
        set_button_label(add, emojis.ADD, strings.ADD)
        add.setEnabled(False)
        set_button_label(buttons.button(QDialogButtonBox.StandardButton.Cancel), emojis.CANCEL, strings.CANCEL)
        self._view.selectionModel().selectionChanged.connect(
            lambda: add.setEnabled(self._view.selectionModel().hasSelection())
        )
        for button in buttons.buttons():
            button.setAutoDefault(False)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self._show_directory(str(directory))
        self._view.setFocus()

    def selected_paths(self) -> list[str]:
        return [self._model.filePath(index) for index in self._view.selectionModel().selectedRows()]

    def _set_show_hidden(self, enabled: bool):
        filters = QDir.Filter.AllEntries | QDir.Filter.NoDotAndDotDot
        self._model.setFilter(filters | QDir.Filter.Hidden if enabled else filters)

    def _show_directory(self, path: str):
        self._view.clearSelection()
        index = self._model.setRootPath(path)
        self._view.setRootIndex(index)
        self._location.setText(QDir.toNativeSeparators(self._model.rootPath()))
        self._up.setEnabled(index.isValid())
        self._error.hide()

    def _open_parent(self):
        self._show_directory(self._model.filePath(self._view.rootIndex().parent()))

    def _open_location(self):
        path = self._location.text()
        if not QDir.isAbsolutePath(path) or not QFileInfo(path).isDir():
            self._error.show()
            return
        self._show_directory(path)
