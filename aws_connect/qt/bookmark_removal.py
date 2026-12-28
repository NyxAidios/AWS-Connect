"""Temporary multi-selection controls for removing bookmarks in place."""

import sys
from typing import TYPE_CHECKING

from PyQt6.QtCore import QSignalBlocker, Qt, pyqtSignal
from PyQt6.QtGui import QMouseEvent
from PyQt6.QtWidgets import QAbstractItemView, QHBoxLayout, QPushButton, QWidget

from ..bookmarks import Bookmark
from ..constants import emojis, strings
from .appearance import action_button, set_button_label

if TYPE_CHECKING:
    from .bookmarks import BookmarksWidget

_MODIFIER_NAME = "Command" if sys.platform == "darwin" else "Ctrl"


class _RemoveButton(QPushButton):
    select_multiple_requested = pyqtSignal()

    def mouseReleaseEvent(self, event: QMouseEvent | None) -> None:
        # Qt maps ControlModifier to Command on macOS.
        if (
            event is not None
            and event.button() == Qt.MouseButton.LeftButton
            and event.modifiers() & Qt.KeyboardModifier.ControlModifier
            and self.isDown()
            and self.hitButton(event.position().toPoint())
        ):
            self.setDown(False)
            event.accept()
            self.select_multiple_requested.emit()
            return
        super().mouseReleaseEvent(event)


class BookmarkRemoval:
    def __init__(self, view: "BookmarksWidget", row: QHBoxLayout):
        self.view = view
        self._previous: Bookmark | None = None
        self.remove_button = _RemoveButton(view)
        self.cancel_button = action_button(emojis.CANCEL, strings.CANCEL, view)
        self.remove_button.clicked.connect(self.remove)
        self.remove_button.select_multiple_requested.connect(self.begin)
        self.cancel_button.clicked.connect(lambda: self.cancel())
        view.tree.remove_requested.connect(self.remove)
        for button in (self.remove_button, self.cancel_button):
            row.addWidget(button)
        self._update_controls()

    @property
    def active(self) -> bool:
        return self.view.tree.removing_multiple

    def handles_space(self, focus: QWidget) -> bool:
        return focus in (self.remove_button, self.cancel_button) or (self.active and focus is self.view.tree)

    def begin(self) -> None:
        if self.active or not self.view.entries:
            return
        self._previous = self.view.selected()
        self.view.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._update_controls()
        self.view.selection_changed()
        self.view.tree.setFocus()

    def cancel(self, *, focus: bool = True) -> bool:
        if not self.active:
            return False
        tree = self.view.tree
        if focus:
            tree.setFocus()
        with QSignalBlocker(tree):
            tree.restore_visible_selection(self.reset())
        self.view.selection_changed()
        return True

    def reset(self) -> Bookmark | None:
        previous, self._previous = self._previous, None
        self.view.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._update_controls()
        return previous

    def _update_controls(self) -> None:
        active = self.active
        label = strings.BOOKMARK_REMOVE_SELECTED if active else strings.REMOVE_BOOKMARK
        hint = "" if active else strings.BOOKMARK_REMOVE_MODIFIER_HINT.format(modifier=_MODIFIER_NAME)
        set_button_label(self.remove_button, emojis.DELETE, label, tooltip=hint)
        self.cancel_button.setVisible(active)

    def _selected_bookmarks(self) -> list[Bookmark]:
        return [
            item.data(0, Qt.ItemDataRole.UserRole) for item in self.view.tree.selectedItems() if not item.isHidden()
        ]

    def update(self, bookmark: Bookmark | None) -> str:
        if self.active:
            count = len(self._selected_bookmarks())
            self.remove_button.setEnabled(count > 0)
            return strings.BOOKMARK_REMOVAL_MODE.format(count=count, modifier=_MODIFIER_NAME)
        self.remove_button.setEnabled(bookmark is not None)
        return ""

    def remove(self) -> None:
        if self.active:
            if bookmarks := self._selected_bookmarks():
                self.view.app._remove_bookmarks(bookmarks, bulk=True)
        elif bookmark := self.view.selected():
            self.view.toggle(bookmark)
