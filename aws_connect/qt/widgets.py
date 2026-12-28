"""Reusable Qt widgets for the AWS Connect application."""

from PyQt6.QtCore import (
    QEvent,
    QModelIndex,
    QObject,
    QRegularExpression,
    QSortFilterProxyModel,
    Qt,
    QTimer,
)
from PyQt6.QtGui import QFontMetrics
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QToolTip,
    QTreeWidget,
    QVBoxLayout,
    QWidget,
)

from ..constants import KNOWN_TERMINAL_TITLE_ARGS, emojis, strings
from .appearance import action_button, set_button_label
from .terminal_availability import TerminalAvailabilityController


class _MultiRoleFilterProxy(QSortFilterProxyModel):
    """QSortFilterProxyModel that also matches against extra item data roles."""

    def __init__(self, extra_roles=None, parent=None):
        super().__init__(parent)
        self._extra_roles = extra_roles or []

    def filterAcceptsRow(self, source_row, source_parent):
        pattern = self.filterRegularExpression()
        if not pattern.pattern():
            return True
        idx = self.sourceModel().index(source_row, 0, source_parent)
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        if (idx.flags() & flags) != flags:
            return False
        if super().filterAcceptsRow(source_row, source_parent):
            return True
        for role in self._extra_roles:
            data = idx.data(role)
            if data and pattern.match(str(data)).hasMatch():
                return True
        return False


