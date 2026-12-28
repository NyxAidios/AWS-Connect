"""S3 file-explorer widget: bucket/prefix navigation, transfers, sync, drag-drop.

The widget is driven by the main window, which provides AWS session details,
background-worker plumbing, and settings. Transfers run via
:class:`aws_connect.aws.s3_transfer.S3TransferWorker` with a non-modal progress
dialog. Drag-out (download by dragging to the OS file manager) is supported on
all platforms: the dragged selection is downloaded to a temporary directory when
the drag starts and exposed as real ``file://`` URIs. Qt maps those local-file
URLs to the native drop format on each platform (``CF_HDROP`` on Windows,
``NSFilenamesPboardType`` on macOS, ``text/uri-list`` on Linux); the
``CFSTR_FILEDESCRIPTOR`` promise protocol is only needed for virtual files and
is therefore not required. The drag offers a single Move action so the file
manager relocates the staged files out of the temp directory (rather than
prompting for Copy/Move/Link); a cancelled drag reclaims its temp directory
immediately, and any directory left behind by an interrupted or copy-style drop
is swept by :func:`_cleanup_stale_drag_temp_dirs` at startup and before each new
drag.
"""

import os
import shutil
import tempfile
from collections.abc import Iterable, Iterator
from functools import partial

from PyQt6.QtCore import QMimeData, Qt, QUrl, pyqtSignal
from PyQt6.QtGui import QDrag
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QMessageBox,
    QProgressBar,
    QRadioButton,
    QToolButton,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..aws.s3 import S3Client, friendly_s3_error
from ..aws.s3_listing import resolve_s3_location, s3_row
from ..aws.s3_transfer import S3TransferWorker
from ..bookmarks import Bookmark, bookmark_for_row, row_identity
from ..constants import DEFAULT_SETTINGS, emojis, strings
from .appearance import action_button, format_tree_count, menu_label, set_button_label
from .bookmark_tree import add_search_bookmark_button
from .s3_navigation import S3AddressBar
from .s3_transfer import run_transfer
from .widgets import ResourceTreeWidget

# Prefix for the temp directories that drag-out downloads materialize into.
_DRAG_TEMP_PREFIX = "aws-connect-s3-"


def _cleanup_stale_drag_temp_dirs():
    """Remove leftover drag-out temp directories from earlier drags/sessions.

    Drag-out downloads materialize into ``aws-connect-s3-*`` temp directories so
    the OS file manager can copy from real files. The file manager copies
    asynchronously and may still be reading after ``QDrag.exec()`` returns, so a
    dir cannot be safely deleted right after its own drag. They are instead
    swept here — at widget startup and before each new drag — by which point any
    prior drop has long since finished. The app is single-instance, so any
    matching dir found is guaranteed stale.
    """
    root = tempfile.gettempdir()
    try:
        names = os.listdir(root)
    except OSError:
        return
    for name in names:
        if not name.startswith(_DRAG_TEMP_PREFIX):
            continue
        path = os.path.join(root, name)
        if os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)


def human_size(num):
    """Return a compact human-readable byte size."""
    try:
        num = float(num)
    except (TypeError, ValueError):
        return ""
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if abs(num) < 1024.0:
            if unit == "B":
                return f"{int(num)} {unit}"
            return f"{num:.1f} {unit}"
        num /= 1024.0
    return f"{num:.1f} EB"


def _fmt_dt(dt):
    if dt is None:
        return ""
    try:
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except (AttributeError, ValueError):
        return str(dt)


class _S3TreeItem(QTreeWidgetItem):
    """Tree item with optional folder/file grouping and column-aware sorting."""

    def _sort_key(self, column):
        data = self.data(0, Qt.ItemDataRole.UserRole) or {}
        if column == 1:  # Size
            try:
                return float(data.get("size", 0) or 0)
            except (TypeError, ValueError):
                return 0.0
        if column == 2:  # Last Modified
            dt = data.get("last_modified") or data.get("creation_date")
            try:
                return dt.timestamp() if dt is not None else 0.0
            except (AttributeError, OSError, ValueError):
                return 0.0
        if column == 3:  # Storage Class
            return self.text(3).lower()
        return str(data.get("name", "")).lower()  # Name

    def __lt__(self, other):
        tree = self.treeWidget()
        column = tree.sortColumn() if tree is not None else 0
        if isinstance(other, _S3TreeItem):
            if isinstance(tree, S3ExplorerTree) and tree._item_order != "mixed":
                kind = (self.data(0, Qt.ItemDataRole.UserRole) or {}).get("type")
                other_kind = (other.data(0, Qt.ItemDataRole.UserRole) or {}).get("type")
                if {kind, other_kind} == {"folder", "file"}:
                    first_kind = "folder" if tree._item_order == "folders_first" else "file"
                    # Qt reverses comparisons for descending sorts, not the grouping preference.
                    if tree.header().sortIndicatorOrder() == Qt.SortOrder.DescendingOrder:
                        return kind != first_kind
                    return kind == first_kind
            return self._sort_key(column) < other._sort_key(column)
        return super().__lt__(other)


