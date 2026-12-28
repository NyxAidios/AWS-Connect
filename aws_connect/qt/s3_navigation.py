"""Editable S3 location navigation."""

from PyQt6.QtCore import QEvent, QSignalBlocker, Qt, pyqtSignal
from PyQt6.QtGui import QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLineEdit,
    QSizePolicy,
    QStackedWidget,
    QToolBar,
    QToolButton,
    QWidget,
)

from ..aws.s3_listing import split_s3_address
from ..constants import emojis, strings
from .appearance import set_button_label


def parse_s3_address(address: str) -> tuple[str | None, str]:
    """Parse AWS-style S3 notation without URL-decoding the object prefix."""
    if any(ord(character) < 32 or 127 <= ord(character) < 160 for character in address):
        raise ValueError(strings.INVALID_ADDRESS)
    return split_s3_address(address)


class S3AddressBar(QWidget):
    """Switch between clickable S3 breadcrumbs and a literal address editor."""

    navigationRequested = pyqtSignal(object, str)
    invalidAddress = pyqtSignal(str)
    editingFinished = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._bucket, self._prefix = None, ""
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._stack = QStackedWidget()
        self._crumbs = QToolBar()
        self._crumbs.setMovable(False)
        self._crumbs.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self._crumbs.setMinimumWidth(0)
        self._crumbs.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
        self._crumbs.installEventFilter(self)
        self._editor = QLineEdit()
        self._editor.setAccessibleName(strings.ADDRESS)
        self._editor.setPlaceholderText(strings.ADDRESS_PLACEHOLDER)
        self._editor.returnPressed.connect(self._submit)
        self._editor.installEventFilter(self)
        self._stack.addWidget(self._crumbs)
        self._stack.addWidget(self._editor)
        layout.addWidget(self._stack, 1)
        self._edit_button = QToolButton()
        set_button_label(self._edit_button, emojis.EDIT, strings.EDIT_ADDRESS, tooltip=strings.EDIT_ADDRESS)
        self._edit_button.setCheckable(True)
        self._edit_button.toggled.connect(self.set_editable)
        layout.addWidget(self._edit_button)
        self._shortcuts = []
        for sequence in ("Ctrl+L", "Alt+D"):
            shortcut = QShortcut(QKeySequence(sequence), parent or self)
            shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
            shortcut.activated.connect(self.start_edit)
            self._shortcuts.append(shortcut)
        self.set_location(None, "")

    @property
    def address(self):
        return f"s3://{self._bucket}/{self._prefix}" if self._bucket else "s3://"

    def set_location(self, bucket, prefix):
        self._bucket, self._prefix = bucket, prefix
        self._crumbs.clear()
        self._add_crumb("s3://", None, "")
        if bucket:
            self._add_crumb(bucket, bucket, "")
            accumulated = ""
            parts = prefix.split("/")
            if not prefix or prefix.endswith("/"):
                parts = parts[:-1]
            for index, part in enumerate(parts):
                accumulated += part
                if index < len(parts) - 1 or prefix.endswith("/"):
                    accumulated += "/"
                self._add_crumb(part, bucket, accumulated)
        action = self._crumbs.actions()[-1]
        font = action.font()
        font.setBold(True)
        action.setFont(font)
        self.set_editable(False)

    def _add_crumb(self, label, bucket, prefix):
        if bucket and (not prefix or prefix.endswith("/")):
            label += "/"
        action = self._crumbs.addAction(label.replace("&", "&&"))
        action.setData((bucket, prefix))
        action.setToolTip(f"s3://{bucket}/{prefix}" if bucket else "s3://")
        action.triggered.connect(lambda checked=False: self.navigationRequested.emit(bucket, prefix))

    def start_edit(self):
        if QApplication.activeWindow() is self.window() and QApplication.activePopupWidget() is None:
            self.set_editable(True)

    def set_editable(self, editable):
        was_editing = self._stack.currentWidget() is self._editor
        with QSignalBlocker(self._edit_button):
            self._edit_button.setChecked(editable)
        self._stack.setCurrentWidget(self._editor if editable else self._crumbs)
        if not editable or not was_editing:
            self._editor.setText(self.address)
        if editable:
            self._editor.setFocus()
            self._editor.selectAll()
        elif was_editing:
            self.editingFinished.emit()

    def _submit(self):
        try:
            bucket, prefix = parse_s3_address(self._editor.text())
        except ValueError as error:
            self.invalidAddress.emit(str(error))
            return
        self.set_location(bucket, prefix)
        self.navigationRequested.emit(bucket, prefix)

    def eventFilter(self, watched, event):
        if watched is self._editor and event.type() == QEvent.Type.KeyPress:
            if event.key() == Qt.Key.Key_Escape:
                self.set_editable(False)
                return True
        if watched is self._crumbs and event.type() == QEvent.Type.MouseButtonRelease:
            if event.button() == Qt.MouseButton.LeftButton and self._crumbs.actionAt(event.pos()) is None:
                self.start_edit()
                return True
        return super().eventFilter(watched, event)