class FilterComboBox(QComboBox):
    """QComboBox that shows a search/filter field at the top of its dropdown popup.

    The combo itself stays non-editable so it looks identical to a plain QComboBox.
    The filter input only appears inside the popup when it is open.
    """

    def __init__(self, parent=None, extra_search_roles=None):
        super().__init__(parent)
        self.setEditable(False)
        self._extra_search_roles = extra_search_roles or []

    def showPopup(self):
        combo = self
        popup = QFrame(self, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        popup.setFrameShape(QFrame.Shape.StyledPanel)
        popup.setFrameShadow(QFrame.Shadow.Raised)

        layout = QVBoxLayout(popup)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(2)

        filter_edit = QLineEdit()
        filter_edit.setPlaceholderText("🔍︎ Type to filter…")
        filter_edit.setClearButtonEnabled(True)
        layout.addWidget(filter_edit)

        proxy = _MultiRoleFilterProxy(extra_roles=self._extra_search_roles, parent=popup)
        proxy.setSourceModel(self.model())
        proxy.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        proxy.setFilterRole(Qt.ItemDataRole.DisplayRole)

        list_view = QListView()
        list_view.setModel(proxy)
        list_view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        current_source_idx = self.model().index(self.currentIndex(), 0)
        current_proxy_idx = proxy.mapFromSource(current_source_idx)
        list_view.setCurrentIndex(current_proxy_idx)
        list_view.scrollTo(current_proxy_idx)
        layout.addWidget(list_view)

        pos = self.mapToGlobal(self.rect().bottomLeft())
        popup.move(pos)
        popup.resize(max(self.width(), 220), 280)

        def is_selectable(index):
            flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
            return index.isValid() and (index.flags() & flags) == flags

        def first_selectable_index():
            for row in range(proxy.rowCount()):
                index = proxy.index(row, 0)
                if is_selectable(index):
                    return index
            return QModelIndex()

        def commit(proxy_index):
            if not is_selectable(proxy_index):
                return
            source_index = proxy.mapToSource(proxy_index)
            combo.setCurrentIndex(source_index.row())
            popup.close()

        def on_filter_changed(text):
            """Update the regex filter and highlight the first selectable match."""
            proxy.setFilterRegularExpression(
                QRegularExpression(
                    QRegularExpression.escape(text),
                    QRegularExpression.PatternOption.CaseInsensitiveOption,
                )
            )
            list_view.setCurrentIndex(first_selectable_index())

        def on_filter_return():
            """Commit the highlighted item (or first selectable match) on Enter."""
            idx = list_view.currentIndex()
            if not is_selectable(idx):
                idx = first_selectable_index()
            commit(idx)

        def on_filter_key(event):
            """Forward Up/Down/PgUp/PgDn arrow keys from filter_edit to the list."""
            key = event.key()
            if key in (Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_PageUp, Qt.Key.Key_PageDown):
                cur = list_view.currentIndex()
                if not is_selectable(cur):
                    list_view.setCurrentIndex(first_selectable_index())
                else:
                    list_view.keyPressEvent(event)
                return True
            return False

        # Install a viewport event filter so mouse press/release are handled
        # directly without a focus-change consuming the first click.
        class _ViewportFilter(QObject):
            def eventFilter(self, obj, event):  # noqa: N802
                if event.type() == QEvent.Type.MouseButtonPress:
                    idx = list_view.indexAt(event.pos())
                    if is_selectable(idx):
                        list_view.setCurrentIndex(idx)
                    return True
                if event.type() == QEvent.Type.MouseButtonRelease:
                    idx = list_view.indexAt(event.pos())
                    commit(idx)
                    return True
                return False

        _vp_filter = _ViewportFilter(popup)
        list_view.viewport().installEventFilter(_vp_filter)

        # Keep focus in filter_edit when the list view receives a click so the
        # text cursor / keyboard navigation stays available throughout.
        original_filter_key_press = filter_edit.keyPressEvent
        filter_edit.keyPressEvent = lambda e: None if on_filter_key(e) else original_filter_key_press(e)

        # Clear keyboard focus from the combo when the popup hides so it doesn't
        # render with an active/focused border after closing.
        def _popup_hide_event(event):
            QTimer.singleShot(0, combo.clearFocus)
            QFrame.hideEvent(popup, event)

        popup.hideEvent = _popup_hide_event

        filter_edit.textChanged.connect(on_filter_changed)
        filter_edit.returnPressed.connect(on_filter_return)

        popup.show()
        filter_edit.setFocus()


class FilterForwardMixin:
    """Mixin that forwards printable keystrokes to an attached filter field.

    When the widget has keyboard focus and the user types a printable
    character, the keystroke is redirected to the linked ``QLineEdit`` filter
    field (giving it focus) so typing anywhere in a resource list starts
    filtering — mirroring native "type to filter" behaviour.
    """

    _filter_field = None

    def set_filter_field(self, field):
        """Link a QLineEdit that should receive forwarded keystrokes."""
        self._filter_field = field

    def _forward_to_filter(self, event):
        field = self._filter_field
        if field is None or not field.isEnabled():
            return False
        if event.modifiers() & (
            Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.MetaModifier
        ):
            return False
        text = event.text()
        if not text or not text.isprintable() or text.isspace():
            return False
        field.setFocus(Qt.FocusReason.ShortcutFocusReason)
        field.insert(text)
        return True

    def keyPressEvent(self, event):  # noqa: N802 - Qt override
        if self._forward_to_filter(event):
            return
        super().keyPressEvent(event)


class TruncationTooltipListWidget(FilterForwardMixin, QListWidget):
    """QListWidget that shows a tooltip with the full item text when it is truncated."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)

    def mouseMoveEvent(self, event):
        item = self.itemAt(event.pos())
        if item is None:
            QToolTip.hideText()
        else:
            text = item.text()
            fm = QFontMetrics(item.font() if item.font().family() else self.font())
            available = self.viewport().width() - 4
            if text and fm.horizontalAdvance(text) > available:
                QToolTip.showText(event.globalPosition().toPoint(), text, self)
            else:
                QToolTip.hideText()
        super().mouseMoveEvent(event)


class ResourceTreeWidget(FilterForwardMixin, QTreeWidget):
    """QTreeWidget that shows a tooltip with the full cell text when it is truncated."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMouseTracking(True)

    def mouseMoveEvent(self, event):
        item = self.itemAt(event.pos())
        if item is None:
            QToolTip.hideText()
            super().mouseMoveEvent(event)
            return
        col = self.columnAt(event.pos().x())
        if col < 0:
            QToolTip.hideText()
            super().mouseMoveEvent(event)
            return
        text = item.text(col)
        if not text:
            QToolTip.hideText()
            super().mouseMoveEvent(event)
            return
        # Measure the text against the available section width (minus a small cell padding).
        fm = QFontMetrics(item.font(col) if item.font(col).family() else self.font())
        section_width = self.header().sectionSize(col) - 6
        if fm.horizontalAdvance(text) > section_width:
            QToolTip.showText(event.globalPosition().toPoint(), text, self)
        else:
            QToolTip.hideText()
        super().mouseMoveEvent(event)


class TerminalEditDialog(QDialog):
    """Dialog to edit a single terminal configuration."""

    def __init__(self, parent=None, config=None):
        super().__init__(parent)
        self.setWindowTitle("Edit Terminal")
        self.setMinimumWidth(400)

        layout = QFormLayout(self)

        self._name_input = QLineEdit()
        self._name_input.setPlaceholderText("e.g. konsole, gnome-terminal")
        layout.addRow("Name", self._name_input)

        self._exec_flag_input = QLineEdit()
        self._exec_flag_input.setPlaceholderText("e.g. -e, --, -x (flag to pass command)")
        layout.addRow("Exec flag", self._exec_flag_input)

        self._title_args_input = QLineEdit()
        self._title_args_input.setPlaceholderText(strings.TERMINAL_TITLE_ARGS_EXAMPLE)
        self._title_args_input.setToolTip(strings.TERMINAL_TITLE_ARGS_HELP)
        layout.addRow(strings.TERMINAL_TITLE_ARGS, self._title_args_input)

        path_layout = QHBoxLayout()
        self._path_input = QLineEdit()
        self._path_input.setPlaceholderText("Leave empty to find in PATH")
        path_browse = action_button(emojis.BROWSE, strings.BROWSE_PROMPT)
        path_browse.clicked.connect(self._browse_path)
        path_layout.addWidget(self._path_input)
        path_layout.addWidget(path_browse)
        layout.addRow("Path", path_layout)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addRow(buttons)

        if config:
            self._name_input.setText(config.get("name", ""))
            self._exec_flag_input.setText(config.get("exec_flag", ""))
            self._title_args_input.setText(config.get("title_args", ""))
            self._path_input.setText(config.get("path", ""))

    def _browse_path(self):
        filename, _ = QFileDialog.getOpenFileName(self, "Select Terminal Executable", self._path_input.text())
        if filename:
            self._path_input.setText(filename)

    def get_config(self):
        """Return the edited terminal config dict."""
        return {
            "name": self._name_input.text().strip(),
            "exec_flag": self._exec_flag_input.text().strip(),
            "title_args": self._title_args_input.text().strip(),
            "path": self._path_input.text().strip(),
        }


class TerminalListWidget(QWidget):
    """Terminal priority list with drag-and-drop and action controls."""

    def __init__(self, parent=None, configs=None, availability=None):
        super().__init__(parent)
        self._availability = (
            availability if availability is not None else TerminalAvailabilityController(QApplication.instance())
        )
        self._availability.changed.connect(self._update_availability)
        self._availability_connected = True
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self._list = QListWidget()
        self._list.setDragDropMode(QListWidget.DragDropMode.InternalMove)
        self._list.setDefaultDropAction(Qt.DropAction.MoveAction)
        self._list.setSelectionMode(QListWidget.SelectionMode.SingleSelection)
        self._list.setAlternatingRowColors(True)
        self._list.itemDoubleClicked.connect(self._edit_current)
        layout.addWidget(self._list)

        btn_layout = QHBoxLayout()
        add_btn = action_button(emojis.ADD, strings.ADD)
        add_btn.clicked.connect(self._add_terminal)
        self._edit_button = action_button(emojis.EDIT, strings.EDIT)
        self._edit_button.clicked.connect(self._edit_current)
        self._up_button = action_button(emojis.UP, strings.UP)
        self._up_button.clicked.connect(lambda: self._move_current(-1))
        self._down_button = action_button(emojis.DOWN, strings.DOWN)
        self._down_button.clicked.connect(lambda: self._move_current(1))
        self._remove_button = action_button(emojis.DELETE, strings.REMOVE)
        self._remove_button.clicked.connect(self._remove_current)
        btn_layout.addWidget(add_btn)
        btn_layout.addWidget(self._edit_button)
        btn_layout.addWidget(self._up_button)
        btn_layout.addWidget(self._down_button)
        btn_layout.addWidget(self._remove_button)

        self._check_button = QPushButton()
        self._check_button.clicked.connect(self._check_availability)
        btn_layout.addWidget(self._check_button)
        btn_layout.addStretch()
        layout.addLayout(btn_layout)

        self._availability_error = QLabel()
        self._availability_error.setWordWrap(True)
        layout.addWidget(self._availability_error)

        self._list.itemSelectionChanged.connect(self._update_action_buttons)
        model = self._list.model()
        model.rowsInserted.connect(self._update_action_buttons)
        model.rowsRemoved.connect(self._update_action_buttons)
        model.rowsMoved.connect(self._update_action_buttons)
        model.modelReset.connect(self._update_action_buttons)
        self._update_action_buttons()
        self._configs = []
        if configs:
            self.set_configs(configs)
        self._update_availability()

    def _update_action_buttons(self):
        selected_items = self._list.selectedItems()
        has_selection = bool(selected_items)
        row = self._list.row(selected_items[0]) if has_selection else -1
        self._edit_button.setEnabled(has_selection)
        self._remove_button.setEnabled(has_selection)
        self._up_button.setEnabled(row > 0)
        self._down_button.setEnabled(has_selection and row < self._list.count() - 1)
        self._check_button.setEnabled(bool(self._list.count()) and not self._availability.busy)

    def _check_availability(self):
        self._availability.scan(self.get_configs())

    def _update_availability(self):
        for index in range(self._list.count()):
            self._render_item(self._list.item(index))
        label = strings.CHECKING_AVAILABILITY if self._availability.busy else strings.CHECK_AVAILABILITY
        set_button_label(
            self._check_button,
            emojis.REFRESH,
            strings.CHECK,
            tooltip=f"{label}\n{strings.AVAILABILITY_TOOLTIP}",
            accessible_name=strings.CHECK_AVAILABILITY,
        )
        self._availability_error.setText(self._availability.error)
        self._availability_error.setVisible(bool(self._availability.error))
        self._update_action_buttons()

    def disconnect_availability(self):
        if self._availability_connected:
            self._availability.changed.disconnect(self._update_availability)
            self._availability_connected = False

    def set_configs(self, configs):
        """Populate the list from a list of terminal config dicts."""
        self._configs = []
        for config in configs:
            entry = dict(config)
            entry.setdefault("title_args", KNOWN_TERMINAL_TITLE_ARGS.get(entry["name"], ""))
            self._configs.append(entry)
        self._rebuild_list()

    def get_configs(self):
        """Return the current terminal configs in priority order."""
        configs = []
        for i in range(self._list.count()):
            item = self._list.item(i)
            configs.append(item.data(Qt.ItemDataRole.UserRole))
        return configs

    def _rebuild_list(self):
        self._list.clear()
        for cfg in self._configs:
            self._add_item(cfg)

    def _format_label(self, cfg):
        parts = [cfg["name"]]
        if cfg.get("exec_flag"):
            parts.append(f'[{cfg["exec_flag"]}]')
        if cfg.get("path"):
            parts.append(f'({cfg["path"]})')
        if self._availability.result(cfg)[0] == "found":
            parts.append(emojis.STATUS_OK)
        return "  ".join(parts)

    def _render_item(self, item):
        cfg = item.data(Qt.ItemDataRole.UserRole)
        item.setText(self._format_label(cfg))
        state, detail = self._availability.result(cfg)
        tooltips = {
            "unchecked": strings.AVAILABILITY_UNCHECKED,
            "checking": strings.CHECKING_AVAILABILITY,
            "found": strings.AVAILABILITY_FOUND.format(path=detail),
            "missing": strings.AVAILABILITY_MISSING,
            "failed": strings.AVAILABILITY_FAILED.format(error=detail),
        }
        item.setToolTip(tooltips[state])

    def _add_item(self, cfg):
        item = QListWidgetItem(self._format_label(cfg))
        item.setData(Qt.ItemDataRole.UserRole, cfg)
        self._render_item(item)
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsDragEnabled | Qt.ItemFlag.ItemIsEnabled)
        self._list.addItem(item)

    def _add_terminal(self):
        dlg = TerminalEditDialog(self)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            cfg = dlg.get_config()
            if cfg["name"]:
                self._add_item(cfg)

    def _edit_current(self):
        item = self._list.currentItem()
        if not item:
            return
        cfg = item.data(Qt.ItemDataRole.UserRole)
        dlg = TerminalEditDialog(self, cfg)
        if dlg.exec() == QDialog.DialogCode.Accepted:
            new_cfg = dlg.get_config()
            if new_cfg["name"]:
                item.setData(Qt.ItemDataRole.UserRole, new_cfg)
                self._render_item(item)

    def _move_current(self, offset):
        selected_items = self._list.selectedItems()
        if not selected_items:
            return
        item = selected_items[0]
        row = self._list.row(item)
        target = row + offset
        if 0 <= target < self._list.count():
            self._list.takeItem(row)
            self._list.insertItem(target, item)
            self._list.setCurrentItem(item)

    def _remove_current(self):
        row = self._list.currentRow()
        if row >= 0:
            self._list.takeItem(row)