# ---------------------------------------------------------------------------
# Tree widget with drag-in (upload) and drag-out (download) support.
# ---------------------------------------------------------------------------
class S3ExplorerTree(ResourceTreeWidget):
    """Tree that accepts local-file drops and supports dragging objects out."""

    localFilesDropped = pyqtSignal(list)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setAcceptDrops(True)
        self.setDragEnabled(True)
        self.setDropIndicatorShown(True)
        self._drag_out_handler = None
        self._backspace_handler = None
        self._delete_handler = None
        self._copy_handler = None
        self._item_order = DEFAULT_SETTINGS["s3"]["item_order"]

    # -- key handling ------------------------------------------------------
    def keyPressEvent(self, event):  # noqa: N802 - Qt override
        if (
            event.key() in (Qt.Key.Key_Backspace, Qt.Key.Key_Back)
            and not event.modifiers()
            and self._backspace_handler is not None
        ):
            self._backspace_handler()
            return
        if event.key() == Qt.Key.Key_Delete and not event.modifiers() and self._delete_handler is not None:
            self._delete_handler()
            return
        if (
            event.key() == Qt.Key.Key_C
            and event.modifiers() == Qt.KeyboardModifier.ControlModifier
            and self._copy_handler is not None
        ):
            self._copy_handler()
            return
        super().keyPressEvent(event)

    # -- drag-in (upload) --------------------------------------------------
    def dragEnterEvent(self, event):
        if event.source() is self:
            # Our own drag-out staged files dropped back onto us — not an upload.
            event.ignore()
            return
        if event.mimeData().hasUrls() and any(u.isLocalFile() for u in event.mimeData().urls()):
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event):
        if event.source() is self:
            event.ignore()
            return
        if event.mimeData().hasUrls() and any(u.isLocalFile() for u in event.mimeData().urls()):
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event):
        if event.source() is self:
            event.ignore()
            return
        urls = event.mimeData().urls() if event.mimeData().hasUrls() else []
        paths = [u.toLocalFile() for u in urls if u.isLocalFile()]
        if paths:
            event.acceptProposedAction()
            self.localFilesDropped.emit(paths)
        else:
            super().dropEvent(event)

    # -- drag-out (download) ----------------------------------------------
    def startDrag(self, supported_actions):
        # The selection is downloaded to a temp dir before the drag starts, so
        # setUrls() exposes real files. Qt maps those to the native drop format
        # on every platform (CF_HDROP on Windows, NSFilenamesPboardType on
        # macOS, text/uri-list on Linux); the CFSTR_FILEDESCRIPTOR promise
        # protocol is only needed for virtual files and is not required here.
        if self._drag_out_handler is None:
            return
        urls = self._drag_out_handler()
        if not urls:
            return
        # The staged files live directly under a single temp dir; recover it so
        # we can reclaim it immediately if the drag is cancelled.
        temp_dir = os.path.dirname(urls[0].toLocalFile())
        mime = QMimeData()
        mime.setUrls(urls)
        drag = QDrag(self)
        drag.setMimeData(mime)
        # Offer a single Move action only. Multiple actions make some file
        # managers (e.g. KDE/Dolphin) pop up a Copy/Move/Link chooser; a lone
        # action is performed silently. Move also tells the file manager to
        # relocate the staged files out of our temp dir, so large downloads do
        # not linger; any now-empty dir is reclaimed by the deferred sweep.
        result = drag.exec(Qt.DropAction.MoveAction)
        # On cancel/reject the file manager took nothing, so the temp dir is
        # safe to delete right away rather than waiting for the next sweep.
        if result != Qt.DropAction.MoveAction:
            shutil.rmtree(temp_dir, ignore_errors=True)


