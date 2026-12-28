#!/usr/bin/env python3
"""Qt-only AWS Connect GUI with profile-aware AWS login and settings management."""

import copy
import hashlib
import html
import json
import logging
import os
import re
import shlex
import socket
import subprocess
import sys
import time
from collections.abc import Iterable, Iterator
from configparser import ConfigParser
from dataclasses import replace
from datetime import UTC, datetime, timezone
from functools import partial
from itertools import batched
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from typing import Literal

import botocore
from botocore.exceptions import (
    ClientError,
    NoCredentialsError,
    PartialCredentialsError,
    SSOTokenLoadError,
    UnauthorizedSSOTokenError,
)
from PyQt6.QtCore import (
    QEvent,
    QSignalBlocker,
    Qt,
    QTimer,
    QUrl,
    pyqtSignal,
    pyqtSlot,
)
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QDesktopServices,
    QFont,
    QStandardItem,
    QStandardItemModel,
    QTextCharFormat,
    QTextCursor,
)
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QAbstractSpinBox,
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QSystemTrayIcon,
    QTabWidget,
    QTextBrowser,
    QTextEdit,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .__version__ import __version__
from .aws.bookmark_resolution import (
    BookmarkListings,
    ResolvedBookmark,
    bookmark_target_missing,
    cached_connection_target,
    resolve_bookmark,
)
from .aws.login_credentials import login_required, uses_login_profile
from .aws.session import (
    CredentialVerification,
    create_session,
    credential_display_metadata,
)
from .aws.tags import fetch_ecs_tags, fetch_rds_tags, tags_to_dict
from .aws_login import run_aws_login, stop_login_process
from .bookmarks import (
    DRILL_LEVELS,
    Bookmark,
    ProfileRegion,
    Resource,
    bookmark_for_row,
    bookmark_for_search,
)
from .constants import (
    DEFAULT_LABEL_APPEARANCE,
    DEFAULT_SETTINGS,
    DEFAULT_TERMINAL_CONFIGS,
    DEFAULT_TERMINAL_PRIORITY,
    EXPIRY_WARNING_THRESHOLD_SECONDS,
    aws_config_file,
    aws_shared_credentials_file,
    default_profile,
    default_region,
    emojis,
    priority_to_terminal_configs,
    settings_file,
    settings_path,
    strings,
)
from .logging_utils import configure_root_logging, logger
from .port_forwarding import PortForwardProcess, stop_process
from .port_forwarding import start_port_forward_process as launch_port_forward
from .qt.appearance import (
    LABEL_APPEARANCES,
    action_button,
    button_menu_label,
    format_label,
    format_tree_count,
    menu_label,
    set_button_appearance,
    set_button_label,
)
from .qt.bookmark_tree import BookmarkMenu, add_search_bookmark_button
from .qt.bookmarks import BookmarksWidget
from .qt.help import HelpDialog
from .qt.port_forwarding import PortForwardJobs
from .qt.s3_explorer import S3ExplorerWidget
from .qt.sftp_transfer import SFTPTransferDialog
from .qt.ssh_settings import SSHSettingsTab
from .qt.terminal_availability import TerminalAvailabilityController
from .qt.widgets import (
    FilterComboBox,
    ResourceTreeWidget,
    TerminalListWidget,
    TruncationTooltipListWidget,
)
from .qt_utils import get_app_icon
from .settings_store import (
    detect_cli_path,
    is_valid_aws_cli_path,
    normalize_aws_cli_path,
    normalize_bookmark_settings,
    prompt_for_aws_cli_path,
    prompt_for_kubectl_path,
    resolve_sftp_path,
    resolve_ssh_path,
    set_cli_path_hint,
    update_raw_settings,
    write_settings,
)
from .sftp_over_ssm import build_sftp_command
from .signal_handler import signal_handler
from .ssh_over_ssm import build_ssh_command, normalize_ssh_settings, ssh_login_arguments
from .terminal_commands import TerminalBatch, TerminalConnection, disable_terminal_flow_control, format_shell_command
from .terminals import open_command_in_terminal
from .workers import WorkerThread

_WINDOW_APPEARANCES = {
    "button_appearance": (strings.BUTTON_APPEARANCE, LABEL_APPEARANCES),
    "tab_appearance": (strings.TAB_APPEARANCE, LABEL_APPEARANCES),
    "menu_appearance": (
        strings.MENU_APPEARANCE,
        {DEFAULT_LABEL_APPEARANCE: strings.SYMBOL_AND_TEXT, "text_only": strings.TEXT_ONLY},
    ),
}

_RESOURCE_TAB_LABELS = {
    "ec2": (emojis.EC2, strings.EC2),
    "rds": (emojis.RDS, strings.RDS),
    "ecs": (emojis.ECS, strings.ECS),
    "eks": (emojis.EKS, strings.EKS),
    "s3": (emojis.S3, strings.S3),
    "bookmarks": (emojis.BOOKMARK, strings.BOOKMARKS),
}


class AWSConnectAppQt(QMainWindow):
    """Main Qt application window for AWS resource browsing and actions."""

    login_log_signal = pyqtSignal(str)
    TERMINAL_EMULATORS = DEFAULT_TERMINAL_PRIORITY

    def __init__(self):
        """Initialize UI state and defer heavy work until after the window shows."""
        super().__init__()
        self.setWindowTitle("AWS Connect")
        self.setGeometry(100, 100, 900, 600)
        icon = get_app_icon()
        if not icon.isNull():
            self.setWindowIcon(icon)
        status_bar = self.statusBar()
        status_bar.setContentsMargins(4, 0, 4, 0)
        status_bar.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        status_bar.setSizeGripEnabled(False)
        status_bar.setStyleSheet("QStatusBar::item { border: none; }")
        message_label = status_bar.findChild(QLabel, "qt_statusbar_label")
        if message_label is not None:
            message_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            message_label.setMinimumWidth(0)
            message_label.setContentsMargins(0, 0, 0, 0)
        self._setup_load_error_notifications()
        self._version_label = QLabel(f"v{__version__}")
        self._version_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._version_label.setContentsMargins(0, 0, 0, 0)
        self._version_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        status_bar.addPermanentWidget(self._version_label, 0)

        self._threads = []
        self._auth_prompt_active = False
        self._auth_required = False
        self._pending_auth_operations = []
        self._auth_prompt_dialog = None
        self._auth_context = None
        self._login_context = None
        self._credential_check_context = None
        self._credential_verified_context = None
        self._credential_verification_error = None
        self._credential_status = {}
        self._credential_status_generation = 0
        self._initializing = True
        self._refresh_after_regions = True
        self._logging_initialized = False
        self._help_dialog = None
        self._terminal_availability = None
        self._terminal_exit_pending = False
        self.login_log_dialog = None
        self.login_log_text = None
        self._login_running = False
        self._toolbar_unlocked = False  # True once the first resource tab has loaded
        self._loading_tabs = set()  # keys of tabs with an in-progress reload
        self._bulk_actions_in_progress = set()
        self._login_confirmed = False
        self._login_proc_holder = []
        self._login_cancel_event = Event()
        self._last_refresh_times = {}
        self._tab_keys = {}
        self._resource_trees = {}
        self._resource_base_columns = {}
        self._resource_tag_columns = {}
        self._resource_default_hidden = {
            "ec2": {"Availability Zone", "Private IP"},
            "rds": {"ARN", "Endpoint", "Endpoint Port"},
        }
        self._account_id_cache = {}
        self._resource_cache = {"ec2": {}, "rds": {}, "ecs": {}, "eks": {}}
        self._bookmark_destination: Bookmark | None = None
        self._resource_requests = {}
        self._displayed_resource_contexts = {}
        self._region_cache = {}  # profile -> sorted list of enabled region codes
        self._eks_drilling = False
        self._eks_drill_cache = {}  # {profile:region -> {cache_key -> child items}}
        self._eks_last_focused_level = "cluster"
        self._header_state_timers = {}
        self._applying_header_state = False
        self._pending_distribution = set()
        self._header_state_initialized = set()
        self._port_forwards = []
        self._port_forward_dialog = None
        self._port_forward_tree = None
        self._port_forward_refresh_timer = None
        self._port_forward_selected = None
        self._port_forward_selected_keys = set()
        self._port_forward_jobs = None
        self._port_forward_exit_pending = False
        self._port_forward_closing = False
        self._tray_icon = None
        self._is_shutting_down = False
        self._global_status_message = ""
        self._global_status_context = None
        self._transient_status_message = ""
        self._transient_status_context = None
        self._expiry_warn_active = False  # True while the expiry dialog is open
        self._expiry_warned_expiration = None  # expiration we last warned about (avoid repeats)
        self._auto_restart_timer = QTimer(self)
        self._auto_restart_timer.setInterval(5000)
        self._auto_restart_timer.timeout.connect(self._auto_restart_port_forwards)
        self._auto_restart_timer.start()
        self._ec2_poll_ids = set()
        self._ec2_poll_ctx = (None, None)
        self._ec2_poll_timer = QTimer(self)
        self._ec2_poll_timer.setInterval(10000)
        self._ec2_poll_timer.timeout.connect(self._ec2_poll_tick)
        self._rds_poll_ids = set()
        self._rds_poll_ctx = (None, None)
        self._rds_poll_timer = QTimer(self)
        self._rds_poll_timer.setInterval(15000)
        self._rds_poll_timer.timeout.connect(self._rds_poll_tick)
        self._shutdown_timer = QTimer(self)
        self._shutdown_timer.setInterval(200)
        self._shutdown_timer.timeout.connect(self._check_for_shutdown)
        self._shutdown_timer.start()
        self.central_widget = QWidget()
        self.setCentralWidget(self.central_widget)
        self.layout = QVBoxLayout(self.central_widget)

        self.new_aws_session()
        self.init_settings()
        self._apply_saved_window_size()
        self.setup_ui()
        self._update_tray_state()
        self.login_log_signal.connect(self._append_login_log)
        self._set_status_message("Loading...")
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
        QTimer.singleShot(0, self._initialize_after_show)

    def _auto_restart_port_forwards(self):
        """Restart any dead port forwards that have keep_alive set."""
        # Skip restarts while credentials are known to be invalid.
        if (
            self._auth_required
            or self._auth_prompt_active
            or self._login_running
            or getattr(self, "_port_forward_closing", False)
        ):
            return
        for entry in list(self._port_forwards):
            if not entry.get("keep_alive") or entry.get("_restarting") or entry.get("_auth_retry_paused"):
                continue
            proc = entry.get("process")
            if proc is not None and proc.poll() is None:
                entry.pop("_auth_retried", None)
                continue
            name = entry.get("display_name") or entry.get("instance_name") or entry["instance_id"]
            local_port = entry["local_port"]
            credential_error = None
            if proc is not None:
                rc = proc.poll()
                # Read stderr from the dead process to detect credential errors.
                stderr_text = ""
                try:
                    if isinstance(proc, PortForwardProcess):
                        stderr_text = proc.error_text()
                    else:
                        stderr_text = proc.stderr.read() if proc.stderr else ""
                except Exception:
                    pass
                logger.warning(
                    "Port forward died: %s local=%s exit_code=%s — attempting restart",
                    name,
                    local_port,
                    rc,
                )
                if stderr_text and self._is_auth_error(RuntimeError(stderr_text)):
                    logger.warning(
                        "Port forward died due to expired/invalid credentials: %s local=%s stderr=%s",
                        name,
                        local_port,
                        stderr_text.strip(),
                    )
                    credential_error = RuntimeError(stderr_text)
            if credential_error is not None and entry.get("_auth_retried"):
                entry["_auth_retry_paused"] = True
                self._show_non_modal_message(
                    strings.PORT_FORWARDS, str(credential_error), icon=QMessageBox.Icon.Critical
                )
                continue
            self._restart_port_forward_entry(entry, credential_error)
        self._refresh_port_forward_manager()

    def _restart_port_forward_entry(self, entry, credential_error=None):
        if entry.get("_restarting") or getattr(self, "_port_forward_closing", False):
            return
        entry["_restarting"] = True
        arguments = (
            entry["instance_id"],
            entry["profile"],
            entry["region"],
            entry["local_port"],
            entry["remote_port"],
            entry.get("remote_host"),
        )
        previous = dict(entry)

        def failed(error):
            entry["_restarting"] = False
            entry["_auth_retry_paused"] = bool(
                credential_error is not None or entry.get("_auth_retried") or self._auth_required
            )
            self._refresh_port_forward_manager()
            message = strings.PORT_FORWARD_FAILED.format(error=error)
            if getattr(error, "port_forward_cleanup_unconfirmed", False):
                message += f" {strings.PORT_FORWARD_CLEANUP_UNCONFIRMED}"
            self._set_status_message(message, context=arguments[1:3])

        def completed(proc):
            entry["_restarting"] = False
            if entry not in self._port_forwards or getattr(self, "_port_forward_closing", False):
                self._queue_port_forward_cleanup(dict(previous, process=proc))
                return
            entry["process"] = proc
            entry["started"] = datetime.now(timezone.utc)
            for key in ("session_id", "reason", "document", "aws_bin"):
                entry.pop(key, None)
            if isinstance(proc, PortForwardProcess):
                entry.update(proc.context)
            self._refresh_port_forward_manager()
            self._set_status_message(
                strings.PORT_FORWARD_STARTED.format(port=entry["local_port"]),
                context=arguments[1:3],
            )

        def mark_retry():
            entry["_auth_retried"] = True

        def launch():
            if previous.get("process") is not None:
                self._cleanup_port_forward(previous)
            return self._start_port_forward_process(*arguments)

        def start(retrying=False):
            if entry not in self._port_forwards or getattr(self, "_port_forward_closing", False):
                entry["_restarting"] = False
                return
            if retrying:
                mark_retry()

            def handle_error(error):
                if not retrying and self._handle_auth_error(
                    error,
                    retry=lambda: start(True),
                    on_error=failed,
                    context=arguments[1:3],
                ):
                    return
                failed(error)

            self._get_port_forward_jobs().submit(launch, completed, handle_error)

        if credential_error is not None:

            def cancelled(error):
                failed(error)
                self._show_non_modal_message(strings.PORT_FORWARDS, str(error), icon=QMessageBox.Icon.Critical)

            self._handle_auth_error(
                credential_error,
                retry=lambda: start(True),
                on_error=cancelled,
                context=arguments[1:3],
            )
        else:
            start()

    def _check_for_shutdown(self):
        if not signal_handler.stop:
            return
        if signal_handler.name and signal_handler.number != -1:
            logger.info("Received signal %s (%s). Exiting.", signal_handler.number, signal_handler.name)
        self.close()

    def _update_minimum_window_width(self):
        """Set the window minimum width to the toolbar's intrinsic minimum.

        Accounts for all margins between the toolbar layout and the outer
        window frame by measuring the horizontal offset of the toolbar widget
        inside the window.
        """
        toolbar_min = self.toolbar_widget.layout().minimumSize().width()
        if toolbar_min <= 0:
            return
        # Horizontal inset from the window's content area to the toolbar widget.
        toolbar_x = self.toolbar_widget.mapTo(self, self.toolbar_widget.rect().topLeft()).x()
        # Mirror inset on the right side (assume symmetric margins).
        total_inset = toolbar_x * 2
        self.setMinimumWidth(toolbar_min + total_inset)

    def setup_ui(self):
        """Build the main layout, toolbar, and tabs."""
        set_button_appearance(self.settings["window"]["button_appearance"])
        toolbar_layout = QHBoxLayout()

        toolbar_layout.addWidget(QLabel("Account:"))
        self.account_combo = FilterComboBox(extra_search_roles=[Qt.ItemDataRole.UserRole + 1])
        self.account_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.account_combo.currentIndexChanged.connect(self._on_account_changed)
        toolbar_layout.addWidget(self.account_combo)

        toolbar_layout.addWidget(QLabel("Region:"))
        self.region_combo = FilterComboBox()
        self.region_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.region_combo.currentIndexChanged.connect(self._on_region_changed)
        toolbar_layout.addWidget(self.region_combo)

        self.refresh_button = action_button(emojis.REFRESH, strings.REFRESH)
        self.refresh_button.clicked.connect(self.refresh_active_tab)
        toolbar_layout.addWidget(self.refresh_button)

        toolbar_separator = QFrame()
        toolbar_separator.setFrameShape(QFrame.Shape.VLine)
        toolbar_separator.setFrameShadow(QFrame.Shadow.Sunken)
        toolbar_layout.addWidget(toolbar_separator)

        self.port_forward_list_button = action_button(emojis.PORT_FORWARDS, strings.PORT_FORWARDS)
        self.port_forward_list_button.clicked.connect(self._show_port_forward_manager)
        toolbar_layout.addWidget(self.port_forward_list_button)

        self.login_button = action_button(emojis.LOGIN, strings.LOGIN, tooltip=strings.LOGIN_TOOLTIP)
        self.login_button.clicked.connect(self._start_aws_login)
        toolbar_layout.addWidget(self.login_button)

        self.settings_button = action_button(emojis.SETTINGS, strings.SETTINGS)
        self.settings_button.clicked.connect(self._on_settings_clicked)
        toolbar_layout.addWidget(self.settings_button)

        self.help_button = action_button(emojis.HELP, strings.HELP, tooltip=strings.HELP_TOOLTIP)
        self.help_button.setShortcut("F1")
        self.help_button.clicked.connect(self._show_help)
        toolbar_layout.addWidget(self.help_button)

        toolbar_layout.addStretch()

        toolbar_widget = QWidget()
        toolbar_widget.setLayout(toolbar_layout)
        self.toolbar_widget = toolbar_widget
        self.layout.addWidget(toolbar_widget)

        self.tab_widget = QTabWidget()
        self.tab_widget.setMovable(True)
        self.setup_ec2_tab()
        self.setup_ecs_tab()
        self.setup_rds_tab()
        self.setup_eks_tab()
        self.setup_s3_tab()
        self.bookmarks_widget = BookmarksWidget(self)
        self.bookmarks_widget.availability_changed.connect(self._update_refresh_button_enabled)
        self.bookmarks_widget.entries_changed.connect(self._update_resource_bookmark_buttons)
        self._add_resource_tab(self.bookmarks_widget, "bookmarks")
        self._apply_saved_tab_order()
        self._restore_active_tab()
        self.tab_widget.tabBar().tabMoved.connect(self._on_tab_moved)
        self.tab_widget.currentChanged.connect(self._update_refresh_tooltip)
        self.tab_widget.currentChanged.connect(self._on_tab_changed)
        self.layout.addWidget(self.tab_widget)
        self._update_refresh_tooltip()
        self._set_toolbar_enabled(False)

    def _show_help(self):
        if self._help_dialog is None:
            self._help_dialog = HelpDialog()
        self._help_dialog.set_context(self.settings, self.get_profile_region())
        self._help_dialog.show()
        self._help_dialog.raise_()
        self._help_dialog.activateWindow()

    def _set_toolbar_enabled(self, enabled):
        """Enable or disable the toolbar controls that depend on loaded data."""
        self.account_combo.setEnabled(enabled)
        self.region_combo.setEnabled(enabled)
        self._update_refresh_button_enabled()
        self.port_forward_list_button.setEnabled(enabled)
        self.ec2_search_entry.setEnabled(enabled)
        self.rds_search_entry.setEnabled(enabled)
        self.ecs_search_entry.setEnabled(enabled)
        self.eks_search_entry.setEnabled(enabled)

    def _try_unlock_toolbar(self):
        """Enable toolbar controls on first call; no-op thereafter."""
        if self._toolbar_unlocked:
            return
        self._toolbar_unlocked = True
        self._set_toolbar_enabled(True)
        # Give keyboard focus to the active tab's search field so "type to
        # filter" works immediately after the initial load, without the user
        # having to click into the list first.
        QTimer.singleShot(0, self._focus_active_search_field)

    def _active_search_field(self):
        """Return the search/filter QLineEdit for the currently active tab."""
        search_map = {
            "ec2": getattr(self, "ec2_search_entry", None),
            "rds": getattr(self, "rds_search_entry", None),
            "ecs": getattr(self, "ecs_search_entry", None),
            "eks": getattr(self, "eks_search_entry", None),
            "bookmarks": getattr(getattr(self, "bookmarks_widget", None), "search", None),
        }
        s3_widget = getattr(self, "s3_widget", None)
        if s3_widget is not None:
            search_map["s3"] = s3_widget.search_field
        return search_map.get(self._current_tab_key())

    def _focus_active_search_field(self):
        """Set keyboard focus to the active tab's search field, if enabled."""
        field = self._active_search_field()
        if field is not None and field.isEnabled():
            field.setFocus(Qt.FocusReason.OtherFocusReason)

    def _configure_search_field(self, field, placeholder):
        field.setPlaceholderText(placeholder)
        field.setClearButtonEnabled(True)
        field.setAccessibleName("Search")
        field.setAccessibleDescription(placeholder)

        _original_key_press = field.keyPressEvent

        def _search_key_press(event):
            if event.key() == Qt.Key.Key_Escape and field.text():
                field.clear()
                return
            _original_key_press(event)

        field.keyPressEvent = _search_key_press

    def _focus_first_tree_item(self, tree):
        if not tree:
            return
        for idx in range(tree.topLevelItemCount()):
            item = tree.topLevelItem(idx)
            if item is None or item.isHidden():
                continue
            tree.setCurrentItem(item)
            tree.scrollToItem(item)
            tree.setFocus()
            return
        tree.setFocus()

    def _get_visible_column_labels(self, tree):
        if not tree:
            return []
        header = tree.headerItem()
        if not header:
            return []
        labels = []
        for idx in range(tree.columnCount()):
            if tree.isColumnHidden(idx):
                continue
            label = header.text(idx)
            if label:
                labels.append(label)
        return labels

    def _update_flat_resource_count(self, resource):
        """Update the visible instance count beside the EC2 or RDS search field."""
        tree = self._resource_trees.get(resource)
        label = getattr(self, f"{resource}_count_label", None)
        if tree is None or label is None:
            return
        label.setText(format_tree_count(tree, "instance"))

    def _update_drill_level_count(self, resource, level):
        """Update a drill-down heading with its visible, enabled item count."""
        lists = getattr(self, f"_{resource}_lists", {})
        labels = getattr(self, f"_{resource}_level_labels", {})
        list_widget = lists.get(level)
        label = labels.get(level)
        if list_widget is None or label is None:
            return
        count = sum(
            1
            for index in range(list_widget.count())
            if not list_widget.item(index).isHidden() and list_widget.item(index).flags() & Qt.ItemFlag.ItemIsEnabled
        )
        selected_count = len(list_widget.selectedItems()) if level == "container" else 0
        selected_text = f", {selected_count} selected" if selected_count > 1 else ""
        label.setText(f"{level.capitalize()} ({count}{selected_text})")

    def _clear_drill_levels(self, resource, levels):
        """Clear drill-down levels and reset their headings to zero."""
        lists = getattr(self, f"_{resource}_lists", {})
        items_data = getattr(self, f"_{resource}_items_data", {})
        for level in levels:
            list_widget = lists.get(level)
            if list_widget is not None:
                list_widget.clear()
            items_data[level] = []
            self._update_drill_level_count(resource, level)

    def _bulk_warning_required(self, affected_count):
        settings = self.settings.get("resources", {}).get("bulk_action_warning", {})
        return bool(settings.get("enabled", True)) and affected_count > int(settings.get("threshold", 10))

    def _confirm_bulk_action(self, action, affected_count):
        """Confirm a non-destructive bulk action when it exceeds the configured threshold."""
        if not self._bulk_warning_required(affected_count):
            return True
        result = QMessageBox.question(
            self,
            f"Confirm {action}",
            f"This will {action.lower()} {affected_count} resources. Continue?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        return result == QMessageBox.StandardButton.Yes

    def _setup_resource_tree(self, resource, tree, base_columns):
        self._resource_trees[resource] = tree
        self._resource_base_columns[resource] = list(base_columns)
        self._resource_tag_columns.setdefault(resource, [])
        tree.setColumnCount(len(base_columns))
        tree.setHeaderLabels(list(base_columns))
        tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        tree.customContextMenuRequested.connect(partial(self._show_resource_menu, resource))
        self._reassert_header_interactive(resource)
        header = tree.header()
        header.setSortIndicatorShown(True)
        header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header.customContextMenuRequested.connect(partial(self._show_column_menu, resource))
        header.sectionMoved.connect(lambda *_: self._schedule_header_state_save(resource))
        header.sectionResized.connect(lambda *_: self._schedule_header_state_save(resource))
        header.sortIndicatorChanged.connect(lambda *_: self._schedule_header_state_save(resource))
        tree.setSortingEnabled(True)

    def _schedule_header_state_save(self, resource):
        if self._applying_header_state:
            return
        timer = self._header_state_timers.get(resource)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(partial(self._persist_header_state, resource))
            self._header_state_timers[resource] = timer
        timer.start(200)

    def _persist_header_state(self, resource):
        if self._applying_header_state:
            return
        tree = self._resource_trees.get(resource)
        if not tree:
            return
        header = tree.header()
        col_count = tree.columnCount()
        column_widths = {}
        hidden_columns = []
        column_order = []
        for vi in range(col_count):
            li = header.logicalIndex(vi)
            label = tree.headerItem().text(li)
            if not label:
                continue
            column_order.append(label)
            if tree.isColumnHidden(li):
                hidden_columns.append(label)
            else:
                column_widths[label] = header.sectionSize(li)
        sort_li = header.sortIndicatorSection()
        sort_label = tree.headerItem().text(sort_li) if 0 <= sort_li < col_count else ""
        sort_ascending = header.sortIndicatorOrder() == Qt.SortOrder.AscendingOrder
        prefs = self.settings.get("resources", {}).get("column_prefs", {})
        prefs[resource] = {
            "column_widths": column_widths,
            "column_order": column_order,
            "hidden_columns": hidden_columns,
            "sort_column": sort_label,
            "sort_ascending": sort_ascending,
        }
        self.settings["resources"]["column_prefs"] = prefs
        self.save_settings()

    def _apply_header_state(self, resource):
        tree = self._resource_trees.get(resource)
        if not tree:
            return
        prefs = self.settings.get("resources", {}).get("column_prefs", {}).get(resource, {})
        column_widths = prefs.get("column_widths")
        if not column_widths:
            # No saved state — distribute evenly on first show
            self._pending_distribution.add(resource)
            if self._current_tab_key() == resource:
                QTimer.singleShot(0, partial(self._distribute_columns_evenly, resource))
            return
        header = tree.header()
        col_count = tree.columnCount()
        label_to_logical = {}
        for li in range(col_count):
            label_to_logical[tree.headerItem().text(li)] = li
        # --- Restore column order ---
        saved_order = prefs.get("column_order", [])
        if saved_order:
            target_vi = 0
            for label in saved_order:
                li = label_to_logical.get(label)
                if li is None:
                    continue
                current_vi = header.visualIndex(li)
                if current_vi != target_vi:
                    header.moveSection(current_vi, target_vi)
                target_vi += 1
        # --- Restore column widths ---
        for label, width in column_widths.items():
            li = label_to_logical.get(label)
            if li is not None and width > 0 and header.sectionResizeMode(li) != QHeaderView.ResizeMode.ResizeToContents:
                header.resizeSection(li, width)
        # --- Restore sort indicator ---
        sort_label = prefs.get("sort_column", "")
        sort_li = label_to_logical.get(sort_label)
        if sort_li is not None:
            order = Qt.SortOrder.AscendingOrder if prefs.get("sort_ascending", True) else Qt.SortOrder.DescendingOrder
            tree.sortItems(sort_li, order)
        self._reassert_header_interactive(resource)

    def _reassert_header_interactive(self, resource):
        """Force the header back to an interactive state.

        Called after restoreState() or any operation that may leave the header
        in a non-interactive configuration (e.g. clickable/movable disabled,
        resize mode set to Fixed or Stretch).
        """
        tree = self._resource_trees.get(resource)
        if not tree:
            return
        header = tree.header()
        header.setSectionsClickable(True)
        header.setSectionsMovable(True)
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        if resource == "bookmarks":
            header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setStretchLastSection(False)

    def _show_column_menu(self, resource, position):
        tree = self._resource_trees.get(resource)
        if not tree:
            return
        header = tree.header()
        menu = QMenu(tree)
        columns_action = menu.addAction("Columns...")
        columns_action.triggered.connect(partial(self._show_columns_dialog, resource))
        menu.addSeparator()
        for idx in range(tree.columnCount()):
            label = tree.headerItem().text(idx) or f"Column {idx + 1}"
            action = menu.addAction(label)
            action.setCheckable(True)
            action.setChecked(not tree.isColumnHidden(idx))
            action.toggled.connect(partial(self._toggle_column_visibility, resource, idx))
        menu.exec(header.mapToGlobal(position))

    def _show_columns_dialog(self, resource):
        tree = self._resource_trees.get(resource)
        if not tree:
            return
        self._sync_resource_columns(resource)

        dialog = QDialog(self)
        dialog.setWindowTitle("Select Columns")
        dialog.setModal(True)
        dialog.setMinimumWidth(320)
        layout = QVBoxLayout(dialog)

        checkboxes = []
        for idx in range(tree.columnCount()):
            label = tree.headerItem().text(idx) or f"Column {idx + 1}"
            checkbox = QCheckBox(label)
            checkbox.setChecked(not tree.isColumnHidden(idx))
            checkboxes.append((idx, checkbox))
            layout.addWidget(checkbox)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        set_button_label(buttons.button(QDialogButtonBox.StandardButton.Ok), emojis.OK, strings.OK)
        set_button_label(buttons.button(QDialogButtonBox.StandardButton.Cancel), emojis.CANCEL, strings.CANCEL)
        layout.addWidget(buttons)

        def apply_columns():
            for idx, checkbox in checkboxes:
                tree.setColumnHidden(idx, not checkbox.isChecked())
            self._schedule_header_state_save(resource)
            dialog.accept()

        buttons.accepted.connect(apply_columns)
        buttons.rejected.connect(dialog.reject)
        dialog.exec()

    def _show_resource_menu(self, resource, position):
        tree = self._resource_trees.get(resource)
        if not tree or (resource == "bookmarks" and self.bookmarks_widget.removal.active):
            return
        item = tree.itemAt(position)
        if item and not item.isSelected():
            tree.setCurrentItem(item)
        if resource == "bookmarks":
            if item is not None:
                bookmark = item.data(0, Qt.ItemDataRole.UserRole)
                menu = self._build_bookmarked_menu(bookmark, tree)
                menu.show_at(tree.viewport().mapToGlobal(position))
            return

        menu = QMenu(tree)
        self._populate_flat_menu(menu, resource, bool(item))
        if item is not None and resource in ("ec2", "rds"):
            self._append_bookmark_action(menu, next(self._resource_bookmarks(resource, "instance", [item]), None))
        menu.exec(tree.viewport().mapToGlobal(position))

    def _populate_flat_menu(self, menu, resource, has_item, bookmark=None):
        add = self._resource_menu_adder(menu, has_item, bookmark)
        caption = partial(menu_label, self.settings)
        if resource == "ec2":
            has_alternate = not self.ec2_alternate_connect_button.isHidden()
            add(
                button_menu_label(self.settings, self.ec2_connect_button),
                self.ec2_connect_to_instance,
                self.ec2_connect_button,
                self._bookmark_can_connect,
                copy_on_ctrl=True,
            )
            if has_alternate:
                add(
                    button_menu_label(self.settings, self.ec2_alternate_connect_button),
                    partial(self.ec2_connect_to_instance, alternate=True),
                    self.ec2_alternate_connect_button,
                    self._bookmark_can_connect,
                    copy_on_ctrl=True,
                )
            if self._sftp_bin:
                add(
                    button_menu_label(self.settings, self.ec2_sftp_button),
                    self.ec2_open_sftp,
                    self.ec2_sftp_button,
                    self._bookmark_can_connect,
                    copy_on_ctrl=True,
                )
                menu.addSeparator()
                for button, upload in ((self.ec2_sftp_download, False), (self.ec2_sftp_upload, True)):
                    add(
                        button_menu_label(self.settings, button),
                        partial(self.ec2_transfer_sftp, upload=upload),
                        button,
                        self._bookmark_can_connect,
                    )
        if resource in ("ec2", "rds"):
            if not menu.isEmpty():
                menu.addSeparator()
            add(
                caption(emojis.PORT_FORWARD, strings.PORT_FORWARD),
                getattr(self, f"{resource}_open_port_forward"),
                getattr(self, f"{resource}_port_forward_button"),
                partial(self._bookmark_flat_allowed, action="port_forward"),
            )
            menu.addSeparator()
            for action, symbol, label in (
                ("start", emojis.START, strings.START),
                ("stop", emojis.STOP, strings.STOP),
            ):
                add(
                    caption(symbol, label),
                    getattr(self, f"{resource}_{action}_instance"),
                    getattr(self, f"{action}_{resource}_button"),
                    partial(self._bookmark_flat_allowed, action=action),
                )
        if resource == "ec2":
            menu.addSeparator()
            ssh_primary = self._ec2_uses_ssh()
            copy_modes = (ssh_primary, not ssh_primary) if has_alternate else (False,)
            for ssh in copy_modes:
                label = strings.COPY_SSH_COMMAND if ssh else strings.COPY_AWS_COMMAND
                add(
                    caption(emojis.CLIPBOARD, label),
                    partial(self.ec2_copy_connect_command, ssh=ssh),
                    self.ec2_connect_button,
                    self._bookmark_can_connect,
                )
            if self._sftp_bin:
                add(
                    caption(emojis.CLIPBOARD, strings.COPY_SFTP_COMMAND),
                    partial(self.ec2_open_sftp, copy=True),
                    self.ec2_sftp_button,
                    self._bookmark_can_connect,
                )
        if not menu.isEmpty():
            menu.addSeparator()
        add(caption(emojis.INFO, strings.INFO), partial(self.show_resource_info, resource))

    def _resource_menu_adder(self, menu, has_item, bookmark):
        def add(label, handler, button=None, allowed=None, *, copy_on_ctrl=False):
            if bookmark is None:
                self._add_resource_action(menu, label, handler, button, has_item)
                return
            view = self.bookmarks_widget

            def trigger():
                selected = view.selected()
                if selected is not None and selected.key == bookmark.key:
                    if copy_on_ctrl:
                        view.connect_bookmark(handler)
                    else:
                        view.resolve(lambda target: handler(target=target))

            action = menu.addAction(label, trigger)
            if copy_on_ctrl:
                menu.watch(action, lambda: view.can_connect(bookmark))
            elif allowed is not None:
                menu.watch(
                    action,
                    lambda: view.resolved is None
                    or view.resolved.bookmark.key != bookmark.key
                    or allowed(view.resolved),
                )

        return add

    def _build_bookmarked_menu(self, bookmark, owner):
        menu = BookmarkMenu(owner, self.bookmarks_widget)
        if bookmark.is_search:
            menu.addAction(menu_label(self.settings, emojis.GO_TO, strings.GO_TO), self.bookmarks_widget.go_to)
        elif bookmark.resource in ("ec2", "rds"):
            self._populate_flat_menu(menu, bookmark.resource, True, bookmark)
        elif bookmark.resource in DRILL_LEVELS:
            self._populate_drill_menu(menu, bookmark.resource, bookmark.kind, True, bookmark)
        else:
            self.s3_widget.populate_resource_menu(menu, bookmark=bookmark)
        self._append_bookmark_action(menu, bookmark)
        return menu

    def _add_resource_action(self, menu, label, handler, button, has_item=True):
        action = menu.addAction(label)
        action.triggered.connect(handler)
        if not has_item:
            action.setEnabled(False)
        elif button is not None:
            action.setEnabled(button.isEnabled())

    def _toggle_column_visibility(self, resource, index, checked):
        tree = self._resource_trees.get(resource)
        if not tree:
            return
        tree.setColumnHidden(index, not checked)
        self._schedule_header_state_save(resource)

    def _apply_column_preferences(self, resource):
        tree = self._resource_trees.get(resource)
        if not tree:
            return
        prefs = self.settings.get("resources", {}).get("column_prefs", {}).get(resource, {})
        hidden_columns = prefs.get("hidden_columns")
        if hidden_columns is not None:
            hidden = set(hidden_columns)
            known = set(prefs.get("column_order", []))
            tag_columns = set(self._resource_tag_columns.get(resource, []))
            default_hidden = self._resource_default_hidden.get(resource, set())
            for idx in range(tree.columnCount()):
                label = tree.headerItem().text(idx)
                if label in known:
                    tree.setColumnHidden(idx, label in hidden)
                else:
                    # New column not in saved prefs — use defaults
                    tree.setColumnHidden(idx, label in tag_columns or label in default_hidden)
            return
        # No saved preferences — apply defaults (hide tag columns and default-hidden)
        tag_columns = set(self._resource_tag_columns.get(resource, []))
        default_hidden = self._resource_default_hidden.get(resource, set())
        for idx in range(tree.columnCount()):
            label = tree.headerItem().text(idx)
            tree.setColumnHidden(idx, label in tag_columns or label in default_hidden)

    def _ensure_resource_columns(self, resource, items):
        current = list(self._resource_tag_columns.get(resource, []))
        base = set(self._resource_base_columns.get(resource, []))
        new_tags = []
        for item in items or []:
            for key in (item.get("tags") or {}).keys():
                if key in base:
                    continue
                if key not in current and key not in new_tags:
                    new_tags.append(key)
        if new_tags:
            current.extend(sorted(new_tags))
            self._resource_tag_columns[resource] = current
            self._sync_resource_columns(resource)

    def _sync_resource_columns(self, resource):
        self._header_state_initialized.add(resource)
        tree = self._resource_trees.get(resource)
        if not tree:
            return
        columns = list(self._resource_base_columns.get(resource, [])) + list(
            self._resource_tag_columns.get(resource, [])
        )
        current = [tree.headerItem().text(idx) for idx in range(tree.columnCount())]
        if tree.columnCount() != len(columns) or current != columns:
            tree.setColumnCount(len(columns))
            tree.setHeaderLabels(columns)
        self._applying_header_state = True
        try:
            self._apply_header_state(resource)
            self._apply_column_preferences(resource)
            self._reassert_header_interactive(resource)
        finally:
            self._applying_header_state = False
        self._apply_tag_values(resource, tree.invisibleRootItem())

    def _sync_s3_columns(self):
        """Apply persisted header state to the S3 explorer tree.

        The S3 tree manages its own rows but reuses the shared header-state
        machinery (column width/order/visibility/sort) keyed as "s3".
        """
        self._header_state_initialized.add("s3")
        tree = self._resource_trees.get("s3")
        if not tree:
            return
        self._applying_header_state = True
        try:
            self._apply_header_state("s3")
            self._apply_column_preferences("s3")
            self._reassert_header_interactive("s3")
        finally:
            self._applying_header_state = False

    def _distribute_columns_evenly(self, resource):
        if getattr(self, "_is_shutting_down", False):
            return
        tree = self._resource_trees.get(resource)
        if not tree:
            self._pending_distribution.discard(resource)
            return
        visible = [i for i in range(tree.columnCount()) if not tree.isColumnHidden(i)]
        if not visible:
            return
        available = tree.viewport().width()
        if available <= 0:
            # Tab not yet visible — will retry when the tab is shown
            return
        self._pending_distribution.discard(resource)
        header = tree.header()
        interactive = [i for i in visible if header.sectionResizeMode(i) == QHeaderView.ResizeMode.Interactive]
        if not interactive:
            return
        available -= sum(header.sectionSize(i) for i in visible if i not in interactive)
        width = max(available // len(interactive), 50)
        self._applying_header_state = True
        try:
            for i in interactive:
                header.resizeSection(i, width)
        finally:
            self._applying_header_state = False
        self._schedule_header_state_save(resource)

    def _apply_tag_values(self, resource, root_item):
        tag_columns = self._resource_tag_columns.get(resource, [])
        if not tag_columns or root_item is None:
            return
        base_count = len(self._resource_base_columns.get(resource, []))
        stack = [root_item]
        while stack:
            item = stack.pop()
            if item is not root_item:
                data = item.data(0, Qt.ItemDataRole.UserRole)
                if not isinstance(data, dict):
                    data = {}
                tags = data.get("tags", {})
                for offset, tag in enumerate(tag_columns):
                    value = tags.get(tag, "")
                    if value is None:
                        value = ""
                    item.setText(base_count + offset, str(value))
            for idx in range(item.childCount()):
                stack.append(item.child(idx))

    def _build_row(self, resource, item):
        base = item.get("base", {})
        tags = item.get("tags", {})
        row = [str(base.get(col, "")) for col in self._resource_base_columns.get(resource, [])]
        for tag in self._resource_tag_columns.get(resource, []):
            row.append(str(tags.get(tag, "")))
        return row

    def _render_flat_items(self, resource, items):
        tree = self._resource_trees.get(resource)
        if not tree:
            return
        self._ensure_resource_columns(resource, items)

        # Determine which base field is the stable unique key for this resource
        base_cols = self._resource_base_columns.get(resource, [])
        if "Instance ID" in base_cols:
            key_field = "Instance ID"
        elif "DB identifier" in base_cols:
            key_field = "DB identifier"
        else:
            key_field = base_cols[0] if base_cols else None

        # Keep _applying_header_state=True for the entire rendering cycle so that
        # header signals (sectionResized, sortIndicatorChanged, …) produced while
        # setSortingEnabled(False/True) is cycling cannot schedule an intermediate
        # save of corrupted header state.  The flag is cleared only after the final
        # re-assertion of interactive header properties.
        self._applying_header_state = True
        try:
            if resource not in self._header_state_initialized:
                self._header_state_initialized.add(resource)
                self._apply_header_state(resource)
            self._apply_column_preferences(resource)

            if key_field is None:
                # Fallback: full clear (no stable key available)
                with QSignalBlocker(tree):
                    tree.setSortingEnabled(False)
                    tree.clear()
                    for item in items:
                        row = self._build_row(resource, item)
                        tree_item = QTreeWidgetItem(tree, row)
                        tree_item.setData(
                            0, Qt.ItemDataRole.UserRole, {"tags": item.get("tags", {}), "base": item.get("base", {})}
                        )
                    tree.setSortingEnabled(True)
            else:
                # Build map of existing items by stable key
                existing = {}
                for i in range(tree.topLevelItemCount()):
                    ti = tree.topLevelItem(i)
                    d = ti.data(0, Qt.ItemDataRole.UserRole) or {}
                    k = d.get("base", {}).get(key_field)
                    if k is not None:
                        existing[k] = ti

                incoming_keys = set()
                with QSignalBlocker(tree):
                    tree.setSortingEnabled(False)
                    for item in items:
                        base = item.get("base", {})
                        tags = item.get("tags", {})
                        k = base.get(key_field)
                        incoming_keys.add(k)
                        row = self._build_row(resource, item)
                        if k in existing:
                            ti = existing[k]
                            for col, val in enumerate(row):
                                if ti.text(col) != val:
                                    ti.setText(col, val)
                            ti.setData(0, Qt.ItemDataRole.UserRole, {"tags": tags, "base": base})
                        else:
                            ti = QTreeWidgetItem(tree, row)
                            ti.setData(0, Qt.ItemDataRole.UserRole, {"tags": tags, "base": base})
                    # Remove stale items
                    for k, ti in existing.items():
                        if k not in incoming_keys:
                            idx = tree.indexOfTopLevelItem(ti)
                            if idx >= 0:
                                tree.takeTopLevelItem(idx)
                    tree.setSortingEnabled(True)

            sort_col = tree.header().sortIndicatorSection()
            sort_order = tree.header().sortIndicatorOrder()
            tree.sortItems(sort_col, sort_order)

            # Re-assert interactive header properties while the flag is still True
            # so that any signals emitted by the re-assertion itself are suppressed.
            self._reassert_header_interactive(resource)
        finally:
            self._applying_header_state = False
        getattr(self, f"update_{resource}_action_buttons")()
        self._schedule_header_state_save(resource)

    def _get_account_id(self, profile, region):
        cache_key = f"{profile}:{region}"
        cached = self._account_id_cache.get(cache_key)
        if cached:
            return cached
        try:
            config_session = botocore.session.Session(profile=profile)
            config = config_session.full_config.get("profiles", {}).get(profile, {})
            arn = config.get("role_arn") or config.get("login_session") or ""
            account_id = config.get("sso_account_id") or (arn.split(":")[4] if arn.count(":") >= 5 else None)
            if account_id and re.fullmatch(r"\d{12}", account_id):
                self._account_id_cache[cache_key] = account_id
                return account_id
            if uses_login_profile(config_session, profile):
                return None
            session = self._create_aws_session(profile, region)
            sts = session.client("sts")
            account_id = sts.get_caller_identity().get("Account")
        except (ClientError, NoCredentialsError, PartialCredentialsError, SSOTokenLoadError):
            account_id = None
        if account_id:
            self._account_id_cache[cache_key] = account_id
        return account_id

    def _get_item_metadata(self, item):
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(data, dict):
            return {}, {}
        return data.get("base", {}) or {}, data.get("tags", {}) or {}

    def _format_tags(self, tags):
        if not tags:
            return ["  (none)"]
        lines = []
        for key in sorted(tags.keys()):
            lines.append(f"  {key}: {tags.get(key, '')}")
        return lines

    def _build_describe_command(self, resource, base, profile, region, level=None):
        """Build a shell-safe AWS CLI or kubectl describe command, or return None."""
        if resource == "eks" and level not in ("cluster", None):
            name = base.get("EKS Resources", "")
            if not name:
                return None
            kubectl_path = self._ensure_kubectl_path(prompt=False)
            if not kubectl_path:
                return None
            ns = base.get("Namespace", "")
            kind = level
            if level == "container":
                pod_list = self._eks_lists.get("pod")
                pod_item = pod_list.currentItem() if pod_list is not None else None
                if pod_item is None:
                    return None
                pod_base = (pod_item.data(Qt.ItemDataRole.UserRole) or {}).get("base", {})
                name = pod_base.get("EKS Resources", "")
                if not name:
                    return None
                ns = pod_base.get("Namespace", "") or ns
                kind = "pod"
            elif level not in ("namespace", "deployment", "pod"):
                return None
            args = ["kubectl" if detect_cli_path("kubectl") else kubectl_path]
            kubeconfig = base.get("Kubeconfig", "")
            context = base.get("Context", "")
            if kubeconfig:
                args.extend(["--kubeconfig", kubeconfig])
            if context:
                args.extend(["--context", context])
            if ns and kind != "namespace":
                args.extend(["-n", ns])
            args.extend(["describe", kind, name])
            return format_shell_command(args, os.name == "nt")

        aws_prefix = self._aws_cli_command_prefix(quoted=False)
        if not aws_prefix:
            return None
        args = [aws_prefix, "--region", region, "--profile", profile]
        if resource == "ec2":
            instance_id = base.get("Instance ID", "")
            if not instance_id:
                return None
            args.extend(["ec2", "describe-instances", "--instance-ids", instance_id])
        elif resource == "rds":
            db_id = base.get("DB identifier", "")
            if not db_id:
                return None
            args.extend(["rds", "describe-db-instances", "--db-instance-identifier", db_id])
        elif resource == "ecs":
            arn = base.get("ARN", "")
            if not arn:
                return None
            if "service/" in arn:
                cluster_arn = "/".join(arn.replace(":service/", ":cluster/").split("/")[:2])
                args.extend(["ecs", "describe-services", "--cluster", cluster_arn, "--services", arn])
            elif "task/" in arn:
                cluster_arn = "/".join(arn.replace(":task/", ":cluster/").split("/")[:2])
                args.extend(["ecs", "describe-tasks", "--cluster", cluster_arn, "--tasks", arn])
            else:
                args.extend(["ecs", "describe-clusters", "--clusters", arn])
        elif resource == "eks":
            name = base.get("EKS Resources", "")
            if not name:
                return None
            args.extend(["eks", "describe-cluster", "--name", name])
        else:
            return None
        return format_shell_command(args, os.name == "nt")

    def _show_combined_info_dialog(self, entries):
        """Show one Info dialog for multiple resource entries."""
        info_text_value = "\n\n".join("\n".join(entry["lines"]) for entry in entries)
        payloads = [entry["payload"] for entry in entries]
        commands = list(dict.fromkeys(entry.get("command") for entry in entries if entry.get("command")))

        dialog = QDialog(self)
        dialog.setWindowTitle(f"Resource Info ({len(entries)} selected)")
        dialog.setModal(True)
        dialog.setMinimumSize(640, 500)
        layout = QVBoxLayout(dialog)

        info_text = QTextEdit(dialog)
        info_text.setReadOnly(True)
        info_text.setPlainText(info_text_value)
        layout.addWidget(info_text)

        button_row = QHBoxLayout()
        copy_button = action_button(emojis.CLIPBOARD, strings.COPY_INFO)
        copy_json_button = action_button(emojis.DOCUMENT, strings.COPY_JSON)
        button_row.addWidget(copy_button)
        button_row.addWidget(copy_json_button)
        if commands:
            copy_describe_button = action_button(emojis.COMMAND, strings.COPY_DESCRIBE_COMMANDS)
            copy_describe_button.clicked.connect(lambda: QApplication.clipboard().setText("\n".join(commands)))
            button_row.addWidget(copy_describe_button)
        close_button = action_button(emojis.CLOSE, strings.CLOSE)
        button_row.addStretch()
        button_row.addWidget(close_button)
        layout.addLayout(button_row)

        copy_button.clicked.connect(lambda: QApplication.clipboard().setText(info_text_value))
        copy_json_button.clicked.connect(
            lambda: QApplication.clipboard().setText(json.dumps(payloads, indent=2, sort_keys=True, default=str))
        )
        close_button.clicked.connect(dialog.accept)
        dialog.exec()

    def _show_flat_multi_resource_info(self, resource, items):
        profile, region = self.get_profile_region()
        account_id = self._get_account_id(profile, region) or "Unknown"
        entries = []
        for item in items:
            base, tags = self._get_item_metadata(item)
            lines = [
                f"Account name: {profile}",
                f"Account id: {account_id}",
                f"Region: {region}",
            ]
            if resource == "ec2":
                lines.extend(
                    f"{field}: {base.get(field, '')}"
                    for field in ("Name", "Instance ID", "State", "Instance Type", "Launch Time", "Availability Zone")
                )
            else:
                lines.extend(
                    f"{field}: {base.get(field, '')}"
                    for field in ("DB identifier", "Status", "Engine", "EngineVersion", "DB Class")
                )
            lines.append("Tags:")
            lines.extend(self._format_tags(tags))
            payload = {
                "resource": resource,
                "account_name": profile,
                "account_id": account_id,
                "region": region,
                "base": base,
                "tags": tags,
            }
            arn = base.get("ARN")
            if arn:
                payload["arn"] = arn
            entries.append(
                {
                    "lines": lines,
                    "payload": payload,
                    "command": self._build_describe_command(resource, base, profile, region),
                }
            )
        self._show_combined_info_dialog(entries)

    def show_resource_info(self, resource, *, target=None):
        if resource == "ecs":
            return self._show_ecs_resource_info(target=target)
        if resource == "eks":
            return self._show_eks_resource_info(target=target)
        if target is not None:
            return self._show_flat_info(resource, target.row, target.context, target=target)
        tree = self._resource_trees.get(resource)
        if not tree:
            return
        selected_items = tree.selectedItems()
        if len(selected_items) > 1:
            self._show_flat_multi_resource_info(resource, selected_items)
            return
        item = tree.currentItem()
        if not item:
            QMessageBox.warning(self, "Info", "No resource selected.")
            return
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if data == "placeholder":
            QMessageBox.warning(self, "Info", "Resource details are still loading.")
            return

        base, tags = self._get_item_metadata(item)
        self._show_flat_info(resource, {"base": base, "tags": tags}, self.get_profile_region())

    def _show_flat_info(self, resource, row, context, *, target=None):
        profile, region = context
        account_id = self._info_account_id(context, target)
        base, tags = row.get("base", {}), row.get("tags", {})
        lines = [
            f"Account name: {profile}",
            f"Account id: {account_id}",
            f"Region: {region}",
        ]

        if resource == "ec2":
            lines.extend(
                [
                    f"Name: {base.get('Name', '')}",
                    f"Instance ID: {base.get('Instance ID', '')}",
                    f"State: {base.get('State', '')}",
                    f"Instance Type: {base.get('Instance Type', '')}",
                    f"Launch Time: {base.get('Launch Time', '')}",
                    f"Availability Zone: {base.get('Availability Zone', '')}",
                ]
            )
        elif resource == "rds":
            lines.extend(
                [
                    f"DB identifier: {base.get('DB identifier', '')}",
                    f"Status: {base.get('Status', '')}",
                    f"Engine: {base.get('Engine', '')}",
                    f"EngineVersion: {base.get('EngineVersion', '')}",
                    f"DB Class: {base.get('DB Class', '')}",
                ]
            )
        elif resource == "ecs":
            resource_value = base.get("ECS Resources", "")
            resource_arn = base.get("ARN", resource_value)
            resource_type = "Cluster"
            if "service/" in resource_arn:
                resource_type = "Service"
            elif "task/" in resource_arn:
                resource_type = "Task"
            elif base.get("Type") == "container":
                resource_type = "Container"
            lines.extend(
                [
                    f"Type: {resource_type}",
                    f"Name: {resource_value}",
                    f"ARN: {resource_arn}",
                ]
            )

        lines.append("Tags:")
        lines.extend(self._format_tags(tags))

        dialog = QDialog(self)
        dialog.setWindowTitle("Resource Info")
        dialog.setModal(True)
        dialog.setMinimumSize(480, 500)
        layout = QVBoxLayout(dialog)

        info_text = QTextEdit(dialog)
        info_text.setReadOnly(True)
        info_text.setPlainText("\n".join(lines))
        layout.addWidget(info_text)

        button_row = QHBoxLayout()
        copy_button = action_button(emojis.CLIPBOARD, strings.COPY_INFO)
        copy_json_button = action_button(emojis.DOCUMENT, strings.COPY_JSON)
        button_row.addWidget(copy_button)
        button_row.addWidget(copy_json_button)

        describe_cmd = self._build_describe_command(resource, base, profile, region)
        if describe_cmd:
            copy_describe_button = action_button(emojis.COMMAND, strings.COPY_DESCRIBE_COMMAND)
            button_row.addWidget(copy_describe_button)

            def copy_describe_cmd(*_args, _cmd=describe_cmd):
                QApplication.clipboard().setText(_cmd)
                self._show_transient_status_message("AWS describe command copied.", 2000)

            copy_describe_button.clicked.connect(copy_describe_cmd)

        close_button = action_button(emojis.CLOSE, strings.CLOSE)
        button_row.addStretch()
        button_row.addWidget(close_button)
        layout.addLayout(button_row)

        def copy_info():
            QApplication.clipboard().setText(info_text.toPlainText())

        def copy_json():
            payload = {
                "resource": resource,
                "account_name": profile,
                "account_id": account_id,
                "region": region,
                "base": {key: value for key, value in base.items() if key not in ("_account_id", "_resource_id")},
                "tags": tags,
            }
            arn = base.get("ARN")
            if arn:
                payload["arn"] = arn
            QApplication.clipboard().setText(json.dumps(payload, indent=2, sort_keys=True))

        copy_button.clicked.connect(copy_info)
        copy_json_button.clicked.connect(copy_json)
        close_button.clicked.connect(dialog.accept)
        self._present_resource_info(dialog, target)

    def _info_account_id(self, context, target):
        return (target.account_id if target is not None else self._get_account_id(*context)) or "Unknown"

    def _present_resource_info(self, dialog, target):
        if target is None:
            dialog.exec()
        else:
            dialog.setModal(False)
            dialog.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
            self._show_non_modal_dialog(dialog)

    def _set_ecs_focused_level(self, level, current):
        """Track the last ECS list column where the user made a selection."""
        if current is not None:
            self._ecs_last_focused_level = level
        self._update_resource_bookmark_button("ecs")

    def _show_ecs_multi_container_info(self, items):
        profile, region = self.get_profile_region()
        account_id = self._get_account_id(profile, region) or "Unknown"
        task_item = self._ecs_lists["task"].currentItem()
        cluster_item = self._ecs_lists["cluster"].currentItem()
        task_base = (task_item.data(Qt.ItemDataRole.UserRole) or {}).get("base", {}) if task_item else {}
        cluster_base = (cluster_item.data(Qt.ItemDataRole.UserRole) or {}).get("base", {}) if cluster_item else {}
        task_arn = task_base.get("ARN", "")
        cluster_arn = cluster_base.get("ARN", "")
        entries = []
        for item in items:
            data = item.data(Qt.ItemDataRole.UserRole) or {}
            base = data.get("base", {})
            lines = [
                f"Account name: {profile}",
                f"Account id: {account_id}",
                f"Region: {region}",
                "Type: Container",
                f"Name: {base.get('ECS Resources', '')}",
                f"Task ARN: {task_arn}",
                f"Cluster ARN: {cluster_arn}",
            ]
            for field in ("Image", "Health Status", "CPU", "Memory", "Memory Reservation"):
                value = base.get(field)
                if value is not None:
                    lines.append(f"{field}: {value}")
            entries.append(
                {
                    "lines": lines,
                    "payload": {
                        "resource": "ecs",
                        "account_name": profile,
                        "account_id": account_id,
                        "region": region,
                        "type": "container",
                        "base": {key: value for key, value in base.items() if not key.startswith("_")},
                        "task_arn": task_arn,
                        "cluster_arn": cluster_arn,
                        "tags": {},
                    },
                }
            )
        self._show_combined_info_dialog(entries)

    def _show_ecs_resource_info(self, level=None, *, target=None):
        """Show info for the selected ECS resource in the given (or last-focused) column."""
        if target is not None:
            return self._show_ecs_info(target.row, target.bookmark.kind, target.context, target=target)
        selected_containers = self._ecs_lists["container"].selectedItems()
        if len(selected_containers) > 1:
            self._show_ecs_multi_container_info(selected_containers)
            return
        if level is None:
            level = getattr(self, "_ecs_last_focused_level", None)
        # Determine item to show: prefer the specified level, then fall back to deepest selection
        selected_item = None
        selected_level = None
        if level:
            item = self._ecs_lists.get(level, QListWidget()).currentItem()
            if item and item.flags() & Qt.ItemFlag.ItemIsEnabled:
                selected_item = item
                selected_level = level
        if selected_item is None:
            for lvl in ("container", "task", "service", "cluster"):
                item = self._ecs_lists[lvl].currentItem()
                if item and item.flags() & Qt.ItemFlag.ItemIsEnabled:
                    selected_item = item
                    selected_level = lvl
                    break
        if not selected_item:
            QMessageBox.warning(self, "Info", "No resource selected.")
            return
        data = selected_item.data(Qt.ItemDataRole.UserRole) or {}
        self._show_ecs_info(data, selected_level, self.get_profile_region())

    def _show_ecs_info(self, data, selected_level, context, *, target=None):
        base = data.get("base", {})
        tags = data.get("tags", {})
        profile, region = context
        account_id = self._info_account_id(context, target)
        resource_value = base.get("ECS Resources", "")
        resource_arn = base.get("ARN", resource_value)
        resource_type = selected_level.capitalize()
        lines = [
            f"Account name: {profile}",
            f"Account id: {account_id}",
            f"Region: {region}",
            f"Type: {resource_type}",
            f"Name: {resource_value}",
        ]
        if resource_arn and resource_arn != resource_value:
            lines.append(f"ARN: {resource_arn}")
        if selected_level == "task":
            for field in ("Availability Zone", "Connectivity At", "CPU", "Memory"):
                val = base.get(field)
                if val is not None:
                    lines.append(f"{field}: {val}")
        elif selected_level == "container":
            for field in ("Image", "Health Status", "CPU", "Memory", "Memory Reservation"):
                val = base.get(field)
                if val is not None:
                    lines.append(f"{field}: {val}")
        if selected_level not in ("container",):
            lines.append("Tags:")
            lines.extend(self._format_tags(tags))

        dialog = QDialog(self)
        dialog.setWindowTitle("Resource Info")
        dialog.setModal(True)
        dialog.setMinimumSize(480, 500)
        layout = QVBoxLayout(dialog)

        info_text = QTextEdit(dialog)
        info_text.setReadOnly(True)
        info_text.setPlainText("\n".join(lines))
        layout.addWidget(info_text)

        button_row = QHBoxLayout()
        copy_button = action_button(emojis.CLIPBOARD, strings.COPY_INFO)
        copy_json_button = action_button(emojis.DOCUMENT, strings.COPY_JSON)
        button_row.addWidget(copy_button)
        button_row.addWidget(copy_json_button)

        if selected_level != "container":
            describe_cmd = self._build_describe_command("ecs", base, profile, region)
            if describe_cmd:
                copy_describe_button = action_button(emojis.COMMAND, strings.COPY_DESCRIBE_COMMAND)
                button_row.addWidget(copy_describe_button)

                def copy_describe_cmd(*_args, _cmd=describe_cmd):
                    QApplication.clipboard().setText(_cmd)
                    self._show_transient_status_message("AWS describe command copied.", 2000)

                copy_describe_button.clicked.connect(copy_describe_cmd)

        close_button = action_button(emojis.CLOSE, strings.CLOSE)
        button_row.addStretch()
        button_row.addWidget(close_button)
        layout.addLayout(button_row)

        def copy_info():
            QApplication.clipboard().setText(info_text.toPlainText())

        def copy_json():
            payload = {
                "resource": "ecs",
                "account_name": profile,
                "account_id": account_id,
                "region": region,
                "type": resource_type,
                "base": {k: v for k, v in base.items() if not k.startswith("_")},
                "tags": tags,
            }
            if resource_arn:
                payload["arn"] = resource_arn

            def _json_default(obj):
                if hasattr(obj, "isoformat"):
                    return obj.isoformat()
                return str(obj)

            QApplication.clipboard().setText(json.dumps(payload, indent=2, sort_keys=True, default=_json_default))

        copy_button.clicked.connect(copy_info)
        copy_json_button.clicked.connect(copy_json)
        close_button.clicked.connect(dialog.accept)
        self._present_resource_info(dialog, target)

    def _show_ecs_context_menu(self, level, position):
        self._show_drill_menu("ecs", level, position)

    def _show_drill_menu(self, resource, level, position):
        columns = getattr(self, f"_{resource}_lists")
        list_widget = columns.get(level)
        if list_widget is None:
            return
        item = list_widget.itemAt(position)
        if item and not item.isSelected():
            list_widget.setCurrentItem(item)
        menu = QMenu(list_widget)
        self._populate_drill_menu(menu, resource, level, bool(item))
        if item is not None:
            self._append_bookmark_action(menu, next(self._resource_bookmarks(resource, level, [item]), None))
        menu.exec(list_widget.viewport().mapToGlobal(position))

    def _populate_drill_menu(self, menu, resource, level, has_item, bookmark=None):
        add = self._resource_menu_adder(menu, has_item, bookmark)
        caption = partial(menu_label, self.settings)
        if level == "container":
            button = getattr(self, f"{resource}_connect_button")
            add(
                caption(emojis.CONNECT, strings.CONNECT),
                getattr(self, f"{resource}_connect_to_container"),
                button,
                self._bookmark_can_connect,
                copy_on_ctrl=True,
            )
            add(
                (
                    caption(emojis.CLIPBOARD, strings.COPY_AWS_COMMAND)
                    if resource == "ecs"
                    else caption(emojis.COMMAND, strings.COPY_KUBECTL)
                ),
                getattr(self, f"{resource}_copy_connect_command"),
                button,
                self._bookmark_can_connect,
            )
            menu.addSeparator()
        add(caption(emojis.INFO, strings.INFO), partial(getattr(self, f"_show_{resource}_resource_info"), level))

    def setup_ec2_tab(self):
        """Create the EC2 tab controls and layout."""
        self.ec2_widget = QWidget()
        ec2_layout = QVBoxLayout(self.ec2_widget)
        search_layout = QHBoxLayout()
        self.ec2_search_entry = QLineEdit()
        self._configure_search_field(self.ec2_search_entry, "🔍︎ Type to filter…")
        self.ec2_search_entry.textChanged.connect(self.on_ec2_search)
        self.ec2_search_entry.returnPressed.connect(lambda: self._focus_first_tree_item(self.ec2_tree))
        search_layout.addWidget(self.ec2_search_entry)
        add_search_bookmark_button(search_layout, self.ec2_search_entry, partial(self._save_search_bookmark, "ec2"))
        self.ec2_count_label = QLabel()
        self.ec2_count_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.ec2_count_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        search_layout.addWidget(self.ec2_count_label)

        ec2_layout.addLayout(search_layout)

        self.ec2_tree = ResourceTreeWidget()
        self.ec2_tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._setup_resource_tree(
            "ec2",
            self.ec2_tree,
            ["Name", "Instance ID", "State", "Instance Type", "Launch Time", "Availability Zone", "Private IP"],
        )
        self._update_flat_resource_count("ec2")
        self.ec2_tree.itemSelectionChanged.connect(self.update_ec2_action_buttons)
        self.ec2_tree.itemDoubleClicked.connect(self.ec2_connect_to_instance)
        self.ec2_tree.set_filter_field(self.ec2_search_entry)
        ec2_layout.addWidget(self.ec2_tree)

        button_layout = QHBoxLayout()
        self.ec2_connect_button = QPushButton()
        self.ec2_connect_button.clicked.connect(self.ec2_connect_to_instance)
        self.ec2_connect_button.setEnabled(False)
        button_layout.addWidget(self.ec2_connect_button)
        self.ec2_alternate_connect_button = QPushButton()
        self.ec2_alternate_connect_button.clicked.connect(partial(self.ec2_connect_to_instance, alternate=True))
        self.ec2_alternate_connect_button.setEnabled(False)
        button_layout.addWidget(self.ec2_alternate_connect_button)

        self.ec2_port_forward_button = action_button(emojis.PORT_FORWARD, strings.PORT_FORWARD)
        self.ec2_port_forward_button.clicked.connect(self.ec2_open_port_forward)
        self.ec2_port_forward_button.setEnabled(False)
        button_layout.addWidget(self.ec2_port_forward_button)

        self.start_ec2_button = action_button(emojis.START, strings.START)
        self.start_ec2_button.clicked.connect(self.ec2_start_instance)
        self.start_ec2_button.setEnabled(False)
        button_layout.addWidget(self.start_ec2_button)

        self.stop_ec2_button = action_button(emojis.STOP, strings.STOP)
        self.stop_ec2_button.clicked.connect(self.ec2_stop_instance)
        self.stop_ec2_button.setEnabled(False)
        button_layout.addWidget(self.stop_ec2_button)

        self.ec2_info_button = action_button(emojis.INFO, strings.INFO)
        self.ec2_info_button.clicked.connect(partial(self.show_resource_info, "ec2"))
        self.ec2_info_button.setEnabled(False)
        button_layout.addWidget(self.ec2_info_button)
        self.ec2_bookmark_button = self._add_resource_bookmark_button(button_layout, "ec2")

        button_layout.addStretch()
        ec2_layout.addLayout(button_layout)

        self.ec2_sftp_bar = QWidget(self.ec2_widget)
        sftp_layout = QHBoxLayout(self.ec2_sftp_bar)
        sftp_layout.setContentsMargins(0, 0, 0, 0)
        self.ec2_sftp_button = action_button(emojis.BROWSE, strings.SFTP, tooltip=strings.CONNECT_SFTP_TOOLTIP)
        self.ec2_sftp_button.clicked.connect(self.ec2_open_sftp)
        self.ec2_sftp_download = action_button(emojis.DOWNLOAD, f"{strings.DOWNLOAD}...")
        self.ec2_sftp_download.clicked.connect(partial(self.ec2_transfer_sftp, upload=False))
        self.ec2_sftp_upload = action_button(emojis.UPLOAD, f"{strings.UPLOAD}...")
        self.ec2_sftp_upload.clicked.connect(partial(self.ec2_transfer_sftp, upload=True))
        for button in (self.ec2_sftp_button, self.ec2_sftp_download, self.ec2_sftp_upload):
            button.setEnabled(False)
            sftp_layout.addWidget(button)
        sftp_layout.addStretch()
        ec2_layout.addWidget(self.ec2_sftp_bar)
        self._apply_ec2_connection_settings()

        self._add_resource_tab(self.ec2_widget, "ec2")

    def setup_rds_tab(self):
        """Create the RDS tab controls and layout."""
        self.rds_widget = QWidget()
        rds_layout = QVBoxLayout(self.rds_widget)
        search_layout = QHBoxLayout()
        self.rds_search_entry = QLineEdit()
        self._configure_search_field(self.rds_search_entry, "🔍︎ Type to filter…")
        self.rds_search_entry.textChanged.connect(self.on_rds_search)
        self.rds_search_entry.returnPressed.connect(lambda: self._focus_first_tree_item(self.rds_tree))
        search_layout.addWidget(self.rds_search_entry)
        add_search_bookmark_button(search_layout, self.rds_search_entry, partial(self._save_search_bookmark, "rds"))
        self.rds_count_label = QLabel()
        self.rds_count_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.rds_count_label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Preferred)
        search_layout.addWidget(self.rds_count_label)

        rds_layout.addLayout(search_layout)

        self.rds_tree = ResourceTreeWidget()
        self.rds_tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._setup_resource_tree(
            "rds",
            self.rds_tree,
            ["DB identifier", "Status", "Engine", "EngineVersion", "DB Class", "ARN", "Endpoint", "Endpoint Port"],
        )
        self._update_flat_resource_count("rds")
        self.rds_tree.itemSelectionChanged.connect(self.update_rds_action_buttons)
        self.rds_tree.itemDoubleClicked.connect(self.rds_open_port_forward)
        self.rds_tree.set_filter_field(self.rds_search_entry)
        rds_layout.addWidget(self.rds_tree)

        button_layout = QHBoxLayout()
        self.rds_port_forward_button = action_button(emojis.PORT_FORWARD, strings.PORT_FORWARD)
        self.rds_port_forward_button.clicked.connect(self.rds_open_port_forward)
        self.rds_port_forward_button.setEnabled(False)
        button_layout.addWidget(self.rds_port_forward_button)

        self.start_rds_button = action_button(emojis.START, strings.START)
        self.start_rds_button.clicked.connect(self.rds_start_instance)
        self.start_rds_button.setEnabled(False)
        button_layout.addWidget(self.start_rds_button)

        self.stop_rds_button = action_button(emojis.STOP, strings.STOP)
        self.stop_rds_button.clicked.connect(self.rds_stop_instance)
        self.stop_rds_button.setEnabled(False)
        button_layout.addWidget(self.stop_rds_button)

        self.rds_info_button = action_button(emojis.INFO, strings.INFO)
        self.rds_info_button.clicked.connect(partial(self.show_resource_info, "rds"))
        self.rds_info_button.setEnabled(False)
        button_layout.addWidget(self.rds_info_button)
        self.rds_bookmark_button = self._add_resource_bookmark_button(button_layout, "rds")

        button_layout.addStretch()
        rds_layout.addLayout(button_layout)
        self._add_resource_tab(self.rds_widget, "rds")

    def setup_ecs_tab(self):
        """Create the ECS tab with four drill-down list columns."""
        self.ecs_widget = QWidget()
        ecs_layout = QVBoxLayout(self.ecs_widget)

        # Search bar
        search_layout = QHBoxLayout()
        self.ecs_search_entry = QLineEdit()
        self._configure_search_field(self.ecs_search_entry, "🔍︎ Type to filter…")
        self.ecs_search_entry.textChanged.connect(self.on_ecs_search)
        search_layout.addWidget(self.ecs_search_entry)
        add_search_bookmark_button(search_layout, self.ecs_search_entry, partial(self._save_search_bookmark, "ecs"))
        ecs_layout.addLayout(search_layout)

        # Four-column drill-down lists
        columns_layout = QHBoxLayout()
        self._ecs_lists = {}
        self._ecs_level_labels = {}
        self._ecs_items_data = {"cluster": [], "service": [], "task": [], "container": []}
        self._ecs_drilling = False
        self._ecs_drill_cache = {}  # {profile:region -> {ARN -> child items}}
        self._ecs_last_focused_level = "cluster"
        for level in ("cluster", "service", "task", "container"):
            frame = QVBoxLayout()
            label = QLabel(f"{level.capitalize()} (0)")
            label.setStyleSheet("font-weight: bold;")
            self._ecs_level_labels[level] = label
            frame.addWidget(label)
            list_widget = TruncationTooltipListWidget()
            list_widget.setSortingEnabled(True)
            list_widget.setMinimumHeight(80)
            list_widget.set_filter_field(self.ecs_search_entry)
            if level == "container":
                list_widget.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
            self._ecs_lists[level] = list_widget
            frame.addWidget(list_widget, 1)
            columns_layout.addLayout(frame)

        self._track_drill_selection("ecs", self._ecs_lists, self._set_ecs_focused_level)

        # Single-click / select shows cached children
        self._ecs_lists["cluster"].currentItemChanged.connect(self._ecs_select_cluster)
        self._ecs_lists["service"].currentItemChanged.connect(self._ecs_select_service)
        self._ecs_lists["task"].currentItemChanged.connect(self._ecs_select_task)

        # Double-click / Enter on a column forces a fresh fetch
        self._ecs_lists["cluster"].itemActivated.connect(self._ecs_drill_services)
        self._ecs_lists["service"].itemActivated.connect(self._ecs_drill_tasks)
        self._ecs_lists["task"].itemActivated.connect(self._ecs_drill_containers)

        # Selection change updates action buttons
        self._ecs_lists["container"].itemSelectionChanged.connect(self.update_ecs_action_buttons)
        # Double-click a container connects
        self._ecs_lists["container"].itemActivated.connect(self.ecs_connect_to_container)

        # Context menu on all ECS lists
        for level in ("cluster", "service", "task", "container"):
            lw = self._ecs_lists[level]
            lw.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            lw.customContextMenuRequested.connect(partial(self._show_ecs_context_menu, level))

        ecs_layout.addLayout(columns_layout, 1)

        # Action buttons
        button_layout = QHBoxLayout()
        self.ecs_connect_button = action_button(
            emojis.CONNECT,
            strings.CONNECT,
            tooltip="Open an ECS exec session in a terminal.\nCtrl-click to copy the AWS connect command.",
        )
        self.ecs_connect_button.clicked.connect(self.ecs_connect_to_container)
        self.ecs_connect_button.setEnabled(False)
        button_layout.addWidget(self.ecs_connect_button)

        self.ecs_info_button = action_button(emojis.INFO, strings.INFO)
        self.ecs_info_button.clicked.connect(partial(self.show_resource_info, "ecs"))
        self.ecs_info_button.setEnabled(False)
        button_layout.addWidget(self.ecs_info_button)
        self.ecs_bookmark_button = self._add_resource_bookmark_button(button_layout, "ecs")

        button_layout.addStretch()
        ecs_layout.addLayout(button_layout)
        self._add_resource_tab(self.ecs_widget, "ecs")

    def _initialize_after_show(self):
        """Load profiles/regions and trigger the initial refresh."""
        self.load_profiles()
        load_context = self._begin_automatic_load(
            (self._current_profile_name() or default_profile, self._initial_region())
        )
        self.load_regions(load_context=load_context)
        # Derive the minimum window width from the toolbar's actual content after
        # both combos have received their data-driven fixed widths.
        QTimer.singleShot(0, self._update_minimum_window_width)
        self._initializing = False
        QTimer.singleShot(0, partial(self.refresh_views, load_context=load_context))
        self._credential_check_timer = QTimer(self)
        self._credential_check_timer.setInterval(60_000)  # check every 60 s
        self._credential_check_timer.timeout.connect(self._check_expiry_warning)
        self._credential_check_timer.start()

    def new_aws_session(self, profile=default_profile, region=default_region):
        """Create and store a new boto3 session for the selected profile/region."""
        try:
            aws_session = self._create_aws_session(profile, region)
        except botocore.exceptions.ProfileNotFound:
            logger.debug("AWS profile %s is not configured yet", profile)
            aws_session = None
        self.aws_session = aws_session
        return aws_session

    def _create_aws_session(self, profile, region):
        return create_session(profile, region, aws_bin=self._ensure_aws_cli_path(prompt=False))

    def init_settings(self):
        """Load settings, apply defaults, validate, and configure logging."""
        if not os.path.exists(settings_path):
            os.makedirs(settings_path, 0o770)
        settings = self.load_settings()
        merged = copy.deepcopy(DEFAULT_SETTINGS)
        if isinstance(settings, dict):
            self._deep_update_settings(merged, settings)
        stored_platform = str(merged.get("terminal", {}).get("platform", "")).strip()
        current_platform = sys.platform
        if not stored_platform or stored_platform != current_platform:
            merged["terminal"]["priority"] = DEFAULT_TERMINAL_PRIORITY
        merged["terminal"]["platform"] = current_platform
        if not isinstance(merged.get("terminal", {}).get("priority"), list) or not merged["terminal"]["priority"]:
            merged["terminal"]["priority"] = DEFAULT_TERMINAL_PRIORITY
        try:
            merged["aws"]["sso_max_workers"] = max(1, int(merged.get("aws", {}).get("sso_max_workers", 8)))
        except (TypeError, ValueError):
            merged["aws"]["sso_max_workers"] = 8
        merged["logging"]["debug"] = bool(merged.get("logging", {}).get("debug", False))
        merged["aws"]["cli_path"] = normalize_aws_cli_path(merged.get("aws", {}).get("cli_path", ""))
        if merged["aws"]["cli_path"] and not is_valid_aws_cli_path(merged["aws"]["cli_path"]):
            merged["aws"]["cli_path"] = ""
        merged["aws"]["auto_refresh_resources"] = bool(merged.get("aws", {}).get("auto_refresh_resources", False))
        raw_logging = settings.get("logging") if isinstance(settings, dict) else None
        has_log_file = isinstance(raw_logging, dict) and "file" in raw_logging
        if has_log_file:
            merged["logging"]["file"] = str(merged.get("logging", {}).get("file", "")).strip()
        else:
            merged["logging"]["file"] = ""
        try:
            merged["logging"]["max_bytes"] = max(
                0, int(merged.get("logging", {}).get("max_bytes", DEFAULT_SETTINGS["logging"]["max_bytes"]))
            )
        except (TypeError, ValueError):
            merged["logging"]["max_bytes"] = DEFAULT_SETTINGS["logging"]["max_bytes"]
        try:
            merged["logging"]["backup_count"] = max(
                0, int(merged.get("logging", {}).get("backup_count", DEFAULT_SETTINGS["logging"]["backup_count"]))
            )
        except (TypeError, ValueError):
            merged["logging"]["backup_count"] = DEFAULT_SETTINGS["logging"]["backup_count"]
        merged["logging"]["rotate_on_start"] = bool(merged.get("logging", {}).get("rotate_on_start", True))
        merged["window"]["single_instance"] = bool(merged.get("window", {}).get("single_instance", True))
        merged["window"]["remember_size"] = bool(merged.get("window", {}).get("remember_size", True))
        merged["window"]["use_systray"] = bool(merged.get("window", {}).get("use_systray", False))
        for key, (_, options) in _WINDOW_APPEARANCES.items():
            appearance = merged["window"][key]
            if not isinstance(appearance, str) or appearance not in options:
                logger.warning("Invalid window.%s in settings file %s; using default", key, settings_file)
                merged["window"][key] = DEFAULT_SETTINGS["window"][key]
        window_size = merged.get("window", {}).get("size")
        if not isinstance(window_size, (list, tuple)) or len(window_size) != 2:
            window_size = []
        else:
            try:
                width = int(window_size[0])
                height = int(window_size[1])
            except (TypeError, ValueError):
                width, height = 0, 0
            if width <= 0 or height <= 0:
                window_size = []
            else:
                window_size = [width, height]
        merged["window"]["size"] = window_size
        if os.name == "nt":
            merged["terminal"]["disable_flow_control"] = False
        else:
            merged["terminal"]["disable_flow_control"] = bool(
                merged.get("terminal", {}).get("disable_flow_control", False)
            )
        column_prefs = merged.get("resources", {}).get("column_prefs")
        if not isinstance(column_prefs, dict):
            column_prefs = {}
        for resource in ("ec2", "rds", "ecs", "bookmarks"):
            entry = column_prefs.get(resource)
            if not isinstance(entry, dict):
                entry = {}
            # Discard legacy blob-based format; keep only structured keys
            if "header_state" in entry or "customized" in entry:
                entry = {}
            sanitized = {}
            for key in ("column_widths", "column_order", "hidden_columns", "sort_column", "sort_ascending"):
                if key in entry:
                    sanitized[key] = entry[key]
            column_prefs[resource] = sanitized
        merged["resources"]["column_prefs"] = column_prefs
        bulk_warning = merged.get("resources", {}).get("bulk_action_warning", {})
        if not isinstance(bulk_warning, dict):
            bulk_warning = {}
        bulk_warning["enabled"] = bool(bulk_warning.get("enabled", True))
        try:
            bulk_warning["threshold"] = max(1, int(bulk_warning.get("threshold", 10)))
        except (TypeError, ValueError):
            bulk_warning["threshold"] = 10
        merged["resources"]["bulk_action_warning"] = bulk_warning
        # EKS settings
        eks_raw = merged.get("eks", {})
        kubectl_path = normalize_aws_cli_path(eks_raw.get("kubectl_path", ""))
        if kubectl_path and not is_valid_aws_cli_path(kubectl_path):
            kubectl_path = ""
        merged.setdefault("eks", {})["kubectl_path"] = kubectl_path
        # Auto-detect enabled state when the key is absent from the persisted file
        raw_eks_persisted = (settings or {}).get("eks") if isinstance(settings, dict) else None
        eks_enabled_explicit = isinstance(raw_eks_persisted, dict) and "enabled" in raw_eks_persisted
        if not eks_enabled_explicit:
            merged["eks"]["enabled"] = bool(kubectl_path or detect_cli_path("kubectl"))
        else:
            merged["eks"]["enabled"] = bool(eks_raw.get("enabled", True))
        merged["ssh"] = normalize_ssh_settings(merged["ssh"])
        # S3 settings
        s3_raw = merged.get("s3", {})
        merged.setdefault("s3", {})["enabled"] = bool(s3_raw.get("enabled", True))
        item_order = s3_raw.get("item_order", DEFAULT_SETTINGS["s3"]["item_order"])
        if item_order not in ("folders_first", "files_first", "mixed"):
            logging.warning("Invalid s3.item_order in settings file %s; using default", settings_file)
            item_order = DEFAULT_SETTINGS["s3"]["item_order"]
        merged["s3"]["item_order"] = item_order
        try:
            merged["s3"]["max_concurrent_transfers"] = max(1, min(32, int(s3_raw.get("max_concurrent_transfers", 8))))
        except (TypeError, ValueError):
            merged["s3"]["max_concurrent_transfers"] = 8
        download_dir = str(s3_raw.get("default_download_dir", "")).strip()
        if download_dir and not os.path.isdir(os.path.expanduser(download_dir)):
            download_dir = ""
        merged["s3"]["default_download_dir"] = download_dir
        merged["bookmarks"] = normalize_bookmark_settings(merged.get("bookmarks"))
        self.settings = merged
        self._configure_logging()

    def _configure_logging(self):
        """Configure stdout and rotating file logging based on settings."""
        configure_root_logging(self.settings, rotate_once=not self._logging_initialized)
        self._logging_initialized = True

    def load_settings(self):
        """Load persisted settings if available."""
        if os.path.exists(settings_file):
            try:
                with open(settings_file, "r") as handle:
                    settings = json.load(handle)
                    return settings
            except (json.JSONDecodeError, ValueError):
                logging.warning("Failed to parse settings file %s; using defaults", settings_file)
        return None

    def _deep_update_settings(self, base, updates):
        for key, value in (updates or {}).items():
            if isinstance(value, dict) and isinstance(base.get(key), dict):
                self._deep_update_settings(base[key], value)
            else:
                base[key] = value

    def _add_resource_tab(self, widget: QWidget, key: str):
        index = self.tab_widget.addTab(widget, "")
        self._tab_keys[widget] = key
        self._update_tab_label(key, index, loading=False)

    def _update_tab_label(self, key: str, index: int, *, loading: bool):
        if index < 0:
            return
        symbol, label = _RESOURCE_TAB_LABELS[key]
        appearance = self.settings.get("window", {}).get("tab_appearance", DEFAULT_LABEL_APPEARANCE)
        name = strings.TAB_LOADING.format(name=label) if loading else label
        if loading:
            symbol = f"{symbol} {emojis.STATUS_LOADING}" if appearance == "symbol_only" else emojis.STATUS_LOADING
        caption = format_label(symbol, name if appearance == "text_only" else label, appearance)
        self.tab_widget.setTabText(index, caption)
        self.tab_widget.setTabToolTip(index, name if appearance == "symbol_only" else "")
        self.tab_widget.tabBar().setAccessibleTabName(index, name)

    def _update_tab_appearance(self):
        for widget, key in self._tab_keys.items():
            self._update_tab_label(key, self.tab_widget.indexOf(widget), loading=key in self._loading_tabs)

    def _set_tab_loading(self, key, loading):
        """Show or clear the loading indicator on a tab."""
        if loading:
            self._loading_tabs.add(key)
        else:
            self._loading_tabs.discard(key)
        widget = next((w for w, k in self._tab_keys.items() if k == key), None)
        if widget is not None:
            self._update_tab_label(key, self.tab_widget.indexOf(widget), loading=loading)

    def _apply_saved_tab_order(self):
        """Reorder tabs according to the saved user preference."""
        saved_order = self.settings.get("window", {}).get("tab_order", [])
        if not saved_order:
            return
        key_to_widget = {v: k for k, v in self._tab_keys.items()}
        desired = [key_to_widget[k] for k in saved_order if k in key_to_widget]
        for target_idx, widget in enumerate(desired):
            current_idx = self.tab_widget.indexOf(widget)
            if current_idx != target_idx:
                self.tab_widget.tabBar().moveTab(current_idx, target_idx)

    def _restore_active_tab(self):
        """Switch to the tab that was active in the previous session."""
        saved_key = self.settings.get("window", {}).get("active_tab", "")
        if not saved_key:
            return
        key_to_widget = {v: k for k, v in self._tab_keys.items()}
        widget = key_to_widget.get(saved_key)
        if widget is not None:
            idx = self.tab_widget.indexOf(widget)
            if idx >= 0:
                self.tab_widget.setCurrentIndex(idx)
                if saved_key == "bookmarks" and self.bookmarks_widget.selected() is None:
                    self._focus_first_tree_item(self.bookmarks_widget.tree)

    def _on_tab_moved(self, from_idx, to_idx):
        """Persist the new tab order after the user drags a tab."""
        order = [
            self._tab_keys[self.tab_widget.widget(i)]
            for i in range(self.tab_widget.count())
            if self.tab_widget.widget(i) in self._tab_keys
        ]
        self.settings.setdefault("window", {})["tab_order"] = order
        self.save_settings()

    def save_settings(self, save_window_size=False):
        """Persist current settings to disk."""
        if not self.settings.get("window", {}).get("remember_size", True):
            self.settings["window"]["size"] = []
        elif save_window_size:
            size = self.size()
            self.settings["window"]["size"] = [int(size.width()), int(size.height())]
        self.settings["aws"]["profile"] = self._current_profile_name()
        _ridx = self.region_combo.currentIndex()
        self.settings["aws"]["region"] = (
            self.region_combo.itemData(_ridx, Qt.ItemDataRole.UserRole)
            if _ridx >= 0
            else self.region_combo.currentText()
        )
        settings = {
            "aws": self.settings.get("aws", {}),
            "eks": self.settings.get("eks", {}),
            "s3": self.settings.get("s3", {}),
            "bookmarks": self.settings.get("bookmarks", {}),
            "ssh": self.settings.get("ssh", {}),
            "terminal": self.settings.get("terminal", {}),
            "logging": self.settings.get("logging", {}),
            "window": self.settings.get("window", {}),
            "resources": self.settings.get("resources", {}),
            "port_forward": self.settings.get("port_forward", {}),
        }
        log_file = settings.get("logging", {}).get("file", "")
        if not log_file or log_file == DEFAULT_SETTINGS["logging"]["file"]:
            settings.get("logging", {}).pop("file", None)
        if os.name == "nt":
            settings.get("terminal", {}).pop("disable_flow_control", None)
        write_settings(settings, settings_file, sort_keys=True)

    def _save_bookmarks(self, entries: list[Bookmark], *, skip_confirmation: bool = False) -> bool:
        previous = self.settings
        self.settings = copy.deepcopy(previous)
        self.settings["bookmarks"]["items"] = [entry.record() for entry in entries]
        if skip_confirmation:
            self.settings["bookmarks"]["confirm_removal"] = False
        try:
            self.save_settings()
        except OSError as error:
            self.settings = previous
            logger.warning("Unable to save settings to %s: %s", settings_file, error)
            self._show_non_modal_message(strings.BOOKMARKS, strings.SETTINGS_SAVE_FAILED.format(error=error))
            return False
        return True

    def _remove_bookmarks(self, bookmarks: list[Bookmark], *, bulk: bool = False) -> None:
        view = self.bookmarks_widget
        in_bookmarks = self._current_tab_key() == "bookmarks"
        if not bookmarks or bulk != (in_bookmarks and view.removal.active):
            return
        keys = {bookmark.key for bookmark in bookmarks}
        skip_confirmation = False
        if bulk or (in_bookmarks and self.settings["bookmarks"]["confirm_removal"]):
            if bulk:
                title = strings.BOOKMARK_REMOVE_SELECTED
                text = (
                    strings.BOOKMARK_REMOVE_ONE_SELECTED_CONFIRMATION
                    if len(keys) == 1
                    else strings.BOOKMARK_REMOVE_SELECTED_CONFIRMATION.format(count=len(keys))
                )
            else:
                title = strings.REMOVE_BOOKMARK
                text = strings.BOOKMARK_REMOVE_CONFIRMATION.format(name=bookmarks[0].name)
            dialog = QMessageBox(
                QMessageBox.Icon.Question,
                title,
                f"{text}\n\n{strings.BOOKMARK_REMOVE_LOCAL_ONLY}",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                self,
            )
            dialog.setTextFormat(Qt.TextFormat.PlainText)
            dialog.setDefaultButton(QMessageBox.StandardButton.Cancel)
            checkbox = None
            if not bulk:
                checkbox = QCheckBox(strings.DONT_SHOW_AGAIN, dialog)
                dialog.setCheckBox(checkbox)
            confirmed = dialog.exec() == QMessageBox.StandardButton.Yes
            skip_confirmation = checkbox is not None and checkbox.isChecked()
            dialog.deleteLater()
            if not confirmed or (bulk and (not view.removal.active or self._current_tab_key() != "bookmarks")):
                return
        if not keys <= {entry.key for entry in view.entries}:
            self._show_non_modal_message(strings.BOOKMARKS, strings.BOOKMARK_NOT_SAVED)
            return
        selected = view.selected()
        keep = selected if selected is not None and selected.key not in keys else None
        if in_bookmarks and not bulk and selected is not None and keep is None:
            item = view.tree.selectedItems()[0]
            neighbor = view.tree.itemBelow(item) or view.tree.itemAbove(item)
            if neighbor is not None:
                keep = neighbor.data(0, Qt.ItemDataRole.UserRole)
        entries = [entry for entry in view.entries if entry.key not in keys]
        if self._save_bookmarks(entries, skip_confirmation=skip_confirmation):
            if in_bookmarks and view.isVisible():
                view.tree.setFocus()
            view.set_entries(entries, keep)

    def _bookmark_tab(self, bookmark: Bookmark) -> QWidget | None:
        widget = next((widget for widget, key in self._tab_keys.items() if key == bookmark.resource), None)
        index = self.tab_widget.indexOf(widget) if widget is not None else -1
        return widget if index >= 0 and self.tab_widget.isTabVisible(index) else None

    def _bookmark_notice(self, bookmark: Bookmark, reason: str | Exception):
        message = strings.BOOKMARK_UNAVAILABLE
        if isinstance(reason, Exception) and bookmark_target_missing(reason):
            message = f"{strings.BOOKMARK_NOT_FOUND}\n\n{strings.BOOKMARK_REMOVE_HINT}"
        self._show_non_modal_message(strings.BOOKMARKS, message, detailed_text=f"{bookmark.details}\n\n{reason}")

    def _bookmark_unavailable(self, bookmark: Bookmark) -> str | None:
        index = self.account_combo.findData(bookmark.profile, Qt.ItemDataRole.UserRole)
        if index < 0:
            return strings.BOOKMARK_PROFILE_MISSING
        account_id = self.account_combo.itemData(index, Qt.ItemDataRole.UserRole + 1)
        if bookmark.account_id and account_id and bookmark.account_id != account_id:
            return strings.BOOKMARK_ACCOUNT_CHANGED
        if self._bookmark_tab(bookmark) is None:
            return strings.BOOKMARK_TAB_DISABLED
        return None

    def _bookmark_listings(self, bookmark: Bookmark) -> BookmarkListings:
        scope = self._resource_cache_key(*bookmark.context)
        cached = BookmarkListings()
        entry = self._resource_cache.get(bookmark.resource, {}).get(scope, {})
        if bookmark.resource == "s3":
            cached.s3 = entry.copy()
        else:
            cached.root = entry.get("items")
            if bookmark.resource in DRILL_LEVELS:
                cached.drill = getattr(self, f"_{bookmark.resource}_drill_cache").get(scope, {}).copy()
        return cached

    def _resolve_bookmark(
        self, bookmark: Bookmark, on_done, on_error, *, interactive, force, is_current, navigate=False
    ):
        if reason := self._bookmark_unavailable(bookmark):
            on_error(RuntimeError(reason))
            return
        cached = self._bookmark_listings(bookmark) if navigate else BookmarkListings()

        def resolve():
            target = resolve_bookmark(self, bookmark, cached, verify_account=(interactive or force) and not navigate)
            if navigate and bookmark.resource == "s3" and target.s3_client is None:
                target.s3_client = self.s3_widget.make_client(*bookmark.context)
            return target

        def done(target):
            if not is_current():
                return
            if reason := self._bookmark_unavailable(bookmark):
                on_error(RuntimeError(reason))
            else:
                on_done(target)

        self._start_worker(
            resolve,
            done,
            strings.BOOKMARKS,
            strings.BOOKMARK_UNAVAILABLE,
            on_error=on_error,
            context=bookmark.context,
            handle_auth=interactive,
            silent=True,
            is_current=is_current,
        )

    def _append_bookmark_action(self, menu, bookmark: Bookmark | None):
        view = getattr(self, "bookmarks_widget", None)
        if bookmark is None or view is None:
            return
        saved = view.saved(bookmark)
        if bookmark.ephemeral and not saved and not self.settings["bookmarks"]["allow_ephemeral"]:
            return
        if not menu.isEmpty():
            menu.addSeparator()
        if saved and isinstance(menu, BookmarkMenu):
            action = menu.addAction(menu_label(self.settings, emojis.EDIT, strings.EDIT), view.edit_button.click)
            menu.watch(action, view.edit_button.isEnabled)
        emoji, label = (emojis.DELETE, strings.REMOVE_BOOKMARK_MENU) if saved else (emojis.BOOKMARK, strings.BOOKMARK)
        menu.addAction(menu_label(self.settings, emoji, label), lambda: view.toggle(bookmark))

    def _bookmark_account_id(self, context: ProfileRegion) -> str:
        return (
            self._account_id_cache.get(self._resource_cache_key(*context))
            or self.account_combo.currentData(Qt.ItemDataRole.UserRole + 1)
            or ""
        )

    def _save_search_bookmark(self, resource: Resource, query: str, *, s3_address: str | None = None):
        if not query.strip():
            return
        context = self.get_profile_region()
        account_id = self._bookmark_account_id(context)
        name, accepted = QInputDialog.getText(
            self, strings.BOOKMARK_SAVE_SEARCH, strings.BOOKMARK_SEARCH_NAME, text=query
        )
        if not accepted:
            return
        try:
            entry = bookmark_for_search(
                resource, context, query, name.strip() or query.strip(), account_id=account_id, s3_address=s3_address
            )
        except ValueError as error:
            self._show_non_modal_message(strings.BOOKMARKS, str(error))
            return
        view = self.bookmarks_widget
        if view.saved(entry):
            self._show_non_modal_message(strings.BOOKMARKS, strings.BOOKMARK_SEARCH_EXISTS)
        else:
            view.change([*view.entries, entry], view.selected())

    def _resource_bookmarks(
        self, resource: Resource, level: str, items: Iterable[QTreeWidgetItem | QListWidgetItem]
    ) -> Iterator[Bookmark]:
        if getattr(self, "bookmarks_widget", None) is None:
            return
        context = self.get_profile_region()
        if getattr(self, "_displayed_resource_contexts", {}).get(resource) != context:
            return
        role = Qt.ItemDataRole.UserRole
        parents = ()
        if resource in DRILL_LEVELS:
            columns = getattr(self, f"_{resource}_lists")
            levels = DRILL_LEVELS[resource]
            parents = tuple(
                current.data(role) or {} if (current := columns[parent].currentItem()) else {}
                for parent in levels[: levels.index(level)]
            )
        account_id = self._bookmark_account_id(context)
        for item in items:
            if item.isHidden() or not item.flags() & Qt.ItemFlag.ItemIsEnabled:
                continue
            row = item.data(0, role) if isinstance(item, QTreeWidgetItem) else item.data(role)
            if isinstance(row, dict) and (
                bookmark := bookmark_for_row(resource, level, context, row, parents=parents, account_id=account_id)
            ):
                yield bookmark

    def _track_drill_selection(self, resource, columns, set_focused_level):
        for level, column in columns.items():
            column.currentItemChanged.connect(lambda current, _previous, level=level: set_focused_level(level, current))
            column.itemClicked.connect(partial(set_focused_level, level))
            column.itemSelectionChanged.connect(partial(self._update_resource_bookmark_button, resource))

    def _add_resource_bookmark_button(self, layout: QHBoxLayout, resource: Resource) -> QPushButton:
        button = action_button(emojis.BOOKMARK, strings.BOOKMARK)
        button.setEnabled(False)
        button.clicked.connect(partial(self._bookmark_selected_resources, resource))
        layout.addWidget(button)
        return button

    def _selected_bookmark_additions(self, resource: Resource) -> list[Bookmark]:
        view = getattr(self, "bookmarks_widget", None)
        if view is None:
            return []
        if resource == "s3":
            selected = self.s3_widget.selected_bookmarks()
        elif resource in DRILL_LEVELS:
            level = getattr(self, f"_{resource}_last_focused_level")
            column = getattr(self, f"_{resource}_lists")[level]
            selected = self._resource_bookmarks(resource, level, column.selectedItems())
        else:
            selected = self._resource_bookmarks(resource, "instance", self._resource_trees[resource].selectedItems())
        allow_ephemeral = self.settings["bookmarks"]["allow_ephemeral"]
        saved = {entry.key for entry in view.entries}
        additions = {}
        for bookmark in selected:
            if bookmark.key not in saved and (allow_ephemeral or not bookmark.ephemeral):
                additions.setdefault(bookmark.key, bookmark)
        return list(additions.values())

    def _bookmark_selected_resources(self, resource: Resource):
        if additions := self._selected_bookmark_additions(resource):
            view = self.bookmarks_widget
            view.change([*view.entries, *additions], view.selected())

    def _update_resource_bookmark_button(self, resource: Resource):
        button = getattr(self, f"{resource}_bookmark_button", None)
        if button is not None:
            button.setEnabled(bool(self._selected_bookmark_additions(resource)))

    def _update_resource_bookmark_buttons(self):
        for resource in ("ec2", "ecs", "rds", "eks", "s3"):
            self._update_resource_bookmark_button(resource)

    def _bookmark_flat_allowed(self, target: ResolvedBookmark, *, action: str) -> bool:
        resource = target.bookmark.resource
        if action in ("start", "stop") and resource in self._bulk_actions_in_progress:
            return False
        return getattr(self, f"_{resource}_action_allowed")(target.base, action)

    def _bookmark_can_connect(self, target: ResolvedBookmark | None) -> bool:
        if target is None or not target.bookmark.connectable:
            return False
        resource = target.bookmark.resource
        if resource == "ec2":
            return self._ec2_action_allowed(target.base, "connect")
        allowed = self._ecs_action_allowed if resource == "ecs" else self._eks_action_allowed
        return allowed(target.ancestors[-1]["base"], target.base)

    def _cached_bookmark_connection(self, bookmark: Bookmark) -> ResolvedBookmark | None:
        return cached_connection_target(bookmark, self._bookmark_listings(bookmark))

    def _bookmark_connect_handler(self, bookmark: Bookmark):
        if bookmark.resource == "ec2":
            return self.ec2_connect_to_instance
        if bookmark.resource == "ecs":
            return self.ecs_connect_to_container
        return self.eks_connect_to_container

    def _connect_bookmark(self, bookmark: Bookmark, handler):
        if reason := self._bookmark_unavailable(bookmark):
            self._bookmark_notice(bookmark, reason)
        elif self._should_copy_connect_command():
            self.bookmarks_widget.resolve(lambda target: handler(target=target, copy=True))
        else:
            handler(target=bookmark, copy=False)

    def _launch_bookmark_connection(self, command, title, *, identity_check=None):
        connection = TerminalConnection(
            command, strings.BOOKMARK_REMOVE_HINT, identity_check, strings.BOOKMARK_POD_REPLACED
        )
        self.run_command_in_new_terminal(self._wrap_interactive_terminal_command(connection), terminal_title=title)

    def _show_bookmark_info(self, target: ResolvedBookmark):
        resource = target.bookmark.resource
        if resource == "s3":
            self.s3_widget.show_resource_info(target=target)
        else:
            self.show_resource_info(resource, target=target)

    def _on_settings_clicked(self):
        """Open settings dialog."""
        self.open_settings_dialog()

    def open_settings_dialog(self):
        """Open the tabbed settings dialog and persist changes if saved."""
        if getattr(self, "_terminal_availability", None) is None:
            self._terminal_availability = TerminalAvailabilityController(self)
        dialog = QDialog(self)
        dialog.setWindowTitle("Settings")
        dialog.setModal(True)
        dialog.setMinimumSize(640, 480)

        main_layout = QVBoxLayout(dialog)
        tab_widget = QTabWidget()
        main_layout.addWidget(tab_widget)

        # --- Window tab ---
        window_tab = QWidget()
        window_form = QFormLayout(window_tab)

        single_instance_checkbox = QCheckBox("Single instance only (restart required)")
        single_instance_checkbox.setChecked(bool(self.settings.get("window", {}).get("single_instance", True)))
        window_form.addRow("Single instance", single_instance_checkbox)

        remember_size_checkbox = QCheckBox("Remember window size")
        remember_size_checkbox.setChecked(bool(self.settings.get("window", {}).get("remember_size", True)))
        window_form.addRow("Window size", remember_size_checkbox)

        tray_checkbox = QCheckBox("Use system tray icon")
        tray_checkbox.setChecked(bool(self.settings.get("window", {}).get("use_systray", False)))
        window_form.addRow("System tray", tray_checkbox)

        appearance_combos: dict[str, QComboBox] = {}
        for key, (label, options) in _WINDOW_APPEARANCES.items():
            combo = QComboBox()
            for mode, caption in options.items():
                combo.addItem(caption, mode)
            combo.setCurrentIndex(combo.findData(self.settings.get("window", {}).get(key, DEFAULT_LABEL_APPEARANCE)))
            window_form.addRow(label, combo)
            appearance_combos[key] = combo

        tab_widget.addTab(window_tab, "Window")

        # --- AWS tab ---
        aws_tab = QWidget()
        aws_form = QFormLayout(aws_tab)

        aws_cli_layout = QHBoxLayout()
        aws_cli_input = QLineEdit()
        aws_cli_input.setText(self.settings.get("aws", {}).get("cli_path", ""))
        set_cli_path_hint(aws_cli_input, detect_cli_path("aws"))
        aws_cli_browse = action_button(emojis.BROWSE, strings.BROWSE)

        def browse_aws_cli():
            filename, _ = QFileDialog.getOpenFileName(self, "Select AWS CLI", aws_cli_input.text())
            if filename:
                aws_cli_input.setText(filename)

        aws_cli_browse.clicked.connect(browse_aws_cli)
        aws_cli_layout.addWidget(aws_cli_input)
        aws_cli_layout.addWidget(aws_cli_browse)
        aws_form.addRow("AWS CLI path", aws_cli_layout)

        workers_spin = QSpinBox()
        workers_spin.setMinimum(1)
        workers_spin.setMaximum(64)
        workers_spin.setValue(int(self.settings.get("aws", {}).get("sso_max_workers", 8)))
        aws_form.addRow("AWS SSO workers", workers_spin)

        auto_refresh_checkbox = QCheckBox("Auto refresh resources on account/region change")
        auto_refresh_checkbox.setChecked(bool(self.settings.get("aws", {}).get("auto_refresh_resources", False)))
        aws_form.addRow("Resource refresh", auto_refresh_checkbox)

        bulk_warning_settings = self.settings.get("resources", {}).get("bulk_action_warning", {})
        bulk_warning_checkbox = QCheckBox("Warn before large bulk actions")
        bulk_warning_checkbox.setChecked(bool(bulk_warning_settings.get("enabled", True)))
        aws_form.addRow("Bulk actions", bulk_warning_checkbox)

        bulk_warning_threshold_spin = QSpinBox()
        bulk_warning_threshold_spin.setMinimum(1)
        bulk_warning_threshold_spin.setMaximum(1000)
        bulk_warning_threshold_spin.setValue(int(bulk_warning_settings.get("threshold", 10)))
        bulk_warning_threshold_spin.setEnabled(bulk_warning_checkbox.isChecked())
        bulk_warning_checkbox.toggled.connect(bulk_warning_threshold_spin.setEnabled)
        aws_form.addRow("Bulk warning threshold", bulk_warning_threshold_spin)

        pf_auto_restart_checkbox = QCheckBox("Auto-restart port forwards by default")
        pf_auto_restart_checkbox.setChecked(
            bool(self.settings.get("port_forward", {}).get("auto_restart_default", False))
        )
        aws_form.addRow("Port fwd auto-restart", pf_auto_restart_checkbox)

        tab_widget.addTab(aws_tab, "AWS")

        # --- EKS tab ---
        eks_tab = QWidget()
        eks_form = QFormLayout(eks_tab)

        eks_enabled_checkbox = QCheckBox("Enable EKS cluster browser")
        eks_enabled_checkbox.setChecked(bool(self.settings.get("eks", {}).get("enabled", False)))
        eks_form.addRow("EKS", eks_enabled_checkbox)

        eks_kubectl_layout = QHBoxLayout()
        eks_kubectl_input = QLineEdit()
        eks_kubectl_input.setText(self.settings.get("eks", {}).get("kubectl_path", ""))
        set_cli_path_hint(eks_kubectl_input, detect_cli_path("kubectl"))
        eks_kubectl_input.setEnabled(eks_enabled_checkbox.isChecked())
        eks_kubectl_browse = action_button(emojis.BROWSE, strings.BROWSE)
        eks_kubectl_browse.setEnabled(eks_enabled_checkbox.isChecked())

        def browse_eks_kubectl():
            filename, _ = QFileDialog.getOpenFileName(self, "Select kubectl", eks_kubectl_input.text())
            if filename:
                eks_kubectl_input.setText(filename)

        eks_kubectl_browse.clicked.connect(browse_eks_kubectl)
        eks_enabled_checkbox.toggled.connect(eks_kubectl_input.setEnabled)
        eks_enabled_checkbox.toggled.connect(eks_kubectl_browse.setEnabled)
        eks_kubectl_layout.addWidget(eks_kubectl_input)
        eks_kubectl_layout.addWidget(eks_kubectl_browse)
        eks_form.addRow("kubectl path", eks_kubectl_layout)

        tab_widget.addTab(eks_tab, "EKS")

        # --- S3 tab ---
        s3_tab = QWidget()
        s3_form = QFormLayout(s3_tab)

        s3_enabled_checkbox = QCheckBox("Enable S3 file browser")
        s3_enabled_checkbox.setChecked(bool(self.settings.get("s3", {}).get("enabled", True)))
        s3_form.addRow("S3", s3_enabled_checkbox)

        s3_order_combo = QComboBox()
        s3_order_combo.addItem(strings.FOLDERS_FIRST, "folders_first")
        s3_order_combo.addItem(strings.FILES_FIRST, "files_first")
        s3_order_combo.addItem(strings.KEEP_MIXED, "mixed")
        s3_order_combo.setCurrentIndex(
            s3_order_combo.findData(self.settings.get("s3", {}).get("item_order", DEFAULT_SETTINGS["s3"]["item_order"]))
        )
        s3_order_combo.setToolTip(strings.DISPLAY_ORDER_HELP)
        s3_form.addRow(strings.DISPLAY_ORDER, s3_order_combo)

        s3_threads_spin = QSpinBox()
        s3_threads_spin.setMinimum(1)
        s3_threads_spin.setMaximum(32)
        s3_threads_spin.setValue(
            int(
                self.settings.get("s3", {}).get(
                    "max_concurrent_transfers",
                    DEFAULT_SETTINGS["s3"]["max_concurrent_transfers"],
                )
            )
        )
        s3_threads_spin.setToolTip("Number of parallel transfer threads for uploads/downloads/sync.")
        s3_form.addRow("Transfer threads", s3_threads_spin)

        s3_download_layout = QHBoxLayout()
        s3_download_input = QLineEdit()
        s3_download_input.setText(self.settings.get("s3", {}).get("default_download_dir", ""))
        s3_download_input.setPlaceholderText("Prompt each time when empty")
        s3_download_browse = action_button(emojis.BROWSE, strings.BROWSE)

        def browse_s3_download_dir():
            directory = QFileDialog.getExistingDirectory(
                self, "Select default download directory", s3_download_input.text()
            )
            if directory:
                s3_download_input.setText(directory)

        s3_download_browse.clicked.connect(browse_s3_download_dir)
        s3_download_layout.addWidget(s3_download_input)
        s3_download_layout.addWidget(s3_download_browse)
        s3_form.addRow("Default download dir", s3_download_layout)

        tab_widget.addTab(s3_tab, "S3")

        bookmarks_tab = QWidget(dialog)
        bookmarks_layout = QVBoxLayout(bookmarks_tab)
        connect_bookmarks_checkbox = QCheckBox(strings.BOOKMARK_CONNECT_DEFAULT)
        connect_bookmarks_checkbox.setChecked(self.settings["bookmarks"]["connect_on_double_click"])
        bookmarks_layout.addWidget(connect_bookmarks_checkbox)
        ephemeral_bookmarks_checkbox = QCheckBox(strings.BOOKMARK_EPHEMERAL)
        ephemeral_bookmarks_checkbox.setToolTip(strings.BOOKMARK_EPHEMERAL_TOOLTIP)
        ephemeral_bookmarks_checkbox.setChecked(self.settings["bookmarks"]["allow_ephemeral"])
        bookmarks_layout.addWidget(ephemeral_bookmarks_checkbox)
        confirm_bookmark_removal_checkbox = QCheckBox(strings.BOOKMARK_CONFIRM_REMOVAL)
        confirm_bookmark_removal_checkbox.setChecked(self.settings["bookmarks"]["confirm_removal"])
        confirm_bookmark_removal_checkbox.setToolTip(strings.BOOKMARK_CONFIRM_REMOVAL_TOOLTIP)
        bookmarks_layout.addWidget(confirm_bookmark_removal_checkbox)
        bookmarks_layout.addStretch()
        tab_widget.addTab(bookmarks_tab, strings.BOOKMARKS)

        ssh_tab = SSHSettingsTab(self.settings["ssh"])
        tab_widget.addTab(ssh_tab, strings.SSH)

        # --- Terminal tab ---
        terminal_tab = QWidget()
        terminal_form = QFormLayout(terminal_tab)

        # Load terminal configs (new format) or convert from legacy priority list.
        terminal_settings = self.settings.get("terminal", {})
        existing_configs = terminal_settings.get("configs")
        if not existing_configs:
            existing_configs = priority_to_terminal_configs(
                terminal_settings.get("priority", DEFAULT_TERMINAL_PRIORITY)
            )

        terminal_list_widget = TerminalListWidget(configs=existing_configs, availability=self._terminal_availability)
        terminal_form.addRow(strings.PRIORITY, terminal_list_widget)

        flow_control_checkbox = None
        if os.name != "nt":
            flow_control_checkbox = QCheckBox("Disable terminal flow control for interactive sessions")
            flow_control_checkbox.setChecked(bool(self.settings.get("terminal", {}).get("disable_flow_control", False)))
            terminal_form.addRow("Flow control", flow_control_checkbox)

        tab_widget.addTab(terminal_tab, "Terminal")

        # --- Logging tab ---
        logging_tab = QWidget()
        logging_form = QFormLayout(logging_tab)

        log_file_layout = QHBoxLayout()
        log_file_input = QLineEdit()
        log_file_input.setText(self.settings.get("logging", {}).get("file", ""))
        log_file_input.setPlaceholderText(str(DEFAULT_SETTINGS.get("logging", {}).get("file", "")))
        browse_button = action_button(emojis.BROWSE, strings.BROWSE)

        def browse_log_file():
            filename, _ = QFileDialog.getSaveFileName(self, "Select Log File", log_file_input.text())
            if filename:
                log_file_input.setText(filename)

        browse_button.clicked.connect(browse_log_file)
        log_file_layout.addWidget(log_file_input)
        log_file_layout.addWidget(browse_button)
        logging_form.addRow("Log file", log_file_layout)

        rotate_checkbox = QCheckBox("Rotate log on app start")
        rotate_checkbox.setChecked(bool(self.settings.get("logging", {}).get("rotate_on_start", True)))
        logging_form.addRow("Log rotation", rotate_checkbox)

        max_bytes_spin = QSpinBox()
        max_bytes_spin.setMinimum(0)
        max_bytes_spin.setMaximum(1024)
        max_bytes_spin.setValue(
            int(self.settings.get("logging", {}).get("max_bytes", DEFAULT_SETTINGS["logging"]["max_bytes"]))
            // (1024 * 1024)
        )
        max_bytes_spin.setSuffix(" MB")
        logging_form.addRow("Log max size", max_bytes_spin)

        backup_count_spin = QSpinBox()
        backup_count_spin.setMinimum(0)
        backup_count_spin.setMaximum(100)
        backup_count_spin.setValue(
            int(self.settings.get("logging", {}).get("backup_count", DEFAULT_SETTINGS["logging"]["backup_count"]))
        )
        logging_form.addRow("Log backups", backup_count_spin)

        debug_checkbox = QCheckBox("Enable debug logging")
        debug_checkbox.setChecked(bool(self.settings.get("logging", {}).get("debug", False)))
        logging_form.addRow("Debug", debug_checkbox)

        config_path_input = QLineEdit()
        config_path_input.setReadOnly(True)
        config_path_input.setText(str(settings_file))
        config_path_input.setToolTip("Config file location")
        logging_form.addRow("Config file", config_path_input)

        tab_widget.addTab(logging_tab, "Logging")

        # --- Bottom buttons ---
        bottom_row = QHBoxLayout()

        reset_tab_button = action_button(emojis.RESET, strings.RESET_TAB)
        reset_all_button = action_button(emojis.RESET_ALL, strings.RESET_ALL)

        def reset_defaults(tab=None):
            if tab is None or tab is window_tab:
                single_instance_checkbox.setChecked(bool(DEFAULT_SETTINGS["window"]["single_instance"]))
                remember_size_checkbox.setChecked(bool(DEFAULT_SETTINGS["window"]["remember_size"]))
                tray_checkbox.setChecked(bool(DEFAULT_SETTINGS["window"]["use_systray"]))
                for key, combo in appearance_combos.items():
                    combo.setCurrentIndex(combo.findData(DEFAULT_SETTINGS["window"][key]))
            if tab is None or tab is aws_tab:
                aws_cli_input.setText(str(DEFAULT_SETTINGS["aws"]["cli_path"]))
                workers_spin.setValue(int(DEFAULT_SETTINGS["aws"]["sso_max_workers"]))
                auto_refresh_checkbox.setChecked(bool(DEFAULT_SETTINGS["aws"]["auto_refresh_resources"]))
                default_bulk_warning = DEFAULT_SETTINGS["resources"]["bulk_action_warning"]
                bulk_warning_checkbox.setChecked(bool(default_bulk_warning["enabled"]))
                bulk_warning_threshold_spin.setValue(int(default_bulk_warning["threshold"]))
                pf_auto_restart_checkbox.setChecked(bool(DEFAULT_SETTINGS["port_forward"]["auto_restart_default"]))
            if tab is None or tab is eks_tab:
                eks_enabled_checkbox.setChecked(detect_cli_path("kubectl") is not None)
                eks_kubectl_input.setText("")
            if tab is None or tab is s3_tab:
                s3_enabled_checkbox.setChecked(bool(DEFAULT_SETTINGS["s3"]["enabled"]))
                s3_order_combo.setCurrentIndex(s3_order_combo.findData(DEFAULT_SETTINGS["s3"]["item_order"]))
                s3_threads_spin.setValue(int(DEFAULT_SETTINGS["s3"]["max_concurrent_transfers"]))
                s3_download_input.setText(str(DEFAULT_SETTINGS["s3"]["default_download_dir"]))
            if tab is None or tab is bookmarks_tab:
                connect_bookmarks_checkbox.setChecked(DEFAULT_SETTINGS["bookmarks"]["connect_on_double_click"])
                ephemeral_bookmarks_checkbox.setChecked(DEFAULT_SETTINGS["bookmarks"]["allow_ephemeral"])
                confirm_bookmark_removal_checkbox.setChecked(DEFAULT_SETTINGS["bookmarks"]["confirm_removal"])
            if tab is None or tab is ssh_tab:
                ssh_tab.set_settings(DEFAULT_SETTINGS["ssh"])
            if tab is None or tab is terminal_tab:
                terminal_list_widget.set_configs(DEFAULT_TERMINAL_CONFIGS)
                if flow_control_checkbox is not None:
                    flow_control_checkbox.setChecked(bool(DEFAULT_SETTINGS["terminal"]["disable_flow_control"]))
            if tab is None or tab is logging_tab:
                debug_checkbox.setChecked(bool(DEFAULT_SETTINGS["logging"]["debug"]))
                log_file_input.setText("")
                max_bytes_spin.setValue(int(DEFAULT_SETTINGS["logging"]["max_bytes"]) // (1024 * 1024))
                backup_count_spin.setValue(int(DEFAULT_SETTINGS["logging"]["backup_count"]))
                rotate_checkbox.setChecked(bool(DEFAULT_SETTINGS["logging"]["rotate_on_start"]))

        def reset_all_defaults():
            answer = QMessageBox.question(
                dialog,
                strings.RESET_ALL,
                strings.RESET_ALL_CONFIRMATION,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer == QMessageBox.StandardButton.Yes:
                reset_defaults()

        reset_tab_button.clicked.connect(lambda: reset_defaults(tab_widget.currentWidget()))
        reset_all_button.clicked.connect(reset_all_defaults)
        bottom_row.addWidget(reset_tab_button)
        bottom_row.addWidget(reset_all_button)
        bottom_row.addStretch()

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Apply
            | QDialogButtonBox.StandardButton.Cancel
        )
        set_button_label(buttons.button(QDialogButtonBox.StandardButton.Save), emojis.SAVE, strings.SAVE)
        set_button_label(buttons.button(QDialogButtonBox.StandardButton.Cancel), emojis.CANCEL, strings.CANCEL)
        apply_button = buttons.button(QDialogButtonBox.StandardButton.Apply)
        set_button_label(apply_button, emojis.OK, strings.APPLY, tooltip=strings.APPLY_TAB_TOOLTIP)
        bottom_row.addWidget(buttons)

        main_layout.addLayout(bottom_row)

        def apply_settings(tab: QWidget | None = None):
            updates = {}
            if tab is None or tab is ssh_tab:
                ssh_settings = ssh_tab.validated_settings()
                if ssh_settings is None:
                    tab_widget.setCurrentWidget(ssh_tab)
                    return
                updates["ssh"] = ssh_settings

            if tab is None or tab is logging_tab:
                log_file_value = log_file_input.text().strip()
                if log_file_value:
                    log_file_value = os.path.expanduser(log_file_value)
                    try:
                        Path(log_file_value).parent.mkdir(parents=True, exist_ok=True)
                    except OSError as error:
                        tab_widget.setCurrentWidget(logging_tab)
                        QMessageBox.warning(dialog, strings.SETTINGS, f"Unable to use log file path: {error}")
                        return
                updates["logging"] = {
                    "file": log_file_value,
                    "debug": debug_checkbox.isChecked(),
                    "max_bytes": max_bytes_spin.value() * 1024 * 1024,
                    "backup_count": backup_count_spin.value(),
                    "rotate_on_start": rotate_checkbox.isChecked(),
                }

            if tab is None or tab is aws_tab:
                aws_cli_value = normalize_aws_cli_path(aws_cli_input.text())
                if aws_cli_value and not is_valid_aws_cli_path(aws_cli_value):
                    tab_widget.setCurrentWidget(aws_tab)
                    QMessageBox.warning(dialog, strings.SETTINGS, "Selected AWS CLI path is not a valid file.")
                    return
                updates["aws"] = {
                    "cli_path": aws_cli_value,
                    "auto_refresh_resources": auto_refresh_checkbox.isChecked(),
                    "sso_max_workers": workers_spin.value(),
                }
                updates["resources"] = {
                    "bulk_action_warning": {
                        "enabled": bulk_warning_checkbox.isChecked(),
                        "threshold": bulk_warning_threshold_spin.value(),
                    }
                }
                updates["port_forward"] = {"auto_restart_default": pf_auto_restart_checkbox.isChecked()}

            if tab is None or tab is eks_tab:
                eks_kubectl_value = normalize_aws_cli_path(eks_kubectl_input.text())
                if eks_kubectl_value and not is_valid_aws_cli_path(eks_kubectl_value):
                    tab_widget.setCurrentWidget(eks_tab)
                    QMessageBox.warning(dialog, strings.SETTINGS, "Selected kubectl path is not a valid file.")
                    return
                eks_enabled = eks_enabled_checkbox.isChecked()
                if eks_enabled and not eks_kubectl_value and not detect_cli_path("kubectl"):
                    eks_kubectl_value = prompt_for_kubectl_path(dialog, "")
                    eks_enabled = bool(eks_kubectl_value)
                updates["eks"] = {"enabled": eks_enabled, "kubectl_path": eks_kubectl_value}

            if tab is None or tab is s3_tab:
                updates["s3"] = {
                    "enabled": s3_enabled_checkbox.isChecked(),
                    "item_order": s3_order_combo.currentData(),
                    "max_concurrent_transfers": s3_threads_spin.value(),
                    "default_download_dir": s3_download_input.text().strip(),
                }
            if tab is None or tab is bookmarks_tab:
                updates["bookmarks"] = {
                    "connect_on_double_click": connect_bookmarks_checkbox.isChecked(),
                    "allow_ephemeral": ephemeral_bookmarks_checkbox.isChecked(),
                    "confirm_removal": confirm_bookmark_removal_checkbox.isChecked(),
                }

            if tab is None or tab is terminal_tab:
                terminal_configs = terminal_list_widget.get_configs() or DEFAULT_TERMINAL_CONFIGS
                updates["terminal"] = {
                    "priority": [config["name"] for config in terminal_configs],
                    "configs": terminal_configs,
                    "platform": sys.platform,
                }
                if flow_control_checkbox is not None:
                    updates["terminal"]["disable_flow_control"] = flow_control_checkbox.isChecked()

            if tab is None or tab is window_tab:
                updates["window"] = {
                    "single_instance": single_instance_checkbox.isChecked(),
                    "remember_size": remember_size_checkbox.isChecked(),
                    "use_systray": tray_checkbox.isChecked(),
                    **{key: combo.currentData() for key, combo in appearance_combos.items()},
                }

            s3_was_enabled = "s3" in updates and self._is_s3_enabled()
            previous_settings = self.settings
            staged_settings = copy.deepcopy(previous_settings)
            for category, values in updates.items():
                staged_settings.setdefault(category, {}).update(values)
            if "logging" in updates and not staged_settings["logging"]["file"]:
                staged_settings["logging"].pop("file")
            self.settings = staged_settings
            try:
                self.save_settings()
            except OSError as error:
                self.settings = previous_settings
                logger.warning("Unable to save settings to %s: %s", settings_file, error)
                QMessageBox.warning(dialog, strings.SETTINGS, strings.SETTINGS_SAVE_FAILED.format(error=error))
                return

            if "logging" in updates:
                self._configure_logging()
            if "window" in updates:
                self._update_tray_state()
                previous_window = previous_settings.get("window", {})
                window = self.settings["window"]
                if window["button_appearance"] != previous_window.get("button_appearance", DEFAULT_LABEL_APPEARANCE):
                    set_button_appearance(window["button_appearance"])
                    self._update_minimum_window_width()
                if window["tab_appearance"] != previous_window.get("tab_appearance", DEFAULT_LABEL_APPEARANCE):
                    self._update_tab_appearance()
            if "eks" in updates:
                self._apply_eks_tab_visibility()
                if tab is eks_tab:
                    eks_enabled_checkbox.setChecked(self.settings["eks"]["enabled"])
                    eks_kubectl_input.setText(self.settings["eks"]["kubectl_path"])
                if (
                    self.settings["eks"]["enabled"]
                    and not self._eks_items_data.get("cluster")
                    and "eks" not in self._loading_tabs
                ):
                    self.eks_refresh_view()
            if "ssh" in updates:
                self._apply_ec2_connection_settings()
            if "s3" in updates:
                self._apply_s3_tab_visibility()
                s3_widget = getattr(self, "s3_widget", None)
                if s3_widget is not None:
                    s3_widget.apply_settings()
                if self._is_s3_enabled() and not s3_was_enabled:
                    self.s3_refresh_view()
            if "bookmarks" in updates and getattr(self, "bookmarks_widget", None) is not None:
                self._update_resource_bookmark_buttons()
            if tab is terminal_tab and not terminal_list_widget.get_configs():
                terminal_list_widget.set_configs(DEFAULT_TERMINAL_CONFIGS)
            if tab is None:
                dialog.accept()

        def apply_current_tab():
            tab = tab_widget.currentWidget()
            if tab is not None:
                apply_settings(tab)

        buttons.accepted.connect(apply_settings)
        buttons.rejected.connect(dialog.reject)
        apply_button.clicked.connect(apply_current_tab)
        dialog.finished.connect(terminal_list_widget.disconnect_availability)
        try:
            dialog.exec()
        finally:
            terminal_list_widget.disconnect_availability()

    def closeEvent(self, event):
        """Ensure settings are saved when the app closes."""
        if self._port_forwards:
            self._set_status_message(strings.STOPPING_PORT_FORWARDS)
        if self._exit_application() is False:
            event.ignore()
        else:
            event.accept()

    def _apply_saved_window_size(self):
        """Apply the saved window size if enabled and valid."""
        if not self.settings.get("window", {}).get("remember_size", True):
            return
        size = self.settings.get("window", {}).get("size") or []
        if not isinstance(size, (list, tuple)) or len(size) != 2:
            return
        try:
            width = int(size[0])
            height = int(size[1])
        except (TypeError, ValueError):
            return
        if width > 0 and height > 0:
            self.resize(width, height)

    def load_profiles(self):
        """Populate configured profiles without requiring active credentials."""
        self._credential_status = {}
        self._credential_status_generation = getattr(self, "_credential_status_generation", 0) + 1
        self._credential_verified_context = None
        profiles = sorted(botocore.session.Session().available_profiles)
        last_used_profile = self.settings.get("aws", {}).get("profile", default_profile)
        with QSignalBlocker(self.account_combo):
            self.account_combo.clear()
            for profile_name in profiles:
                self.account_combo.addItem(profile_name)
                self.account_combo.setItemData(
                    self.account_combo.count() - 1,
                    profile_name,
                    Qt.ItemDataRole.UserRole,
                )
            self._select_profile_name(last_used_profile, profiles)
            expired, unknown = self._profiles_with_expired_credentials(profiles)
            self._update_profile_statuses(expired, profiles, unknown)
        if profiles:
            self.account_combo.setFixedWidth(self.account_combo.sizeHint().width())
        self._load_account_ids()

    def _account_item_text(self, status, base_name, account_id=None):
        """Build the display text for an account combo item."""
        return f"{status} {base_name}"

    def _load_account_ids(self):
        """Read sso_account_id from ~/.aws/config and update combo display."""
        session = botocore.session.Session()
        config_path = os.path.expanduser(session.get_config_variable("config_file") or aws_config_file)
        config = ConfigParser()
        if os.path.exists(config_path):
            config.read(config_path)

        for index in range(self.account_combo.count()):
            profile_name = self.account_combo.itemData(index, Qt.ItemDataRole.UserRole)
            if not profile_name:
                continue
            section = "default" if profile_name == "default" else f"profile {profile_name}"
            account_id = config.get(section, "sso_account_id", fallback=None)
            if not account_id:
                continue
            self.account_combo.setItemData(index, account_id, Qt.ItemDataRole.UserRole + 1)
            self.account_combo.setItemData(index, account_id, Qt.ItemDataRole.ToolTipRole)

    def _populate_region_combo(self, groups, select_code, *, retain_missing=False):
        """Fill region_combo grouped by geography with non-selectable headers.

        `groups` is a list of (group_name, [(region_code, description, geography), ...])
        as returned by fetch_regions / stored in _region_cache.
        """
        model = QStandardItemModel(self.region_combo)

        header_font = QFont()
        header_font.setBold(True)

        select_index = 0  # fallback: first selectable row
        first_selectable_set = False
        found_region = False

        for group_name, pairs in groups:
            if not pairs:
                continue

            # Non-selectable header row
            header_item = QStandardItem(group_name)
            header_item.setFlags(Qt.ItemFlag.NoItemFlags)
            header_item.setFont(header_font)
            header_item.setForeground(QBrush(QColor("gray")))
            model.appendRow(header_item)

            for code, desc, geo in pairs:
                label = f"{desc} [{code}]" if desc else code
                item = QStandardItem("  " + label)
                item.setData(code, Qt.ItemDataRole.UserRole)
                if geo:
                    item.setData(geo, Qt.ItemDataRole.ToolTipRole)
                model.appendRow(item)
                if not first_selectable_set:
                    select_index = model.rowCount() - 1
                    first_selectable_set = True
                if code == select_code:
                    select_index = model.rowCount() - 1
                    found_region = True

        if retain_missing and not found_region:
            item = QStandardItem(f"  {select_code}")
            item.setData(select_code, Qt.ItemDataRole.UserRole)
            model.insertRow(0, item)
            select_index = 0

        self.region_combo.setModel(model)
        self.region_combo.setCurrentIndex(select_index)
        fm = self.region_combo.fontMetrics()
        widest = max(
            (
                fm.horizontalAdvance("  " + (f"{desc} [{code}]" if desc else code))
                for _, pairs in groups
                for code, desc, _ in pairs
            ),
            default=0,
        )
        if widest > 0:
            self.region_combo.setFixedWidth(widest + 48)
            self._update_minimum_window_width()

    def _initial_region(self):
        """Return the region to pre-select on startup for the current account."""
        profile = self._current_profile_name()
        account_regions = self.settings.get("aws", {}).get("account_regions", {})
        return (
            account_regions.get(profile)
            or self._get_profile_region(profile)
            or self.settings.get("aws", {}).get("region", default_region)
        )

    @staticmethod
    def _group_regions(regions):
        from botocore.loaders import Loader

        endpoints = Loader().load_data("endpoints")
        descriptions = {
            code: meta.get("description", code)
            for partition in endpoints.get("partitions", [])
            for code, meta in partition.get("regions", {}).items()
        }
        grouped = {}
        for code, geography in regions if regions is not None else ((code, "") for code in descriptions):
            match = re.match(r"^(.+?)\s*\((.+)\)$", descriptions.get(code, code))
            group, label = (match.group(1).strip(), match.group(2).strip()) if match else ("Other", code)
            grouped.setdefault(group, []).append((code, label, geography))
        return [(group, sorted(pairs)) for group, pairs in sorted(grouped.items())]

    def _fetch_region_groups(self, profile):
        ec2 = self._create_aws_session(profile, default_region).client("ec2", region_name="us-east-1")
        return self._group_regions(
            (region["RegionName"], ", ".join(g["Name"] for g in region.get("Geography") or []))
            for region in ec2.describe_regions(AllRegions=True)["Regions"]
            if region.get("OptInStatus") != "not-opted-in"
        )

    def _seed_region_combo(self, region):
        model = QStandardItemModel(self.region_combo)
        item = QStandardItem(f"  {region}  (loading regions…)")
        item.setData(region, Qt.ItemDataRole.UserRole)
        model.appendRow(item)
        with QSignalBlocker(self.region_combo):
            self.region_combo.setModel(model)
            self.region_combo.setCurrentIndex(0)

    def load_regions(self, *, load_context=None, bookmark_region=None):
        """Populate the region combo for the current profile.

        Uses a per-profile cache so switching back to a previously seen account
        is instant.  On the first visit for a profile a loading placeholder is
        shown while describe_regions fetches the real enabled-region list with
        geography grouping in the background.
        """
        profile = self._current_profile_name() or default_profile
        last_used_region = self._initial_region()

        def retain(region):
            destination = getattr(self, "_bookmark_destination", None)
            return destination is not None and destination.context == (profile, region)

        cached = self._region_cache.get(profile)
        if cached is not None:
            with QSignalBlocker(self.region_combo):
                self._populate_region_combo(cached, last_used_region, retain_missing=retain(last_used_region))
            return

        # No cache yet — seed the combo with the saved region so that
        # get_profile_region() returns the correct value while the async
        # fetch is in flight.  The full grouped list replaces it in on_done.
        self._seed_region_combo(last_used_region)

        def on_done(groups):
            if profile in self._region_cache:
                return
            self._region_cache[profile] = groups
            if (self._current_profile_name() or default_profile) != profile:
                return
            ri = self.region_combo.currentIndex()
            current_code = (
                self.region_combo.itemData(ri, Qt.ItemDataRole.UserRole) if ri >= 0 else None
            ) or last_used_region
            with QSignalBlocker(self.region_combo):
                self._populate_region_combo(groups, current_code, retain_missing=retain(current_code))
            self._update_resource_bookmark_buttons()
            if self._refresh_after_regions and not self._initializing:
                self._refresh_after_regions = False
                self.refresh_views(load_context=load_context)

        def on_error(_exc):
            # Fall back to the botocore static endpoints data (no API call required)
            # so the combo is never stuck on the loading placeholder.
            try:
                groups = self._group_regions(None)
            except (OSError, ValueError, botocore.exceptions.BotoCoreError) as error:
                logger.warning("Unable to load fallback AWS regions: %s", error)
                self._show_non_modal_message("Region Error", f"Error loading fallback AWS regions: {error}")
            else:
                on_done(groups)

        self._start_worker(
            partial(self._fetch_region_groups, profile),
            on_done,
            "Region Error",
            "Error retrieving regions",
            on_error=on_error,
            silent=True,
            handle_auth=bookmark_region is None,
        )

    def get_aws_session(self):
        """Return the active boto3 session."""
        return self.aws_session

    def change_aws_session(self):
        """Recreate the boto3 session based on current profile/region."""
        profile, region = self.get_profile_region()
        aws_session = self.new_aws_session(profile, region)
        return aws_session

    def refresh_views(self, *, load_context=None, preserve=None):
        """Refresh all resource tabs after validating authentication."""
        if self._initializing:
            return
        if load_context is not None and not self._is_current_load_error_context(load_context):
            return
        profile, region = self.get_profile_region()
        destination = getattr(self, "_bookmark_destination", None)
        if (
            preserve is None
            and destination is not None
            and not destination.is_search
            and destination.context == (profile, region)
            and destination.resource == self._current_tab_key()
            and destination.resource in self._loading_tabs
        ):
            preserve = destination.resource
        resume = partial(self.refresh_views, load_context=load_context, preserve=preserve)
        if not self.settings.get("aws", {}).get("auto_refresh_resources", False):
            needs_refresh = []
            for resource in ("ec2", "rds", "ecs"):
                if resource != preserve and not self._restore_cached_resource(resource, profile, region):
                    needs_refresh.append(resource)
            if (
                preserve != "eks"
                and self._is_eks_effectively_enabled()
                and not self._restore_cached_resource("eks", profile, region)
            ):
                needs_refresh.append("eks")
            self.change_aws_session()
            if not needs_refresh:
                if preserve != "s3":
                    self._refresh_s3_session(load_context=load_context)
                self._try_unlock_toolbar()
                return
            if not self._ensure_authenticated(on_verified=resume):
                self._try_unlock_toolbar()
                return
            self._mark_profile_known(self._current_profile_name())
            if "ec2" in needs_refresh:
                self.ec2_refresh_view(load_context=load_context)
            if "rds" in needs_refresh:
                self.rds_refresh_view(load_context=load_context)
            if "ecs" in needs_refresh:
                self.ecs_refresh_view(load_context=load_context)
            if "eks" in needs_refresh:
                self.eks_refresh_view(load_context=load_context)
            if preserve != "s3":
                self._refresh_s3_session(load_context=load_context)
            return
        if not self._ensure_authenticated(on_verified=resume):
            self._try_unlock_toolbar()
            return
        self._mark_profile_known(self._current_profile_name())
        self.change_aws_session()
        for resource in ("ec2", "rds", "ecs", "eks"):
            if resource != preserve:
                getattr(self, f"{resource}_refresh_view")(load_context=load_context)
        if preserve != "s3":
            self._refresh_s3_session(load_context=load_context)

    def refresh_active_tab(self, force_single=False):
        """Refresh the currently selected resource tab."""
        if self._initializing:
            return
        tab_key = self._current_tab_key()
        if tab_key == "bookmarks" and self.bookmarks_widget.removal.active:
            return
        if not force_single and QApplication.keyboardModifiers() & Qt.KeyboardModifier.ControlModifier:
            self._refresh_all_tabs()
            return
        if tab_key == "bookmarks":
            self.bookmarks_widget.resolve(force=True)
            return
        # Ignore the request if the active tab is already reloading; repeated
        # refreshes (e.g. holding Ctrl+R) would otherwise spawn many workers.
        if tab_key in self._loading_tabs:
            return
        if not self._ensure_authenticated(on_verified=lambda: self.refresh_active_tab(force_single=force_single)):
            return
        self._mark_profile_known(self._current_profile_name())
        self.change_aws_session()
        tab_key = self._current_tab_key()
        if tab_key == "ec2":
            self.ec2_refresh_view()
        elif tab_key == "ecs":
            self.ecs_refresh_view()
        elif tab_key == "rds":
            self.rds_refresh_view()
        elif tab_key == "eks":
            self.eks_refresh_view()
        elif tab_key == "s3":
            self.s3_refresh_view()

    def _refresh_all_tabs(self):
        """Force-refresh all resource tabs, ignoring cache."""
        # Skip if any tab is still loading to avoid stacking up worker threads.
        if self._loading_tabs:
            return
        if not self._ensure_authenticated(on_verified=self._refresh_all_tabs):
            self._try_unlock_toolbar()
            return
        self._mark_profile_known(self._current_profile_name())
        self.change_aws_session()
        self.ec2_refresh_view()
        self.rds_refresh_view()
        self.ecs_refresh_view()
        self.eks_refresh_view()
        self._refresh_s3_session(force=True)

    def _refresh_s3_session(self, force=False, *, load_context=None):
        """Reset the S3 explorer to the current account/region and reload its buckets."""
        s3_widget = getattr(self, "s3_widget", None)
        if s3_widget is None or not self._is_s3_enabled():
            return
        profile, region = self.get_profile_region()
        s3_widget.set_session(profile, region)
        s3_widget.reload(force=force, load_context=load_context)

    def _update_refresh_button_enabled(self):
        enabled = (
            not self.bookmarks_widget.removal.active
            if self._current_tab_key() == "bookmarks"
            else self.account_combo.isEnabled()
        )
        self.refresh_button.setEnabled(enabled)

    def _update_refresh_tooltip(self):
        tab_label = _RESOURCE_TAB_LABELS.get(self._current_tab_key())
        resource = tab_label[1] if tab_label else "current"
        set_button_label(
            self.refresh_button,
            emojis.REFRESH,
            strings.REFRESH,
            tooltip=f"Refresh the {resource} resource list\nCtrl-click to refresh all resources",
        )
        self._update_refresh_button_enabled()
        self._refresh_status_message()

    def _on_tab_changed(self, _index=None):
        """Ensure the ECS tab is populated when it becomes visible."""
        tab_key = self._current_tab_key()
        bookmarks_widget = getattr(self, "bookmarks_widget", None)
        removal_cancelled = (
            tab_key != "bookmarks" and bookmarks_widget is not None and bookmarks_widget.removal.cancel(focus=False)
        )
        if (
            tab_key == "bookmarks"
            and bookmarks_widget is not None
            and not bookmarks_widget.removal.active
            and bookmarks_widget.selected() is None
        ):
            self._focus_first_tree_item(bookmarks_widget.tree)
        if self._initializing:
            return
        if tab_key:
            self.settings.setdefault("window", {})["active_tab"] = tab_key
            self.save_settings()
        if bookmarks_widget is not None and not removal_cancelled:
            bookmarks_widget.selection_changed()
        if tab_key == "ecs":
            self._ensure_ecs_populated()
        elif tab_key == "eks":
            self._ensure_eks_populated()
        elif tab_key == "s3":
            profile, region = self.get_profile_region()
            self.s3_widget.set_session(profile, region)
            self.s3_widget.ensure_loaded()
        if tab_key and tab_key in self._pending_distribution:
            # Tab is now visible; distribute columns directly (viewport has correct dimensions)
            self._distribute_columns_evenly(tab_key)

    def eventFilter(self, obj, event):
        """Handle main-window shortcuts without overriding popups or dialogs."""
        if (
            event.type() == QEvent.Type.KeyPress
            and QApplication.activeWindow() is self
            and QApplication.activePopupWidget() is None
            and QApplication.activeModalWidget() is None
        ):
            if event.key() == Qt.Key.Key_R and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                self.refresh_active_tab(force_single=True)
                return True
            # Don't intercept while the user is typing into a real text input.
            focus = QApplication.focusWidget()
            if (
                bookmarks := getattr(self, "bookmarks_widget", None)
            ) is not None and self._current_tab_key() == "bookmarks":
                if event.key() == Qt.Key.Key_Escape:
                    if event.isAutoRepeat():
                        return True
                    if bookmarks.removal.active and bookmarks.search.text():
                        bookmarks.search.clear()
                        return True
                    if bookmarks.removal.cancel():
                        return True
                if event.key() == Qt.Key.Key_Space and focus is not None and bookmarks.removal.handles_space(focus):
                    return super().eventFilter(obj, event)
            if (
                event.key() == Qt.Key.Key_Space
                and focus is not None
                and focus is getattr(self, "_load_errors_button", None)
            ):
                return super().eventFilter(obj, event)
            if not isinstance(focus, (QLineEdit, QComboBox, QAbstractSpinBox, QPlainTextEdit, QTextEdit)):
                if self._forward_key_to_search(event):
                    return True
        return super().eventFilter(obj, event)

    def _forward_key_to_search(self, event):
        """Forward a key event to the active tab's search field.

        Returns True if the event was consumed.
        """
        entry = self._active_search_field()
        if entry is None:
            return False
        text = event.text()
        if (
            text
            and text.isprintable()
            and not event.modifiers()
            & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.MetaModifier)
        ):
            if entry.isEnabled() and not entry.hasFocus():
                entry.setFocus()
                QApplication.sendEvent(entry, event)
                return True
        elif event.key() == Qt.Key.Key_Escape:
            if entry.text() and not entry.hasFocus():
                entry.clear()
                return True
        return False

    def _ensure_ecs_populated(self):
        """Re-populate the ECS cluster list from stored data, cache, or a fresh fetch."""
        if "ecs" in self._loading_tabs:
            return
        cluster_list = self._ecs_lists.get("cluster")
        if cluster_list is None:
            return
        # If the list already has visible items, nothing to do
        if cluster_list.count() > 0:
            return
        # Try stored items first (populated by _render_ecs_clusters while tab was hidden)
        stored = self._ecs_items_data.get("cluster", [])
        if stored:
            logger.debug("ECS tab: re-populating %d clusters from stored data", len(stored))
            self._populate_cluster_list(stored)
            return
        # Try in-memory cache
        profile, region = self.get_profile_region()
        if self._restore_cached_resource("ecs", profile, region):
            return
        # Fetch fresh
        logger.debug("ECS tab: no stored data or cache, fetching clusters")
        self.ecs_refresh_view(load_context=self._load_error_context_for((profile, region)))

    def _populate_cluster_list(self, clusters):
        """Add cluster items to the QListWidget."""
        cluster_list = self._ecs_lists.get("cluster")
        if cluster_list is None:
            return
        cluster_list.setSortingEnabled(False)
        cluster_list.clear()
        if not clusters:
            placeholder = QListWidgetItem("No clusters")
            placeholder.setFlags(Qt.ItemFlag.NoItemFlags)
            cluster_list.addItem(placeholder)
        else:
            for cluster in clusters:
                base = cluster.get("base", {})
                display = base.get("ECS Resources", base.get("ARN", ""))
                widget_item = QListWidgetItem(display)
                widget_item.setData(Qt.ItemDataRole.UserRole, cluster)
                cluster_list.addItem(widget_item)
        cluster_list.setSortingEnabled(True)
        cluster_list.sortItems(Qt.SortOrder.AscendingOrder)
        self._update_drill_level_count("ecs", "cluster")
        logger.debug(
            "_populate_cluster_list: added %d items (count=%d, visible=%s)",
            len(clusters),
            cluster_list.count(),
            cluster_list.isVisible(),
        )

    def _fetch_ecs_clusters_data(self, profile, region):
        """Fetch ECS cluster items (shared by refresh and lazy-load)."""
        session = self._create_aws_session(profile, region)
        ecs = session.client("ecs")
        paginator = ecs.get_paginator("list_clusters")
        clusters = []
        for page in paginator.paginate():
            clusters.extend(page.get("clusterArns", []))
        items = []
        for cluster_arn in clusters:
            tags = fetch_ecs_tags(ecs, cluster_arn)
            cluster_name = cluster_arn.split("/")[-1]
            base = {"ECS Resources": cluster_name, "ARN": cluster_arn}
            items.append({"base": base, "tags": tags})
        return items

    def _on_ecs_tab_loaded(self, clusters, profile, region, *, load_context=None):
        """Callback for lazy-loaded ECS clusters on tab switch."""
        refreshed_at = datetime.now(timezone.utc)
        self._note_displayed_resource("ecs", (profile, region))
        self._render_ecs_clusters(clusters)
        self.on_ecs_search()
        self.update_ecs_action_buttons()
        self._last_refresh_times["ecs"] = refreshed_at
        self._set_tab_loading("ecs", False)
        self._apply_idle_status()
        self.ecs_all_items = []
        self._cache_resource_items("ecs", profile, region, clusters, refreshed_at)
        self._try_unlock_toolbar()
        self._clear_load_error("ecs", load_context)

    def _ensure_authenticated(self, on_verified=None):
        """Validate a new credential context asynchronously before resource loading."""
        context = self.get_profile_region()
        if not self._auth_required and getattr(self, "_credential_verified_context", None) == context:
            return True
        if (
            self._login_running
            or self._auth_prompt_active
            or getattr(self, "_credential_check_context", None) is not None
        ):
            if self._login_running and getattr(self, "_login_context", None) == context:
                self._set_status_message(strings.LOGIN_RUNNING, context=context)
            elif self._auth_prompt_active and getattr(self, "_auth_context", None) == context:
                self._set_status_message(strings.LOGIN_NEEDED_STATUS, context=context)
            elif getattr(self, "_credential_check_context", None) == context:
                self._set_status_message(strings.CHECKING_CREDENTIALS, context=context)
            else:
                self._refresh_status_message()
            return False
        self._credential_check_context = context
        generation = getattr(self, "_credential_status_generation", 0)
        continuation = on_verified or self.refresh_views

        def checked(result):
            self._credential_check_context = None
            if generation != getattr(self, "_credential_status_generation", 0) or getattr(
                self, "_is_shutting_down", False
            ):
                return
            if context != self.get_profile_region():
                QTimer.singleShot(0, self.refresh_views)
                return
            is_valid, auth_error = result
            if is_valid and not auth_error:
                self._credential_verified_context = context
                self._auth_required = False
                self._record_credential_status(context, "known", result)
                self._set_status_message("")
                QTimer.singleShot(0, continuation)
            elif auth_error:
                self._record_credential_status(context, "failed")
                self._handle_auth_error(
                    ClientError({"Error": {"Code": "AuthFailure"}}, "AuthCheck"),
                    retry=continuation,
                    on_error=lambda error: self._set_status_message(str(error), context=context),
                    context=context,
                )
            else:
                self._record_credential_status(context, "unknown")
                verification_error = getattr(self, "_credential_verification_error", None)
                self._set_status_message(
                    str(verification_error[1])
                    if verification_error and verification_error[0] == context
                    else strings.LOGIN_FAILED
                )

        def failed(error):
            self._credential_check_context = None
            if generation != getattr(self, "_credential_status_generation", 0):
                return
            self._record_credential_status(context, "failed" if self._is_auth_error(error) else "unknown")
            self._set_status_message(str(error), context=context)

        self._set_status_message(strings.CHECKING_CREDENTIALS, context=context)
        self._start_worker(
            lambda: self._verify_credentials(context),
            checked,
            strings.LOGIN_REQUIRED,
            "Credential verification failed",
            on_error=failed,
            handle_auth=False,
            silent=True,
        )
        return False

    def _setup_load_error_notifications(self):
        self._load_error_generation = 0
        self._load_error_context: tuple[str, str, int] | None = None
        self._load_errors: dict[str, tuple[str, str, str | None]] = {}
        self._load_errors_dialog = None
        button = QPushButton(strings.LOADING_ERRORS.format(count=0))
        button.setAutoDefault(False)
        button.setAccessibleName(strings.LOADING_ERRORS_TITLE)
        button.setToolTip(strings.LOADING_ERRORS_TOOLTIP)
        button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        button.clicked.connect(self._show_load_errors)
        button.hide()
        self.statusBar().addPermanentWidget(button)
        self._load_errors_button = button

    def _begin_automatic_load(self, context):
        self._load_error_generation += 1
        self._load_error_context = (*context, self._load_error_generation)
        self._load_errors.clear()
        self._update_load_error_notification()
        return self._load_error_context

    def _load_error_context_for(self, context):
        load_context = getattr(self, "_load_error_context", None)
        return load_context if load_context is not None and load_context[:2] == context else None

    def _is_current_load_error_context(self, load_context):
        return (
            load_context is not None
            and load_context == getattr(self, "_load_error_context", None)
            and load_context[:2] == self.get_profile_region()
        )

    def _load_error_notifier(self, resource, load_context):
        if load_context is None:
            return None

        def notify(title, text, icon=QMessageBox.Icon.Critical, detailed_text=None):
            if not self._is_current_load_error_context(load_context):
                return
            self._load_errors[resource] = (title, text, detailed_text)
            self._update_load_error_notification()

        return notify

    def _clear_load_error(self, resource, load_context):
        if self._is_current_load_error_context(load_context) and resource in self._load_errors:
            del self._load_errors[resource]
            self._update_load_error_notification()

    def _update_load_error_notification(self):
        self._load_errors_button.setText(strings.LOADING_ERRORS.format(count=len(self._load_errors)))
        self._load_errors_button.setVisible(bool(self._load_errors))
        if self._load_errors_dialog is None:
            return
        if not self._load_errors:
            self._load_errors_text.clear()
            self._load_errors_dialog.close()
            return
        profile, region, _ = self._load_error_context
        sections = [strings.LOADING_ERRORS_CONTEXT.format(profile=profile, region=region)]
        for resource in sorted(self._load_errors):
            title, text, detailed_text = self._load_errors[resource]
            sections.append("\n".join(part for part in (title, text, detailed_text) if part))
        self._load_errors_text.setPlainText("\n\n".join(sections))

    def _show_load_errors(self):
        if not self._load_errors:
            return
        if self._load_errors_dialog is None:
            dialog = QDialog(self)
            dialog.setWindowTitle(strings.LOADING_ERRORS_TITLE)
            dialog.setModal(False)
            dialog.resize(640, 360)
            layout = QVBoxLayout(dialog)
            self._load_errors_text = QPlainTextEdit(dialog)
            self._load_errors_text.setReadOnly(True)
            layout.addWidget(self._load_errors_text)
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
            set_button_label(buttons.button(QDialogButtonBox.StandardButton.Close), emojis.CLOSE, strings.CLOSE)
            buttons.rejected.connect(dialog.close)
            layout.addWidget(buttons)
            self._load_errors_dialog = dialog
        self._update_load_error_notification()
        self._show_non_modal_dialog(self._load_errors_dialog)

    def _set_status_message(self, text, update_global=True, *, context=None):
        """Update the status text on the global status bar."""
        if context is not None and context != self.get_profile_region():
            return
        if update_global:
            self._global_status_message = text
            self._global_status_context = (context or self.get_profile_region()) if text else None
        status_bar = self.statusBar()
        if text:
            status_bar.showMessage(text)
            return
        tab_key = self._current_tab_key()
        status_bar.showMessage(self._idle_status_message(tab_key))

    def _apply_idle_status(self):
        """Apply the idle status message for the current tab."""
        self._set_status_message("", update_global=False)

    def _idle_status_message(self, tab_key=None):
        """Return the default status message when not loading."""
        profile_name = self._current_profile_name()
        if not profile_name:
            return ""
        status, reason, expiration, cache_expiration = self._profile_status_detail(profile_name)
        if expiration:
            local_expiration = expiration.astimezone().strftime("%Y-%m-%d %H:%M %Z")
        else:
            local_expiration = ""
        cache_expiration_text = ""
        if cache_expiration and not expiration:
            cache_expiration_text = cache_expiration.astimezone().strftime("%Y-%m-%d %H:%M %Z")
        if status == "known":
            if local_expiration:
                message = f"Profile {profile_name} expires {local_expiration}"
            elif reason:
                message = f"Profile {profile_name}: {reason}"
            else:
                message = f"Profile {profile_name}: credentials ok"
            if cache_expiration_text and reason == "Static credentials":
                message = f"{message} | SSO cache expires {cache_expiration_text}"
            recorded = getattr(self, "_credential_status", {})
            if recorded and not expiration and not cache_expiration:
                details = recorded.get(self.get_profile_region(), {})
                credential_expiry = details.get("expiration") if details.get("status") == "known" else None
                if credential_expiry is not None:
                    label = (
                        strings.CREDENTIALS_EXPIRY
                        if credential_expiry > datetime.now(timezone.utc)
                        else strings.CREDENTIALS_RECORDED_EXPIRY
                    )
                    timestamp = credential_expiry.astimezone().strftime("%Y-%m-%d %H:%M %Z")
                    message = f"Profile {profile_name}: {label.format(expiration=timestamp)}"
            return self._append_last_refresh(message, tab_key)
        if status == "failed":
            if local_expiration:
                message = f"Profile {profile_name} expired {local_expiration}"
            else:
                message = f"Profile {profile_name}: {reason or 'credentials expired'}"
            return self._append_last_refresh(message, tab_key)
        if status == "unknown":
            message = f"Profile {profile_name}: {reason or 'credentials status unknown'}"
            if cache_expiration_text:
                message = f"{message} | SSO cache expires {cache_expiration_text}"
            return self._append_last_refresh(message, tab_key)
        message = f"Profile {profile_name}"
        return self._append_last_refresh(message, tab_key)

    def _current_tab_key(self):
        widget = self.tab_widget.currentWidget()
        return self._tab_keys.get(widget)

    def _show_transient_status_message(self, text, timeout_ms=None, *, context=None):
        """Temporarily override the status message across tabs."""
        context = context or self.get_profile_region()
        if context != self.get_profile_region():
            return
        self._transient_status_message = text
        self._transient_status_context = context
        self._set_status_message(text, update_global=False, context=context)
        if timeout_ms:
            QTimer.singleShot(timeout_ms, lambda: self._clear_transient_status_message(context))

    def _clear_transient_status_message(self, context=None):
        """Restore the status message after a transient override."""
        if context is not None and context != getattr(self, "_transient_status_context", None):
            return
        if not self._transient_status_message:
            return
        self._transient_status_message = ""
        self._transient_status_context = None
        self._refresh_status_message()

    def _refresh_status_message(self):
        """Refresh the status message after a tab change or transient message."""
        context = self.get_profile_region()
        if getattr(self, "_transient_status_message", ""):
            if getattr(self, "_transient_status_context", context) == context:
                return
            self._transient_status_message = ""
            self._transient_status_context = None
        if getattr(self, "_global_status_message", ""):
            if getattr(self, "_global_status_context", context) == context:
                self._set_status_message(self._global_status_message, update_global=False, context=context)
                return
            self._global_status_message = ""
            self._global_status_context = None
        self._set_status_message("", update_global=False)

    def _update_tray_state(self):
        """Create or remove the system tray icon based on settings."""
        if not self.settings.get("window", {}).get("use_systray", False):
            if self._tray_icon is not None:
                self._tray_icon.hide()
                self._tray_icon.deleteLater()
                self._tray_icon = None
            return
        if not QSystemTrayIcon.isSystemTrayAvailable():
            if self._tray_icon is not None:
                self._tray_icon.hide()
                self._tray_icon.deleteLater()
                self._tray_icon = None
            return
        if self._tray_icon is None:
            icon = get_app_icon()
            if icon.isNull():
                icon = self.windowIcon()
            self._tray_icon = QSystemTrayIcon(icon, self)
            self._tray_icon.setToolTip("AWS Connect")
            self._tray_icon.activated.connect(self._on_tray_activated)
            tray_menu = QMenu(self)
            tray_menu.aboutToShow.connect(self._refresh_tray_menu)
            self._tray_toggle_action = tray_menu.addAction("Show")
            self._tray_toggle_action.triggered.connect(self._toggle_window_visibility)
            tray_menu.addSeparator()
            exit_action = tray_menu.addAction("Exit")
            exit_action.triggered.connect(self._exit_application)
            self._tray_icon.setContextMenu(tray_menu)
            self._refresh_tray_menu()
        if not self._tray_icon.isVisible():
            self._tray_icon.show()

    def _on_tray_activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self._toggle_window_visibility()

    def _toggle_window_visibility(self):
        if self.isVisible() and not self.isMinimized():
            self.hide()
            self._refresh_tray_menu()
            return
        self.showNormal()
        self.raise_()
        self.activateWindow()
        self._refresh_tray_menu()

    def _refresh_tray_menu(self):
        if self._tray_icon is None:
            return
        toggle_action = getattr(self, "_tray_toggle_action", None)
        if toggle_action is None:
            return
        if self.isVisible() and not self.isMinimized():
            toggle_action.setText("Hide")
        else:
            toggle_action.setText("Show")

    def _exit_application(self):
        if self._is_shutting_down:
            return
        self._port_forward_closing = True
        self._terminate_all_port_forwards()
        jobs = getattr(self, "_port_forward_jobs", None)
        if jobs is not None and jobs.busy:
            if not getattr(self, "_port_forward_exit_pending", False):
                self._port_forward_exit_pending = True
                jobs.settled.connect(self._exit_application)
            return False
        availability = getattr(self, "_terminal_availability", None)
        if availability is not None and availability.busy:
            if not getattr(self, "_terminal_exit_pending", False):
                self._terminal_exit_pending = True
                availability.settled.connect(self._exit_application)
            availability.stop()
            return False
        self._is_shutting_down = True
        self.save_settings(save_window_size=True)
        if self._tray_icon is not None:
            self._tray_icon.hide()
            self._tray_icon.deleteLater()
            self._tray_icon = None
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def _append_last_refresh(self, message, tab_key):
        if not tab_key:
            return message
        last_refresh = self._last_refresh_times.get(tab_key)
        if not last_refresh:
            return message
        local_refresh = last_refresh.astimezone().strftime("%Y-%m-%d %H:%M %Z")
        return f"{message} | Last refresh {local_refresh}"

    def _resource_cache_key(self, profile, region):
        return f"{profile}:{region}"

    def _begin_resource_request(self, resource):
        if not hasattr(self, "_resource_requests"):
            self._resource_requests = {}
        request = object()
        self._resource_requests[resource] = request
        return request

    def _resource_request_current(self, resource, request, context):
        return (
            getattr(self, "_resource_requests", {}).get(resource) is request
            and self.get_profile_region() == context
            and not getattr(self, "_is_shutting_down", False)
        )

    def _end_resource_request(self, resource, request):
        if self._resource_requests.get(resource) is request:
            self._set_tab_loading(resource, False)

    def _drill_callbacks(self, resource, level, item, render):
        request = getattr(self, "_resource_requests", {}).get(resource)
        context = self.get_profile_region()
        column = getattr(self, f"_{resource}_lists")[level]

        def failed(_error):
            if getattr(self, "_resource_requests", {}).get(resource) is request:
                setattr(self, f"_{resource}_drilling", False)

        def completed(rows):
            failed(None)
            if self._resource_request_current(resource, request, context) and column.currentItem() is item:
                render(rows)

        return completed, failed

    def _note_displayed_resource(self, resource, context):
        if not hasattr(self, "_displayed_resource_contexts"):
            self._displayed_resource_contexts = {}
        self._displayed_resource_contexts[resource] = context

    def _cache_resource_items(self, resource, profile, region, items, refreshed_at=None):
        cache_key = self._resource_cache_key(profile, region)
        if refreshed_at is None:
            refreshed_at = datetime.now(timezone.utc)
        self._resource_cache.setdefault(resource, {})[cache_key] = {
            "items": items,
            "refreshed_at": refreshed_at,
        }

    def _restore_cached_resource(self, resource, profile, region):
        cache_key = self._resource_cache_key(profile, region)
        cached = self._resource_cache.get(resource, {}).get(cache_key)
        if not cached:
            return False
        self._note_displayed_resource(resource, (profile, region))
        items = cached.get("items") or []
        refreshed_at = cached.get("refreshed_at")
        if resource == "ec2":
            self.ec2_all_items = items
            self.on_ec2_search()
            self.update_ec2_action_buttons()
        elif resource == "rds":
            self.rds_all_items = items
            self.on_rds_search()
            self.update_rds_action_buttons()
        elif resource == "ecs":
            self._render_ecs_clusters(items)
            self.on_ecs_search()
            self.update_ecs_action_buttons()
            self.ecs_all_items = []
        elif resource == "eks":
            self._render_eks_clusters(items)
            self.on_eks_search()
            self.update_eks_action_buttons()
        if refreshed_at:
            self._last_refresh_times[resource] = refreshed_at
        self._apply_idle_status()
        return True

    def _parse_expiration(self, expires):
        if not expires:
            return None
        try:
            expiration = datetime.fromisoformat(expires)
        except ValueError:
            cleaned = str(expires).strip()
            if cleaned.endswith("UTC"):
                cleaned = cleaned[:-3]
            if cleaned.endswith("Z"):
                cleaned = cleaned[:-1]
            # Handle malformed double-offset written by older credential syncs,
            # e.g. "2026-03-03T20:28:10+00:00+0000" — strip the trailing "+0000"
            if cleaned.endswith("+0000") and ("+00:00" in cleaned or "-00:00" in cleaned):
                cleaned = cleaned[:-5]
            try:
                expiration = datetime.fromisoformat(cleaned)
            except ValueError:
                try:
                    expiration = datetime.strptime(expires, "%Y-%m-%dT%H:%M:%S+0000")
                except ValueError:
                    return None
        if expiration.tzinfo is None:
            expiration = expiration.replace(tzinfo=UTC)
        return expiration

    def _record_credential_status(self, context, status, result=None):
        cache = getattr(self, "_credential_status", None)
        if cache is None:
            cache = self._credential_status = {}
        metadata = getattr(result, "metadata", {}) if status == "known" else {}
        cache.pop(context, None)
        cache[context] = {
            "status": status,
            "method": metadata.get("method", ""),
            "expiration": metadata.get("expiration"),
        }
        if getattr(self, "account_combo", None) is not None:
            self._update_profile_statuses(
                [context[0]] if status == "failed" else [],
                [context[0]],
                [context[0]] if status == "unknown" else [],
            )

    def _profile_has_sso_settings(self, profile_name, session):
        profile = session.full_config.get("profiles", {}).get(profile_name, {})
        return any(key.startswith("sso_") for key in profile)

    def _profile_status_detail(self, profile_name):
        """Return (status, reason, expiration, cache_expiration) for the provided profile."""
        session = botocore.session.Session()
        if not self._profile_has_sso_settings(profile_name, session):
            recorded = next(
                (
                    value
                    for context, value in reversed(getattr(self, "_credential_status", {}).items())
                    if context[0] == profile_name
                ),
                None,
            )
            if recorded is not None:
                status = recorded["status"]
                reason = {"known": strings.CREDENTIALS_VERIFIED, "failed": strings.CREDENTIALS_FAILED}.get(
                    status, strings.CREDENTIALS_UNVERIFIED
                )
                return status, reason, None, None
            verified = getattr(self, "_credential_verified_context", None)
            if verified and verified[0] == profile_name and not getattr(self, "_auth_required", False):
                return "known", strings.CREDENTIALS_VERIFIED, None, None
            return "unknown", strings.CREDENTIALS_UNVERIFIED, None, None
        credentials_path = os.path.expanduser(
            session.get_config_variable("credentials_file") or aws_shared_credentials_file
        )
        config_path = os.path.expanduser(session.get_config_variable("config_file") or aws_config_file)

        sso_config = ConfigParser()
        if os.path.exists(config_path):
            sso_config.read(config_path)

        section = profile_name if profile_name == "default" else f"profile {profile_name}"
        has_sso_config = sso_config.has_section(section)
        start_url = self._resolve_sso_start_url(
            profile_name,
            config=sso_config,
            session=session,
            log_missing=False,
        )
        cache_status, cache_expiration = self._sso_cache_details(profile_name, session=session)

        if not os.path.exists(credentials_path):
            if cache_status == "expired":
                return "failed", "SSO token expired", cache_expiration, cache_expiration
            if start_url and cache_status == "valid":
                return "known", "SSO token valid", cache_expiration, cache_expiration
            if start_url:
                return "unknown", "SSO token missing", cache_expiration, cache_expiration
            if has_sso_config:
                return "unknown", "SSO config missing start URL", None, None
            return "unknown", "Credentials file missing", None, None

        config = ConfigParser()
        config.read(credentials_path)
        section = profile_name if profile_name == "default" else profile_name
        if not config.has_section(section):
            if cache_status == "expired":
                return "failed", "SSO token expired", cache_expiration, cache_expiration
            if start_url:
                return "unknown", "Credentials not synced", cache_expiration, cache_expiration
            return "unknown", "Credentials section missing", None, None

        access_key = config.get(section, "aws_access_key_id", fallback=None)
        secret_key = config.get(section, "aws_secret_access_key", fallback=None)
        if not access_key or not secret_key:
            if cache_status == "expired":
                return "failed", "SSO token expired", cache_expiration, cache_expiration
            if start_url:
                return "unknown", "Credentials missing access keys", cache_expiration, cache_expiration
            return "unknown", "Credentials missing access keys", None, None

        expires = config.get(section, "aws_session_expiration", fallback=None)
        expiration = self._parse_expiration(expires)
        if not expires:
            return "known", "Static credentials", None, cache_expiration
        if expiration is None:
            if cache_status == "expired":
                return "failed", "SSO token expired", cache_expiration, cache_expiration
            if cache_status == "valid":
                return "known", "SSO token valid", cache_expiration, cache_expiration
            return "unknown", "Unparseable expiration", None, cache_expiration

        now = datetime.now(timezone.utc)
        if now >= expiration:
            return "failed", "Credentials expired", expiration, cache_expiration
        return "known", "Credentials valid", expiration, cache_expiration

    def _ensure_login_log_dialog(self):
        """Create the AWS login log dialog on demand."""
        if self.login_log_dialog:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(strings.LOGIN)
        dialog.setModal(False)
        dialog.setMinimumSize(520, 320)

        layout = QVBoxLayout(dialog)
        self.login_log_text = QTextBrowser(dialog)
        self.login_log_text.setReadOnly(True)
        self.login_log_text.setOpenLinks(False)
        self.login_log_text.setOpenExternalLinks(False)
        self.login_log_text.anchorClicked.connect(self._handle_login_link)
        if hasattr(self.login_log_text, "highlighted"):
            self.login_log_text.highlighted.connect(self._handle_login_hover)
        layout.addWidget(self.login_log_text)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        set_button_label(buttons.button(QDialogButtonBox.StandardButton.Close), emojis.CLOSE, strings.CLOSE)
        buttons.rejected.connect(self._on_login_dialog_close)
        buttons.accepted.connect(self._on_login_dialog_close)
        layout.addWidget(buttons)

        self.login_log_dialog = dialog

    def _append_login_log(self, message):
        """Append a log line to the AWS login dialog and auto-scroll."""
        self._ensure_login_log_dialog()
        if not self.login_log_dialog.isVisible():
            self._show_non_modal_dialog(self.login_log_dialog)
        html_message, has_markup = self._linkify_login_message(message)
        cursor = self.login_log_text.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        if has_markup:
            cursor.insertHtml(html_message)
        else:
            plain_format = QTextCharFormat()
            plain_format.setAnchor(False)
            cursor.setCharFormat(plain_format)
            cursor.insertText(message)
        cursor.insertBlock()
        self.login_log_text.moveCursor(QTextCursor.MoveOperation.End)

    def _handle_login_link(self, url):
        if url.scheme() == "copycode":
            code_value = url.path() or url.toString()[len("copycode:") :]
            if code_value:
                QApplication.clipboard().setText(code_value)
                self._show_transient_status_message("Code copied.", 2000)
            return
        if url.scheme() in {"http", "https"}:
            QDesktopServices.openUrl(url)

    def _handle_login_hover(self, href):
        if isinstance(href, QUrl):
            href = href.toString()
        href = href or ""
        if href.startswith("copycode:"):
            self._show_transient_status_message("Click to copy to clipboard.")
        else:
            self._clear_transient_status_message()

    def _linkify_login_message(self, message):
        code_pattern = re.compile(r"^[A-Z0-9]{4,}(?:-[A-Z0-9]{4,})+$")
        if code_pattern.match(message.strip()):
            code_value = message.strip()
            safe_code = html.escape(code_value)
            return f'<a href="copycode:{safe_code}">{safe_code}</a>', True

        pattern = re.compile(r"https?://[\w\-._~:/?#\[\]@!$&'()*+,;=%]+")
        parts = []
        last = 0
        has_link = False
        for match in pattern.finditer(message):
            if match.start() > last:
                parts.append(html.escape(message[last : match.start()]))
            url = match.group(0)
            safe_url = html.escape(url, quote=True)
            parts.append(f'<a href="{safe_url}">{html.escape(url)}</a>')
            last = match.end()
            has_link = True
        parts.append(html.escape(message[last:]))
        return "".join(parts), has_link

    def _verify_credentials(self, context=None):
        """Validate credentials with STS from a background worker."""
        profile, region = context or self.get_profile_region()
        context = (profile, region)
        self._credential_verification_error = None
        logger.debug("Verifying credentials for profile=%s region=%s", profile, region)

        try:
            session = self._create_aws_session(profile, region)
            sts = session.client("sts")
            identity = sts.get_caller_identity()
            account_id = identity.get("Account")
            cache = getattr(self, "_account_id_cache", None)
            if cache is not None and account_id:
                cache[f"{profile}:{region}"] = account_id
            logger.debug("STS get_caller_identity succeeded.")
            return CredentialVerification(True, False, credential_display_metadata(session))
        except (botocore.exceptions.BotoCoreError, ClientError) as e:
            self._credential_verification_error = (context, e)
            logger.debug("STS get_caller_identity failed: %s", e)
            if isinstance(
                e, (NoCredentialsError, PartialCredentialsError, SSOTokenLoadError, botocore.exceptions.ProfileNotFound)
            ):
                return False, True
            return False, self._is_auth_error(e)

    def _clear_search_fields(self):
        for entry in (self.ec2_search_entry, self.rds_search_entry, self.ecs_search_entry):
            entry.clear()

    def _on_account_changed(self):
        """When the account changes, reload the region list for the new profile and refresh resources."""
        self._bookmark_destination = None
        load_context = self._begin_automatic_load(
            (self._current_profile_name() or default_profile, self._initial_region())
        )
        self._refresh_status_message()
        self._clear_search_fields()
        self.load_regions(load_context=load_context)
        self.refresh_views(load_context=load_context)
        if hasattr(self, "bookmarks_widget"):
            self.bookmarks_widget.selection_changed()
            self._update_resource_bookmark_buttons()

    def _on_region_changed(self):
        """When the region changes, remember the choice for the current account."""
        self._bookmark_destination = None
        self._clear_search_fields()
        profile = self._current_profile_name()
        ridx = self.region_combo.currentIndex()
        region = (
            self.region_combo.itemData(ridx, Qt.ItemDataRole.UserRole) if ridx >= 0 else None
        ) or self.region_combo.currentText()
        if profile and region:
            self.settings.setdefault("aws", {}).setdefault("account_regions", {})[profile] = region
        load_context = self._begin_automatic_load(self.get_profile_region())
        self._refresh_status_message()
        self.refresh_views(load_context=load_context)
        if hasattr(self, "bookmarks_widget"):
            self.bookmarks_widget.selection_changed()
            self._update_resource_bookmark_buttons()

    def _get_profile_region(self, profile_name):
        """Read ``region`` from the AWS config file for the given profile. Returns None if not set."""
        session = botocore.session.Session()
        config_path = os.path.expanduser(session.get_config_variable("config_file") or aws_config_file)
        config = ConfigParser()
        if os.path.exists(config_path):
            config.read(config_path)
        section = "default" if profile_name == "default" else f"profile {profile_name}"
        return config.get(section, "region", fallback=None)

    def _get_sso_region(self, profile_name):
        """Read ``sso_region`` from ~/.aws/config (or platform equivalent) for the given profile (used for SSO login)."""
        session = botocore.session.Session()
        config_path = os.path.expanduser(session.get_config_variable("config_file") or aws_config_file)
        config = ConfigParser()
        if os.path.exists(config_path):
            config.read(config_path)
        section = "default" if profile_name == "default" else f"profile {profile_name}"
        return config.get(section, "sso_region", fallback=None)

    def _select_region(self, region_code):
        """Select a region in region_combo by its code, if present."""
        for i in range(self.region_combo.count()):
            if self.region_combo.itemData(i, Qt.ItemDataRole.UserRole) == region_code:
                self.region_combo.setCurrentIndex(i)
                return

    def get_profile_region(self):
        """Return the selected profile and region with fallbacks."""
        profile = self._current_profile_name()
        index = self.region_combo.currentIndex()
        region = (
            (self.region_combo.itemData(index, Qt.ItemDataRole.UserRole) if index >= 0 else None)
            or self.settings.get("aws", {}).get("region")
            or default_region
        )
        return profile, region

    def _current_profile_name(self):
        index = self.account_combo.currentIndex()
        if index >= 0:
            stored = self.account_combo.itemData(index, Qt.ItemDataRole.UserRole)
            if stored:
                return stored
        return self.account_combo.currentText() or self.settings.get("aws", {}).get("profile") or default_profile

    def _select_profile_name(self, desired_profile, profiles):
        if desired_profile in profiles:
            target = desired_profile
        elif default_profile in profiles:
            target = default_profile
        elif profiles:
            target = profiles[0]
        else:
            return

        for index in range(self.account_combo.count()):
            if self.account_combo.itemData(index, Qt.ItemDataRole.UserRole) == target:
                self.account_combo.setCurrentIndex(index)
                return

    def _update_profile_statuses(self, failed_profiles, attempted_profiles=None, unknown_profiles=None):
        failed_set = set(failed_profiles or [])
        attempted_set = set(attempted_profiles or [])
        unknown_set = set(unknown_profiles or [])
        for index in range(self.account_combo.count()):
            base_name = self.account_combo.itemData(index, Qt.ItemDataRole.UserRole)
            if not base_name:
                base_name = self.account_combo.itemText(index)
                self.account_combo.setItemData(index, base_name, Qt.ItemDataRole.UserRole)
            if attempted_set and base_name not in attempted_set:
                continue
            if base_name in unknown_set:
                status = emojis.STATUS_UNKNOWN
            elif base_name in failed_set:
                status = emojis.STATUS_ERROR
            else:
                status = emojis.STATUS_OK
            account_id = self.account_combo.itemData(index, Qt.ItemDataRole.UserRole + 1)
            self.account_combo.setItemText(index, self._account_item_text(status, base_name, account_id))
            if account_id:
                self.account_combo.setItemData(index, account_id, Qt.ItemDataRole.ToolTipRole)

    def _mark_profile_known(self, profile_name):
        if not profile_name:
            return
        for index in range(self.account_combo.count()):
            base_name = self.account_combo.itemData(index, Qt.ItemDataRole.UserRole)
            if base_name == profile_name:
                account_id = self.account_combo.itemData(index, Qt.ItemDataRole.UserRole + 1)
                self.account_combo.setItemText(index, self._account_item_text(emojis.STATUS_OK, base_name, account_id))
                if account_id:
                    self.account_combo.setItemData(index, account_id, Qt.ItemDataRole.ToolTipRole)
                return

    def _profiles_with_expired_credentials(self, profiles):
        session = botocore.session.Session()
        non_sso_profiles = {profile for profile in profiles if not self._profile_has_sso_settings(profile, session)}
        statuses = {profile: self._profile_status_detail(profile)[0] for profile in non_sso_profiles}
        unverified = sorted(profile for profile, status in statuses.items() if status not in ("known", "failed"))
        credential_failed = sorted(profile for profile, status in statuses.items() if status == "failed")
        profiles = [profile for profile in profiles if profile not in non_sso_profiles]
        if not profiles:
            return credential_failed, unverified
        credentials_path = os.path.expanduser(
            session.get_config_variable("credentials_file") or aws_shared_credentials_file
        )
        config_path = os.path.expanduser(session.get_config_variable("config_file") or aws_config_file)
        sso_config = ConfigParser()
        if os.path.exists(config_path):
            sso_config.read(config_path)
        logger.debug(
            "SSO cache scan profiles=%s config_path=%s credentials_path=%s",
            len(profiles),
            config_path,
            credentials_path,
        )
        if not os.path.exists(credentials_path):
            expired = list(credential_failed)
            unknown = list(unverified)
            for profile_name in profiles:
                section = profile_name if profile_name == "default" else f"profile {profile_name}"
                has_sso_config = False
                if sso_config.has_section(section):
                    has_sso_config = bool(
                        sso_config.get(section, "sso_session", fallback=None)
                        or sso_config.get(section, "sso_start_url", fallback=None)
                    )
                else:
                    logger.debug("SSO cache skipped profile=%s reason=no_sso_config", profile_name)
                start_url = self._resolve_sso_start_url(
                    profile_name,
                    config=sso_config,
                    session=session,
                    log_missing=False,
                )
                status = self._sso_cache_status(profile_name) if start_url else None
                if status == "expired":
                    expired.append(profile_name)
                elif start_url and status != "valid":
                    unknown.append(profile_name)
            return expired, unknown

        config = ConfigParser()
        config.read(credentials_path)
        logger.debug(
            "SSO credentials loaded path=%s sections=%s",
            credentials_path,
            len(config.sections()),
        )
        failed = list(credential_failed)
        unknown = list(unverified)
        now = datetime.now(timezone.utc)
        for profile_name in profiles:
            section = profile_name if profile_name == "default" else f"profile {profile_name}"
            has_sso_config = False
            if sso_config.has_section(section):
                has_sso_config = bool(
                    sso_config.get(section, "sso_session", fallback=None)
                    or sso_config.get(section, "sso_start_url", fallback=None)
                )
            else:
                logger.debug("SSO cache skipped profile=%s reason=no_sso_config", profile_name)
            start_url = self._resolve_sso_start_url(
                profile_name,
                config=sso_config,
                session=session,
                log_missing=False,
            )
            if not start_url and has_sso_config:
                logger.debug("SSO cache skipped profile=%s reason=no_start_url", profile_name)
            cache_status = self._sso_cache_status(profile_name) if start_url else None
            if start_url:
                logger.debug("SSO cache status profile=%s status=%s", profile_name, cache_status or "none")
            section = profile_name if profile_name == "default" else profile_name
            if not config.has_section(section):
                logger.debug(
                    "SSO status profile=%s section=%s keys=%s expires=%s cache=%s result=%s",
                    profile_name,
                    False,
                    False,
                    False,
                    cache_status or "none",
                    "failed" if cache_status == "expired" else "unknown",
                )
                if cache_status == "expired":
                    failed.append(profile_name)
                elif start_url:
                    unknown.append(profile_name)
                continue
            access_key = config.get(section, "aws_access_key_id", fallback=None)
            secret_key = config.get(section, "aws_secret_access_key", fallback=None)
            if not access_key or not secret_key:
                logger.debug(
                    "SSO status profile=%s section=%s keys=%s expires=%s cache=%s result=%s",
                    profile_name,
                    True,
                    False,
                    False,
                    cache_status or "none",
                    "failed" if cache_status == "expired" else "unknown",
                )
                if cache_status == "expired":
                    failed.append(profile_name)
                elif start_url:
                    unknown.append(profile_name)
                continue
            expires = config.get(section, "aws_session_expiration", fallback=None)
            if not expires:
                logger.debug(
                    "SSO status profile=%s section=%s keys=%s expires=%s cache=%s result=%s",
                    profile_name,
                    True,
                    True,
                    False,
                    cache_status or "none",
                    "known",
                )
                continue
            try:
                expiration = self._parse_expiration(expires)
                if expiration is None:
                    raise ValueError(f"Unparseable expiration: {expires}")
                if expiration.tzinfo is None:
                    expiration = expiration.replace(tzinfo=timezone.utc)
                if now >= expiration:
                    logger.debug(
                        "SSO status profile=%s section=%s keys=%s expires=%s cache=%s result=%s",
                        profile_name,
                        True,
                        True,
                        True,
                        cache_status or "none",
                        "failed",
                    )
                    failed.append(profile_name)
                else:
                    logger.debug(
                        "SSO status profile=%s section=%s keys=%s expires=%s cache=%s result=%s",
                        profile_name,
                        True,
                        True,
                        True,
                        cache_status or "none",
                        "known",
                    )
            except ValueError:
                if cache_status == "expired":
                    result = "failed"
                    failed.append(profile_name)
                elif cache_status == "valid":
                    result = "known"
                else:
                    result = "unknown"
                    unknown.append(profile_name)
                logger.debug(
                    "SSO status profile=%s section=%s keys=%s expires=%s cache=%s result=%s",
                    profile_name,
                    True,
                    True,
                    True,
                    cache_status or "none",
                    result,
                )
        return failed, unknown

    def _resolve_sso_start_url(self, profile_name, config=None, session=None, log_missing=False):
        session = session or botocore.session.Session()
        config_path = os.path.expanduser(session.get_config_variable("config_file") or aws_config_file)
        if not os.path.exists(config_path):
            return None

        if config is None:
            config = ConfigParser()
            config.read(config_path)

        section = profile_name if profile_name == "default" else f"profile {profile_name}"
        if not config.has_section(section):
            if log_missing:
                logger.debug("SSO cache missing profile section=%s", section)
            return None

        session_name = config.get(section, "sso_session", fallback=None)
        if session_name:
            session_section = f"sso-session {session_name}"
            start_url = config.get(session_section, "sso_start_url", fallback=None)
        else:
            start_url = config.get(section, "sso_start_url", fallback=None)

        if not start_url:
            if log_missing:
                logger.debug("SSO cache missing start_url profile=%s", profile_name)
            return None

        return start_url

    def _sso_cache_status(self, profile_name):
        status, _expiration = self._sso_cache_details(profile_name)
        return status

    def _sso_cache_details(self, profile_name, session=None):
        session = session or botocore.session.Session()
        start_url = self._resolve_sso_start_url(profile_name, session=session, log_missing=True)
        if not start_url:
            return None, None

        start_url = start_url.rstrip("/")

        cache_path = session.get_config_variable("sso_cache") or "~/.aws/sso/cache"
        cache_path = os.path.expanduser(cache_path)
        if not os.path.exists(cache_path):
            logger.debug("SSO cache path missing path=%s", cache_path)
            return None, None

        logger.debug("SSO cache check profile=%s start_url=%s", profile_name, start_url)
        found_match = False
        for cache_file in Path(cache_path).iterdir():
            if cache_file.suffix != ".json":
                continue
            try:
                with open(cache_file, "r") as handle:
                    data = json.load(handle)
            except (OSError, json.JSONDecodeError):
                continue
            cache_start = data.get("startUrl") or data.get("startURL")
            if not cache_start:
                continue
            cache_start = cache_start.rstrip("/")
            if cache_start != start_url:
                logger.debug(
                    "SSO cache mismatch profile=%s cache_start=%s file=%s",
                    profile_name,
                    cache_start,
                    cache_file,
                )
                continue
            found_match = True
            logger.debug("SSO cache match profile=%s file=%s", profile_name, cache_file)
            expires_at = data.get("expiresAt")
            if not expires_at:
                return None, None

            expiration = self._parse_expiration(expires_at)
            if expiration is None:
                return None, None
            if datetime.now(timezone.utc) >= expiration:
                return "expired", expiration
            return "valid", expiration
        if not found_match:
            logger.debug("SSO cache no match profile=%s start_url=%s path=%s", profile_name, start_url, cache_path)
        return None, None

    def _fetch_ec2_items(self, profile, region):
        """Fetch EC2 instances from AWS and return a list of {base, tags} dicts."""
        session = self._create_aws_session(profile, region)
        ec2 = session.client("ec2")
        items = []
        paginator = ec2.get_paginator("describe_instances")
        for page in paginator.paginate():
            for reservation in page.get("Reservations", []):
                for instance in reservation.get("Instances", []):
                    tags = tags_to_dict(instance.get("Tags", []))
                    launch_time = instance.get("LaunchTime")
                    launch_time_str = launch_time.strftime("%Y-%m-%d %H:%M UTC") if launch_time else "N/A"
                    base = {
                        "Name": tags.get("Name", "N/A"),
                        "Instance ID": instance["InstanceId"],
                        "State": instance["State"]["Name"],
                        "Instance Type": instance["InstanceType"],
                        "Launch Time": launch_time_str,
                        "Availability Zone": instance.get("Placement", {}).get("AvailabilityZone", "N/A"),
                        "Private IP": (instance.get("NetworkInterfaces") or [{}])[0].get("PrivateIpAddress", ""),
                        "_root_device_type": instance.get("RootDeviceType", ""),
                        "_account_id": reservation.get("OwnerId", ""),
                    }
                    items.append({"base": base, "tags": tags})
        return items

    def ec2_refresh_view(self, *, load_context=None):
        """Load EC2 instances in a worker thread and update the UI."""
        self.update_ec2_action_buttons()
        self._set_tab_loading("ec2", True)
        profile, region = self.get_profile_region()
        context = (profile, region)
        request = self._begin_resource_request("ec2")
        clear_context = load_context or self._load_error_context_for((profile, region))

        def fetch_ec2():
            return self._fetch_ec2_items(profile, region)

        def on_done(items):
            if not self._resource_request_current("ec2", request, context):
                self._end_resource_request("ec2", request)
                return
            refreshed_at = datetime.now(timezone.utc)
            self._note_displayed_resource("ec2", context)
            self.ec2_all_items = items
            self.on_ec2_search()
            self.update_ec2_action_buttons()
            self._last_refresh_times["ec2"] = refreshed_at
            self._set_tab_loading("ec2", False)
            self._apply_idle_status()
            self._cache_resource_items("ec2", profile, region, items, refreshed_at)
            self._try_unlock_toolbar()
            self._ec2_check_poll_complete(items)
            self._clear_load_error("ec2", clear_context)

        self._start_worker(
            fetch_ec2,
            on_done,
            "EC2 Error",
            "Error loading EC2 instances",
            on_error=lambda _: self._end_resource_request("ec2", request),
            context=context,
            notify_error=self._load_error_notifier("ec2", load_context),
        )

    def _fetch_rds_items(self, profile, region):
        rds = self._create_aws_session(profile, region).client("rds")
        items = []
        paginator = rds.get_paginator("describe_db_instances")
        for page in paginator.paginate():
            for instance in page.get("DBInstances", []):
                arn = instance.get("DBInstanceArn")
                tags = fetch_rds_tags(rds, arn) if arn else {}
                base = {
                    "DB identifier": instance["DBInstanceIdentifier"],
                    "Status": instance["DBInstanceStatus"],
                    "Engine": instance["Engine"],
                    "EngineVersion": instance.get("EngineVersion", ""),
                    "DB Class": instance.get("DBInstanceClass", ""),
                    "ARN": arn or "",
                    "Endpoint": instance.get("Endpoint", {}).get("Address", ""),
                    "Endpoint Port": str(instance.get("Endpoint", {}).get("Port", "")),
                    "_resource_id": instance.get("DbiResourceId", ""),
                    "_cluster_id": instance.get("DBClusterIdentifier", ""),
                    "_replica_source": instance.get("ReadReplicaSourceDBInstanceIdentifier", ""),
                    "_replica_source_cluster": instance.get("ReadReplicaSourceDBClusterIdentifier", ""),
                    "_replicas": (
                        instance.get("ReadReplicaDBInstanceIdentifiers", [])
                        + instance.get("ReadReplicaDBClusterIdentifiers", [])
                    ),
                    "_multi_az": instance.get("MultiAZ", False),
                }
                items.append({"base": base, "tags": tags})
        return items

    def rds_refresh_view(self, *, load_context=None):
        """Load RDS instances in a worker thread and update the UI."""
        self.update_rds_action_buttons()
        self._set_tab_loading("rds", True)
        profile, region = context = self.get_profile_region()
        request = self._begin_resource_request("rds")
        clear_context = load_context or self._load_error_context_for(context)

        def on_done(items):
            if not self._resource_request_current("rds", request, context):
                self._end_resource_request("rds", request)
                return
            refreshed_at = datetime.now(timezone.utc)
            self._note_displayed_resource("rds", context)
            refreshed_at = datetime.now(timezone.utc)
            self.rds_all_items = items
            self.on_rds_search()
            self.update_rds_action_buttons()
            self._last_refresh_times["rds"] = refreshed_at
            self._last_refresh_times["rds"] = refreshed_at
            self._set_tab_loading("rds", False)
            self._apply_idle_status()
            self._cache_resource_items("rds", profile, region, items, refreshed_at)
            self._try_unlock_toolbar()
            self._rds_check_poll_complete(items)
            self._clear_load_error("rds", clear_context)

        self._start_worker(
            partial(self._fetch_rds_items, profile, region),
            on_done,
            "RDS Error",
            "Error loading RDS instances",
            on_error=lambda _: self._end_resource_request("rds", request),
            context=context,
            notify_error=self._load_error_notifier("rds", load_context),
        )

    def ecs_refresh_view(self, *, load_context=None):
        """Load ECS clusters in a worker thread and populate the Cluster column."""
        self._clear_drill_levels("ecs", ("cluster", "service", "task", "container"))
        self.ecs_connect_button.setEnabled(False)
        self.ecs_info_button.setEnabled(False)
        profile, region = context = self.get_profile_region()
        request = self._begin_resource_request("ecs")
        self._ecs_drilling = False
        clear_context = load_context or self._load_error_context_for(context)
        # Invalidate the drill cache for the current profile:region on explicit refresh
        ck = self._resource_cache_key(profile, region)
        self._ecs_drill_cache.pop(ck, None)
        self._set_tab_loading("ecs", True)

        def on_done(clusters):
            if self._resource_request_current("ecs", request, context):
                self._on_ecs_tab_loaded(clusters, profile, region, load_context=clear_context)
            else:
                self._end_resource_request("ecs", request)

        self._start_worker(
            lambda: self._fetch_ecs_clusters_data(profile, region),
            on_done,
            "ECS Error",
            "Error loading ECS clusters",
            on_error=lambda _: self._end_resource_request("ecs", request),
            context=context,
            notify_error=self._load_error_notifier("ecs", load_context),
        )

    def _render_ecs_clusters(self, clusters):
        """Store cluster data and populate the Cluster list if the tab is visible."""
        logger.debug("_render_ecs_clusters called with %d clusters", len(clusters))
        # Always clear downstream columns and store data
        self._clear_drill_levels("ecs", ("service", "task", "container"))
        self._ecs_items_data["cluster"] = clusters
        # Populate the list widget
        self._populate_cluster_list(clusters)

    @staticmethod
    def _ec2_action_allowed(base, action):
        if not base.get("Instance ID"):
            return False
        state = str(base.get("State") or "").lower()
        if action in ("connect", "port_forward"):
            return state == "running"
        if base.get("_root_device_type") == "instance-store":
            return False
        return state == {"start": "stopped", "stop": "running"}.get(action)

    @staticmethod
    def _rds_action_allowed(base, action):
        if not base.get("DB identifier"):
            return False
        status = str(base.get("Status") or "").lower()
        if action == "port_forward":
            return status == "available" and bool(str(base.get("Endpoint") or "").strip())
        engine = str(base.get("Engine") or "").lower()
        if base.get("_cluster_id") or engine.startswith("aurora"):
            return False
        if action == "start":
            return status == "stopped"
        if action == "stop":
            return (
                status == "available"
                and not base.get("_replica_source")
                and not base.get("_replica_source_cluster")
                and not base.get("_replicas")
                and not (base.get("_multi_az") and "sqlserver" in engine)
            )
        return False

    def _selected_action_items(self, resource, action):
        tree = getattr(self, f"{resource}_tree")
        allowed = getattr(self, f"_{resource}_action_allowed")
        return [
            item
            for item in tree.selectedItems()
            if allowed((item.data(0, Qt.ItemDataRole.UserRole) or {}).get("base", {}), action)
        ]

    @staticmethod
    def _ecs_action_allowed(task_base, container_base):
        return (
            str(task_base.get("_task_status") or "").upper() == "RUNNING"
            and task_base.get("_exec_enabled") is True
            and str(container_base.get("_container_status") or "").upper() == "RUNNING"
            and str(container_base.get("_exec_agent_status") or "").upper() == "RUNNING"
        )

    @staticmethod
    def _eks_action_allowed(pod_base, container_base):
        state = container_base.get("_container_state") or {}
        return str(pod_base.get("Status") or "").lower() not in {"succeeded", "failed"} and isinstance(
            state.get("running"), dict
        )

    @staticmethod
    def _eks_pod_container_data(pod):
        return {
            "_containers": [
                container["name"] for container in pod.get("spec", {}).get("containers", []) if container.get("name")
            ],
            "_container_states": {
                status["name"]: status.get("state", {})
                for status in pod.get("status", {}).get("containerStatuses", [])
                if status.get("name")
            },
        }

    @staticmethod
    def _eks_container_items(base, pod_key):
        return [
            {
                "base": {
                    "EKS Resources": name,
                    "Type": "container",
                    "_cache_key": f"{pod_key}::c::{name}",
                    "_pod_key": pod_key,
                    "_container_state": base.get("_container_states", {}).get(name, {}),
                },
                "tags": {},
            }
            for name in base.get("_containers", [])
        ]

    def update_ec2_action_buttons(self):
        """Enable or disable EC2 actions based on selection state."""
        items = self.ec2_tree.selectedItems()
        self._update_flat_resource_count("ec2")
        self.ec2_info_button.setEnabled(bool(items))
        can_connect = bool(self._selected_action_items("ec2", "connect"))
        self.ec2_connect_button.setEnabled(can_connect)
        self.ec2_alternate_connect_button.setEnabled(can_connect)
        self.ec2_sftp_button.setEnabled(can_connect)
        self.ec2_sftp_download.setEnabled(can_connect and len(items) == 1)
        self.ec2_sftp_upload.setEnabled(can_connect and len(items) == 1)
        self.ec2_port_forward_button.setEnabled(
            len(items) == 1 and bool(self._selected_action_items("ec2", "port_forward"))
        )
        idle = "ec2" not in self._bulk_actions_in_progress
        self.start_ec2_button.setEnabled(idle and bool(self._selected_action_items("ec2", "start")))
        self.stop_ec2_button.setEnabled(idle and bool(self._selected_action_items("ec2", "stop")))
        self._update_resource_bookmark_button("ec2")

    def update_rds_action_buttons(self):
        """Enable or disable RDS actions based on selection state."""
        items = self.rds_tree.selectedItems()
        self._update_flat_resource_count("rds")
        self.rds_info_button.setEnabled(bool(items))
        self.rds_port_forward_button.setEnabled(
            len(items) == 1 and bool(self._selected_action_items("rds", "port_forward"))
        )
        idle = "rds" not in self._bulk_actions_in_progress
        self.start_rds_button.setEnabled(idle and bool(self._selected_action_items("rds", "start")))
        self.stop_rds_button.setEnabled(idle and bool(self._selected_action_items("rds", "stop")))
        self._update_resource_bookmark_button("rds")

    def update_ecs_action_buttons(self):
        """Enable or disable ECS actions based on selection state."""
        self._update_drill_level_count("ecs", "container")
        self.ecs_connect_button.setEnabled(bool(self._selected_ecs_containers()))
        # Enable info for any selected item across all four columns
        has_any = any(self._ecs_lists[level].currentItem() for level in ("cluster", "service", "task", "container"))
        self.ecs_info_button.setEnabled(has_any)

    def on_ec2_search(self, _text=None):
        """Filter EC2 rows across visible columns."""
        query = self.ec2_search_entry.text().lower().strip()

        items = getattr(self, "ec2_all_items", [])
        if not items:
            self._render_flat_items("ec2", [])
            return

        if not query:
            self._render_flat_items("ec2", items)
            return

        columns = self._get_visible_column_labels(self.ec2_tree)
        if not columns:
            columns = list(self._resource_base_columns.get("ec2", []))

        def matches(item):
            base = item.get("base", {})
            tags = item.get("tags", {})
            for column in columns:
                if column in base:
                    value = base.get(column, "")
                else:
                    value = tags.get(column, "")
                if query in str(value).lower():
                    return True
            return False

        filtered = [item for item in items if matches(item)]
        self._render_flat_items("ec2", filtered)

    def on_rds_search(self, _text=None):
        """Filter RDS rows across visible columns."""
        query = self.rds_search_entry.text().lower().strip()

        items = getattr(self, "rds_all_items", [])
        if not items:
            self._render_flat_items("rds", [])
            return

        if not query:
            self._render_flat_items("rds", items)
            return

        columns = self._get_visible_column_labels(self.rds_tree)
        if not columns:
            columns = list(self._resource_base_columns.get("rds", []))

        def matches(item):
            base = item.get("base", {})
            tags = item.get("tags", {})
            for column in columns:
                if column in base:
                    value = base.get(column, "")
                else:
                    value = tags.get(column, "")
                if query in str(value).lower():
                    return True
            return False

        filtered = [item for item in items if matches(item)]
        self._render_flat_items("rds", filtered)

    def on_ecs_search(self, _text=None):
        """Filter each ECS list column by the search query."""
        query = self.ecs_search_entry.text().lower().strip()
        for level in ("cluster", "service", "task", "container"):
            list_widget = self._ecs_lists[level]
            for idx in range(list_widget.count()):
                item = list_widget.item(idx)
                item.setHidden(bool(query) and query not in item.text().lower())
            self._update_drill_level_count("ecs", level)
        self._update_resource_bookmark_button("ecs")

    # ------------------------------------------------------------------
    # ECS single-click / selection: show cached children
    # ------------------------------------------------------------------

    def _ecs_select_cluster(self, current, _previous):
        """When a cluster is selected, show cached services if available."""
        if current is None:
            return
        data = current.data(Qt.ItemDataRole.UserRole) or {}
        cluster_arn = (data.get("base") or {}).get("ARN", "")
        if not cluster_arn:
            return
        self._clear_drill_levels("ecs", ("service", "task", "container"))
        ck = self._resource_cache_key(*self.get_profile_region())
        cached = self._ecs_drill_cache.get(ck, {}).get(cluster_arn)
        if cached is not None:
            self._render_ecs_level("service", cached)
        self.update_ecs_action_buttons()

    def _ecs_select_service(self, current, _previous):
        """When a service is selected, show cached tasks if available."""
        if current is None:
            return
        data = current.data(Qt.ItemDataRole.UserRole) or {}
        service_arn = (data.get("base") or {}).get("ARN", "")
        if not service_arn:
            return
        self._clear_drill_levels("ecs", ("task", "container"))
        ck = self._resource_cache_key(*self.get_profile_region())
        cached = self._ecs_drill_cache.get(ck, {}).get(service_arn)
        if cached is not None:
            self._render_ecs_level("task", cached)
        self.update_ecs_action_buttons()

    def _ecs_select_task(self, current, _previous):
        """When a task is selected, show cached containers if available."""
        if current is None:
            return
        data = current.data(Qt.ItemDataRole.UserRole) or {}
        task_arn = (data.get("base") or {}).get("ARN", "")
        if not task_arn:
            return
        self._clear_drill_levels("ecs", ("container",))
        ck = self._resource_cache_key(*self.get_profile_region())
        cached = self._ecs_drill_cache.get(ck, {}).get(task_arn)
        if cached is not None:
            self._render_ecs_level("container", cached)
        self.update_ecs_action_buttons()

    # ------------------------------------------------------------------
    # ECS cache invalidation helpers
    # ------------------------------------------------------------------

    def _ecs_invalidate_children(self, ck, parent_arn):
        """Remove parent_arn from drill cache and recursively remove all descendants."""
        scope = self._ecs_drill_cache.get(ck)
        if scope is None:
            return
        children = scope.pop(parent_arn, None)
        if children:
            for child in children:
                child_arn = (child.get("base") or {}).get("ARN", "")
                if child_arn:
                    self._ecs_invalidate_children(ck, child_arn)

    # ------------------------------------------------------------------
    # ECS double-click / Enter: force fresh fetch
    # ------------------------------------------------------------------

    def _ecs_drill_services(self, item):
        """Drill into a cluster: load its services."""
        if not item or self._ecs_drilling:
            return
        data = item.data(Qt.ItemDataRole.UserRole) or {}
        cluster_arn = (data.get("base") or {}).get("ARN", "")
        if not cluster_arn:
            return
        self._ecs_drilling = True
        self._clear_drill_levels("ecs", ("service", "task", "container"))
        self.update_ecs_action_buttons()
        profile, region = self.get_profile_region()
        ck = self._resource_cache_key(profile, region)
        self._ecs_invalidate_children(ck, cluster_arn)
        self._set_status_message("Loading services...", update_global=False)

        def on_done(services):
            self._ecs_drill_cache.setdefault(ck, {})[cluster_arn] = services
            self._render_ecs_level("service", services)
            self._apply_idle_status()

        completed, failed = self._drill_callbacks("ecs", "cluster", item, on_done)

        self._start_worker(
            lambda arn=cluster_arn: self.populate_services(arn, profile, region),
            completed,
            "ECS Error",
            f"Error fetching ECS services for {cluster_arn}",
            on_error=failed,
        )

    def _ecs_drill_tasks(self, item):
        """Drill into a service: load its tasks."""
        if not item or self._ecs_drilling:
            return
        data = item.data(Qt.ItemDataRole.UserRole) or {}
        service_arn = (data.get("base") or {}).get("ARN", "")
        if not service_arn:
            return
        cluster_item = self._ecs_lists["cluster"].currentItem()
        if not cluster_item:
            return
        cluster_data = cluster_item.data(Qt.ItemDataRole.UserRole) or {}
        cluster_arn = (cluster_data.get("base") or {}).get("ARN", "")
        self._ecs_drilling = True
        self._clear_drill_levels("ecs", ("task", "container"))
        self.update_ecs_action_buttons()
        profile, region = self.get_profile_region()
        ck = self._resource_cache_key(profile, region)
        self._ecs_invalidate_children(ck, service_arn)
        self._set_status_message("Loading tasks...", update_global=False)

        def on_done(tasks):
            self._ecs_drill_cache.setdefault(ck, {})[service_arn] = tasks
            self._render_ecs_level("task", tasks)
            self._apply_idle_status()

        completed, failed = self._drill_callbacks("ecs", "service", item, on_done)

        self._start_worker(
            lambda sarn=service_arn, carn=cluster_arn: self.populate_tasks(sarn, carn, profile, region),
            completed,
            "ECS Error",
            f"Error fetching ECS tasks for {service_arn}",
            on_error=failed,
        )

    def _ecs_drill_containers(self, item):
        """Drill into a task: load its containers."""
        if not item or self._ecs_drilling:
            return
        data = item.data(Qt.ItemDataRole.UserRole) or {}
        task_arn = (data.get("base") or {}).get("ARN", "")
        if not task_arn:
            return
        cluster_item = self._ecs_lists["cluster"].currentItem()
        if not cluster_item:
            return
        cluster_data = cluster_item.data(Qt.ItemDataRole.UserRole) or {}
        cluster_arn = (cluster_data.get("base") or {}).get("ARN", "")
        self._ecs_drilling = True
        self._clear_drill_levels("ecs", ("container",))
        self.update_ecs_action_buttons()
        profile, region = self.get_profile_region()
        ck = self._resource_cache_key(profile, region)
        self._ecs_invalidate_children(ck, task_arn)
        self._set_status_message("Loading containers...", update_global=False)

        def on_done(containers):
            self._ecs_drill_cache.setdefault(ck, {})[task_arn] = containers
            self._render_ecs_level("container", containers)
            self._apply_idle_status()
            self.update_ecs_action_buttons()

        completed, failed = self._drill_callbacks("ecs", "task", item, on_done)

        # Extract cached containers on the main thread (safe Qt access)
        prefetched_containers = (data.get("base") or {}).get("_containers", [])
        self._start_worker(
            lambda tarn=task_arn, carn=cluster_arn, pre=prefetched_containers: self.populate_containers(
                tarn, carn, profile, region, pre
            ),
            completed,
            "ECS Error",
            f"Error fetching ECS containers for {task_arn}",
            on_error=failed,
        )

    def _render_ecs_level(self, level, items):
        """Populate one of the ECS list columns with items."""
        list_widget = self._ecs_lists.get(level)
        if list_widget is None:
            return
        list_widget.setSortingEnabled(False)
        list_widget.clear()
        self._ecs_items_data[level] = items
        if not items:
            label_map = {"service": "No services", "task": "No tasks", "container": "No containers"}
            placeholder = QListWidgetItem(label_map.get(level, f"No {level}s"))
            placeholder.setFlags(Qt.ItemFlag.NoItemFlags)
            list_widget.addItem(placeholder)
        else:
            for entry in items:
                base = entry.get("base", {})
                display = base.get("ECS Resources", base.get("ARN", ""))
                widget_item = QListWidgetItem(display)
                widget_item.setData(Qt.ItemDataRole.UserRole, entry)
                list_widget.addItem(widget_item)
        list_widget.setSortingEnabled(True)
        list_widget.sortItems(Qt.SortOrder.AscendingOrder)
        self._update_drill_level_count("ecs", level)
        logger.debug(
            "_render_ecs_level(%s): added %d items (count=%d)",
            level,
            len(items),
            list_widget.count(),
        )

    # ------------------------------------------------------------------
    # EC2 / RDS status polling after start/stop
    # ------------------------------------------------------------------

    _EC2_TRANSITIONAL_STATES = {"pending", "stopping", "shutting-down"}
    _RDS_TRANSITIONAL_STATES = {"starting", "stopping", "modifying", "backing-up", "rebooting"}

    def _start_ec2_status_poll(self, instance_ids):
        """Begin polling EC2 until *instance_ids* reach a stable state."""
        self._ec2_poll_ids.update(instance_ids)
        self._ec2_poll_ctx = self.get_profile_region()
        if not self._ec2_poll_timer.isActive():
            self._ec2_poll_timer.start()

    def _ec2_poll_tick(self):
        """Timer callback: trigger an EC2 refresh to re-check states."""
        if not self._ec2_poll_ids or self.get_profile_region() != self._ec2_poll_ctx:
            self._ec2_poll_ids.clear()
            self._ec2_poll_timer.stop()
            return
        self.ec2_refresh_view()

    def _ec2_check_poll_complete(self, items):
        """Called after EC2 refresh; stop polling when all tracked instances are stable."""
        if not self._ec2_poll_ids:
            return
        found = set()
        for item in items:
            iid = item.get("base", {}).get("Instance ID", "")
            if iid in self._ec2_poll_ids:
                found.add(iid)
                state = item.get("base", {}).get("State", "").lower()
                if state not in self._EC2_TRANSITIONAL_STATES:
                    self._ec2_poll_ids.discard(iid)
        # Remove IDs that disappeared from the results (e.g. terminated)
        self._ec2_poll_ids &= found
        if not self._ec2_poll_ids:
            self._ec2_poll_timer.stop()

    def _start_rds_status_poll(self, db_ids):
        """Begin polling RDS until *db_ids* reach a stable state."""
        self._rds_poll_ids.update(db_ids)
        self._rds_poll_ctx = self.get_profile_region()
        if not self._rds_poll_timer.isActive():
            self._rds_poll_timer.start()

    def _rds_poll_tick(self):
        """Timer callback: trigger an RDS refresh to re-check statuses."""
        if not self._rds_poll_ids or self.get_profile_region() != self._rds_poll_ctx:
            self._rds_poll_ids.clear()
            self._rds_poll_timer.stop()
            return
        self.rds_refresh_view()

    def _rds_check_poll_complete(self, items):
        """Called after RDS refresh; stop polling when all tracked instances are stable."""
        if not self._rds_poll_ids:
            return
        found = set()
        for item in items:
            db_id = item.get("base", {}).get("DB identifier", "")
            if db_id in self._rds_poll_ids:
                found.add(db_id)
                status = item.get("base", {}).get("Status", "").lower()
                if status not in self._RDS_TRANSITIONAL_STATES:
                    self._rds_poll_ids.discard(db_id)
        self._rds_poll_ids &= found
        if not self._rds_poll_ids:
            self._rds_poll_timer.stop()

    def _format_bulk_targets(self, labels, limit=10):
        visible = list(labels[:limit])
        text = "\n".join(f"- {label}" for label in visible)
        remaining = len(labels) - len(visible)
        if remaining > 0:
            text += f"\n- ... and {remaining} more"
        return text

    def _confirm_stop_action(self, resource_name, labels):
        count = len(labels)
        warning = ""
        if self._bulk_warning_required(count):
            warning = f"This action affects {count} resources.\n\n"
        result = QMessageBox.question(
            self,
            f"Stop {resource_name}",
            f"{warning}Stop the following selected resources?\n\n{self._format_bulk_targets(labels)}",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        return result == QMessageBox.StandardButton.Yes

    def _execute_bulk_calls(self, identifiers, client_factory, operation, ignored_error_codes):
        client = client_factory()
        result = {"succeeded": [], "ignored": [], "failed": []}
        for index, identifier in enumerate(identifiers):
            try:
                operation(client, identifier)
                result["succeeded"].append(identifier)
            except ClientError as error:
                if self._is_auth_error(error):
                    result["auth_error"] = error
                    result["remaining"] = list(identifiers[index:])
                    break
                code = error.response.get("Error", {}).get("Code", "")
                if code in ignored_error_codes:
                    result["ignored"].append(identifier)
                else:
                    result["failed"].append((identifier, str(error)))
        return result

    def _start_bulk_resource_action(
        self,
        resource,
        action,
        identifiers,
        worker,
        poll_callback,
        refresh_callback,
        retrying=False,
        *,
        target=None,
    ):
        if resource in self._bulk_actions_in_progress:
            return
        context = (
            target.context
            if target is not None
            else (self.get_profile_region() if getattr(self, "account_combo", None) is not None else None)
        )
        self._bulk_actions_in_progress.add(resource)
        getattr(self, f"update_{resource}_action_buttons")()
        progress_verb = {"start": "Starting", "stop": "Stopping"}.get(action, f"{action.capitalize()}ing")
        self._set_status_message(f"{progress_verb} {len(identifiers)} {resource.upper()} resources...", context=context)

        combined = {"succeeded": [], "ignored": [], "failed": []}

        def finish():
            self._bulk_actions_in_progress.discard(resource)
            getattr(self, f"update_{resource}_action_buttons")()
            succeeded = combined["succeeded"]
            ignored = combined["ignored"]
            failed = combined["failed"]
            if succeeded and (target is None or context == self.get_profile_region()):
                poll_callback(succeeded)
            summary = f"{action.capitalize()} submitted for {len(succeeded)} resource(s)"
            if ignored:
                summary += f"; {len(ignored)} already in the requested state"
            if failed:
                summary += f"; {len(failed)} failed"
                details = "\n".join(f"{identifier}: {error}" for identifier, error in failed)
                self._show_non_modal_message(
                    f"{resource.upper()} {action.capitalize()} Errors",
                    summary,
                    icon=QMessageBox.Icon.Critical,
                    detailed_text=details,
                )
            self._show_transient_status_message(summary, 5000, context=context)
            if target is None:
                refresh_callback()
            else:
                scope = self._resource_cache_key(*target.context)
                self._resource_cache.get(resource, {}).pop(scope, None)
                if target.context == self.get_profile_region():
                    refresh_callback()
                selected = self.bookmarks_widget.selected()
                if selected is not None and selected.key == target.bookmark.key:
                    self.bookmarks_widget.resolve(force=True)

        def terminal_error(error, remaining):
            combined["failed"].extend((identifier, str(error)) for identifier in remaining)
            if self._is_auth_error(error) and (target is None or context == self.get_profile_region()):
                self._auth_required = True
            finish()

        def fail(error, remaining, retried):
            if not retried and self._handle_auth_error(
                error,
                retry=lambda: submit(remaining, True),
                on_error=lambda failure: terminal_error(failure, remaining),
                context=context,
            ):
                return
            terminal_error(error, remaining)

        def completed(result, remaining, retried):
            for key in combined:
                combined[key].extend(result.get(key, []))
            if result.get("auth_error") is not None:
                fail(result["auth_error"], result["remaining"], retried)
            else:
                finish()

        def submit(remaining, retried):
            self._start_worker(
                lambda: worker(remaining),
                lambda result: completed(result, remaining, retried),
                f"{resource.upper()} {action.capitalize()} Error",
                f"Unable to {action} selected resources",
                on_error=lambda error: fail(error, remaining, retried),
                handle_auth=False,
                silent=True,
                context=context,
            )

        submit(list(identifiers), retrying)

    def ec2_start_instance(self, *, target=None):
        self._change_instance_state("ec2", "start", target)

    def ec2_stop_instance(self, *, target=None):
        self._change_instance_state("ec2", "stop", target)

    def _flat_action_bases(self, resource, action, target):
        if target is not None:
            return [target.base] if self._bookmark_flat_allowed(target, action=action) else []
        return [self._get_item_metadata(item)[0] for item in self._selected_action_items(resource, action)]

    def _change_instance_state(self, resource, action, target):
        if resource in self._bulk_actions_in_progress:
            return
        bases = self._flat_action_bases(resource, action, target)
        if not bases:
            return
        ec2 = resource == "ec2"
        key = "Instance ID" if ec2 else "DB identifier"
        identifiers = [base[key] for base in bases]
        profile, region = target.context if target is not None else self.get_profile_region()
        if action == "stop":
            labels = [
                f"{name} ({base[key]})" if ec2 and (name := base.get("Name")) not in (None, "", "N/A") else base[key]
                for base in bases
            ]
            if target is not None:
                labels[0] += f" [{profile} / {region}]"
            if not self._confirm_stop_action(f"{resource.upper()} Instances", labels):
                return
        elif not self._confirm_bulk_action("Start", len(identifiers)):
            return

        def operate(client, identifier):
            if ec2:
                return getattr(client, f"{action}_instances")(InstanceIds=[identifier])
            return getattr(client, f"{action}_db_instance")(DBInstanceIdentifier=identifier)

        self._start_bulk_resource_action(
            resource,
            action,
            identifiers,
            lambda remaining=identifiers: self._execute_bulk_calls(
                remaining,
                lambda: self._create_aws_session(profile, region).client(resource),
                operate,
                {"InvalidInstanceID.IncorrectState" if ec2 else "InvalidDBInstanceState"},
            ),
            getattr(self, f"_start_{resource}_status_poll"),
            getattr(self, f"{resource}_refresh_view"),
            **({"target": target} if target is not None else {}),
        )

    def _ec2_uses_ssh(self):
        ssh = self.settings.get("ssh", {})
        return bool(ssh.get("enabled") and ssh.get("use_by_default"))

    def _apply_ec2_connection_settings(self):
        settings = self.settings.get("ssh", {})
        ssh_primary = self._ec2_uses_ssh()
        for button, ssh, shell_label in (
            (self.ec2_connect_button, ssh_primary, strings.CONNECT),
            (self.ec2_alternate_connect_button, not ssh_primary, strings.SSM),
        ):
            if ssh:
                set_button_label(button, emojis.SSH, strings.SSH, tooltip=strings.CONNECT_SSH_TOOLTIP)
            else:
                set_button_label(button, emojis.CONNECT, shell_label, tooltip=strings.CONNECT_SHELL_TOOLTIP)
        ssh_enabled = bool(settings.get("enabled"))
        self.ec2_alternate_connect_button.setVisible(ssh_enabled)
        ssh_bin = resolve_ssh_path(settings.get("ssh_path", "")) if ssh_enabled else None
        self._sftp_bin = resolve_sftp_path(ssh_bin, settings.get("sftp_path", "")) if ssh_bin else None
        self.ec2_sftp_bar.setVisible(bool(self._sftp_bin))

    def ec2_connect_to_instance(self, _item=None, _column=None, *, alternate=False, target=None, copy=None):
        """Open the chosen connection type for selected running EC2 instances."""
        if alternate and not self.settings.get("ssh", {}).get("enabled"):
            return
        protocol = "SSH" if self._ec2_uses_ssh() != alternate else "AWS"
        self._open_ec2_connection(protocol, target=target, copy=copy)

    def ec2_copy_connect_command(self, *, ssh=False, target=None):
        """Copy the chosen connection commands for selected running EC2 instances."""
        if ssh and not self.settings.get("ssh", {}).get("enabled"):
            return
        self._open_ec2_connection("SSH" if ssh else "AWS", copy=True, target=target)

    def ec2_open_sftp(self, *, copy=None, target=None):
        self._open_ec2_connection("SFTP", copy=copy, target=target)

    def _open_ec2_connection(self, protocol: Literal["AWS", "SSH", "SFTP"], *, copy=None, target=None):
        bookmark = target if isinstance(target, Bookmark) else None
        if bookmark is not None:
            base = {"Instance ID": bookmark.path[0], "Name": bookmark.name}
            targets = self._ec2_connection_targets(protocol, [base], bookmark.context, bookmark=bookmark)
        elif target is None:
            targets = self._selected_ec2_connect_targets(protocol=protocol)
        elif self._bookmark_can_connect(target):
            targets = self._ec2_connection_targets(protocol, [target.base], target.context, bookmark=target.bookmark)
        else:
            return
        self._open_connection_targets(targets, copy=copy, protocol=protocol, bookmark=bookmark)

    def _open_connection_targets(
        self, targets, *, copy, protocol: Literal["AWS", "SSH", "SFTP"] | None = None, bookmark=None
    ):
        if not targets:
            return
        if self._should_copy_connect_command() if copy is None else copy:
            commands = [command for command, _ in targets]
            if protocol is None:
                self._copy_connect_commands(commands)
            else:
                self._copy_connect_commands(commands, protocol=protocol)
            return
        if not self._confirm_bulk_action("Connect", len(targets)):
            return
        for command, terminal_title in targets:
            if bookmark is not None:
                self._launch_bookmark_connection(command, terminal_title)
            else:
                self.run_command_in_new_terminal(
                    self._wrap_interactive_terminal_command(command),
                    terminal_title=terminal_title,
                )

    def ec2_transfer_sftp(self, *, upload: bool, target=None):
        if not self._sftp_bin or (target is None and len(self.ec2_tree.selectedItems()) != 1):
            return
        context = target.context if target is not None else self.get_profile_region()
        if target is None:
            targets = self._selected_ec2_connect_targets(protocol="SFTP", context=context, batch=True)
        elif self._bookmark_can_connect(target):
            targets = self._ec2_connection_targets("SFTP", [target.base], context, batch=True, bookmark=target.bookmark)
        else:
            return
        if not targets:
            return
        command, title = targets[0]
        skip_warning = self.settings["ssh"]["sftp_skip_transfer_warning"]
        label = f"{title} ({context[0]} / {context[1]})" if target is not None else title
        dialog = SFTPTransferDialog(self, label, upload=upload, skip_warning=skip_warning)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        transfer = dialog.transfer
        suppress_warning = dialog.skip_warning
        dialog.deleteLater()
        if not accepted or transfer is None:
            return
        if suppress_warning and not skip_warning:
            try:
                update_raw_settings({"ssh": {"sftp_skip_transfer_warning": True}})
            except OSError as error:
                logger.warning("Unable to save settings to %s: %s", settings_file, error)
                self._set_status_message(strings.SETTINGS_SAVE_FAILED.format(error=error), context=context)
            else:
                self.settings["ssh"]["sftp_skip_transfer_warning"] = True

        def launch(batch):
            if not getattr(self, "_is_shutting_down", False):
                self.run_command_in_new_terminal(
                    TerminalBatch(command, batch, command.index("-b") + 1), terminal_title=title
                )

        self._start_worker(
            transfer.checked_batch,
            launch,
            strings.SFTP,
            strings.SFTP_TRANSFER_FAILED,
            handle_auth=False,
            context=context,
        )

    def _selected_ec2_connect_targets(self, *, protocol: Literal["AWS", "SSH", "SFTP"], context=None, batch=False):
        rows = [
            (item.data(0, Qt.ItemDataRole.UserRole) or {}).get("base", {})
            for item in self._selected_action_items("ec2", "connect")
        ]
        return self._ec2_connection_targets(protocol, rows, context or self.get_profile_region(), batch=batch)

    def _ec2_connection_targets(self, protocol, rows, context, *, batch=False, bookmark=None):
        if protocol == "SFTP" and not self._sftp_bin:
            return []
        if not rows:
            return []
        profile, region = context

        def collect_targets(build_command):
            targets = []
            for base in rows:
                instance_id = base["Instance ID"]
                command = build_command(instance_id, profile, region)
                if command:
                    name = str(base.get("Name", "")).strip()
                    terminal_title = name if name and name != "N/A" else instance_id
                    targets.append((command, terminal_title))
            return targets

        if protocol == "AWS":
            return collect_targets(self._build_ec2_connect_command)

        settings = self.settings["ssh"]
        try:
            ssh_bin = resolve_ssh_path(settings["ssh_path"])
            if not ssh_bin:
                raise ValueError(strings.SSH_CLIENT_NOT_FOUND)
            aws_bin = self._ensure_aws_cli_path(prompt=False)
            if not aws_bin:
                raise ValueError(strings.SSH_AWS_NOT_FOUND)
            build_command = build_ssh_command
            if protocol == "SFTP":
                build_command = partial(build_sftp_command, sftp_bin=self._sftp_bin, batch=batch)
            return collect_targets(
                partial(
                    build_command,
                    ssh_bin=ssh_bin,
                    aws_bin=os.path.abspath(aws_bin),
                    port=settings["port"],
                    ssh_args=ssh_login_arguments(
                        settings["user"], settings["identity_file"], settings["extra_options"]
                    ),
                    windows=os.name == "nt",
                )
            )
        except ValueError as error:
            template = strings.SFTP_SETUP_FAILED if protocol == "SFTP" else strings.SSH_SETUP_FAILED
            message = template.format(error=error)
            logger.warning("%s", message)
            self._set_status_message(message, context=(profile, region))
            if bookmark is not None and context != self.get_profile_region():
                self._bookmark_notice(bookmark, message)
            return []

    def _open_port_forward_dialog(
        self, instance_id, instance_name, profile, region, remote_port=8080, local_port=8080, destination_host=""
    ):
        """Show the port forward dialog, optionally pre-filling port and destination host."""
        dialog = QDialog(self)
        dialog.setWindowTitle("⇄ Port Forward")
        dialog.setModal(True)
        dialog.setMinimumWidth(560)

        layout = QVBoxLayout(dialog)
        form_layout = QFormLayout()

        remote_port_spin = QSpinBox()
        remote_port_spin.setRange(1, 65535)
        remote_port_spin.setValue(remote_port)
        form_layout.addRow("Remote port", remote_port_spin)

        local_port_spin = QSpinBox()
        local_port_spin.setRange(1, 65535)
        local_port_spin.setValue(local_port)
        form_layout.addRow("Local port", local_port_spin)

        remote_host_display = QLineEdit()
        remote_host_display.setReadOnly(True)
        remote_host_display.setText(instance_name)
        form_layout.addRow("Remote host", remote_host_display)

        remote_host_input = QLineEdit()
        remote_host_input.setPlaceholderText("Optional destination host")
        remote_host_input.setText(destination_host)
        form_layout.addRow("Destination host", remote_host_input)

        layout.addLayout(form_layout)

        destination_help = QLabel("If set, the remote host will forward traffic to this destination host.")
        destination_help.setWordWrap(True)
        destination_help.setContentsMargins(0, 2, 0, 6)
        layout.addWidget(destination_help)

        auto_restart_default = bool(self.settings.get("port_forward", {}).get("auto_restart_default", False))
        auto_restart_checkbox = QCheckBox("Auto-restart if the forward dies")
        auto_restart_checkbox.setChecked(auto_restart_default)
        layout.addWidget(auto_restart_checkbox)

        btn_layout = QHBoxLayout()
        copy_command_button = action_button(emojis.COMMAND, strings.COPY_COMMAND)
        manage_button = action_button(emojis.PORT_FORWARDS, strings.PORT_FORWARDS)
        ok_button = action_button(emojis.OK, strings.OK)
        ok_button.setDefault(True)
        cancel_button = action_button(emojis.CANCEL, strings.CANCEL)
        btn_layout.addWidget(copy_command_button)
        btn_layout.addWidget(manage_button)
        btn_layout.addStretch()
        btn_layout.addWidget(ok_button)
        btn_layout.addWidget(cancel_button)
        layout.addLayout(btn_layout)

        manage_button.clicked.connect(self._show_port_forward_manager)

        def build_port_forward_command():
            lp = int(local_port_spin.value())
            rp = int(remote_port_spin.value())
            rh = remote_host_input.text().strip()
            if rh:
                document = "AWS-StartPortForwardingSessionToRemoteHost"
                parameters = {
                    "host": [rh],
                    "portNumber": [str(rp)],
                    "localPortNumber": [str(lp)],
                }
            else:
                document = "AWS-StartPortForwardingSession"
                parameters = {
                    "portNumber": [str(rp)],
                    "localPortNumber": [str(lp)],
                }
            aws_bin = self._ensure_aws_cli_path(prompt=False) or "aws"
            args = [
                aws_bin,
                "ssm",
                "start-session",
                "--profile",
                profile,
                "--region",
                region,
                "--target",
                instance_id,
                "--document-name",
                document,
                "--parameters",
                json.dumps(parameters),
            ]
            try:
                return shlex.join(args)
            except AttributeError:
                return " ".join(shlex.quote(str(arg)) for arg in args)

        latest_command = ""

        def update_port_forward_command():
            nonlocal latest_command
            latest_command = build_port_forward_command()

        def copy_port_forward_command():
            text = latest_command.strip()
            if not text:
                return
            QApplication.clipboard().setText(text)
            self._show_transient_status_message("AWS CLI command copied.", 2000)

        def apply_forward():
            lp = int(local_port_spin.value())
            rp = int(remote_port_spin.value())
            rh = remote_host_input.text().strip()
            try:
                entry = self._start_port_forward(
                    instance_name,
                    instance_id,
                    profile,
                    region,
                    lp,
                    rp,
                    rh,
                    keep_alive=auto_restart_checkbox.isChecked(),
                    display_name=instance_name,
                )
            except RuntimeError as e:
                self._set_status_message(strings.PORT_FORWARD_FAILED.format(error=e), context=(profile, region))
                return
            if entry is None:
                return
            dialog.accept()
            self._set_status_message(strings.PORT_FORWARD_STARTING, context=(profile, region))

        ok_button.clicked.connect(apply_forward)
        cancel_button.clicked.connect(dialog.reject)
        remote_port_spin.valueChanged.connect(update_port_forward_command)
        local_port_spin.valueChanged.connect(update_port_forward_command)
        remote_host_input.textChanged.connect(update_port_forward_command)
        copy_command_button.clicked.connect(copy_port_forward_command)
        update_port_forward_command()
        dialog.exec()

    def ec2_open_port_forward(self, *, target=None):
        """Prompt for a port forward and start it for the selected instance."""
        if target is None and len(self.ec2_tree.selectedItems()) != 1:
            return
        bases = self._flat_action_bases("ec2", "port_forward", target)
        if not bases:
            return
        base = bases[0]
        instance_id = base["Instance ID"]
        instance_name = base.get("Name") or instance_id
        profile, region = target.context if target is not None else self.get_profile_region()
        self._open_port_forward_dialog(instance_id, instance_name, profile, region)

    @pyqtSlot()
    def _refresh_port_forward_manager(self):
        if not self._port_forward_tree:
            return
        tree = self._port_forward_tree

        # Build a map of currently displayed items keyed by (instance_id, local_port)
        existing = {}
        for i in range(tree.topLevelItemCount()):
            item = tree.topLevelItem(i)
            key = item.data(0, Qt.ItemDataRole.UserRole)
            if key:
                existing[key] = item

        # Update existing items or add new ones — never clear, so selection is preserved
        for entry in self._port_forwards:
            proc = entry.get("process")
            alive = proc is not None and proc.poll() is None
            if entry.get("stopping") or entry.get("_restarting"):
                status = emojis.STATUS_LOADING
            elif alive:
                status = emojis.STATUS_OK
            else:
                status = emojis.STATUS_ERROR
            started = entry["started"].astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")
            host = entry.get("remote_host") or ""
            name = entry.get("display_name") or entry.get("instance_name") or ""
            pid = str(proc.pid) if proc is not None else ""
            key = (entry["instance_id"], entry["local_port"])
            values = [
                status,
                name,
                entry["instance_id"],
                str(entry["local_port"]),
                str(entry["remote_port"]),
                host,
                entry["profile"],
                entry["region"],
                started,
                pid,
            ]
            if key in existing:
                item = existing.pop(key)
                for col, val in enumerate(values):
                    if item.text(col) != val:
                        item.setText(col, val)
            else:
                item = QTreeWidgetItem(tree, values)
                item.setData(0, Qt.ItemDataRole.UserRole, key)

        # Remove items that are no longer in self._port_forwards
        for item in existing.values():
            idx = tree.indexOfTopLevelItem(item)
            if idx >= 0:
                tree.takeTopLevelItem(idx)

    def _show_port_forward_manager(self):
        if self._port_forward_dialog and self._port_forward_dialog.isVisible():
            self._port_forward_dialog.raise_()
            self._port_forward_dialog.activateWindow()
            self._refresh_port_forward_manager()
            return

        dialog = QDialog(self)
        dialog.setWindowTitle(f"{emojis.PORT_FORWARDS} {strings.PORT_FORWARDS}")
        dialog.setModal(False)
        dialog.setMinimumSize(700, 320)

        layout = QVBoxLayout(dialog)

        _PF_KEY = "port_forwards"
        _PF_COLUMNS = ["●", "Name", "Instance", "Local", "Remote", "Remote Host", "Profile", "Region", "Started", "PID"]
        _PF_DEFAULT_HIDDEN = {"PID"}

        tree = ResourceTreeWidget()
        tree.setColumnCount(len(_PF_COLUMNS))
        tree.setHeaderLabels(_PF_COLUMNS)
        tree.setRootIsDecorated(False)
        tree.setSortingEnabled(True)
        tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        header = tree.header()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        header.setStretchLastSection(False)
        header.setSectionsMovable(True)
        header.setSortIndicatorShown(True)
        header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        tree.setColumnWidth(0, 28)
        layout.addWidget(tree)

        # ---- Column preference helpers ----

        def _pf_load_prefs():
            return self.settings.get("resources", {}).get("column_prefs", {}).get(_PF_KEY, {})

        def _pf_save_prefs():
            col_count = tree.columnCount()
            column_widths = {}
            hidden_columns = []
            column_order = []
            for vi in range(col_count):
                li = header.logicalIndex(vi)
                label = tree.headerItem().text(li)
                if not label:
                    continue
                column_order.append(label)
                if tree.isColumnHidden(li):
                    hidden_columns.append(label)
                else:
                    column_widths[label] = header.sectionSize(li)
            sort_li = header.sortIndicatorSection()
            sort_label = tree.headerItem().text(sort_li) if 0 <= sort_li < col_count else ""
            sort_ascending = header.sortIndicatorOrder() == Qt.SortOrder.AscendingOrder
            prefs = self.settings.setdefault("resources", {}).setdefault("column_prefs", {})
            prefs[_PF_KEY] = {
                "column_widths": column_widths,
                "column_order": column_order,
                "hidden_columns": hidden_columns,
                "sort_column": sort_label,
                "sort_ascending": sort_ascending,
            }
            self.save_settings()

        def _pf_apply_prefs():
            prefs = _pf_load_prefs()
            col_count = tree.columnCount()
            label_to_logical = {}
            for li in range(col_count):
                label_to_logical[tree.headerItem().text(li)] = li
            # Restore column order
            saved_order = prefs.get("column_order", [])
            if saved_order:
                target_vi = 0
                for label in saved_order:
                    li = label_to_logical.get(label)
                    if li is None:
                        continue
                    current_vi = header.visualIndex(li)
                    if current_vi != target_vi:
                        header.moveSection(current_vi, target_vi)
                    target_vi += 1
            # Restore column widths
            column_widths = prefs.get("column_widths", {})
            for label, width in column_widths.items():
                li = label_to_logical.get(label)
                if li is not None and width > 0:
                    header.resizeSection(li, width)
            # Always re-enforce the fixed status column
            header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
            tree.setColumnWidth(0, 28)
            # Restore hidden columns
            hidden_columns = prefs.get("hidden_columns")
            if hidden_columns is not None:
                hidden = set(hidden_columns)
                for i in range(col_count):
                    label = tree.headerItem().text(i)
                    tree.setColumnHidden(i, label in hidden)
            else:
                for i in range(col_count):
                    label = tree.headerItem().text(i)
                    tree.setColumnHidden(i, label in _PF_DEFAULT_HIDDEN)
            # Restore sort indicator
            sort_label = prefs.get("sort_column", "")
            sort_li = label_to_logical.get(sort_label)
            if sort_li is not None:
                order = (
                    Qt.SortOrder.AscendingOrder if prefs.get("sort_ascending", True) else Qt.SortOrder.DescendingOrder
                )
                tree.sortItems(sort_li, order)

        def _pf_distribute_columns():
            visible = [i for i in range(tree.columnCount()) if not tree.isColumnHidden(i) and i != 0]
            if not visible:
                return
            available = max(tree.viewport().width() - 28, 0)
            if available <= 0:
                return
            width = max(available // len(visible), 50)
            for i in visible:
                header.resizeSection(i, width)
            # Always re-enforce status column width
            header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
            tree.setColumnWidth(0, 28)

        _header_save_timer = QTimer(dialog)
        _header_save_timer.setSingleShot(True)
        _header_save_timer.timeout.connect(_pf_save_prefs)

        def _pf_schedule_header_save(*_):
            _header_save_timer.start(200)

        def _pf_toggle_column(idx, checked):
            tree.setColumnHidden(idx, not checked)
            _pf_save_prefs()
            _pf_distribute_columns()

        def _pf_show_columns_dialog():
            col_dialog = QDialog(dialog)
            col_dialog.setWindowTitle("Select Columns")
            col_dialog.setModal(True)
            col_dialog.setMinimumWidth(280)
            col_layout = QVBoxLayout(col_dialog)
            checkboxes = []
            for i in range(tree.columnCount()):
                label = tree.headerItem().text(i) or f"Column {i + 1}"
                cb = QCheckBox(label)
                cb.setChecked(not tree.isColumnHidden(i))
                checkboxes.append((i, cb))
                col_layout.addWidget(cb)
            col_btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
            set_button_label(col_btns.button(QDialogButtonBox.StandardButton.Ok), emojis.OK, strings.OK)
            set_button_label(col_btns.button(QDialogButtonBox.StandardButton.Cancel), emojis.CANCEL, strings.CANCEL)
            col_layout.addWidget(col_btns)

            def _apply_col():
                for i, cb in checkboxes:
                    tree.setColumnHidden(i, not cb.isChecked())
                _pf_save_prefs()
                _pf_distribute_columns()
                col_dialog.accept()

            col_btns.accepted.connect(_apply_col)
            col_btns.rejected.connect(col_dialog.reject)
            col_dialog.exec()

        def _pf_show_column_menu(position):
            menu = QMenu(tree)
            act = menu.addAction("Columns...")
            act.triggered.connect(_pf_show_columns_dialog)
            menu.addSeparator()
            for i in range(tree.columnCount()):
                label = tree.headerItem().text(i) or f"Column {i + 1}"
                action = menu.addAction(label)
                action.setCheckable(True)
                action.setChecked(not tree.isColumnHidden(i))
                action.toggled.connect(partial(_pf_toggle_column, i))
            menu.exec(header.mapToGlobal(position))

        header.customContextMenuRequested.connect(_pf_show_column_menu)
        header.sectionMoved.connect(_pf_schedule_header_save)
        header.sectionResized.connect(_pf_schedule_header_save)
        header.sortIndicatorChanged.connect(_pf_schedule_header_save)

        stop_button = action_button(emojis.STOP, strings.STOP, tooltip="Stop active selected forwards")
        restart_button = action_button(emojis.RESTART, strings.RESTART, tooltip="Restart inactive selected forwards")
        remove_button = action_button(emojis.REMOVE, strings.REMOVE, tooltip="Remove inactive selected forwards")
        remove_stale_button = action_button(emojis.SWEEP, strings.SWEEP, tooltip="Remove all inactive forwards")
        close_button = action_button(emojis.CLOSE, strings.CLOSE)
        for btn in (stop_button, restart_button, remove_button, remove_stale_button):
            btn.setEnabled(False)
        button_row = QHBoxLayout()
        button_row.addWidget(stop_button)
        button_row.addWidget(restart_button)
        button_row.addWidget(remove_button)
        button_row.addWidget(remove_stale_button)
        button_row.addStretch()
        button_row.addWidget(close_button)
        layout.addLayout(button_row)

        self._port_forward_dialog = dialog
        self._port_forward_tree = tree
        self._port_forward_selected = None
        self._port_forward_selected_keys = set()

        def _get_entry_from_item(item):
            if not item:
                return None
            key = item.data(0, Qt.ItemDataRole.UserRole)
            if not key:
                return None
            instance_id, local_port = key
            return next(
                (e for e in self._port_forwards if e["instance_id"] == instance_id and e["local_port"] == local_port),
                None,
            )

        def _get_selected_entries():
            return [e for item in tree.selectedItems() if (e := _get_entry_from_item(item)) is not None]

        def _is_alive(entry):
            proc = entry.get("process")
            return bool(entry.get("_restarting")) or (proc is not None and proc.poll() is None)

        def update_buttons():
            entries = _get_selected_entries()
            has_any_dead = any(not _is_alive(e) for e in self._port_forwards)
            remove_stale_button.setEnabled(has_any_dead)
            if not entries:
                stop_button.setEnabled(False)
                restart_button.setEnabled(False)
                remove_button.setEnabled(False)
                return
            stop_button.setEnabled(any(_is_alive(e) for e in entries))
            restart_button.setEnabled(any(not _is_alive(e) for e in entries))
            remove_button.setEnabled(any(not _is_alive(e) for e in entries))

        def on_selection_changed():
            selected = tree.currentItem()
            self._port_forward_selected = selected.data(0, Qt.ItemDataRole.UserRole) if selected else None
            self._port_forward_selected_keys = {item.data(0, Qt.ItemDataRole.UserRole) for item in tree.selectedItems()}
            update_buttons()

        def stop_selected():
            entries = [e for e in _get_selected_entries() if _is_alive(e)]
            if not entries:
                QMessageBox.information(self, "No Selection", "Select a running port forward to stop.")
                return
            for entry in entries:
                self._stop_port_forward(entry)
            self._refresh_port_forward_manager()
            update_buttons()

        def restart_selected():
            entries = [e for e in _get_selected_entries() if not _is_alive(e)]
            if not entries:
                QMessageBox.information(self, "No Selection", "Select a dead port forward to restart.")
                return
            for entry in entries:
                self._restart_port_forward_entry(entry)
            self._refresh_port_forward_manager()
            update_buttons()

        def remove_selected():
            entries = [e for e in _get_selected_entries() if not _is_alive(e)]
            if not entries:
                QMessageBox.information(self, "No Selection", "Select a dead port forward to remove.")
                return
            for entry in entries:
                self._stop_port_forward(entry)
            self._refresh_port_forward_manager()
            update_buttons()

        def remove_stale():
            dead = [e for e in self._port_forwards if not _is_alive(e)]
            for entry in dead:
                self._stop_port_forward(entry)
            self._refresh_port_forward_manager()
            update_buttons()

        def show_context_menu(position):
            item = tree.itemAt(position)
            if not item:
                return
            # If the right-clicked item is not already selected, replace the selection
            if not item.isSelected():
                tree.setCurrentItem(item)
            entries = _get_selected_entries()
            if not entries:
                return
            has_running = any(_is_alive(e) for e in entries)
            has_dead = any(not _is_alive(e) for e in entries)
            menu = QMenu(tree)
            if has_running:
                act = menu.addAction(menu_label(self.settings, emojis.STOP, strings.STOP))
                act.triggered.connect(stop_selected)
            if has_dead:
                act = menu.addAction(menu_label(self.settings, emojis.RESTART, strings.RESTART))
                act.triggered.connect(restart_selected)
                act2 = menu.addAction(menu_label(self.settings, emojis.REMOVE, strings.REMOVE))
                act2.triggered.connect(remove_selected)
            menu.exec(tree.viewport().mapToGlobal(position))

        refresh_timer = QTimer(dialog)
        refresh_timer.setInterval(1000)
        refresh_timer.timeout.connect(self._refresh_port_forward_manager)
        refresh_timer.timeout.connect(update_buttons)
        refresh_timer.start()
        self._port_forward_refresh_timer = refresh_timer

        def on_close(_result):
            refresh_timer.stop()
            self._port_forward_dialog = None
            self._port_forward_tree = None
            self._port_forward_refresh_timer = None

        stop_button.clicked.connect(stop_selected)
        restart_button.clicked.connect(restart_selected)
        remove_button.clicked.connect(remove_selected)
        remove_stale_button.clicked.connect(remove_stale)
        tree.itemSelectionChanged.connect(on_selection_changed)
        tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        tree.customContextMenuRequested.connect(show_context_menu)
        close_button.clicked.connect(dialog.accept)
        dialog.finished.connect(on_close)
        _pf_apply_prefs()
        self._refresh_port_forward_manager()
        update_buttons()
        QTimer.singleShot(0, _pf_distribute_columns)
        dialog.show()

    def _prune_port_forwards(self):
        for entry in list(self._port_forwards):
            proc = entry.get("process")
            if (
                not entry.get("_restarting")
                and not entry.get("keep_alive")
                and (proc is None or proc.poll() is not None)
            ):
                self._stop_port_forward(entry)

    def _start_port_forward_process(self, instance_id, profile, region, local_port, remote_port, remote_host=None):
        aws_bin = self._ensure_aws_cli_path(prompt=False)
        if not aws_bin:
            raise RuntimeError("AWS CLI not configured.")
        logger.info(
            "Starting port forward instance=%s local=%s remote=%s host=%s",
            instance_id,
            local_port,
            remote_port,
            remote_host or "",
        )
        return launch_port_forward(
            instance_id,
            profile,
            region,
            local_port,
            remote_port,
            remote_host,
            aws_bin=aws_bin,
            creationflags=self._subprocess_creationflags(),
            cleanup=self._terminate_port_forward_session,
        )

    def _start_port_forward(
        self,
        instance_name,
        instance_id,
        profile,
        region,
        local_port,
        remote_port,
        remote_host=None,
        keep_alive=False,
        display_name=None,
    ):
        if getattr(self, "_port_forward_closing", False):
            raise RuntimeError(strings.STOPPING_PORT_FORWARDS)
        if not self._is_local_port_free(local_port):
            raise RuntimeError(f"Local port {local_port} is already in use.")
        if any(entry["local_port"] == local_port and entry.get("_restarting") for entry in self._port_forwards):
            raise RuntimeError(f"Local port {local_port} is already in use.")
        entry = {
            "instance_name": instance_name,
            "display_name": display_name,
            "instance_id": instance_id,
            "profile": profile,
            "region": region,
            "local_port": local_port,
            "remote_port": remote_port,
            "remote_host": remote_host,
            "keep_alive": keep_alive,
            "started": datetime.now(timezone.utc),
            "process": None,
        }
        self._port_forwards.append(entry)
        self._restart_port_forward_entry(entry)
        self._refresh_port_forward_manager()
        return entry

    def _stop_port_forward(self, entry):
        if entry.get("stopping"):
            return
        entry["stopping"] = True
        if entry in self._port_forwards:
            self._port_forwards.remove(entry)
        self._queue_port_forward_cleanup(entry)
        self._refresh_port_forward_manager()

    def _get_port_forward_jobs(self):
        if getattr(self, "_port_forward_jobs", None) is None:
            self._port_forward_jobs = PortForwardJobs(self)
        return self._port_forward_jobs

    def _queue_port_forward_cleanup(self, entry):
        snapshot = dict(entry)
        proc = snapshot.get("process")
        if isinstance(proc, PortForwardProcess):
            snapshot.update(proc.context)
        if proc is None and not snapshot.get("session_id") and not snapshot.get("reason"):
            return
        context = snapshot.get("profile"), snapshot.get("region")

        def completed(confirmed):
            if not confirmed:
                self._set_status_message(strings.PORT_FORWARD_CLEANUP_UNCONFIRMED, context=context)

        def failed(error):
            logger.warning("Port-forward cleanup failed (%s)", type(error).__name__)
            completed(False)

        self._get_port_forward_jobs().submit(lambda: self._cleanup_port_forward(snapshot), completed, failed)

    def _cleanup_port_forward(self, entry):
        proc = entry.get("process")

        def cleanup():
            stopped = True
            try:
                stop_process(proc)
            except (OSError, subprocess.TimeoutExpired) as error:
                logger.warning("Failed to stop local port-forward process (%s)", type(error).__name__)
                stopped = False
            return bool(self._terminate_port_forward_session(entry)) and stopped

        if isinstance(proc, PortForwardProcess):
            return proc.cleanup(cleanup)
        return cleanup()

    def _terminate_port_forward_session(self, entry):
        aws_bin = entry.get("aws_bin") or self._ensure_aws_cli_path(prompt=False)
        if not aws_bin:
            return False
        profile = entry.get("profile")
        region = entry.get("region")
        instance_id = entry.get("instance_id")
        if not profile or not region or not instance_id:
            return False
        session_id = entry.get("session_id")
        if session_id:
            return self._terminate_ssm_session(aws_bin, profile, region, session_id)
        reason = entry.get("reason")
        if not reason:
            logger.warning("SSM session is unidentified; cleanup unconfirmed")
            return False

        describe_args = [
            aws_bin,
            "ssm",
            "describe-sessions",
            "--state",
            "Active",
            "--filters",
            f"key=Target,value={instance_id}",
            "--profile",
            profile,
            "--region",
            region,
            "--output",
            "json",
        ]
        self._log_aws_cli_command(describe_args, "describe-sessions")
        try:
            result = subprocess.run(
                describe_args,
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
                creationflags=self._subprocess_creationflags(),
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            logger.warning("SSM session discovery unavailable (%s); cleanup unconfirmed", type(error).__name__)
            return False
        if result.returncode != 0:
            logger.warning("SSM session discovery failed; cleanup unconfirmed")
            return False
        try:
            payload = json.loads(result.stdout)
        except json.JSONDecodeError:
            logger.warning("Failed to parse SSM session discovery output; cleanup unconfirmed")
            return False
        sessions = payload.get("Sessions", []) if isinstance(payload, dict) else []
        if not isinstance(sessions, list):
            logger.warning("Invalid SSM session discovery output; cleanup unconfirmed")
            return False

        started = entry.get("started")
        matches = []
        for session in sessions:
            if not isinstance(session, dict) or session.get("Reason") != reason:
                continue
            document = session.get("DocumentName", "")
            if document not in {"AWS-StartPortForwardingSession", "AWS-StartPortForwardingSessionToRemoteHost"}:
                continue
            if entry.get("document") and document != entry["document"]:
                continue
            session_id = session.get("SessionId")
            start_text = session.get("StartDate")
            if not isinstance(session_id, str) or not session_id or not isinstance(start_text, str):
                continue
            try:
                start_dt = datetime.fromisoformat(str(start_text))
            except ValueError:
                continue
            if start_dt.utcoffset() is None:
                continue
            if started and abs((start_dt - started).total_seconds()) > 600:
                continue
            matches.append(session_id)
        if len(matches) != 1:
            logger.warning("SSM session discovery did not identify one owned session; cleanup unconfirmed")
            return False
        return self._terminate_ssm_session(aws_bin, profile, region, matches[0])

    def _terminate_ssm_session(self, aws_bin, profile, region, session_id):
        terminate_args = [
            aws_bin,
            "ssm",
            "terminate-session",
            "--session-id",
            session_id,
            "--profile",
            profile,
            "--region",
            region,
        ]
        self._log_aws_cli_command(terminate_args, "terminate-session")
        try:
            result = subprocess.run(
                terminate_args,
                capture_output=True,
                text=True,
                check=False,
                timeout=10,
                creationflags=self._subprocess_creationflags(),
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            logger.warning("SSM session termination unavailable (%s); cleanup unconfirmed", type(error).__name__)
            return False
        if result.returncode != 0:
            logger.warning("SSM session termination failed; cleanup unconfirmed")
            return False
        return True

    def _wait_for_local_port(self, port, timeout=5.0):
        start = time.perf_counter()
        while time.perf_counter() - start < timeout:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                    return True
            except OSError:
                time.sleep(0.2)
        return False

    def _is_local_port_free(self, port):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind(("127.0.0.1", port))
        except OSError:
            return False
        return True

    def _terminate_all_port_forwards(self):
        for entry in list(self._port_forwards):
            self._stop_port_forward(entry)

    def _open_ec2_picker_for_rds(self, profile, region, rds_endpoint_address, rds_endpoint_port):
        """Open a modal EC2 instance picker for the RDS port-forward flow.

        Returns (instance_id, instance_name) or None if cancelled.
        """
        ec2_columns = self._resource_base_columns.get("ec2", ["Name", "Instance ID", "State", "Private IP"])
        name_col = ec2_columns.index("Name") if "Name" in ec2_columns else 0

        _PICKER_PREFS_KEY = "rds_ec2_picker"
        _PICKER_DEFAULT_VISIBLE = {"Name", "Instance ID", "State", "Private IP"}

        dialog = QDialog(self)
        dialog.setWindowTitle("⇄ Port Forward — Select EC2 Instance")
        dialog.setModal(True)
        dialog.setMinimumSize(700, 420)

        layout = QVBoxLayout(dialog)

        endpoint_label = QLabel(
            f"Select an EC2 instance that can reach the RDS endpoint:<br>"
            f"<b>{rds_endpoint_address}:{rds_endpoint_port}</b>"
        )
        endpoint_label.setTextFormat(Qt.TextFormat.RichText)
        endpoint_label.setWordWrap(True)
        layout.addWidget(endpoint_label)

        search_edit = QLineEdit()
        self._configure_search_field(search_edit, "🔎︎ Type to filter…")
        layout.addWidget(search_edit)

        tree = ResourceTreeWidget()
        tree.setColumnCount(len(ec2_columns))
        tree.setHeaderLabels(ec2_columns)
        tree.setRootIsDecorated(False)
        tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        tree.setSortingEnabled(True)
        tree_header = tree.header()
        tree_header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        tree_header.setStretchLastSection(False)
        tree_header.setSectionsMovable(True)
        tree_header.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        layout.addWidget(tree)

        # ---- Column preference helpers (stored under "rds_ec2_picker" in settings) ----

        def _picker_load_prefs():
            return self.settings.get("resources", {}).get("column_prefs", {}).get(_PICKER_PREFS_KEY, {})

        def _picker_save_prefs():
            col_count = tree.columnCount()
            column_widths = {}
            hidden_columns = []
            column_order = []
            for vi in range(col_count):
                li = tree_header.logicalIndex(vi)
                label = tree.headerItem().text(li)
                if not label:
                    continue
                column_order.append(label)
                if tree.isColumnHidden(li):
                    hidden_columns.append(label)
                else:
                    column_widths[label] = tree_header.sectionSize(li)
            sort_li = tree_header.sortIndicatorSection()
            sort_label = tree.headerItem().text(sort_li) if 0 <= sort_li < col_count else ""
            sort_ascending = tree_header.sortIndicatorOrder() == Qt.SortOrder.AscendingOrder
            prefs = self.settings.setdefault("resources", {}).setdefault("column_prefs", {})
            prefs[_PICKER_PREFS_KEY] = {
                "column_widths": column_widths,
                "column_order": column_order,
                "hidden_columns": hidden_columns,
                "sort_column": sort_label,
                "sort_ascending": sort_ascending,
            }
            self.save_settings()

        def _picker_apply_prefs():
            prefs = _picker_load_prefs()
            col_count = tree.columnCount()
            label_to_logical = {}
            for li in range(col_count):
                label_to_logical[tree.headerItem().text(li)] = li
            # Restore column order
            saved_order = prefs.get("column_order", [])
            if saved_order:
                target_vi = 0
                for label in saved_order:
                    li = label_to_logical.get(label)
                    if li is None:
                        continue
                    current_vi = tree_header.visualIndex(li)
                    if current_vi != target_vi:
                        tree_header.moveSection(current_vi, target_vi)
                    target_vi += 1
            # Restore column widths
            column_widths = prefs.get("column_widths", {})
            for label, width in column_widths.items():
                li = label_to_logical.get(label)
                if li is not None and width > 0:
                    tree_header.resizeSection(li, width)
            # Restore hidden columns
            hidden_columns = prefs.get("hidden_columns")
            if hidden_columns is not None:
                hidden = set(hidden_columns)
                for i in range(col_count):
                    label = tree.headerItem().text(i)
                    tree.setColumnHidden(i, label in hidden)
            else:
                for i in range(col_count):
                    label = tree.headerItem().text(i)
                    tree.setColumnHidden(i, label not in _PICKER_DEFAULT_VISIBLE)
            # Restore sort indicator
            sort_label = prefs.get("sort_column", "")
            sort_li = label_to_logical.get(sort_label)
            if sort_li is not None:
                order = (
                    Qt.SortOrder.AscendingOrder if prefs.get("sort_ascending", True) else Qt.SortOrder.DescendingOrder
                )
                tree.sortItems(sort_li, order)

        def _picker_distribute_columns():
            visible = [i for i in range(tree.columnCount()) if not tree.isColumnHidden(i)]
            if not visible:
                return
            available = tree.viewport().width()
            if available <= 0:
                return
            width = max(available // len(visible), 50)
            for i in visible:
                tree_header.resizeSection(i, width)

        def _picker_toggle_column(idx, checked):
            tree.setColumnHidden(idx, not checked)
            _picker_save_prefs()
            _picker_distribute_columns()

        def _picker_show_columns_dialog():
            col_dialog = QDialog(dialog)
            col_dialog.setWindowTitle("Select Columns")
            col_dialog.setModal(True)
            col_dialog.setMinimumWidth(280)
            col_layout = QVBoxLayout(col_dialog)
            checkboxes = []
            for i in range(tree.columnCount()):
                label = tree.headerItem().text(i) or f"Column {i + 1}"
                cb = QCheckBox(label)
                cb.setChecked(not tree.isColumnHidden(i))
                checkboxes.append((i, cb))
                col_layout.addWidget(cb)
            col_btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
            set_button_label(col_btns.button(QDialogButtonBox.StandardButton.Ok), emojis.OK, strings.OK)
            set_button_label(col_btns.button(QDialogButtonBox.StandardButton.Cancel), emojis.CANCEL, strings.CANCEL)
            col_layout.addWidget(col_btns)

            def _apply_col_dialog():
                for i, cb in checkboxes:
                    tree.setColumnHidden(i, not cb.isChecked())
                _picker_save_prefs()
                _picker_distribute_columns()
                col_dialog.accept()

            col_btns.accepted.connect(_apply_col_dialog)
            col_btns.rejected.connect(col_dialog.reject)
            col_dialog.exec()

        def _picker_show_column_menu(position):
            menu = QMenu(tree)
            act = menu.addAction("Columns...")
            act.triggered.connect(_picker_show_columns_dialog)
            menu.addSeparator()
            for i in range(tree.columnCount()):
                label = tree.headerItem().text(i) or f"Column {i + 1}"
                action = menu.addAction(label)
                action.setCheckable(True)
                action.setChecked(not tree.isColumnHidden(i))
                action.toggled.connect(partial(_picker_toggle_column, i))
            menu.exec(tree_header.mapToGlobal(position))

        tree_header.customContextMenuRequested.connect(_picker_show_column_menu)
        tree_header.sectionMoved.connect(lambda *_: _picker_save_prefs())
        tree_header.sectionResized.connect(lambda *_: _picker_save_prefs())
        tree_header.sortIndicatorChanged.connect(lambda *_: _picker_save_prefs())
        _picker_apply_prefs()

        btn_layout = QHBoxLayout()
        start_btn = action_button(emojis.START, strings.START)
        start_btn.setEnabled(False)
        refresh_btn = action_button(emojis.REFRESH, strings.REFRESH)
        btn_layout.addWidget(start_btn)
        btn_layout.addWidget(refresh_btn)
        btn_layout.addStretch()
        pf_btn = action_button(emojis.PORT_FORWARD, strings.PORT_FORWARD)
        pf_btn.setDefault(True)
        pf_btn.setEnabled(False)
        cancel_btn = action_button(emojis.CANCEL, strings.CANCEL)
        btn_layout.addWidget(pf_btn)
        btn_layout.addWidget(cancel_btn)
        layout.addLayout(btn_layout)

        result = [None]
        start_in_progress = False
        refresh_in_progress = False

        def populate_tree(items):
            tree.setSortingEnabled(False)
            tree.clear()
            for item_data in items:
                base = item_data.get("base", {})
                row_values = [str(base.get(col, "")) for col in ec2_columns]
                tree_item = QTreeWidgetItem(tree, row_values)
                tree_item.setData(0, Qt.ItemDataRole.UserRole, base)
            tree.setSortingEnabled(True)
            sort_col = tree_header.sortIndicatorSection()
            sort_order = tree_header.sortIndicatorOrder()
            if sort_col < 0:
                sort_col = name_col
                sort_order = Qt.SortOrder.AscendingOrder
            tree.sortItems(sort_col, sort_order)
            apply_search_filter()
            update_buttons()

        def apply_search_filter():
            query = search_edit.text().lower().strip()
            for i in range(tree.topLevelItemCount()):
                item = tree.topLevelItem(i)
                if not query:
                    item.setHidden(False)
                    continue
                base = item.data(0, Qt.ItemDataRole.UserRole) or {}
                matches = any(query in str(value).lower() for key, value in base.items() if not key.startswith("_"))
                item.setHidden(not matches)
            update_buttons()

        def update_buttons():
            refresh_btn.setEnabled(not start_in_progress and not refresh_in_progress)
            item = tree.currentItem()
            if not item or item.isHidden():
                start_btn.setEnabled(False)
                pf_btn.setEnabled(False)
                return
            base = item.data(0, Qt.ItemDataRole.UserRole) or {}
            start_btn.setEnabled(
                not start_in_progress and not refresh_in_progress and self._ec2_action_allowed(base, "start")
            )
            pf_btn.setEnabled(self._ec2_action_allowed(base, "port_forward"))

        def on_item_activated(_item=None, _col=None):
            on_accept()

        def do_refresh():
            nonlocal refresh_in_progress
            if start_in_progress or refresh_in_progress:
                return
            refresh_in_progress = True
            update_buttons()
            self._set_tab_loading("ec2", True)

            def on_fetched(items):
                nonlocal refresh_in_progress
                refresh_in_progress = False
                self._set_tab_loading("ec2", False)
                if not dialog.isVisible():
                    return
                self.ec2_all_items = items
                self.on_ec2_search()
                populate_tree(items)

            def on_error(_):
                nonlocal refresh_in_progress
                refresh_in_progress = False
                self._set_tab_loading("ec2", False)
                if dialog.isVisible():
                    update_buttons()

            self._start_worker(
                lambda: self._fetch_ec2_items(profile, region),
                on_fetched,
                "EC2 Error",
                "Error loading EC2 instances",
                on_error=on_error,
                context=(profile, region),
            )

        def on_start_instance():
            nonlocal start_in_progress
            if start_in_progress or refresh_in_progress:
                return
            item = tree.currentItem()
            if not item or item.isHidden():
                return
            base = item.data(0, Qt.ItemDataRole.UserRole) or {}
            if not self._ec2_action_allowed(base, "start"):
                return
            instance_id = base["Instance ID"]
            start_in_progress = True
            update_buttons()

            def start_instance():
                session = self._create_aws_session(profile, region)
                return session.client("ec2").start_instances(InstanceIds=[instance_id])

            def on_started(_):
                nonlocal start_in_progress
                start_in_progress = False
                if dialog.isVisible():
                    do_refresh()

            def on_error(_):
                nonlocal start_in_progress
                start_in_progress = False
                if dialog.isVisible():
                    update_buttons()

            self._start_worker(
                start_instance,
                on_started,
                strings.START_ERROR,
                f"{strings.START_FAILED} {instance_id}",
                on_error=on_error,
                context=(profile, region),
            )

        def on_accept():
            item = tree.currentItem()
            if not item or item.isHidden():
                return
            base = item.data(0, Qt.ItemDataRole.UserRole) or {}
            if not self._ec2_action_allowed(base, "port_forward"):
                return
            result[0] = (base["Instance ID"], base.get("Name") or base["Instance ID"])
            dialog.accept()

        def show_context_menu(position):
            item = tree.itemAt(position)
            if not item or item.isHidden():
                return
            tree.setCurrentItem(item)
            base = item.data(0, Qt.ItemDataRole.UserRole) or {}
            menu = QMenu(tree)
            if self._ec2_action_allowed(base, "start"):
                act = menu.addAction(menu_label(self.settings, emojis.START, strings.START))
                act.setEnabled(not start_in_progress and not refresh_in_progress)
                act.triggered.connect(on_start_instance)
            elif self._ec2_action_allowed(base, "port_forward"):
                act = menu.addAction(menu_label(self.settings, emojis.PORT_FORWARD, strings.PORT_FORWARD))
                act.triggered.connect(on_accept)
            if not menu.isEmpty():
                menu.exec(tree.viewport().mapToGlobal(position))

        pf_btn.clicked.connect(on_accept)
        cancel_btn.clicked.connect(dialog.reject)
        start_btn.clicked.connect(on_start_instance)
        refresh_btn.clicked.connect(do_refresh)
        tree.itemSelectionChanged.connect(update_buttons)
        tree.itemDoubleClicked.connect(on_item_activated)
        tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        tree.customContextMenuRequested.connect(show_context_menu)
        search_edit.textChanged.connect(apply_search_filter)

        context = (profile, region)
        if (
            context == self.get_profile_region()
            and getattr(self, "_displayed_resource_contexts", {}).get("ec2", context) == context
        ):
            cached = getattr(self, "ec2_all_items", [])
        else:
            scope = self._resource_cache_key(*context)
            cached = getattr(self, "_resource_cache", {}).get("ec2", {}).get(scope, {}).get("items", [])
        populate_tree(cached)
        if not cached:
            QTimer.singleShot(0, do_refresh)

        column_timer = QTimer(dialog)
        column_timer.setSingleShot(True)
        column_timer.timeout.connect(_picker_distribute_columns)
        column_timer.start(0)
        dialog.exec()
        return result[0]

    def rds_open_port_forward(self, _item=None, _column=None, *, target=None):
        """Open the EC2 picker and then the port forward dialog for the selected RDS instance."""
        if target is None and len(self.rds_tree.selectedItems()) != 1:
            return
        bases = self._flat_action_bases("rds", "port_forward", target)
        if not bases:
            return
        base = bases[0]
        rds_endpoint_address = base.get("Endpoint", "")
        try:
            rds_endpoint_port = int(base.get("Endpoint Port", "") or 5432)
        except ValueError:
            rds_endpoint_port = 5432
        profile, region = target.context if target is not None else self.get_profile_region()
        picked = self._open_ec2_picker_for_rds(profile, region, rds_endpoint_address, rds_endpoint_port)
        if not picked:
            return
        instance_id, instance_name = picked
        self._open_port_forward_dialog(
            instance_id,
            instance_name,
            profile,
            region,
            remote_port=rds_endpoint_port,
            local_port=rds_endpoint_port,
            destination_host=rds_endpoint_address,
        )

    def rds_start_instance(self, *, target=None):
        self._change_instance_state("rds", "start", target)

    def rds_stop_instance(self, *, target=None):
        self._change_instance_state("rds", "stop", target)

    def ecs_connect_to_container(self, _item=None, _column=None, *, target=None, copy=None):
        """Open ECS execute-command sessions for the selected containers."""
        selection = self._selected_ecs_containers() if target is None else self._selected_ecs_containers(target)
        if not selection:
            return
        container_names, task_arn, cluster_arn = selection
        profile, region = self.get_profile_region() if target is None else target.context
        targets = []
        for name in container_names:
            command = self._build_ecs_connect_command(name, task_arn, cluster_arn, profile, region)
            if command:
                targets.append((command, name))
        self._open_connection_targets(targets, copy=copy, bookmark=target if isinstance(target, Bookmark) else None)

    def ecs_copy_connect_command(self, *, target=None):
        """Copy the AWS CLI connect command for the selected ECS container."""
        selection = self._selected_ecs_containers() if target is None else self._selected_ecs_containers(target)
        if not selection:
            return
        container_names, task_arn, cluster_arn = selection
        profile, region = self.get_profile_region() if target is None else target.context
        commands = [
            self._build_ecs_connect_command(name, task_arn, cluster_arn, profile, region) for name in container_names
        ]
        self._copy_connect_commands([command for command in commands if command])

    def _selected_ecs_containers(self, target=None):
        if target is not None:
            if not isinstance(target, Bookmark) and not self._bookmark_can_connect(target):
                return None
            bookmark = target if isinstance(target, Bookmark) else target.bookmark
            cluster_arn, _, task_arn, name = bookmark.path
            return [name], task_arn, cluster_arn
        container_items = self._ecs_lists["container"].selectedItems()
        if not container_items:
            return None
        task_item = self._ecs_lists["task"].currentItem()
        cluster_item = self._ecs_lists["cluster"].currentItem()
        if not task_item or not cluster_item:
            return None
        task_data = task_item.data(Qt.ItemDataRole.UserRole) or {}
        task_base = task_data.get("base") or {}
        task_arn = task_base.get("ARN", "")
        cluster_data = cluster_item.data(Qt.ItemDataRole.UserRole) or {}
        cluster_arn = (cluster_data.get("base") or {}).get("ARN", "")
        if not task_arn or not cluster_arn:
            return None
        container_names = []
        for item in container_items:
            base = (item.data(Qt.ItemDataRole.UserRole) or {}).get("base", {})
            name = base.get("ECS Resources", "")
            if name and self._ecs_action_allowed(task_base, base):
                container_names.append(name)
        if not container_names:
            return None
        return container_names, task_arn, cluster_arn

    def _build_ec2_connect_command(self, instance_id, profile, region):
        aws_bin = self._aws_cli_command_prefix(quoted=False)
        if not aws_bin:
            return None
        return [aws_bin, "ssm", "start-session", "--profile", profile, "--region", region, "--target", instance_id]

    def _build_ecs_connect_command(self, container_name, task_arn, cluster_arn, profile, region):
        aws_bin = self._aws_cli_command_prefix(quoted=False)
        if not aws_bin:
            return None
        shell_cmd = "/bin/sh -c 'if [ -x /bin/bash ]; then exec /bin/bash --login; else exec /bin/sh; fi'"
        return [
            aws_bin,
            "ecs",
            "execute-command",
            "--profile",
            profile,
            "--region",
            region,
            "--cluster",
            cluster_arn,
            "--task",
            task_arn,
            "--container",
            container_name,
            "--interactive",
            "--command",
            shell_cmd,
        ]

    def _should_copy_connect_command(self):
        return bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.ControlModifier)

    def _copy_connect_commands(self, commands, *, protocol: Literal["AWS", "SSH", "SFTP"] = "AWS"):
        if not commands:
            return
        QApplication.clipboard().setText(
            "\n".join(
                format_shell_command(command, os.name == "nt", native_windows_args=protocol != "AWS")
                for command in commands
            )
        )
        noun = "command" if len(commands) == 1 else "commands"
        self._show_transient_status_message(f"{protocol} connect {noun} copied.", 2000)

    def _start_worker(
        self,
        func,
        on_finished,
        error_title,
        error_prefix,
        on_error=None,
        silent=False,
        handle_auth=True,
        before_retry=None,
        retrying=False,
        context=None,
        *,
        notify_error=None,
        is_current=None,
    ):
        """Run work on a background thread and handle errors in the UI."""
        if context is None and getattr(self, "account_combo", None) is not None:
            context = self.get_profile_region()

        def report_error(error):
            if is_current is not None and not is_current():
                return
            if on_error:
                on_error(error)
            if self._is_auth_error(error):
                if context is None or context == self.get_profile_region():
                    self._auth_required = True
                if context is not None:
                    self._record_credential_status(context, "failed")
            if silent:
                return
            if isinstance(error, subprocess.CalledProcessError):
                cmd_str = shlex.join(error.cmd) if isinstance(error.cmd, list) else error.cmd
                msg = f"Command '{cmd_str}' returned non-zero exit status {error.returncode}."
            else:
                msg = str(error)
            notify = notify_error if notify_error is not None else self._show_non_modal_message
            notify(
                error_title,
                f"{error_prefix}: {msg}",
                icon=QMessageBox.Icon.Critical,
            )

        def retry_operation():
            if is_current is not None and not is_current():
                return
            try:
                if getattr(self, "_is_shutting_down", False):
                    raise RuntimeError(strings.LOGIN_CANCELLED)
                if before_retry:
                    before_retry()
                self._start_worker(
                    func,
                    on_finished,
                    error_title,
                    error_prefix,
                    on_error=on_error,
                    silent=silent,
                    handle_auth=False,
                    retrying=True,
                    context=context,
                    notify_error=notify_error,
                    is_current=is_current,
                )
            except Exception as error:
                report_error(error)

        def handle_error(error):
            if is_current is not None and not is_current():
                return
            if (
                handle_auth
                and not retrying
                and self._handle_auth_error(
                    error,
                    retry=retry_operation,
                    on_error=report_error,
                    context=context,
                )
            ):
                return
            report_error(error)

        def remove_thread():
            if thread in self._threads:
                self._threads.remove(thread)

        thread = WorkerThread(func)
        thread.finished.connect(on_finished)
        thread.error.connect(handle_error)
        thread.finished.connect(lambda _: remove_thread())
        thread.error.connect(lambda _: remove_thread())
        self._threads.append(thread)
        thread.start()

    def _check_expiry_warning(self):
        """Periodically called: show an expiry warning dialog when credentials are close to expiring."""
        if self._expiry_warn_active or self._auth_prompt_active or self._login_running:
            return
        profile_name = self._current_profile_name()
        if not profile_name:
            return
        status, _reason, expiration, cache_expiration = self._profile_status_detail(profile_name)
        # Use credentials expiration when available; fall back to SSO cache expiration.
        effective = expiration or cache_expiration
        if not effective:
            return
        # Don't re-warn about the same expiration the user already dismissed.
        if effective == self._expiry_warned_expiration:
            return
        now = datetime.now(timezone.utc)
        remaining = (effective - now).total_seconds()
        # Only act when within the warning window or already expired.
        if remaining > EXPIRY_WARNING_THRESHOLD_SECONDS:
            return
        # Record we warned about this expiration so we don't spam if the user ignores.
        self._expiry_warned_expiration = effective
        local_exp = effective.astimezone().strftime("%Y-%m-%d %H:%M %Z")
        if remaining > 0:
            mins = int(remaining // 60)
            body = (
                f"Credentials for profile <b>{profile_name}</b> expire at "
                f"<b>{local_exp}</b> (in {mins} minute{'s' if mins != 1 else ''})."
            )
        else:
            body = f"Credentials for profile <b>{profile_name}</b> expired at <b>{local_exp}</b>."
        self._show_expiry_warning_dialog(body)

    def _show_expiry_warning_dialog(self, message):
        """Show a non-modal expiry warning dialog with AWS Login and Ignore buttons."""
        self._expiry_warn_active = True
        dialog = QMessageBox(self)
        dialog.setWindowTitle("AWS Credentials Expiring")
        dialog.setTextFormat(Qt.TextFormat.RichText)
        dialog.setText(message)
        dialog.setIcon(QMessageBox.Icon.Warning)
        login_btn = action_button(emojis.LOGIN, strings.LOGIN)
        dialog.addButton(login_btn, QMessageBox.ButtonRole.AcceptRole)
        dialog.addButton("Ignore", QMessageBox.ButtonRole.RejectRole)
        dialog.setModal(False)

        def _on_finished(_result):
            self._expiry_warn_active = False
            if dialog.clickedButton() is login_btn:
                self._start_aws_login()

        dialog.finished.connect(_on_finished)
        self._show_non_modal_dialog(dialog)

    def _handle_auth_error(self, error, retry=None, on_error=None, *, context=None):
        """Coalesce expired-credential failures into one non-modal login flow."""
        if not self._is_auth_error(error):
            return False
        if getattr(self, "_is_shutting_down", False):
            return False
        context = context or self.get_profile_region()
        active = getattr(self, "_auth_context", None) if self._auth_prompt_active or self._login_running else None
        if active is None and self._login_running:
            active = getattr(self, "_login_context", None)
        if active is not None and active[0] != context[0]:
            self._record_credential_status(context, "failed")
            busy = RuntimeError(strings.LOGIN_OTHER_PROFILE)
            if on_error is not None:
                on_error(busy)
            else:
                self._show_non_modal_message(strings.LOGIN, str(busy))
            return True
        if retry is not None or on_error is not None:
            self._pending_auth_operations.append((retry, on_error, error, context))
        if context == self.get_profile_region():
            self._auth_required = True
        self._record_credential_status(context, "failed")
        if self._auth_prompt_active or self._login_running:
            return True
        self._auth_context = context
        self._set_status_message(strings.LOGIN_NEEDED_STATUS, context=context)
        self._auth_prompt_active = True
        dialog = QMessageBox(self)
        self._auth_prompt_dialog = dialog
        dialog.setWindowTitle(strings.LOGIN_REQUIRED)
        dialog.setText(strings.LOGIN_REQUIRED_DETAIL)
        if context != self.get_profile_region():
            dialog.setTextFormat(Qt.TextFormat.PlainText)
            dialog.setInformativeText(strings.LOGIN_PROFILE_CONTEXT.format(profile=context[0], region=context[1]))
        dialog.setIcon(QMessageBox.Icon.Question)
        dialog.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        dialog.setModal(False)

        def chosen(_result):
            self._auth_prompt_active = False
            self._auth_prompt_dialog = None
            if dialog.clickedButton() is dialog.button(QMessageBox.StandardButton.Yes):
                self._run_aws_login_async(context=context)
            else:
                self._finish_auth_operations(False, RuntimeError(strings.LOGIN_CANCELLED), context=context)
            dialog.deleteLater()

        dialog.finished.connect(chosen)
        self._show_non_modal_dialog(dialog)
        return True

    def _finish_auth_operations(self, success, error=None, *, context=None):
        context = context or getattr(self, "_auth_context", None)
        pending = self._pending_auth_operations
        self._pending_auth_operations = []
        self._auth_prompt_active = False
        self._auth_context = None
        dialog = self._auth_prompt_dialog
        self._auth_prompt_dialog = None
        if dialog is not None:
            dialog.blockSignals(True)
            dialog.close()
            dialog.deleteLater()
        if not success:
            self._set_status_message(str(error or strings.LOGIN_FAILED), context=context)
        for retry, on_error, original_error, operation_context in pending:
            other_profile = context is not None and context[0] != operation_context[0]
            if success and not other_profile and retry is not None:
                QTimer.singleShot(0, retry)
            elif on_error is not None:
                on_error(error or (RuntimeError(strings.LOGIN_OTHER_PROFILE) if other_profile else original_error))
        return bool(pending)

    def _show_non_modal_dialog(self, dialog):
        """Allow input above modal windows without changing QObject ownership."""
        parent = QApplication.activeModalWidget() or dialog.parentWidget()
        dialog.show()
        window = dialog.windowHandle()
        if window is not None:
            window.setTransientParent(parent.window().windowHandle() if parent is not None else None)

    def _show_non_modal_message(
        self, title, text, icon=QMessageBox.Icon.Information, detailed_text=None, *, text_format=None
    ):
        """Show a non-modal message box for background-thread notifications."""
        if not hasattr(self, "_non_modal_messages"):
            self._non_modal_messages = []
        dialog = QMessageBox(self)
        dialog.setWindowTitle(title)
        if text_format is not None:
            dialog.setTextFormat(text_format)
        dialog.setText(text)
        dialog.setIcon(icon)
        if detailed_text:
            dialog.setDetailedText(detailed_text)
        dialog.setStandardButtons(QMessageBox.StandardButton.Ok)
        dialog.setModal(False)

        def _drop_dialog(_result, dlg=dialog):
            if dlg in self._non_modal_messages:
                self._non_modal_messages.remove(dlg)

        dialog.finished.connect(_drop_dialog)
        self._non_modal_messages.append(dialog)
        self._show_non_modal_dialog(dialog)
        return dialog

    def _start_aws_login(self):
        """Start AWS login or bring the log dialog to front if running."""
        if self._login_running:
            self._ensure_login_log_dialog()
            self._show_non_modal_dialog(self.login_log_dialog)
            return
        self._set_status_message(strings.LOGIN_RUNNING)
        self._run_aws_login_async()

    def _is_auth_error(self, error):
        """Return True if the error looks like an auth/token failure."""
        error_message = str(error)
        error_codes = [
            "UnrecognizedClientException",
            "AuthFailure",
            "InvalidClientTokenId",
            "ExpiredToken",
            "ExpiredTokenException",
            "UnauthorizedException",
            "UnauthorizedSSOToken",
            "InvalidSecurityToken",
        ]

        if isinstance(error, UnauthorizedSSOTokenError) or login_required(error):
            return True
        if isinstance(error, ClientError):
            code = error.response.get("Error", {}).get("Code", "")
            return code in error_codes
        if isinstance(error, subprocess.CalledProcessError) and error.stderr:
            stderr = error.stderr.decode(errors="replace") if isinstance(error.stderr, bytes) else error.stderr
            error_message += "\n" + stderr
        return any(code in error_message for code in error_codes)

    def _run_aws_login_async(self, context=None):
        """Run profile-aware login in a worker thread and verify its credentials."""
        if self._login_running or getattr(self, "_is_shutting_down", False):
            return
        context = context or getattr(self, "_auth_context", None) or self.get_profile_region()
        self._auth_context = context
        self._login_context = context
        self._ensure_login_log_dialog()
        self.login_log_text.clear()
        self._show_non_modal_dialog(self.login_log_dialog)
        self._append_login_log(strings.LOGIN_STARTING)
        aws_bin = self._ensure_aws_cli_path()
        if not aws_bin:
            self._finish_auth_operations(False, RuntimeError(strings.LOGIN_CLI_REQUIRED), context=context)
            return
        self._login_running = True
        self._login_confirmed = False
        self._login_proc_holder = []
        self._login_cancel_event = Event()
        process_holder = self._login_proc_holder
        cancel_event = self._login_cancel_event
        self._credential_status_generation = getattr(self, "_credential_status_generation", 0) + 1
        generation = self._credential_status_generation
        self._credential_verified_context = None
        self._auth_required = True
        self._record_credential_status(context, "unknown")

        def confirmed():
            if not cancel_event.is_set():
                self._login_confirmed = True

        def do_login():
            if cancel_event.is_set():
                return (False, strings.LOGIN_CANCELLED, [], []), (False, True)
            max_workers = self.settings.get("aws", {}).get("sso_max_workers", 8)
            result = run_aws_login(
                profile=context[0],
                max_workers=max_workers,
                log_callback=self.login_log_signal.emit,
                aws_bin=aws_bin,
                process_holder=process_holder,
                login_confirmed_callback=confirmed,
                region=context[1],
                cancel_event=cancel_event,
            )
            validity = self._verify_credentials(context) if result[0] and not cancel_event.is_set() else (False, True)
            return result, validity

        def on_finished(payload):
            self._login_running = False
            if getattr(self, "_is_shutting_down", False):
                return
            if cancel_event.is_set() or generation != self._credential_status_generation:
                self._record_credential_status(context, "unknown")
                self._finish_auth_operations(False, RuntimeError(strings.LOGIN_CANCELLED), context=context)
                return
            result, validity = payload
            is_valid, auth_error = validity
            success, message, errors, attempted_profiles = result
            if success and is_valid and not auth_error:
                self._auth_required = False
                self._credential_verified_context = context
                self._record_credential_status(context, "known", validity)
                self._expiry_warned_expiration = None  # re-arm expiry warning for the new credentials
                attempted = list(dict.fromkeys([*(attempted_profiles or []), context[0]]))
                expired, unknown = self._profiles_with_expired_credentials(attempted)
                failed = [profile for profile, _ in errors] if errors else []
                session = botocore.session.Session()
                credentials_path = os.path.expanduser(
                    session.get_config_variable("credentials_file") or aws_shared_credentials_file
                )
                missing = []
                if os.path.exists(credentials_path):
                    config = ConfigParser()
                    config.read(credentials_path, encoding="utf-8")
                    if config.sections():
                        for profile_name in attempted:
                            if profile_name != context[0] and not config.has_section(profile_name):
                                missing.append(profile_name)
                combined_unknown = sorted(set(unknown + missing) - set(failed) - {context[0]})
                self._update_profile_statuses(failed or expired, attempted, combined_unknown)
                self._mark_profile_known(context[0])
                if failed:
                    self._set_status_message(strings.LOGIN_SYNC_WARNING.format(count=len(failed)), context=context)
                else:
                    self._set_status_message("", context=context)
                self._login_running = False
                self.login_log_dialog.close()
                self._resource_cache.clear()
                self._ecs_drill_cache.clear()
                self._eks_drill_cache.clear()
                for entry in self._port_forwards:
                    entry.pop("_auth_retry_paused", None)
                    entry.pop("_auth_retried", None)
                if not self._finish_auth_operations(True, context=context):
                    self.refresh_views()
                return
            self._auth_required = True
            self._record_credential_status(context, "failed" if auth_error else "unknown")
            verification_error = getattr(self, "_credential_verification_error", None)
            error = verification_error[1] if verification_error and verification_error[0] == context else None
            self._finish_auth_operations(False, error or RuntimeError(message or strings.LOGIN_FAILED), context=context)

        def on_error(error):
            self._login_running = False
            if not getattr(self, "_is_shutting_down", False):
                self._record_credential_status(context, "failed" if self._is_auth_error(error) else "unknown")
                self._finish_auth_operations(
                    False,
                    RuntimeError(strings.LOGIN_CANCELLED) if cancel_event.is_set() else error,
                    context=context,
                )

        def remove_thread():
            if thread in self._threads:
                self._threads.remove(thread)

        thread = WorkerThread(do_login)
        thread.finished.connect(on_finished)
        thread.error.connect(on_error)
        thread.finished.connect(lambda _: remove_thread())
        thread.error.connect(lambda _: remove_thread())
        self._threads.append(thread)
        thread.start()

    def _on_login_dialog_close(self):
        """Handle AWS login log dialog close requests while login is running."""
        if not self._login_running:
            self.login_log_dialog.close()
            return

        if not self._login_confirmed:
            # Ask before cancelling — login is still waiting for browser confirmation.
            msg = QMessageBox(self.login_log_dialog)
            msg.setWindowTitle(strings.CANCEL_LOGIN_TITLE)
            msg.setText(strings.CANCEL_LOGIN_DETAIL)
            msg.setIcon(QMessageBox.Icon.Question)
            cancel_btn = action_button(emojis.CANCEL, strings.CANCEL_LOGIN)
            continue_btn = action_button(emojis.START, strings.CONTINUE_LOGIN)
            msg.addButton(cancel_btn, QMessageBox.ButtonRole.DestructiveRole)
            msg.addButton(continue_btn, QMessageBox.ButtonRole.RejectRole)
            msg.setDefaultButton(continue_btn)
            msg.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, False)
            msg.setWindowModality(Qt.WindowModality.ApplicationModal)
            msg.exec()
            if msg.clickedButton() != cancel_btn:
                return
            self._login_cancel_event.set()
            proc = self._login_proc_holder[0] if self._login_proc_holder else None
            if proc is not None:
                self._start_worker(
                    lambda: stop_login_process(proc),
                    lambda _: None,
                    strings.LOGIN,
                    strings.LOGIN_CANCELLED,
                    handle_auth=False,
                    silent=True,
                )
            self._login_confirmed = False
            self._finish_auth_operations(
                False,
                RuntimeError(strings.LOGIN_CANCELLED),
                context=getattr(self, "_login_context", None),
            )
            self._refresh_status_message()
            self.login_log_dialog.close()
            return

        # Login already confirmed — syncing credentials. Ask whether to hide the dialog.
        # Build the box manually so we can remove the window-close button, forcing a choice.
        msg = QMessageBox(self.login_log_dialog)
        msg.setWindowTitle(strings.LOGIN_IN_PROGRESS)
        msg.setText(strings.LOGIN_IN_PROGRESS_DETAIL)
        msg.setIcon(QMessageBox.Icon.Question)
        msg.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        msg.setDefaultButton(QMessageBox.StandardButton.No)
        msg.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, False)
        msg.setWindowModality(Qt.WindowModality.ApplicationModal)
        if msg.exec() == QMessageBox.StandardButton.Yes:
            self.login_log_dialog.close()

    def is_placeholder(self, item):
        """Return True if the item has a placeholder child node."""
        if not item or item.childCount() == 0:
            return False
        return item.child(0).data(0, Qt.ItemDataRole.UserRole) == "placeholder"

    def clear_placeholder(self, item):
        """Remove the placeholder child node if present."""
        if self.is_placeholder(item):
            item.removeChild(item.child(0))

    def is_ecs_container_item(self, item):
        """Return True if the item appears to be a container node (kept for backward compat)."""
        return False

    def populate_services(self, cluster_arn, profile, region):
        """Return ECS services for a cluster."""
        session = self._create_aws_session(profile, region)
        ecs = session.client("ecs")
        services = []
        paginator = ecs.get_paginator("list_services")
        for page in paginator.paginate(cluster=cluster_arn):
            services.extend(page.get("serviceArns", []))
        items = []
        for service_arn in services:
            tags = fetch_ecs_tags(ecs, service_arn)
            service_name = service_arn.split("/")[-1]
            base = {"ECS Resources": service_name, "ARN": service_arn}
            items.append({"base": base, "tags": tags})
        return items

    def populate_tasks(self, service_arn, cluster_arn, profile, region):
        """Return ECS task ARNs for a service."""
        session = self._create_aws_session(profile, region)
        ecs = session.client("ecs")
        task_arns = []
        paginator = ecs.get_paginator("list_tasks")
        for page in paginator.paginate(cluster=cluster_arn, serviceName=service_arn):
            task_arns.extend(page.get("taskArns", []))
        items = []
        # describe_tasks in batches of 100 (API limit)
        for batch in batched(task_arns, 100):
            described = ecs.describe_tasks(cluster=cluster_arn, tasks=list(batch), include=["TAGS"])
            for task in described.get("tasks", []):
                task_arn = task.get("taskArn", "")
                task_id = task_arn.split("/")[-1]
                tags_raw = task.get("tags", [])
                tags = tags_to_dict(tags_raw)

                def _fmt_dt(val):
                    if val is None:
                        return "N/A"
                    if hasattr(val, "strftime"):
                        return val.strftime("%Y-%m-%d %H:%M UTC")
                    return str(val)

                base = {
                    "ECS Resources": task_id,
                    "ARN": task_arn,
                    "Availability Zone": task.get("availabilityZone", "N/A"),
                    "Connectivity At": _fmt_dt(task.get("connectivityAt")),
                    "CPU": task.get("cpu", "N/A"),
                    "Memory": task.get("memory", "N/A"),
                    "_containers": task.get("containers", []),
                    "_task_status": task.get("lastStatus", ""),
                    "_exec_enabled": task.get("enableExecuteCommand", False),
                }
                items.append({"base": base, "tags": tags})
        return items

    def populate_containers(self, task_arn, cluster_arn, profile, region, containers_raw=None):
        """Return ECS container metadata for a task."""
        if not containers_raw:
            session = self._create_aws_session(profile, region)
            ecs = session.client("ecs")
            task_details = ecs.describe_tasks(cluster=cluster_arn, tasks=[task_arn])
            containers_raw = []
            for task in task_details.get("tasks", []):
                containers_raw.extend(task.get("containers", []))
        items = []
        for container in containers_raw:
            container_name = container.get("name", "Unknown")
            base = {
                "ECS Resources": container_name,
                "Type": "container",
                "ARN": container.get("containerArn", ""),
                "Image": container.get("image", "N/A"),
                "Health Status": container.get("healthStatus", "N/A"),
                "CPU": container.get("cpu", "N/A"),
                "Memory": container.get("memory", "N/A"),
                "Memory Reservation": container.get("memoryReservation", "N/A"),
                "_container_status": container.get("lastStatus", ""),
                "_exec_agent_status": next(
                    (
                        agent.get("lastStatus", "")
                        for agent in container.get("managedAgents", [])
                        if agent.get("name") == "ExecuteCommandAgent"
                    ),
                    "",
                ),
            }
            items.append({"base": base, "tags": {}})
        return items

    def _ensure_aws_cli_path(self, prompt=True):
        """Return a valid AWS CLI path, prompting if needed."""
        settings = getattr(self, "settings", {})
        configured = normalize_aws_cli_path(settings.get("aws", {}).get("cli_path", ""))
        if configured:
            if is_valid_aws_cli_path(configured):
                return configured
            settings["aws"]["cli_path"] = ""

        found = detect_cli_path("aws")
        if found:
            return found

        if not prompt:
            return None

        selected = prompt_for_aws_cli_path(self, configured)
        if selected:
            self.settings["aws"]["cli_path"] = selected
            self.save_settings()
            return selected
        return None

    def _aws_cli_command_prefix(self, quoted=True):
        """Return an AWS CLI executable or None, quoted unless argv is requested.

        If 'aws' is found in PATH, returns plain 'aws'.
        Otherwise returns the full configured path; quoted=False keeps it literal.
        """
        aws_bin = self._ensure_aws_cli_path()
        if not aws_bin:
            QMessageBox.critical(
                self,
                "AWS CLI Not Found",
                "AWS CLI was not found in PATH and no valid path was configured.",
            )
            return None
        # If aws is discoverable in PATH, use the short name for cleaner commands
        if detect_cli_path("aws"):
            return "aws"
        if not quoted:
            return aws_bin
        if os.name == "nt":
            if " " in aws_bin or "\t" in aws_bin:
                return f'"{aws_bin}"'
            return aws_bin
        return shlex.quote(aws_bin)

    def _log_aws_cli_command(self, args, context=""):
        if not logger.isEnabledFor(logging.DEBUG):
            return
        try:
            command = shlex.join(args)
        except AttributeError:
            command = " ".join(shlex.quote(str(arg)) for arg in args)
        suffix = f" ({context})" if context else ""
        logger.debug("AWS CLI%s: %s", suffix, command)

    def run_command_in_new_terminal(self, command, terminal_title=None):
        """Open a command in a terminal and keep it open on errors."""
        terminal_configs = self.settings.get("terminal", {}).get("configs")
        if not terminal_configs:
            terminal_configs = self.settings.get("terminal", {}).get("priority", self.TERMINAL_EMULATORS)
        open_command_in_terminal(
            command,
            terminal_configs,
            parent=self,
            keep_open=False,
            keep_open_on_error=True,
            terminal_title=terminal_title,
            notify_error=(
                partial(self._show_non_modal_message, icon=QMessageBox.Icon.Critical)
                if isinstance(command, (TerminalBatch, TerminalConnection))
                else None
            ),
        )

    def _wrap_interactive_terminal_command(self, command):
        """Ensure flow control stays disabled for interactive terminal sessions on POSIX."""
        if os.name != "posix":
            return command
        if not self.settings.get("terminal", {}).get("disable_flow_control", False):
            return command
        if isinstance(command, TerminalConnection):
            return replace(command, disable_flow_control=True)
        return disable_terminal_flow_control(format_shell_command(command))

    # ------------------------------------------------------------------
    # EKS — modularity helpers
    # ------------------------------------------------------------------

    def _is_eks_effectively_enabled(self):
        """Return True if EKS is enabled in settings and kubectl is resolvable."""
        return self.settings.get("eks", {}).get("enabled", False) and bool(self._ensure_kubectl_path(prompt=False))

    def _ensure_kubectl_path(self, prompt=True):
        """Return a valid kubectl binary path, prompting if needed."""
        configured = normalize_aws_cli_path(self.settings.get("eks", {}).get("kubectl_path", ""))
        if configured:
            if is_valid_aws_cli_path(configured):
                return configured
            self.settings.setdefault("eks", {})["kubectl_path"] = ""

        found = detect_cli_path("kubectl")
        if found:
            return found

        if not prompt:
            return None

        selected = prompt_for_kubectl_path(self, configured)
        if selected:
            self.settings.setdefault("eks", {})["kubectl_path"] = selected
            self.save_settings()
            return selected
        return None

    def _apply_eks_tab_visibility(self):
        """Show or hide the EKS tab based on whether EKS is effectively enabled."""
        eks_widget = getattr(self, "eks_widget", None)
        if eks_widget is None:
            return
        idx = self.tab_widget.indexOf(eks_widget)
        if idx < 0:
            return
        self.tab_widget.setTabVisible(idx, self._is_eks_effectively_enabled())

    # ------------------------------------------------------------------
    # S3 — tab setup
    # ------------------------------------------------------------------

    def setup_s3_tab(self):
        """Create the S3 file-explorer tab."""
        self.s3_widget = S3ExplorerWidget(self)
        self.s3_bookmark_button = self.s3_widget.bookmark_button
        self._add_resource_tab(self.s3_widget, "s3")
        self._apply_s3_tab_visibility()

    def _is_s3_enabled(self):
        """Return True if the S3 browser is enabled in settings."""
        return bool(self.settings.get("s3", {}).get("enabled", True))

    def _apply_s3_tab_visibility(self):
        """Show or hide the S3 tab based on the enabled setting."""
        s3_widget = getattr(self, "s3_widget", None)
        if s3_widget is None:
            return
        idx = self.tab_widget.indexOf(s3_widget)
        if idx < 0:
            return
        self.tab_widget.setTabVisible(idx, self._is_s3_enabled())

    def s3_refresh_view(self):
        """Reset the S3 explorer to the current account/region and reload."""
        if not self._is_s3_enabled():
            return
        s3_widget = getattr(self, "s3_widget", None)
        if s3_widget is None:
            return
        profile, region = self.get_profile_region()
        s3_widget.set_session(profile, region)
        s3_widget.reload()

    # ------------------------------------------------------------------
    # EKS — tab setup
    # ------------------------------------------------------------------

    def setup_eks_tab(self):
        """Create the EKS tab with five drill-down list columns."""
        self.eks_widget = QWidget()
        eks_layout = QVBoxLayout(self.eks_widget)

        # Search bar
        search_layout = QHBoxLayout()
        self.eks_search_entry = QLineEdit()
        self._configure_search_field(self.eks_search_entry, "🔍︎ Type to filter…")
        self.eks_search_entry.textChanged.connect(self.on_eks_search)
        search_layout.addWidget(self.eks_search_entry)
        add_search_bookmark_button(search_layout, self.eks_search_entry, partial(self._save_search_bookmark, "eks"))
        eks_layout.addLayout(search_layout)

        # Five-column drill-down lists
        columns_layout = QHBoxLayout()
        self._eks_lists = {}
        self._eks_level_labels = {}
        self._eks_items_data = {"cluster": [], "namespace": [], "deployment": [], "pod": [], "container": []}
        for level in ("cluster", "namespace", "deployment", "pod", "container"):
            frame = QVBoxLayout()
            label = QLabel(f"{level.capitalize()} (0)")
            label.setStyleSheet("font-weight: bold;")
            self._eks_level_labels[level] = label
            frame.addWidget(label)
            list_widget = TruncationTooltipListWidget()
            list_widget.setSortingEnabled(True)
            list_widget.setMinimumHeight(80)
            list_widget.set_filter_field(self.eks_search_entry)
            if level == "container":
                list_widget.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
            self._eks_lists[level] = list_widget
            frame.addWidget(list_widget, 1)
            columns_layout.addLayout(frame)

        self._track_drill_selection("eks", self._eks_lists, self._set_eks_focused_level)

        # Single-click: show cached children
        self._eks_lists["cluster"].currentItemChanged.connect(self._eks_select_cluster)
        self._eks_lists["namespace"].currentItemChanged.connect(self._eks_select_namespace)
        self._eks_lists["deployment"].currentItemChanged.connect(self._eks_select_deployment)
        self._eks_lists["pod"].currentItemChanged.connect(self._eks_select_pod)

        # Double-click / Enter: force a fresh fetch
        self._eks_lists["cluster"].itemActivated.connect(self._eks_drill_namespaces)
        self._eks_lists["namespace"].itemActivated.connect(self._eks_drill_deployments)
        self._eks_lists["deployment"].itemActivated.connect(self._eks_drill_pods)
        self._eks_lists["pod"].itemActivated.connect(self._eks_drill_containers)

        # Container column: selection drives buttons; double-click connects
        self._eks_lists["container"].itemSelectionChanged.connect(self.update_eks_action_buttons)
        self._eks_lists["container"].itemActivated.connect(self.eks_connect_to_container)

        # Context menu on all EKS lists
        for level in ("cluster", "namespace", "deployment", "pod", "container"):
            lw = self._eks_lists[level]
            lw.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            lw.customContextMenuRequested.connect(partial(self._show_eks_context_menu, level))

        eks_layout.addLayout(columns_layout, 1)

        # Action buttons
        button_layout = QHBoxLayout()
        self.eks_connect_button = action_button(
            emojis.CONNECT,
            strings.CONNECT,
            tooltip="Open a kubectl exec session in a terminal.\nCtrl-click to copy the kubectl exec command.",
        )
        self.eks_connect_button.clicked.connect(self.eks_connect_to_container)
        self.eks_connect_button.setEnabled(False)
        button_layout.addWidget(self.eks_connect_button)

        self.eks_info_button = action_button(emojis.INFO, strings.INFO)
        self.eks_info_button.clicked.connect(partial(self.show_resource_info, "eks"))
        self.eks_info_button.setEnabled(False)
        button_layout.addWidget(self.eks_info_button)
        self.eks_bookmark_button = self._add_resource_bookmark_button(button_layout, "eks")

        button_layout.addStretch()
        eks_layout.addLayout(button_layout)

        self._add_resource_tab(self.eks_widget, "eks")
        self._apply_eks_tab_visibility()

    # ------------------------------------------------------------------
    # EKS — cluster refresh (boto3)
    # ------------------------------------------------------------------

    def eks_refresh_view(self, *, load_context=None):
        """Load EKS clusters in a worker thread and populate the Cluster column."""
        if not self._is_eks_effectively_enabled():
            return
        self._clear_drill_levels("eks", ("cluster", "namespace", "deployment", "pod", "container"))
        self.eks_connect_button.setEnabled(False)
        self.eks_info_button.setEnabled(False)
        profile, region = context = self.get_profile_region()
        request = self._begin_resource_request("eks")
        self._eks_drilling = False
        clear_context = load_context or self._load_error_context_for(context)
        ck = self._resource_cache_key(profile, region)
        self._eks_drill_cache.pop(ck, None)
        self._set_tab_loading("eks", True)

        def on_done(clusters):
            if self._resource_request_current("eks", request, context):
                self._on_eks_tab_loaded(clusters, profile, region, load_context=clear_context)
            else:
                self._end_resource_request("eks", request)

        self._start_worker(
            lambda: self._fetch_eks_clusters_data(profile, region),
            on_done,
            "EKS Error",
            "Error loading EKS clusters",
            on_error=lambda _: self._end_resource_request("eks", request),
            context=context,
            notify_error=self._load_error_notifier("eks", load_context),
        )

    def _fetch_eks_clusters_data(self, profile, region, *, required_name=None):
        """Fetch EKS cluster items via boto3."""
        session = self._create_aws_session(profile, region)
        eks = session.client("eks")
        paginator = eks.get_paginator("list_clusters")
        cluster_names = []
        for page in paginator.paginate():
            cluster_names.extend(page.get("clusters", []))
        items = []
        for name in cluster_names:
            try:
                desc = eks.describe_cluster(name=name)
                cluster_info = desc.get("cluster", {})
                arn = cluster_info.get("arn", "")
                version = cluster_info.get("version", "N/A")
                status = cluster_info.get("status", "N/A")
                tags = cluster_info.get("tags") or {}
            except Exception:  # noqa: BLE001
                if name == required_name:
                    raise
                arn = ""
                version = "N/A"
                status = "N/A"
                tags = {}
            base = {
                "EKS Resources": name,
                "ARN": arn,
                "Kubernetes Version": version,
                "Status": status,
            }
            items.append({"base": base, "tags": tags})
        return items

    def _on_eks_tab_loaded(self, clusters, profile, region, *, load_context=None):
        """Callback when EKS cluster list has been fetched."""
        refreshed_at = datetime.now(timezone.utc)
        self._note_displayed_resource("eks", (profile, region))
        self._render_eks_clusters(clusters)
        self.on_eks_search()
        self.update_eks_action_buttons()
        self._last_refresh_times["eks"] = refreshed_at
        self._set_tab_loading("eks", False)
        self._apply_idle_status()
        self.eks_all_items = []
        self._cache_resource_items("eks", profile, region, clusters, refreshed_at)
        self._try_unlock_toolbar()
        self._clear_load_error("eks", load_context)

    def _render_eks_clusters(self, clusters):
        """Store cluster data and populate the Cluster list."""
        self._clear_drill_levels("eks", ("namespace", "deployment", "pod", "container"))
        self._eks_items_data["cluster"] = clusters
        self._populate_eks_cluster_list(clusters)

    def _populate_eks_cluster_list(self, clusters):
        """Add cluster items to the cluster QListWidget."""
        cluster_list = self._eks_lists.get("cluster")
        if cluster_list is None:
            return
        cluster_list.setSortingEnabled(False)
        cluster_list.clear()
        if not clusters:
            placeholder = QListWidgetItem("No clusters")
            placeholder.setFlags(Qt.ItemFlag.NoItemFlags)
            cluster_list.addItem(placeholder)
        else:
            for cluster in clusters:
                base = cluster.get("base", {})
                display = base.get("EKS Resources", base.get("ARN", ""))
                widget_item = QListWidgetItem(display)
                widget_item.setData(Qt.ItemDataRole.UserRole, cluster)
                cluster_list.addItem(widget_item)
        cluster_list.setSortingEnabled(True)
        cluster_list.sortItems(Qt.SortOrder.AscendingOrder)
        self._update_drill_level_count("eks", "cluster")

    # ------------------------------------------------------------------
    # EKS — lazy population on tab switch
    # ------------------------------------------------------------------

    def _ensure_eks_populated(self):
        """Re-populate the EKS cluster list from stored data, cache, or a fresh fetch."""
        if "eks" in self._loading_tabs or not self._is_eks_effectively_enabled():
            return
        cluster_list = self._eks_lists.get("cluster")
        if cluster_list is None:
            return
        if cluster_list.count() > 0:
            return
        stored = self._eks_items_data.get("cluster", [])
        if stored:
            logger.debug("EKS tab: re-populating %d clusters from stored data", len(stored))
            self._populate_eks_cluster_list(stored)
            return
        profile, region = self.get_profile_region()
        if self._restore_cached_resource("eks", profile, region):
            return
        logger.debug("EKS tab: no stored data or cache, fetching clusters")
        self.eks_refresh_view(load_context=self._load_error_context_for((profile, region)))

    # ------------------------------------------------------------------
    # EKS — single-click handlers (show cached children)
    # ------------------------------------------------------------------

    def _eks_select_cluster(self, current, _previous):
        """When a cluster is selected, show cached namespaces if available."""
        if current is None:
            return
        data = current.data(Qt.ItemDataRole.UserRole) or {}
        cluster_arn = (data.get("base") or {}).get("ARN", "")
        if not cluster_arn:
            return
        self._clear_drill_levels("eks", ("namespace", "deployment", "pod", "container"))
        ck = self._resource_cache_key(*self.get_profile_region())
        cached = self._eks_drill_cache.get(ck, {}).get(cluster_arn)
        if cached is not None:
            self._render_eks_level("namespace", cached)
        self.update_eks_action_buttons()

    def _eks_select_namespace(self, current, _previous):
        """When a namespace is selected, show cached deployments if available."""
        if current is None:
            return
        data = current.data(Qt.ItemDataRole.UserRole) or {}
        ns_key = (data.get("base") or {}).get("_cache_key", "")
        if not ns_key:
            return
        self._clear_drill_levels("eks", ("deployment", "pod", "container"))
        ck = self._resource_cache_key(*self.get_profile_region())
        cached = self._eks_drill_cache.get(ck, {}).get(ns_key)
        if cached is not None:
            self._render_eks_level("deployment", cached)
        self.update_eks_action_buttons()

    def _eks_select_deployment(self, current, _previous):
        """When a deployment is selected, show cached pods if available."""
        if current is None:
            return
        data = current.data(Qt.ItemDataRole.UserRole) or {}
        dep_key = (data.get("base") or {}).get("_cache_key", "")
        if not dep_key:
            return
        self._clear_drill_levels("eks", ("pod", "container"))
        ck = self._resource_cache_key(*self.get_profile_region())
        cached = self._eks_drill_cache.get(ck, {}).get(dep_key)
        if cached is not None:
            self._render_eks_level("pod", cached)
        self.update_eks_action_buttons()

    def _eks_select_pod(self, current, _previous):
        """When a pod is selected, show cached containers if available."""
        if current is None:
            return
        data = current.data(Qt.ItemDataRole.UserRole) or {}
        pod_key = (data.get("base") or {}).get("_cache_key", "")
        if not pod_key:
            return
        self._clear_drill_levels("eks", ("container",))
        ck = self._resource_cache_key(*self.get_profile_region())
        cached = self._eks_drill_cache.get(ck, {}).get(pod_key)
        if cached is not None:
            self._render_eks_level("container", cached)
        self.update_eks_action_buttons()

    # ------------------------------------------------------------------
    # EKS — cache invalidation
    # ------------------------------------------------------------------

    def _eks_invalidate_children(self, ck, parent_key):
        """Remove parent_key and all descendant keys from the drill cache."""
        scope = self._eks_drill_cache.get(ck)
        if scope is None:
            return
        children = scope.pop(parent_key, None)
        if children:
            for child in children:
                child_key = (child.get("base") or {}).get("_cache_key", "")
                if child_key:
                    self._eks_invalidate_children(ck, child_key)

    # ------------------------------------------------------------------
    # EKS — double-click / Enter: force fresh fetch
    # ------------------------------------------------------------------

    def _eks_drill_namespaces(self, item):
        """Drill into a cluster: load its namespaces via kubectl."""
        if not item or self._eks_drilling:
            return
        data = item.data(Qt.ItemDataRole.UserRole) or {}
        base = data.get("base") or {}
        cluster_arn = base.get("ARN", "")
        cluster_name = base.get("EKS Resources", "")
        if not cluster_arn:
            return
        self._eks_drilling = True
        self._clear_drill_levels("eks", ("namespace", "deployment", "pod", "container"))
        self.update_eks_action_buttons()
        profile, region = self.get_profile_region()
        ck = self._resource_cache_key(profile, region)
        self._eks_invalidate_children(ck, cluster_arn)
        self._set_status_message("Loading namespaces...", update_global=False)

        def on_done(namespaces):
            self._eks_drill_cache.setdefault(ck, {})[cluster_arn] = namespaces
            self._render_eks_level("namespace", namespaces)
            self._apply_idle_status()

        completed, failed = self._drill_callbacks("eks", "cluster", item, on_done)

        self._start_worker(
            lambda carn=cluster_arn, cname=cluster_name: self.populate_eks_namespaces(cname, carn, profile, region),
            completed,
            "EKS Error",
            f"Error fetching namespaces for cluster {cluster_name}",
            on_error=failed,
        )

    def _eks_drill_deployments(self, item):
        """Drill into a namespace: load its deployments via kubectl."""
        if not item or self._eks_drilling:
            return
        data = item.data(Qt.ItemDataRole.UserRole) or {}
        base = data.get("base") or {}
        ns_name = base.get("EKS Resources", "")
        ns_key = base.get("_cache_key", "")
        context = base.get("Context", "")
        kubeconfig = base.get("Kubeconfig", "")
        if not ns_name or not ns_key:
            return
        self._eks_drilling = True
        self._clear_drill_levels("eks", ("deployment", "pod", "container"))
        self.update_eks_action_buttons()
        profile, region = self.get_profile_region()
        ck = self._resource_cache_key(profile, region)
        self._eks_invalidate_children(ck, ns_key)
        self._set_status_message("Loading deployments...", update_global=False)

        def on_done(deployments):
            self._eks_drill_cache.setdefault(ck, {})[ns_key] = deployments
            self._render_eks_level("deployment", deployments)
            self._apply_idle_status()

        completed, failed = self._drill_callbacks("eks", "namespace", item, on_done)

        self._start_worker(
            lambda ns=ns_name, ctx=context, kc=kubeconfig: self.populate_eks_deployments(ns, ctx, kc),
            completed,
            "EKS Error",
            f"Error fetching deployments for namespace {ns_name}",
            on_error=failed,
        )

    def _eks_drill_pods(self, item):
        """Drill into a deployment (or standalone): load its pods via kubectl."""
        if not item or self._eks_drilling:
            return
        data = item.data(Qt.ItemDataRole.UserRole) or {}
        base = data.get("base") or {}
        dep_name = base.get("EKS Resources", "")
        dep_key = base.get("_cache_key", "")
        ns_name = base.get("Namespace", "")
        selector = base.get("_selector")
        standalone = base.get("_standalone", False)
        context = base.get("Context", "")
        kubeconfig = base.get("Kubeconfig", "")
        if not dep_key:
            return
        self._eks_drilling = True
        self._clear_drill_levels("eks", ("pod", "container"))
        self.update_eks_action_buttons()
        profile, region = self.get_profile_region()
        ck = self._resource_cache_key(profile, region)
        self._eks_invalidate_children(ck, dep_key)
        self._set_status_message("Loading pods...", update_global=False)

        def on_done(pods):
            self._eks_drill_cache.setdefault(ck, {})[dep_key] = pods
            self._render_eks_level("pod", pods)
            self._apply_idle_status()

        completed, failed = self._drill_callbacks("eks", "deployment", item, on_done)

        label = "namespace" if standalone else "deployment"
        self._start_worker(
            lambda ns=ns_name, sel=selector, ctx=context, kc=kubeconfig: self.populate_eks_pods(ns, sel, ctx, kc),
            completed,
            "EKS Error",
            f"Error fetching pods for {label} {dep_name}",
            on_error=failed,
        )

    def _eks_drill_containers(self, item):
        """Drill into a pod: populate the Container column from pre-fetched or re-fetched data."""
        if not item or self._eks_drilling:
            return
        data = item.data(Qt.ItemDataRole.UserRole) or {}
        base = data.get("base") or {}
        pod_key = base.get("_cache_key", "")
        if not pod_key:
            return
        self._clear_drill_levels("eks", ("container",))
        self.update_eks_action_buttons()
        profile, region = self.get_profile_region()
        ck = self._resource_cache_key(profile, region)
        self._eks_invalidate_children(ck, pod_key)

        items = self._eks_container_items(base, pod_key)

        if not items:
            # Fallback: re-fetch pod spec to get container list
            pod_name = base.get("EKS Resources", "")
            ns_name = base.get("Namespace", "")
            context = base.get("Context", "")
            kubeconfig = base.get("Kubeconfig", "")
            self._eks_drilling = True

            def on_done(containers):
                self._eks_drill_cache.setdefault(ck, {})[pod_key] = containers
                self._render_eks_level("container", containers)
                self.update_eks_action_buttons()

            completed, failed = self._drill_callbacks("eks", "pod", item, on_done)

            self._start_worker(
                lambda pn=pod_name, ns=ns_name, ctx=context, kc=kubeconfig, pk=pod_key: self._fetch_eks_pod_containers(
                    pn, ns, ctx, kc, pk
                ),
                completed,
                "EKS Error",
                f"Error fetching containers for pod {pod_name}",
                on_error=failed,
            )
            return

        self._eks_drill_cache.setdefault(ck, {})[pod_key] = items
        self._render_eks_level("container", items)
        self.update_eks_action_buttons()

    # ------------------------------------------------------------------
    # EKS — level rendering
    # ------------------------------------------------------------------

    def _render_eks_level(self, level, items):
        """Populate one of the EKS list columns with items."""
        list_widget = self._eks_lists.get(level)
        if list_widget is None:
            return
        list_widget.setSortingEnabled(False)
        list_widget.clear()
        self._eks_items_data[level] = items
        if not items:
            label_map = {
                "namespace": "No namespaces",
                "deployment": "No deployments",
                "pod": "No pods",
                "container": "No containers",
            }
            placeholder = QListWidgetItem(label_map.get(level, f"No {level}s"))
            placeholder.setFlags(Qt.ItemFlag.NoItemFlags)
            list_widget.addItem(placeholder)
        else:
            italic_font = QFont()
            italic_font.setItalic(True)
            for entry in items:
                base = entry.get("base", {})
                display = base.get("EKS Resources", "")
                widget_item = QListWidgetItem(display)
                widget_item.setData(Qt.ItemDataRole.UserRole, entry)
                if base.get("_standalone"):
                    widget_item.setFont(italic_font)
                list_widget.addItem(widget_item)
        list_widget.setSortingEnabled(True)
        list_widget.sortItems(Qt.SortOrder.AscendingOrder)
        self._update_drill_level_count("eks", level)
        logger.debug(
            "_render_eks_level(%s): added %d items (count=%d)",
            level,
            len(items),
            list_widget.count(),
        )

    # ------------------------------------------------------------------
    # EKS — worker functions (run in background thread)
    # ------------------------------------------------------------------

    @staticmethod
    def _eks_kubeconfig_path(profile, region, cluster_arn):
        scope = json.dumps([profile, region, cluster_arn]).encode()
        return Path(settings_path) / f"eks-{hashlib.sha256(scope).hexdigest()}.kubeconfig"

    def _write_eks_kubeconfig(self, cluster_name, cluster_arn, profile, region):
        aws_bin = self._ensure_aws_cli_path(prompt=False)
        if not aws_bin:
            raise RuntimeError("AWS CLI not found.")
        kc_path = self._eks_kubeconfig_path(profile, region, cluster_arn)
        os.makedirs(settings_path, exist_ok=True)
        # Native and bookmark requests may generate the same config concurrently.
        with TemporaryDirectory(dir=settings_path, prefix="eks-") as directory:
            pending = Path(directory) / "kubeconfig"
            subprocess.run(
                [
                    aws_bin,
                    "eks",
                    "update-kubeconfig",
                    "--region",
                    region,
                    "--profile",
                    profile,
                    "--name",
                    cluster_name,
                    "--kubeconfig",
                    str(pending),
                ],
                check=True,
                capture_output=True,
                creationflags=self._subprocess_creationflags(),
            )
            pending.replace(kc_path)
        return kc_path

    def populate_eks_namespaces(self, cluster_name, cluster_arn, profile, region):
        """Update kubeconfig and return EKS namespace items for a cluster."""
        kubectl_bin = self._ensure_kubectl_path(prompt=False)
        if not kubectl_bin:
            raise RuntimeError("kubectl not found. Please configure it in Settings → EKS.")
        kc_path = self._write_eks_kubeconfig(cluster_name, cluster_arn, profile, region)
        context = cluster_arn  # update-kubeconfig uses the cluster ARN as the context name
        result = subprocess.run(
            [kubectl_bin, "--kubeconfig", str(kc_path), "--context", context, "get", "namespaces", "-o", "json"],
            check=True,
            capture_output=True,
            text=True,
            creationflags=self._subprocess_creationflags(),
        )
        try:
            data = json.loads(result.stdout)
        except json.JSONDecodeError as error:
            logger.warning("Failed to parse kubectl namespace list output for cluster %s: %s", cluster_arn, error)
            return []
        items = []
        for ns in data.get("items", []):
            name = ns.get("metadata", {}).get("name", "")
            status = ns.get("status", {}).get("phase", "Active")
            ns_key = f"{cluster_arn}::ns::{name}"
            base = {
                "EKS Resources": name,
                "Status": status,
                "Context": context,
                "Kubeconfig": str(kc_path),
                "_cache_key": ns_key,
                "_cluster_arn": cluster_arn,
            }
            items.append({"base": base, "tags": {}})
        return items

    def populate_eks_deployments(self, namespace, context, kubeconfig):
        """Return EKS deployment items for a namespace, prepending a standalone-pods entry."""
        kubectl_bin = self._ensure_kubectl_path(prompt=False)
        if not kubectl_bin:
            raise RuntimeError("kubectl not found.")
        cluster_arn = context  # context name equals the cluster ARN
        standalone_key = f"{cluster_arn}::ns::{namespace}::dep::<standalone>"
        result = subprocess.run(
            [
                kubectl_bin,
                "--kubeconfig",
                kubeconfig,
                "--context",
                context,
                "get",
                "deployments",
                "-n",
                namespace,
                "-o",
                "json",
            ],
            check=True,
            capture_output=True,
            text=True,
            creationflags=self._subprocess_creationflags(),
        )
        try:
            data = json.loads(result.stdout)
        except json.JSONDecodeError as error:
            logger.warning(
                "Failed to parse kubectl deployment list output for namespace %s in cluster %s: %s",
                namespace,
                context,
                error,
            )
            return []
        items = []
        # Synthetic entry for standalone (non-deployment-managed) pods
        items.append(
            {
                "base": {
                    "EKS Resources": "<standalone pods>",
                    "Namespace": namespace,
                    "Context": context,
                    "Kubeconfig": kubeconfig,
                    "_cache_key": standalone_key,
                    "_selector": None,
                    "_standalone": True,
                },
                "tags": {},
            }
        )
        dep_key_prefix = f"{cluster_arn}::ns::{namespace}::dep::"
        for dep in data.get("items", []):
            name = dep.get("metadata", {}).get("name", "")
            spec = dep.get("spec", {})
            status = dep.get("status", {})
            ready = status.get("readyReplicas") or 0
            desired = spec.get("replicas") or 0
            match_labels = spec.get("selector", {}).get("matchLabels", {})
            selector = ",".join(f"{k}={v}" for k, v in match_labels.items()) if match_labels else None
            dep_key = f"{dep_key_prefix}{name}"
            base = {
                "EKS Resources": name,
                "Namespace": namespace,
                "Replicas": f"{ready}/{desired}",
                "Context": context,
                "Kubeconfig": kubeconfig,
                "_cache_key": dep_key,
                "_selector": selector,
                "_standalone": False,
            }
            items.append({"base": base, "tags": {}})
        return items

    def populate_eks_pods(self, namespace, selector, context, kubeconfig):
        """Return EKS pod items for a namespace, optionally filtered by a label selector."""
        kubectl_bin = self._ensure_kubectl_path(prompt=False)
        if not kubectl_bin:
            raise RuntimeError("kubectl not found.")
        cluster_arn = context
        cmd = [
            kubectl_bin,
            "--kubeconfig",
            kubeconfig,
            "--context",
            context,
            "get",
            "pods",
            "-n",
            namespace,
            "-o",
            "json",
        ]
        if selector:
            cmd.extend(["-l", selector])
        result = subprocess.run(
            cmd, check=True, capture_output=True, text=True, creationflags=self._subprocess_creationflags()
        )
        try:
            data = json.loads(result.stdout)
        except json.JSONDecodeError as error:
            logger.warning("Failed to parse kubectl pod list output for namespace %s: %s", namespace, error)
            return []
        items = []
        for pod in data.get("items", []):
            name = pod.get("metadata", {}).get("name", "")
            phase = pod.get("status", {}).get("phase", "N/A")
            node = pod.get("spec", {}).get("nodeName", "N/A") or "N/A"
            pod_key = f"{cluster_arn}::ns::{namespace}::pod::{name}"
            base = {
                "EKS Resources": name,
                "Namespace": namespace,
                "Status": phase,
                "Node": node,
                "Context": context,
                "Kubeconfig": kubeconfig,
                "_cache_key": pod_key,
                "_pod_uid": pod.get("metadata", {}).get("uid", ""),
            }
            base.update(self._eks_pod_container_data(pod))
            items.append({"base": base, "tags": {}})
        return items

    def _fetch_eks_pod_containers(self, pod_name, namespace, context, kubeconfig, pod_key):
        """Fallback: fetch container list for a specific pod via kubectl."""
        kubectl_bin = self._ensure_kubectl_path(prompt=False)
        if not kubectl_bin:
            raise RuntimeError("kubectl not found.")
        result = subprocess.run(
            [
                kubectl_bin,
                "--kubeconfig",
                kubeconfig,
                "--context",
                context,
                "get",
                "pod",
                pod_name,
                "-n",
                namespace,
                "-o",
                "json",
            ],
            check=True,
            capture_output=True,
            text=True,
            creationflags=self._subprocess_creationflags(),
        )
        try:
            data = json.loads(result.stdout)
        except json.JSONDecodeError as error:
            logger.warning("Failed to parse kubectl pod output for %s/%s: %s", namespace, pod_name, error)
            return []
        return self._eks_container_items(self._eks_pod_container_data(data), pod_key)

    # ------------------------------------------------------------------
    # EKS — action buttons, search, focus tracking
    # ------------------------------------------------------------------

    def update_eks_action_buttons(self):
        """Enable or disable EKS actions based on selection state."""
        self._update_drill_level_count("eks", "container")
        self.eks_connect_button.setEnabled(bool(self._selected_eks_containers()))
        has_any = any(
            self._eks_lists[level].currentItem() for level in ("cluster", "namespace", "deployment", "pod", "container")
        )
        self.eks_info_button.setEnabled(has_any)

    def on_eks_search(self, _text=None):
        """Filter the EKS cluster list by the search text."""
        query = self.eks_search_entry.text().lower().strip()
        cluster_list = self._eks_lists.get("cluster")
        if cluster_list is None:
            return
        clusters = self._eks_items_data.get("cluster", [])
        if not query and not cluster_list.count():
            self._populate_eks_cluster_list(clusters)
        else:
            for i in range(cluster_list.count()):
                it = cluster_list.item(i)
                it.setHidden(bool(query) and query not in it.text().lower())
        self._update_drill_level_count("eks", "cluster")
        self._update_resource_bookmark_button("eks")

    def _set_eks_focused_level(self, level, current):
        """Track the last EKS column where the user made a selection."""
        if current is not None:
            self._eks_last_focused_level = level
        self._update_resource_bookmark_button("eks")

    # ------------------------------------------------------------------
    # EKS — connection
    # ------------------------------------------------------------------

    def _build_eks_connect_command(self, container_name, pod_name, namespace, context, kubeconfig):
        """Build the kubectl exec command for a pod container."""
        kubectl_bin = self._ensure_kubectl_path(prompt=False) or "kubectl"
        return [
            kubectl_bin,
            "--kubeconfig",
            str(kubeconfig),
            "exec",
            "-it",
            "--context",
            context,
            "-n",
            namespace,
            pod_name,
            "-c",
            container_name,
            "--",
            "/bin/sh",
            "-c",
            "if [ -x /bin/bash ]; then exec /bin/bash --login; else exec /bin/sh; fi",
        ]

    def _selected_eks_containers(self, target=None):
        """Return selected container names and their shared pod connection context."""
        if target is not None:
            if not self._bookmark_can_connect(target):
                return None
            pod = target.ancestors[-1]["base"]
            return (
                [target.base["EKS Resources"]],
                pod["EKS Resources"],
                pod["Namespace"],
                pod["Context"],
                pod["Kubeconfig"],
            )
        container_items = self._eks_lists["container"].selectedItems()
        if not container_items:
            return None
        pod_item = self._eks_lists["pod"].currentItem()
        if not pod_item:
            return None
        pod_data = pod_item.data(Qt.ItemDataRole.UserRole) or {}
        pod_base = pod_data.get("base", {})
        pod_name = pod_base.get("EKS Resources", "")
        namespace = pod_base.get("Namespace", "")
        context = pod_base.get("Context", "")
        kubeconfig = pod_base.get("Kubeconfig", "")
        if not all([pod_name, namespace, context, kubeconfig]):
            return None
        container_names = []
        for item in container_items:
            base = (item.data(Qt.ItemDataRole.UserRole) or {}).get("base", {})
            name = base.get("EKS Resources", "")
            if name and self._eks_action_allowed(pod_base, base):
                container_names.append(name)
        if not container_names:
            return None
        return container_names, pod_name, namespace, context, kubeconfig

    def eks_connect_to_container(self, _item=None, _column=None, *, target=None, copy=None):
        """Open kubectl exec sessions for the selected EKS containers."""
        if isinstance(target, Bookmark):
            self._connect_bookmarked_eks_container(target)
            return
        selection = self._selected_eks_containers() if target is None else self._selected_eks_containers(target)
        if not selection:
            return
        container_names, pod_name, namespace, context, kubeconfig = selection
        targets = [
            (
                self._build_eks_connect_command(name, pod_name, namespace, context, kubeconfig),
                f"{pod_name}/{name}",
            )
            for name in container_names
        ]
        self._open_connection_targets([(command, title) for command, title in targets if command], copy=copy)

    def _connect_bookmarked_eks_container(self, bookmark: Bookmark):
        cluster, namespace, _, pod, uid, container = bookmark.path
        path = self._eks_kubeconfig_path(*bookmark.context, cluster)

        def launch(kubeconfig):
            command = self._build_eks_connect_command(container, pod, namespace, cluster, kubeconfig)
            probe = [
                command[0],
                "--kubeconfig",
                str(kubeconfig),
                "--context",
                cluster,
                "-n",
                namespace,
                "get",
                "pod",
                pod,
                "-o",
                "jsonpath={.metadata.uid}",
            ]
            self._launch_bookmark_connection(command, f"{pod}/{container}", identity_check=(probe, uid))

        if path.is_file():
            launch(path)
            return
        view = self.bookmarks_widget
        generation = view._request

        def current():
            return (
                not self._is_shutting_down
                and self._current_tab_key() == "bookmarks"
                and view._request == generation
                and view.selected() == bookmark
            )

        self._start_worker(
            partial(self._write_eks_kubeconfig, cluster.rsplit("/", 1)[-1], cluster, *bookmark.context),
            lambda kubeconfig: launch(kubeconfig) if current() else None,
            strings.BOOKMARKS,
            strings.BOOKMARK_UNAVAILABLE,
            on_error=lambda error: self._bookmark_notice(bookmark, error),
            context=bookmark.context,
            is_current=current,
            silent=True,
        )

    def eks_copy_connect_command(self, *, target=None):
        """Copy kubectl exec commands for the selected EKS containers."""
        selection = self._selected_eks_containers() if target is None else self._selected_eks_containers(target)
        if not selection:
            return
        container_names, pod_name, namespace, context, kubeconfig = selection
        commands = [
            self._build_eks_connect_command(name, pod_name, namespace, context, kubeconfig) for name in container_names
        ]
        self._copy_connect_commands(commands)

    # ------------------------------------------------------------------
    # EKS — info dialog
    # ------------------------------------------------------------------

    def _show_eks_resource_info(self, level=None, *, target=None):
        """Show info dialog for the selected EKS resource in the given (or last-focused) column."""
        if target is not None:
            return self._show_eks_info(target.row, target.bookmark.kind, target.context, target=target)
        selected_containers = self._eks_lists["container"].selectedItems()
        if len(selected_containers) > 1:
            profile, region = self.get_profile_region()
            account_id = self._get_account_id(profile, region) or "Unknown"
            pod_item = self._eks_lists["pod"].currentItem()
            pod_base = (pod_item.data(Qt.ItemDataRole.UserRole) or {}).get("base", {}) if pod_item else {}
            pod_name = pod_base.get("EKS Resources", "")
            namespace = pod_base.get("Namespace", "")
            entries = []
            for item in selected_containers:
                data = item.data(Qt.ItemDataRole.UserRole) or {}
                base = data.get("base", {})
                entries.append(
                    {
                        "lines": [
                            f"Account name: {profile}",
                            f"Account id: {account_id}",
                            f"Region: {region}",
                            "Type: Container",
                            f"Name: {base.get('EKS Resources', '')}",
                            f"Pod: {pod_name}",
                            f"Namespace: {namespace}",
                        ],
                        "payload": {
                            "resource": "eks",
                            "account_name": profile,
                            "account_id": account_id,
                            "region": region,
                            "type": "container",
                            "base": {key: value for key, value in base.items() if not key.startswith("_")},
                            "pod": pod_name,
                            "namespace": namespace,
                            "tags": {},
                        },
                        "command": self._build_describe_command("eks", pod_base, profile, region, level="container"),
                    }
                )
            self._show_combined_info_dialog(entries)
            return
        if level is None:
            level = getattr(self, "_eks_last_focused_level", None)
        selected_item = None
        selected_level = None
        if level:
            item = self._eks_lists.get(level, QListWidget()).currentItem()
            if item and item.flags() & Qt.ItemFlag.ItemIsEnabled:
                selected_item = item
                selected_level = level
        if selected_item is None:
            for lvl in ("container", "pod", "deployment", "namespace", "cluster"):
                item = self._eks_lists[lvl].currentItem()
                if item and item.flags() & Qt.ItemFlag.ItemIsEnabled:
                    selected_item = item
                    selected_level = lvl
                    break
        if not selected_item:
            QMessageBox.warning(self, "Info", "No resource selected.")
            return
        data = selected_item.data(Qt.ItemDataRole.UserRole) or {}
        self._show_eks_info(data, selected_level, self.get_profile_region())

    def _show_eks_info(self, data, selected_level, context, *, target=None):
        base = data.get("base", {})
        tags = data.get("tags", {})
        profile, region = context
        account_id = self._info_account_id(context, target)
        resource_value = base.get("EKS Resources", "")
        lines = [
            f"Account name: {profile}",
            f"Account id: {account_id}",
            f"Region: {region}",
            f"Type: {selected_level.capitalize()}",
            f"Name: {resource_value}",
        ]
        arn = base.get("ARN", "")
        if arn and arn != resource_value:
            lines.append(f"ARN: {arn}")
        if selected_level == "cluster":
            for field in ("Kubernetes Version", "Status"):
                val = base.get(field)
                if val is not None:
                    lines.append(f"{field}: {val}")
        elif selected_level == "namespace":
            val = base.get("Status")
            if val:
                lines.append(f"Status: {val}")
        elif selected_level == "deployment":
            val = base.get("Replicas")
            if val:
                lines.append(f"Replicas: {val}")
        elif selected_level == "pod":
            for field in ("Status", "Node"):
                val = base.get(field)
                if val is not None:
                    lines.append(f"{field}: {val}")
        if tags:
            lines.append("Tags:")
            lines.extend(self._format_tags(tags))

        dialog = QDialog(self)
        dialog.setWindowTitle("Resource Info")
        dialog.setModal(True)
        dialog.setMinimumSize(480, 400)
        layout = QVBoxLayout(dialog)

        info_text = QTextEdit(dialog)
        info_text.setReadOnly(True)
        info_text.setPlainText("\n".join(lines))
        layout.addWidget(info_text)

        button_row = QHBoxLayout()
        copy_button = action_button(emojis.CLIPBOARD, strings.COPY_INFO)
        copy_json_button = action_button(emojis.DOCUMENT, strings.COPY_JSON)
        button_row.addWidget(copy_button)
        button_row.addWidget(copy_json_button)

        if selected_level == "container" and target is not None:
            describe_cmd = self._build_describe_command(
                "eks", target.ancestors[-1]["base"], profile, region, level="pod"
            )
        else:
            describe_cmd = self._build_describe_command("eks", base, profile, region, level=selected_level)
        if describe_cmd:
            copy_describe_button = action_button(emojis.COMMAND, strings.COPY_DESCRIBE_COMMAND)
            button_row.addWidget(copy_describe_button)

            def copy_describe_cmd(*_args, _cmd=describe_cmd):
                QApplication.clipboard().setText(_cmd)
                self._show_transient_status_message("AWS describe command copied.", 2000)

            copy_describe_button.clicked.connect(copy_describe_cmd)

        close_button = action_button(emojis.CLOSE, strings.CLOSE)
        button_row.addStretch()
        button_row.addWidget(close_button)
        layout.addLayout(button_row)

        def copy_info():
            QApplication.clipboard().setText(info_text.toPlainText())

        def copy_json():
            payload = {
                "resource": "eks",
                "account_name": profile,
                "account_id": account_id,
                "region": region,
                "type": selected_level,
                "base": {k: v for k, v in base.items() if not k.startswith("_")},
                "tags": tags,
            }
            if arn:
                payload["arn"] = arn
            QApplication.clipboard().setText(json.dumps(payload, indent=2, sort_keys=True))

        copy_button.clicked.connect(copy_info)
        copy_json_button.clicked.connect(copy_json)
        close_button.clicked.connect(dialog.accept)
        self._present_resource_info(dialog, target)

    # ------------------------------------------------------------------
    # EKS — context menu
    # ------------------------------------------------------------------

    def _show_eks_context_menu(self, level, position):
        self._show_drill_menu("eks", level, position)

    def _subprocess_creationflags(self):
        if os.name == "nt":
            return getattr(subprocess, "CREATE_NO_WINDOW", 0)
        return 0
