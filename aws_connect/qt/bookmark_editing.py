"""Local bookmark renaming through a details dialog or a native cell editor."""

from dataclasses import replace
from typing import TYPE_CHECKING

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtGui import QValidator
from PyQt6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLineEdit,
    QStyledItemDelegate,
    QWidget,
)

from ..bookmarks import Bookmark
from ..constants import emojis, strings
from .appearance import set_button_label

if TYPE_CHECKING:
    from .bookmarks import BookmarksWidget


def _valid_name(name: str) -> bool:
    return bool(name.strip()) and "\0" not in name


class _NameValidator(QValidator):
    def validate(self, text, position):
        state = self.State.Acceptable if _valid_name(text) else self.State.Intermediate
        return state, text, position


def _name_input(parent: QWidget) -> QLineEdit:
    field = QLineEdit(parent)
    field.setValidator(_NameValidator(field))
    field.setAccessibleName(strings.NAME)
    field.setPlaceholderText(strings.BOOKMARK_NAME_REQUIRED)
    field.setToolTip(strings.BOOKMARK_NAME_REQUIRED)
    return field


def rename_bookmark(view: "BookmarksWidget", bookmark: Bookmark, name: str) -> bool:
    if not _valid_name(name):
        view.app._show_non_modal_message(strings.EDIT_BOOKMARK, strings.BOOKMARK_NAME_REQUIRED)
        return False
    current = next((entry for entry in view.entries if entry.key == bookmark.key), None)
    if current is None:
        view.app._show_non_modal_message(strings.EDIT_BOOKMARK, strings.BOOKMARK_NOT_SAVED)
        return False
    if current.name == name:
        return True
    renamed = replace(current, name=name)
    entries = [renamed if entry.key == bookmark.key else entry for entry in view.entries]
    if not view.app._save_bookmarks(entries):
        return False
    view.set_entries(entries, view.selected())
    return True


def edit_bookmark(view: "BookmarksWidget") -> None:
    bookmark = view.selected()
    if bookmark is None:
        return
    dialog = QDialog(view)
    dialog.setWindowTitle(strings.EDIT_BOOKMARK)
    dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    layout = QFormLayout(dialog)
    name = _name_input(dialog)
    name.setText(bookmark.name)
    layout.addRow(f"{strings.NAME}:", name)
    account = f"{bookmark.profile} ({bookmark.account_id})" if bookmark.account_id else bookmark.profile
    for label, value in (
        (strings.TYPE, view.tree.selectedItems()[0].text(2)),
        (strings.ACCOUNT, account),
        (strings.REGION, bookmark.region),
        (strings.TARGET, bookmark.target),
    ):
        field = QLineEdit(value, dialog)
        field.setReadOnly(True)
        field.setAccessibleName(label)
        field.setToolTip(value)
        field.setCursorPosition(0)
        layout.addRow(f"{label}:", field)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
    save_button = buttons.button(QDialogButtonBox.StandardButton.Save)
    set_button_label(save_button, emojis.SAVE, strings.SAVE)
    set_button_label(buttons.button(QDialogButtonBox.StandardButton.Cancel), emojis.CANCEL, strings.CANCEL)
    save_button.setEnabled(name.hasAcceptableInput())
    name.textChanged.connect(lambda: save_button.setEnabled(name.hasAcceptableInput()))

    def save():
        if rename_bookmark(view, bookmark, name.text()):
            dialog.accept()

    buttons.accepted.connect(save)
    buttons.rejected.connect(dialog.reject)
    layout.addRow(buttons)
    dialog.resize(560, dialog.sizeHint().height())
    dialog.show()
    name.setFocus()
    name.selectAll()


class BookmarkNameDelegate(QStyledItemDelegate):
    rename_requested = pyqtSignal(object, str)

    def createEditor(self, parent, option, index):
        return _name_input(parent) if index.column() == 1 else None

    def setEditorData(self, editor, index):
        bookmark = index.siblingAtColumn(0).data(Qt.ItemDataRole.UserRole)
        editor.setText(bookmark.name)
        editor.selectAll()

    def setModelData(self, editor, model, index):
        if editor.hasAcceptableInput():
            bookmark = index.siblingAtColumn(0).data(Qt.ItemDataRole.UserRole)
            self.rename_requested.emit(bookmark, editor.text())
