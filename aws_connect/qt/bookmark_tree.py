"""Native row moves and live context-menu action availability for Bookmarks."""

from collections.abc import Callable

from PyQt6.QtCore import QEvent, QSignalBlocker, Qt, pyqtSignal
from PyQt6.QtGui import QDrag, QMouseEvent
from PyQt6.QtWidgets import QAbstractItemView, QHBoxLayout, QLineEdit, QMenu, QToolButton, QTreeWidgetItem

from ..bookmarks import Bookmark
from ..constants import emojis, strings
from .appearance import set_button_label
from .bookmark_editing import BookmarkNameDelegate
from .widgets import ResourceTreeWidget

_S3_KIND_LABELS = {"bucket": strings.BUCKET, "folder": strings.PREFIX, "file": strings.OBJECT}


def add_search_bookmark_button(layout: QHBoxLayout, field: QLineEdit, save_search: Callable[[str], None]) -> None:
    button = QToolButton()
    set_button_label(
        button,
        emojis.BOOKMARK,
        strings.BOOKMARK,
        tooltip=strings.BOOKMARK_SAVE_SEARCH_TOOLTIP,
        accessible_name=strings.BOOKMARK_SAVE_SEARCH,
    )
    button.setEnabled(bool(field.text().strip()))
    field.textChanged.connect(lambda query: button.setEnabled(bool(query.strip())))
    button.clicked.connect(lambda: save_search(field.text()))
    layout.addWidget(button)


class BookmarkTree(ResourceTreeWidget):
    move_requested = pyqtSignal(int)
    remove_requested = pyqtSignal()
    rename_requested = pyqtSignal(object, str)

    def __init__(self, app, search):
        super().__init__()
        self.setRootIsDecorated(False)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        delegate = BookmarkNameDelegate(self)
        delegate.rename_requested.connect(self.rename_requested)
        self.setItemDelegate(delegate)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDropIndicatorShown(True)
        self.set_filter_field(search)
        app._setup_resource_tree("bookmarks", self, ["#", "Name", "Type", "Account", "Region"])
        with QSignalBlocker(self.header()):
            self.sortItems(0, Qt.SortOrder.AscendingOrder)
            app._apply_header_state("bookmarks")
            app._apply_column_preferences("bookmarks")

    @property
    def removing_multiple(self) -> bool:
        return self.selectionMode() == QAbstractItemView.SelectionMode.ExtendedSelection

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_F2 and not event.modifiers():
            event.accept()
            if not self.removing_multiple and not event.isAutoRepeat() and (items := self.selectedItems()):
                self.setCurrentItem(items[0], 1)
                self.editItem(items[0], 1)
            return
        if event.key() == Qt.Key.Key_Delete and not event.modifiers():
            event.accept()
            if not event.isAutoRepeat():
                self.remove_requested.emit()
            return
        super().keyPressEvent(event)

    def viewportEvent(self, event: QEvent | None) -> bool:
        if self.removing_multiple and isinstance(event, QMouseEvent) and event.button() == Qt.MouseButton.RightButton:
            event.accept()
            return True
        return super().viewportEvent(event)

    def restore_visible_selection(self, bookmark: Bookmark | None) -> None:
        self.clearSelection()
        self.setCurrentItem(None)
        if bookmark is None:
            return
        for index in range(self.topLevelItemCount()):
            item = self.topLevelItem(index)
            if item is not None and not item.isHidden() and item.data(0, Qt.ItemDataRole.UserRole).key == bookmark.key:
                self.setCurrentItem(item)
                self.scrollToItem(item)
                break

    def update_reordering(self, position: int, *, filtered: bool) -> bool:
        allowed = (
            not self.removing_multiple
            and not filtered
            and self.sortColumn() == 0
            and self.header().sortIndicatorOrder() == Qt.SortOrder.AscendingOrder
        )
        self.setDragEnabled(allowed and position >= 0)
        self.setAcceptDrops(allowed)
        return allowed

    def replace_rows(self, entries, keep):
        with QSignalBlocker(self):
            self.clear()
            for position, entry in enumerate(entries, 1):
                resource = entry.resource.upper()
                kind = _S3_KIND_LABELS[entry.kind] if entry.resource == "s3" and not entry.is_search else entry.kind
                type_label = f"{resource} {kind.capitalize()}"
                item = QTreeWidgetItem(["", f"{getattr(emojis, resource)} {entry.name}", type_label, *entry.context])
                item.setData(0, Qt.ItemDataRole.DisplayRole, position)
                item.setData(0, Qt.ItemDataRole.UserRole, entry)
                item.setToolTip(1, entry.tooltip)
                item.setFlags((item.flags() | Qt.ItemFlag.ItemIsEditable) & ~Qt.ItemFlag.ItemIsDropEnabled)
                self.addTopLevelItem(item)
                if keep is not None and entry.key == keep.key:
                    self.setCurrentItem(item)
                    self.scrollToItem(item)

    def filter_rows(self, text):
        query = text.strip().casefold()
        for index in range(self.topLevelItemCount()):
            item = self.topLevelItem(index)
            hidden = bool(query) and not any(query in item.text(column).casefold() for column in range(1, 5))
            item.setHidden(hidden)
            if hidden and item.isSelected():
                item.setSelected(False)

    def startDrag(self, supported_actions):
        if (
            supported_actions & Qt.DropAction.MoveAction
            and self.dragEnabled()
            and (mime := self.mimeData(self.selectedItems())) is not None
        ):
            drag = QDrag(self)
            drag.setMimeData(mime)
            drag.exec(Qt.DropAction.MoveAction)

    def dropEvent(self, event):
        if event.source() is not self or not self.acceptDrops() or not self.dragEnabled():
            event.ignore()
            return
        point = event.position().toPoint()
        item = self.itemAt(point)
        if item is None:
            insertion = self.topLevelItemCount()
        else:
            insertion = self.indexOfTopLevelItem(item) + int(point.y() >= self.visualItemRect(item).center().y())
        self.move_requested.emit(insertion)
        event.setDropAction(Qt.DropAction.MoveAction)
        event.accept()


class BookmarkMenu(QMenu):
    def __init__(self, parent, view):
        super().__init__(parent)
        self.view = view
        self.checks = []

    def watch(self, action, check):
        self.checks.append((action, check))
        action.setEnabled(check())

    def _refresh(self):
        for action, check in self.checks:
            action.setEnabled(check())

    def show_at(self, position):
        self.view.availability_changed.connect(self._refresh)
        try:
            self.exec(position)
        finally:
            self.view.availability_changed.disconnect(self._refresh)
            self.deleteLater()
