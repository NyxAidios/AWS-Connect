"""Bookmarks table, local edits, and asynchronous selection state."""

from collections.abc import Callable
from typing import TYPE_CHECKING

from PyQt6.QtCore import Qt, pyqtSignal, pyqtSlot
from PyQt6.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QSizePolicy, QVBoxLayout, QWidget

from ..aws.bookmark_resolution import ResolvedBookmark
from ..bookmarks import Bookmark, read_bookmarks
from ..constants import emojis, strings
from .appearance import action_button, format_tree_count
from .bookmark_editing import edit_bookmark, rename_bookmark
from .bookmark_navigation import start_bookmark_navigation
from .bookmark_removal import BookmarkRemoval
from .bookmark_tree import BookmarkTree

if TYPE_CHECKING:
    from ..app import AWSConnectAppQt


class BookmarksWidget(QWidget):
    availability_changed = pyqtSignal()
    entries_changed = pyqtSignal()

    def __init__(self, app: "AWSConnectAppQt"):
        super().__init__()
        self.app = app
        self.entries = read_bookmarks(app.settings["bookmarks"]["items"])
        self.resolved: ResolvedBookmark | None = None
        self._request = 0
        self._acting = False
        self._message = ""
        self._cancel_navigation: Callable[[], None] | None = None
        layout = QVBoxLayout(self)
        search_row = QHBoxLayout()
        self.search = QLineEdit(self)
        app._configure_search_field(self.search, strings.BOOKMARK_SEARCH)
        search_row.addWidget(self.search)
        self.count_label = QLabel(self)
        self.count_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.count_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        search_row.addWidget(self.count_label)
        layout.addLayout(search_row)
        self.tree = BookmarkTree(app, self.search)
        layout.addWidget(self.tree)
        self.status = QLabel(self)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        button_row = QHBoxLayout()

        def add_button(symbol, label, handler):
            button = action_button(symbol, label, self)
            button.clicked.connect(handler)
            button_row.addWidget(button)
            return button

        self.go_button = add_button(emojis.GO_TO, strings.GO_TO, self.go_to)
        self.connect_button = add_button(emojis.CONNECT, strings.CONNECT, self.connect_target)
        self.info_button = add_button(emojis.INFO, strings.INFO, self.info)
        self.up_button = add_button(emojis.UP, strings.UP, lambda: self.move(-1))
        self.down_button = add_button(emojis.DOWN, strings.DOWN, lambda: self.move(1))
        self.edit_button = add_button(emojis.EDIT, strings.EDIT, lambda: edit_bookmark(self))
        self.removal = BookmarkRemoval(self, button_row)
        self.remove_button = self.removal.remove_button
        button_row.addStretch()
        layout.addLayout(button_row)
        self.tree.itemSelectionChanged.connect(self.selection_changed)
        self.tree.itemDoubleClicked.connect(self.activate)
        self.tree.move_requested.connect(self.drop)
        # Replace rows only after Qt has closed the inline editor.
        self.tree.rename_requested.connect(self._rename, Qt.ConnectionType.QueuedConnection)
        self.tree.header().sortIndicatorChanged.connect(self.update_actions)
        self.search.textChanged.connect(self.filter_rows)
        self.search.returnPressed.connect(
            lambda: self.tree.setFocus() if self.removal.active else app._focus_first_tree_item(self.tree)
        )
        self.render()

    def selected(self) -> Bookmark | None:
        items = () if self.removal.active else self.tree.selectedItems()
        return next((item.data(0, Qt.ItemDataRole.UserRole) for item in items), None)

    @pyqtSlot(object, str)
    def _rename(self, bookmark: Bookmark, name: str):
        rename_bookmark(self, bookmark, name)

    def render(self, keep: Bookmark | None = None):
        self.tree.replace_rows(self.entries, keep)
        self.filter_rows()

    def saved(self, bookmark: Bookmark) -> bool:
        return any(entry.key == bookmark.key for entry in self.entries)

    def change(self, entries: list[Bookmark], keep: Bookmark | None = None):
        if self.app._save_bookmarks(entries):
            self.set_entries(entries, keep)

    def set_entries(self, entries: list[Bookmark], keep: Bookmark | None):
        previous = self.selected()
        if self.removal.active:
            keep = self.removal.reset()
        self.entries = entries
        self.render(keep)
        if previous != self.selected():
            self.selection_changed()
        self.entries_changed.emit()

    def toggle(self, bookmark: Bookmark):
        if self.saved(bookmark):
            self.app._remove_bookmarks([bookmark])
        elif not bookmark.ephemeral or self.app.settings["bookmarks"]["allow_ephemeral"]:
            self.change([*self.entries, bookmark], self.selected())

    def filter_rows(self):
        self.tree.filter_rows(self.search.text())
        self.count_label.setText(format_tree_count(self.tree, "bookmark", include_selection=False))
        self.update_actions()

    def update_actions(self):
        bookmark = self.selected()
        position = self.entries.index(bookmark) if bookmark is not None else -1
        can_reorder = self.tree.update_reordering(position, filtered=bool(self.search.text().strip()))
        self.up_button.setEnabled(can_reorder and position > 0)
        self.down_button.setEnabled(can_reorder and 0 <= position < len(self.entries) - 1)
        for button in (self.up_button, self.down_button):
            button.setToolTip("" if can_reorder else strings.BOOKMARK_REORDER_HINT)
        self.go_button.setEnabled(bookmark is not None and not self._acting)
        self.info_button.setEnabled(bookmark is not None and not bookmark.is_search and not self._acting)
        self.edit_button.setEnabled(bookmark is not None)
        self.connect_button.setEnabled(bookmark is not None and self.can_connect(bookmark))
        message = self._message if bookmark is not None else strings.BOOKMARK_EMPTY if not self.entries else ""
        message = self.removal.update(bookmark) or message
        self.status.setText(message)
        self.status.setVisible(bool(message))
        self.availability_changed.emit()

    def move(self, offset):
        if bookmark := self.selected():
            self.move_to(self.entries.index(bookmark) + offset)

    def drop(self, insertion):
        if bookmark := self.selected():
            self.move_to(insertion - int(self.entries.index(bookmark) < insertion))

    def move_to(self, position):
        bookmark = self.selected()
        if bookmark is None or not self.tree.dragEnabled() or not 0 <= position < len(self.entries):
            return
        if (start := self.entries.index(bookmark)) != position:
            entries = self.entries.copy()
            entries.insert(position, entries.pop(start))
            self.change(entries, bookmark)

    def activate(self):
        bookmark = self.selected()
        if bookmark and bookmark.connectable and self.app.settings["bookmarks"]["connect_on_double_click"]:
            self.connect_target()
        else:
            self.go_to()

    def go_to(self):
        if not self.go_button.isEnabled() or self.app._current_tab_key() != "bookmarks":
            return
        if bookmark := self.selected():
            self.cancel()
            self._cancel_navigation = start_bookmark_navigation(self.app, bookmark)

    def connect_target(self):
        self.connect_bookmark()

    def can_connect(self, bookmark: Bookmark) -> bool:
        if self.removal.active or self._acting or not bookmark.connectable:
            return False
        known = self.resolved if self.resolved and self.resolved.bookmark.key == bookmark.key else None
        return known is None or self.app._bookmark_can_connect(known)

    def connect_bookmark(self, handler=None):
        bookmark = self.selected()
        if bookmark is not None and self.can_connect(bookmark):
            self.app._connect_bookmark(bookmark, handler or self.app._bookmark_connect_handler(bookmark))

    def info(self):
        self.resolve(self.app._show_bookmark_info)

    def selection_changed(self):
        self.cancel()
        if (bookmark := self.selected()) is not None and bookmark.connectable:
            self.resolved = self.app._cached_bookmark_connection(bookmark)
            self.update_actions()

    def cancel(self):
        if self._cancel_navigation is not None:
            self._cancel_navigation()
            self._cancel_navigation = None
        self._request += 1
        self._acting = False
        self.resolved = None
        self._message = ""
        self.update_actions()

    def resolve(self, action: Callable[[ResolvedBookmark], None] | None = None, *, force=False):
        bookmark = self.selected()
        if bookmark is None or bookmark.is_search or self._acting or self.app._current_tab_key() != "bookmarks":
            return
        self._request += 1
        token = self._request
        self._acting = action is not None
        self.resolved = None
        self._message = strings.BOOKMARK_CHECKING
        self.update_actions()

        def current():
            return not self.app._is_shutting_down and token == self._request and self.selected() == bookmark

        def done(result):
            if current():
                self._acting = False
                self.resolved = result
                self._message = ""
                self.update_actions()
                if action is not None:
                    action(result)

        def failed(error):
            if current():
                self.cancel()
                self._message = str(error)
                self.update_actions()
                if action is not None:
                    self.app._bookmark_notice(bookmark, error)

        self.app._resolve_bookmark(
            bookmark, done, failed, interactive=action is not None, force=force, is_current=current
        )