# ---------------------------------------------------------------------------
# Transfer progress dialog.
# ---------------------------------------------------------------------------
class TransferProgressDialog(QDialog):
    """Progress dialog with a byte progress bar, current-file label and Cancel."""

    cancelled = pyqtSignal()

    def __init__(self, title, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(False)
        self.setMinimumWidth(420)
        layout = QVBoxLayout(self)

        self._file_label = QLabel("Preparing…")
        self._file_label.setWordWrap(True)
        layout.addWidget(self._file_label)

        self._bar = QProgressBar()
        self._bar.setRange(0, 0)  # indeterminate until we know the total
        layout.addWidget(self._bar)

        self._stats_label = QLabel("")
        layout.addWidget(self._stats_label)

        button_row = QHBoxLayout()
        button_row.addStretch()
        self._cancel_button = action_button(emojis.CANCEL, strings.CANCEL)
        self._cancel_button.clicked.connect(self._on_cancel)
        button_row.addWidget(self._cancel_button)
        layout.addLayout(button_row)

    def _on_cancel(self):
        self._cancel_button.setEnabled(False)
        self._file_label.setText("Cancelling…")
        self.cancelled.emit()

    def update_progress(self, done, total, name):
        if total > 0:
            self._bar.setRange(0, 100)
            self._bar.setValue(int(done * 100 / total))
            self._stats_label.setText(f"{human_size(done)} / {human_size(total)}")
        else:
            self._bar.setRange(0, 0)
        if name:
            self._file_label.setText(name)

    def set_current(self, name):
        if name:
            self._file_label.setText(name)

    def closeEvent(self, event):
        # Closing the window behaves like Cancel.
        if self._cancel_button.isEnabled():
            self._on_cancel()
        event.ignore()


# ---------------------------------------------------------------------------
# Sync dialog.
# ---------------------------------------------------------------------------
class SyncDialog(QDialog):
    """Collect parameters for a local <-> remote directory sync."""

    def __init__(self, bucket, prefix, default_local="", parent=None, *, context=None):
        super().__init__(parent)
        self.setWindowTitle(f"{emojis.SYNC} Sync directory")
        self.setModal(True)
        self.setMinimumWidth(480)
        layout = QVBoxLayout(self)
        form = QFormLayout()

        location = f"s3://{bucket}/{prefix}"
        if context is not None:
            location += f"\n{context[0]} / {context[1]}"
        self._remote_label = QLabel(location)
        self._remote_label.setTextFormat(Qt.TextFormat.PlainText)
        self._remote_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        form.addRow("Remote", self._remote_label)

        local_row = QHBoxLayout()
        self._local_input = QLineEdit(default_local)
        self._local_input.setPlaceholderText("Local directory")
        browse = action_button(emojis.BROWSE, strings.BROWSE)
        browse.clicked.connect(self._browse)
        local_row.addWidget(self._local_input)
        local_row.addWidget(browse)
        form.addRow("Local", local_row)

        self._down_radio = QRadioButton("Remote → Local (download)")
        self._up_radio = QRadioButton("Local → Remote (upload)")
        self._down_radio.setChecked(True)
        form.addRow("Direction", self._down_radio)
        form.addRow("", self._up_radio)

        self._delete_check = QCheckBox("Delete files at destination not present at source")
        form.addRow("Extraneous", self._delete_check)

        layout.addLayout(form)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        set_button_label(buttons.button(QDialogButtonBox.StandardButton.Ok), emojis.SYNC, strings.SYNC)
        set_button_label(buttons.button(QDialogButtonBox.StandardButton.Cancel), emojis.CANCEL, strings.CANCEL)
        buttons.accepted.connect(self._accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _browse(self):
        directory = QFileDialog.getExistingDirectory(self, "Select local directory", self._local_input.text())
        if directory:
            self._local_input.setText(directory)

    def _accept(self):
        if not self._local_input.text().strip():
            QMessageBox.warning(self, "Sync", "Please choose a local directory.")
            return
        self.accept()

    def values(self):
        return {
            "local_dir": self._local_input.text().strip(),
            "direction": "down" if self._down_radio.isChecked() else "up",
            "delete_extraneous": self._delete_check.isChecked(),
        }


# ---------------------------------------------------------------------------
# Main explorer widget.
# ---------------------------------------------------------------------------
class S3ExplorerWidget(QWidget):
    """File-explorer over S3 buckets and prefixes for the current account/region."""

    _COLUMN_LABELS = ["Name", "Size", "Last Modified", "Storage Class"]

    def __init__(self, app, parent=None):
        super().__init__(parent)
        self._app = app
        self._s3 = None
        self._profile = None
        self._region = None
        self._rendered_location = None
        self._aws_bin = None
        self._bucket = None  # None => bucket-list root
        self._prefix = ""  # current prefix within the bucket
        self._workers = []  # keep transfer worker refs alive
        self._loaded = False
        self._listing_in_progress = None
        self._list_request_id = 0

        # Sweep any drag-out temp dirs left over from a prior session/crash.
        _cleanup_stale_drag_temp_dirs()

        self._build_ui()
        # Restore persisted column widths/order/visibility/sort (reuses the
        # main window's header-state machinery, keyed by the "s3" resource).
        self._app._sync_s3_columns()
        self.apply_settings()

    # -- UI construction ----------------------------------------------------
    def _build_ui(self):
        layout = QVBoxLayout(self)

        nav_row = QHBoxLayout()
        self._up_button = QToolButton()
        set_button_label(self._up_button, emojis.UP_DIR, strings.UP_ONE_LEVEL, tooltip=strings.UP_ONE_LEVEL)
        self._up_button.clicked.connect(self.navigate_up)
        nav_row.addWidget(self._up_button)

        self._address_bar = S3AddressBar(self)
        self._address_bar.navigationRequested.connect(self.navigate_to)
        self._address_bar.invalidAddress.connect(lambda message: self._app._set_status_message(message))
        self._address_bar.editingFinished.connect(lambda: self._tree.setFocus())
        nav_row.addWidget(self._address_bar, 1)
        layout.addLayout(nav_row)

        search_row = QHBoxLayout()
        self._search_entry = QLineEdit()
        self._app._configure_search_field(self._search_entry, "🔍︎ Type to filter…")
        self._search_entry.textChanged.connect(self._apply_filter)
        search_row.addWidget(self._search_entry)
        add_search_bookmark_button(search_row, self._search_entry, self._save_search_bookmark)
        self._count_label = QLabel("0 buckets")
        self._count_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        search_row.addWidget(self._count_label)
        layout.addLayout(search_row)

        self._tree = S3ExplorerTree()
        self._tree.setHeaderLabels(self._COLUMN_LABELS)
        self._tree.setRootIsDecorated(False)
        self._tree.setSortingEnabled(True)
        self._tree.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        # Register the tree with the main window's shared header-state machinery
        # so column width/order/visibility/sort are persisted like the other tabs.
        self._app._resource_trees["s3"] = self._tree
        self._app._resource_base_columns["s3"] = list(self._COLUMN_LABELS)
        self._app._resource_tag_columns.setdefault("s3", [])
        header = self._tree.header()
        header.setSectionsMovable(True)
        header.setSectionsClickable(True)
        header.setSortIndicatorShown(True)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(False)
        header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header.customContextMenuRequested.connect(lambda pos: self._app._show_column_menu("s3", pos))
        header.sectionMoved.connect(lambda *_: self._app._schedule_header_state_save("s3"))
        header.sectionResized.connect(lambda *_: self._app._schedule_header_state_save("s3"))
        header.sortIndicatorChanged.connect(lambda *_: self._app._schedule_header_state_save("s3"))
        self._tree.itemDoubleClicked.connect(self._on_item_activated)
        self._tree.itemSelectionChanged.connect(self._update_buttons)
        self._tree.itemSelectionChanged.connect(self._update_count)
        self._tree.localFilesDropped.connect(self._on_files_dropped)
        self._tree._drag_out_handler = self._build_drag_urls
        self._tree.set_filter_field(self._search_entry)
        self._tree._backspace_handler = self.navigate_up
        self._tree._delete_handler = self.delete_selected
        self._tree._copy_handler = self._copy_s3_url_selected
        self._tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._tree.customContextMenuRequested.connect(self._show_tree_context_menu)
        layout.addWidget(self._tree)

        button_row = QHBoxLayout()
        self._download_button = action_button(emojis.DOWNLOAD, strings.DOWNLOAD)
        self._download_button.clicked.connect(self.download_selected)
        button_row.addWidget(self._download_button)

        self._upload_button = action_button(emojis.UPLOAD, strings.UPLOAD)
        self._upload_button.clicked.connect(self._show_upload_menu)
        button_row.addWidget(self._upload_button)

        self._new_folder_button = action_button(emojis.NEW_FOLDER, strings.NEW_FOLDER)
        self._new_folder_button.clicked.connect(self.create_folder)
        button_row.addWidget(self._new_folder_button)

        self._delete_button = action_button(emojis.DELETE, strings.DELETE)
        self._delete_button.clicked.connect(self.delete_selected)
        button_row.addWidget(self._delete_button)

        self._sync_button = action_button(emojis.SYNC, strings.SYNC)
        self._sync_button.clicked.connect(self._on_sync_clicked)
        button_row.addWidget(self._sync_button)

        self.bookmark_button = action_button(emojis.BOOKMARK, strings.BOOKMARK)
        self.bookmark_button.setEnabled(False)
        self.bookmark_button.clicked.connect(lambda: self._app._bookmark_selected_resources("s3"))
        button_row.addWidget(self.bookmark_button)

        button_row.addStretch()
        layout.addLayout(button_row)

        self._update_buttons()

    @property
    def search_placeholder_widget(self):
        return self._tree

    @property
    def search_field(self):
        """The "Type to filter…" line edit (for window-level key forwarding)."""
        return self._search_entry

    def _save_search_bookmark(self, text: str) -> None:
        if self._bucket is not None and (self._profile, self._region) != self._app.get_profile_region():
            self._app._show_non_modal_message(strings.BOOKMARKS, strings.BOOKMARK_SEARCH_S3_CONTEXT)
            return
        self._app._save_search_bookmark("s3", text, s3_address=self._address_bar.address)

    def apply_settings(self):
        """Apply display preferences without reloading or replacing listing rows."""
        item_order = self._app.settings.get("s3", {}).get(
            "item_order",
            DEFAULT_SETTINGS["s3"]["item_order"],
        )
        if item_order == self._tree._item_order:
            return
        self._tree._item_order = item_order
        self._tree.sortItems(self._tree.sortColumn(), self._tree.header().sortIndicatorOrder())

    # -- session handling ---------------------------------------------------
    def make_client(self, profile, region):
        return S3Client(profile, region, aws_bin=self._app.settings.get("aws", {}).get("cli_path") or None)

    def set_session(self, profile: str, region: str, *, defer_client: bool = False) -> None:
        """Point the explorer at a new account/region and reset to bucket root."""
        aws_bin = self._app.settings.get("aws", {}).get("cli_path") or None
        if (profile, region, aws_bin) != (self._profile, self._region, self._aws_bin):
            self._profile, self._region, self._aws_bin = profile, region, aws_bin
            self._s3 = None
            self._bucket = None
            self._prefix = ""
            self._loaded = False
            self._list_request_id += 1
            self._listing_in_progress = None
            self._address_bar.set_location(None, "")
            self._app._update_resource_bookmark_button("s3")
        if not defer_client and self._s3 is None:
            try:
                self._s3 = self.make_client(profile, region)
            except Exception:  # noqa: BLE001 — session creation rarely fails
                self._s3 = None

    def discard_listing(self):
        """Clear old rows and invalidate their in-flight listing on bookmark navigation."""
        self._profile = self._region = None
        self._s3 = None
        self._bucket = None
        self._prefix = ""
        self._loaded = False
        self._list_request_id += 1
        self._listing_in_progress = None
        self._address_bar.set_location(None, "")
        self._tree.clear()
        self._apply_filter()
        self._update_buttons()

    def ensure_loaded(self):
        """Load the current location if its listing isn't already displayed."""
        if self._loaded:
            return
        self.reload(force=False)

    # -- navigation ---------------------------------------------------------
    def navigate_up(self):
        if self._bucket is None:
            return
        if not self._prefix:
            self.navigate_to(None, "")
        else:
            trimmed = self._prefix.removesuffix("/")
            prefix = trimmed.rsplit("/", 1)[0] + "/" if "/" in trimmed else ""
            self.navigate_to(self._bucket, prefix)

    def navigate_to(self, bucket, prefix):
        self._clear_filter()
        self.set_listing_location(bucket, prefix)
        self.reload(force=False)

    def set_listing_location(self, bucket: str | None, prefix: str) -> None:
        """Change the breadcrumb and discard stale rows before a listing loads."""
        changed = (bucket, prefix) != (self._bucket, self._prefix)
        self._bucket = bucket
        self._prefix = prefix
        self._address_bar.set_location(bucket, prefix)
        if changed:
            self._loaded = False
            self._list_request_id += 1
            self._listing_in_progress = None
            self._tree.clear()
            self._apply_filter()
            self._update_buttons()

    def show_bookmark(self, target):
        self._profile, self._region = target.context
        self._aws_bin = self._app.settings.get("aws", {}).get("cli_path") or None
        self._s3 = target.s3_client
        self._bucket, self._prefix = target.bucket, target.prefix
        self._loaded = True
        self._list_request_id += 1
        self._listing_in_progress = None
        self._address_bar.set_location(self._bucket, self._prefix)
        scope = self._app._resource_cache_key(*target.context)
        self._app._resource_cache.setdefault("s3", {}).setdefault(scope, {})[
            (self._bucket, self._prefix)
        ] = target.s3_listing
        if self._bucket is None:
            self._on_buckets_loaded(target.s3_listing)
        else:
            self._on_prefix_loaded(target.s3_listing, self._bucket, self._prefix)
        kind = target.bookmark.kind
        for index in range(self._tree.topLevelItemCount()):
            item = self._tree.topLevelItem(index)
            row = item.data(0, Qt.ItemDataRole.UserRole)
            if row_identity("s3", kind, row) == row_identity("s3", kind, target.row):
                if item.isHidden():
                    self._clear_filter()
                self._tree.setCurrentItem(item)
                self._tree.scrollToItem(item)
                self._tree.setFocus()
                return
        raise RuntimeError(strings.BOOKMARK_NOT_FOUND)

    def _on_item_activated(self, item, _column):
        data = item.data(0, Qt.ItemDataRole.UserRole) or {}
        kind = data.get("type")
        if kind == "bucket":
            self.navigate_to(data.get("name"), "")
        elif kind == "folder":
            self.navigate_to(self._bucket, data.get("prefix"))

    # -- listing ------------------------------------------------------------
    def _operation_client(self, *, target=None):
        context = target.context if target is not None else (self._profile, self._region)
        aws_bin = self._aws_bin
        client = {"value": target.s3_client if target is not None else self._s3}

        def rebuild():
            client["value"] = S3Client(*context, aws_bin=aws_bin)
            if (self._profile, self._region) == context:
                self._s3 = client["value"]

        return client, rebuild

    def reload(self, force=True, *, load_context=None):
        if self._s3 is None:
            bucket, prefix = self._bucket, self._prefix
            self.set_session(*self._app.get_profile_region())
            self._bucket, self._prefix = bucket, prefix
        self._address_bar.set_location(self._bucket, self._prefix)
        if self._s3 is None:
            return
        bucket = self._bucket
        prefix = self._prefix
        context = (self._profile, self._region)
        clear_context = load_context or self._app._load_error_context_for(context)
        notify_error = self._app._load_error_notifier("s3", load_context) if load_context is not None else None
        key = (*context, bucket, prefix)
        if self._listing_in_progress == key:
            return
        cache_key = self._app._resource_cache_key(*context)
        cache = self._app._resource_cache.setdefault("s3", {})
        if force:
            cache.pop(cache_key, None)
        cached = cache.get(cache_key, {})
        if (bucket, prefix) in cached:
            self._loaded = True
            if bucket is None:
                self._on_buckets_loaded(cached[(bucket, prefix)])
            else:
                self._on_prefix_loaded(cached[(bucket, prefix)], bucket, prefix)
            return
        self._listing_in_progress = key
        self._list_request_id += 1
        request_id = self._list_request_id
        self._app._set_tab_loading("s3", True)
        client, rebuild = self._operation_client()

        def completed(result):
            if context != (self._profile, self._region) or request_id != self._list_request_id:
                return
            self._listing_in_progress = None
            self._loaded = True
            cache.setdefault(cache_key, {})[(bucket, prefix)] = result
            if bucket is None:
                self._on_buckets_loaded(result)
            else:
                self._on_prefix_loaded(result, bucket, prefix)
            self._app._clear_load_error("s3", clear_context)

        def failed(error):
            if request_id == self._list_request_id:
                self._listing_in_progress = None
                self._loaded = False
                self._on_list_error(error, notify_error=notify_error)

        def listing():
            if bucket is None:
                return client["value"].list_buckets_in_region(context[1])
            if prefix and not prefix.endswith("/"):
                return resolve_s3_location(client["value"], bucket, prefix)
            return client["value"].list_prefix(bucket, prefix)

        self._app._start_worker(
            listing,
            completed,
            strings.S3,
            "Error loading S3 resources",
            on_error=failed,
            silent=True,
            before_retry=rebuild,
        )

    def _on_list_error(self, error, *, notify_error=None):
        self._app._set_tab_loading("s3", False)
        notify = notify_error if notify_error is not None else self._app._show_non_modal_message
        notify(
            "S3 Error",
            friendly_s3_error(error),
            icon=QMessageBox.Icon.Critical,
            detailed_text=str(error),
        )

    def _on_buckets_loaded(self, buckets):
        self._app._set_tab_loading("s3", False)
        if self._bucket is not None:
            return
        self._rendered_location = (self._profile, self._region, None, "")
        self._tree.clear()
        for bucket in sorted(buckets, key=lambda b: b.get("Name", "")):
            name = bucket.get("Name", "")
            item = _S3TreeItem([f"{emojis.S3} {name}", "", _fmt_dt(bucket.get("CreationDate")), ""])
            item.setData(0, Qt.ItemDataRole.UserRole, s3_row("bucket", bucket))
            self._tree.addTopLevelItem(item)
        self._apply_filter()
        self._update_buttons()
        self._app._try_unlock_toolbar()

    def _on_prefix_loaded(self, result, bucket, prefix):
        self._app._set_tab_loading("s3", False)
        if self._bucket != bucket or self._prefix != prefix:
            return
        selected_key = None
        if isinstance(result, dict):
            self._prefix = result["prefix"]
            self._address_bar.set_location(bucket, self._prefix)
            selected_key = result.get("selected_key")
            result = result["items"]
        self._rendered_location = (self._profile, self._region, bucket, self._prefix)
        folders, files = result
        self._tree.clear()
        for folder in sorted(folders, key=lambda f: f.get("Name", "")):
            item = _S3TreeItem([f"{emojis.FOLDER} {folder['Name']}", "", "", ""])
            item.setData(0, Qt.ItemDataRole.UserRole, s3_row("folder", folder))
            self._tree.addTopLevelItem(item)
        for f in sorted(files, key=lambda f: f.get("Name", "")):
            item = _S3TreeItem(
                [
                    f"{emojis.FILE} {f['Name']}",
                    human_size(f.get("Size", 0)),
                    _fmt_dt(f.get("LastModified")),
                    f.get("StorageClass", ""),
                ]
            )
            item.setData(0, Qt.ItemDataRole.UserRole, s3_row("file", f))
            self._tree.addTopLevelItem(item)
            if f["Key"] == selected_key:
                self._tree.setCurrentItem(item)
                self._tree.scrollToItem(item)
        self._apply_filter()
        self._update_buttons()
        self._app._try_unlock_toolbar()

    def _go_root(self):
        self.navigate_to(None, "")

    # -- selection helpers --------------------------------------------------
    def _selected_data(self):
        return [it.data(0, Qt.ItemDataRole.UserRole) or {} for it in self._tree.selectedItems()]

    def selected_bookmarks(self) -> Iterator[Bookmark]:
        return self._bookmarks_for_items(self._tree.selectedItems())

    def _bookmarks_for_items(self, items: Iterable[QTreeWidgetItem]) -> Iterator[Bookmark]:
        profile, region = self._profile, self._region
        if (
            not profile
            or not region
            or self._rendered_location != (profile, region, self._bucket, self._prefix)
            or self._app.get_profile_region() != (profile, region)
        ):
            return
        context = (profile, region)
        account_id = self._app._bookmark_account_id(context)
        for item in items:
            if item.isHidden() or not item.flags() & Qt.ItemFlag.ItemIsEnabled:
                continue
            row = item.data(0, Qt.ItemDataRole.UserRole)
            if isinstance(row, dict) and (
                bookmark := bookmark_for_row(
                    "s3", row.get("type"), context, row, bucket=self._bucket or "", account_id=account_id
                )
            ):
                yield bookmark

    def _update_buttons(self):
        in_bucket = self._bucket is not None
        selection = self._selected_data()
        has_selection = bool(selection)
        single_bucket = selection[0] if len(selection) == 1 and selection[0].get("type") == "bucket" else None
        self._up_button.setEnabled(in_bucket)
        self._download_button.setEnabled(in_bucket and has_selection)
        self._upload_button.setEnabled(in_bucket)
        self._new_folder_button.setEnabled(in_bucket)
        self._delete_button.setEnabled(in_bucket and has_selection)
        self._sync_button.setEnabled(in_bucket or single_bucket is not None)
        self._app._update_resource_bookmark_button("s3")

    def _on_sync_clicked(self):
        """Sync the current directory, or the selected bucket in the bucket list."""
        if self._bucket is not None:
            self.open_sync_dialog()
            return
        selection = self._selected_data()
        single_bucket = selection[0] if len(selection) == 1 and selection[0].get("type") == "bucket" else None
        if single_bucket is not None:
            self.open_sync_dialog(remote_prefix="", bucket=single_bucket.get("name"))

    def _show_tree_context_menu(self, position):
        """Right-click menu with the relevant actions for the clicked S3 object."""
        item = self._tree.itemAt(position)
        if item is not None and not item.isSelected():
            self._tree.setCurrentItem(item)
        selection = self._selected_data()
        if not selection:
            return
        menu = QMenu(self._tree)
        if self._bucket is not None or (len(selection) == 1 and selection[0].get("type") == "bucket"):
            self.populate_resource_menu(menu, selection=selection)
        if item is not None:
            self._app._append_bookmark_action(menu, next(self._bookmarks_for_items([item]), None))
        if not menu.isEmpty():
            menu.exec(self._tree.viewport().mapToGlobal(position))

    def populate_resource_menu(self, menu, *, selection=None, bookmark=None):
        caption = partial(menu_label, self._app.settings)
        if bookmark is None:

            def add(label, handler, _allowed=None):
                action = menu.addAction(label)
                action.triggered.connect(handler)

            kind = selection[0].get("type") if len(selection) == 1 else None
        else:
            app_add = self._app._resource_menu_adder(menu, True, bookmark)

            def add(label, handler, allowed=None):
                app_add(label, handler, allowed=allowed)

            kind = bookmark.kind

        def sync(*, target=None):
            if target is not None:
                self.open_sync_dialog(target=target)
            elif kind == "bucket":
                self.open_sync_dialog(remote_prefix="", bucket=selection[0]["name"])
            else:
                self.open_sync_dialog(selection[0]["prefix"])

        if kind != "bucket":
            add(caption(emojis.DOWNLOAD, strings.DOWNLOAD), self.download_selected, bool)
        if kind in ("bucket", "folder"):
            add(caption(emojis.SYNC, strings.SYNC), sync, bool)
        if kind != "bucket":
            menu.addSeparator()
            add(caption(emojis.DELETE, strings.DELETE), self.delete_selected, bool)
        menu.addSeparator()
        add(caption(emojis.CLIPBOARD, strings.COPY_S3_URL), self._copy_s3_url_selected, bool)
        if kind is not None:
            add(caption(emojis.INFO, strings.INFO), self.show_resource_info)

    def _copy_s3_url_selected(self, *, target=None):
        """Copy S3 URL(s) for the current tree selection."""
        selection, _, bucket, _ = self._action_scope(target)
        urls = [url for data in selection if (url := self._s3_url(data, bucket))]
        if urls:
            QApplication.clipboard().setText("\n".join(urls))

    @staticmethod
    def _s3_url(data, bucket):
        kind = data.get("type")
        if kind == "bucket":
            return f"s3://{data['name']}"
        if kind == "folder":
            return f"s3://{bucket}/{data['prefix']}"
        if kind == "file":
            return f"s3://{bucket}/{data['key']}"
        return ""

    def _action_scope(self, target):
        if target is not None:
            return [target.row], target.context, target.bucket, target.prefix
        return self._selected_data(), (self._profile, self._region), self._bucket, self._prefix

    def show_resource_info(self, *, target=None):
        rows, (profile, region), bucket, _ = self._action_scope(target)
        if len(rows) != 1:
            return
        row = rows[0]
        fields = [self._s3_url(row, bucket), f"{profile} / {region}"]
        for key, label, fmt in (
            ("creation_date", "Created", _fmt_dt),
            ("size", "Size", human_size),
            ("last_modified", "Last modified", _fmt_dt),
            ("storage_class", "Storage class", str),
        ):
            if key in row and row[key] is not None:
                fields.append(f"{label}: {fmt(row[key])}")
        self._app._show_non_modal_message(strings.INFO, "\n".join(fields), text_format=Qt.TextFormat.PlainText)

    # -- filtering ----------------------------------------------------------
    def _clear_filter(self):
        """Reset the filter field (called when changing directory)."""
        self._search_entry.clear()

    def _apply_filter(self, _text=None):
        """Show only top-level rows whose name contains the query."""
        query = self._search_entry.text().lower().strip()
        for idx in range(self._tree.topLevelItemCount()):
            item = self._tree.topLevelItem(idx)
            data = item.data(0, Qt.ItemDataRole.UserRole) or {}
            name = str(data.get("name", "")).lower()
            item.setHidden(bool(query) and query not in name)
        self._update_count()
        self._app._update_resource_bookmark_button("s3")

    def _update_count(self):
        """Show the number of currently visible buckets or prefix items."""
        noun = "bucket" if self._bucket is None else "item"
        self._count_label.setText(format_tree_count(self._tree, noun))

    # -- transfers ----------------------------------------------------------
    def _threads(self):
        return int(self._app.settings.get("s3", {}).get("max_concurrent_transfers", 8))

    def _run_transfer(self, op, title, on_finished=None, synchronous=False, *, target=None):
        if target is not None and target.s3_client is None:
            self._app._bookmark_notice(target.bookmark, strings.BOOKMARK_UNAVAILABLE)
            return None
        aws_bin = self._aws_bin
        return run_transfer(
            self,
            op,
            title,
            S3TransferWorker,
            TransferProgressDialog,
            lambda profile, region: S3Client(profile, region, aws_bin=aws_bin),
            on_finished=on_finished,
            synchronous=synchronous,
            client=target.s3_client if target is not None else None,
            context=target.context if target is not None else None,
        )

    def _mutation_completed(self, context):
        cache_key = self._app._resource_cache_key(*context)
        self._app._resource_cache.setdefault("s3", {}).pop(cache_key, None)
        if context == (self._profile, self._region):
            self.reload()
        elif self._listing_in_progress is None:
            self._app._set_tab_loading("s3", False)

    def _transfer_completed(self, summary, reload=False, context=None):
        context = context or (self._profile, self._region)
        if summary is not None:
            self._app._set_status_message(self._summary_text(summary), context=context)
            if reload:
                self._mutation_completed(context)

    def _summary_text(self, summary):
        if summary.get("cancelled"):
            base = f"Cancelled after {summary.get('files', 0)} file(s)"
        else:
            base = f"Transferred {summary.get('files', 0)} file(s)"
        skipped = summary.get("skipped", 0)
        if skipped:
            base += f", skipped {skipped} unchanged"
        deleted = summary.get("deleted")
        if deleted:
            base += f", deleted {deleted}"
        return base

    # -- download -----------------------------------------------------------
    def download_selected(self, *, target=None):
        selection, context, bucket, prefix = self._action_scope(target)
        if not selection or bucket is None:
            return
        default_dir = self._app.settings.get("s3", {}).get("default_download_dir", "") or os.path.expanduser("~")
        dest = QFileDialog.getExistingDirectory(self, "Select download destination", default_dir)
        if not dest:
            return
        selections = self._build_selection_specs(selection)
        skip_unchanged = any(s["type"] == "folder" for s in selections)
        op = {
            "type": "download",
            "bucket": bucket,
            "base_prefix": prefix,
            "dest_dir": dest,
            "selections": selections,
            "skip_unchanged": skip_unchanged,
        }
        self._run_transfer(
            op,
            "Downloading…",
            on_finished=lambda summary: self._transfer_completed(summary, context=context),
            target=target,
        )

    def _build_selection_specs(self, selection):
        specs = []
        for data in selection:
            if data.get("type") == "folder":
                specs.append({"type": "folder", "prefix": data["prefix"]})
            elif data.get("type") == "file":
                specs.append(
                    {
                        "type": "file",
                        "key": data["key"],
                        "size": data.get("size", 0),
                        "last_modified": data.get("last_modified"),
                    }
                )
        return specs

    # -- drag-out download --------------------------------------------------
    def _build_drag_urls(self):
        selection = self._selected_data()
        specs = self._build_selection_specs(selection)
        if not specs or self._bucket is None:
            return None
        # Reclaim the previous drag's temp dir (its drop has long since finished)
        # before staging a new download, so dirs don't accumulate during a session.
        _cleanup_stale_drag_temp_dirs()
        temp_dir = tempfile.mkdtemp(prefix=_DRAG_TEMP_PREFIX)
        op = {
            "type": "download",
            "bucket": self._bucket,
            "base_prefix": self._prefix,
            "dest_dir": temp_dir,
            "selections": specs,
            "skip_unchanged": False,
        }
        summary = self._run_transfer(op, "Preparing files…", synchronous=True)
        if summary is None or summary.get("cancelled"):
            shutil.rmtree(temp_dir, ignore_errors=True)
            return None
        # Return the top-level entries (folders as directory URLs, files as file
        # URLs) so the file manager recreates dropped folders rather than
        # flattening their contents into the destination.
        urls = [QUrl.fromLocalFile(os.path.join(temp_dir, name)) for name in os.listdir(temp_dir)]
        return urls or None

    # -- upload -------------------------------------------------------------
    def _show_upload_menu(self):
        if self._bucket is None:
            return
        menu = QMenu(self)
        files_action = menu.addAction(menu_label(self._app.settings, emojis.FILE, strings.UPLOAD_FILES))
        folder_action = menu.addAction(menu_label(self._app.settings, emojis.FOLDER, strings.UPLOAD_FOLDER))
        files_action.triggered.connect(self._upload_files)
        folder_action.triggered.connect(self._upload_folder)
        menu.exec(self._upload_button.mapToGlobal(self._upload_button.rect().bottomLeft()))

    def _upload_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, "Select files to upload", os.path.expanduser("~"))
        if paths:
            self._start_upload(paths)

    def _upload_folder(self):
        directory = QFileDialog.getExistingDirectory(self, "Select folder to upload", os.path.expanduser("~"))
        if directory:
            self._start_upload([directory])

    def _on_files_dropped(self, paths):
        if self._bucket is None or not paths:
            return
        self._start_upload(paths)

    def _start_upload(self, paths):
        skip_unchanged = any(os.path.isdir(p) for p in paths)
        context = (self._profile, self._region)
        op = {
            "type": "upload",
            "bucket": self._bucket,
            "dest_prefix": self._prefix,
            "paths": paths,
            "skip_unchanged": skip_unchanged,
        }
        self._run_transfer(
            op,
            "Uploading…",
            on_finished=lambda summary: self._transfer_completed(summary, reload=True, context=context),
        )

    # -- new folder ---------------------------------------------------------
    def create_folder(self):
        if self._bucket is None:
            return
        name, ok = QInputDialog.getText(self, "New Folder", "Folder name:")
        if not ok or not name.strip():
            return
        name = name.strip().strip("/")
        new_prefix = self._prefix + name + "/"
        bucket = self._bucket
        client, rebuild = self._operation_client()
        context = (self._profile, self._region)
        self._app._set_tab_loading("s3", True)
        self._app._start_worker(
            lambda: client["value"].create_folder(bucket, new_prefix),
            lambda _result: self._mutation_completed(context),
            "S3 Error",
            "Error creating folder",
            on_error=self._on_list_error,
            silent=True,
            before_retry=rebuild,
        )

    # -- delete -------------------------------------------------------------
    def delete_selected(self, *, target=None):
        selection, context, bucket, _ = self._action_scope(target)
        if not selection or bucket is None:
            return
        folders = [d for d in selection if d.get("type") == "folder"]
        files = [d for d in selection if d.get("type") == "file"]
        parts = []
        if files:
            parts.append(f"{len(files)} file(s)")
        if folders:
            parts.append(f"{len(folders)} folder(s) and all their contents")
        text = "Permanently delete " + " and ".join(parts) + "?\nThis cannot be undone."
        buttons = QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        if target is None:
            confirm = QMessageBox.question(self, "Confirm Delete", text, buttons, QMessageBox.StandardButton.No)
        else:
            dialog = QMessageBox(self)
            dialog.setWindowTitle("Confirm Delete")
            dialog.setTextFormat(Qt.TextFormat.PlainText)
            dialog.setIcon(QMessageBox.Icon.Question)
            dialog.setText(f"{text}\n\n{target.bookmark.details}")
            dialog.setStandardButtons(buttons)
            dialog.setDefaultButton(QMessageBox.StandardButton.No)
            confirm = dialog.exec()
            dialog.deleteLater()
        if confirm != QMessageBox.StandardButton.Yes:
            return
        file_keys = [d["key"] for d in files]
        folder_prefixes = [d["prefix"] for d in folders]
        client, rebuild = self._operation_client(target=target)

        def _do_delete():
            if file_keys:
                client["value"].delete_keys(bucket, file_keys)
            for prefix in folder_prefixes:
                client["value"].delete_prefix(bucket, prefix)
            return True

        if target is None:
            self._app._set_tab_loading("s3", True)
        self._app._start_worker(
            _do_delete,
            lambda _result: self._mutation_completed(context),
            "S3 Error",
            "Error deleting objects",
            on_error=(
                self._on_list_error
                if target is None
                else lambda error: self._app._bookmark_notice(target.bookmark, friendly_s3_error(error))
            ),
            silent=True,
            before_retry=rebuild,
            context=context,
        )

    # -- sync ---------------------------------------------------------------
    def open_sync_dialog(self, remote_prefix=None, bucket=None, *, target=None):
        _, context, current_bucket, current_prefix = self._action_scope(target)
        if target is not None:
            if target.bookmark.kind == "bucket":
                bucket, remote_prefix = target.row["name"], ""
            else:
                bucket, remote_prefix = target.bucket, target.row["prefix"]
        bucket = bucket or current_bucket
        if bucket is None:
            return
        if remote_prefix is None:
            remote_prefix = current_prefix
        default_local = self._app.settings.get("s3", {}).get("default_download_dir", "")
        dialog = SyncDialog(bucket, remote_prefix, default_local, self, context=context if target is not None else None)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        values = dialog.values()
        op = {
            "type": "sync",
            "bucket": bucket,
            "remote_prefix": remote_prefix,
            "local_dir": values["local_dir"],
            "direction": values["direction"],
            "delete_extraneous": values["delete_extraneous"],
        }
        self._run_transfer(
            op,
            "Syncing…",
            on_finished=lambda summary: self._transfer_completed(
                summary, reload=values["direction"] == "up", context=context
            ),
            target=target,
        )
