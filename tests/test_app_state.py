import os
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtGui import QFont
from PyQt6.QtTest import QSignalSpy, QTest
from PyQt6.QtWidgets import (
    QComboBox,
    QDialog,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from aws_connect.app import AWSConnectAppQt
from aws_connect.constants import emojis
from aws_connect.qt import s3_explorer
from aws_connect.qt.widgets import FilterComboBox
from qt_test_helpers import AppHarness, QtTestCase


class LoadErrorNotificationTests(QtTestCase):
    def setUp(self):
        self.addCleanup(self.qt_app.setQuitOnLastWindowClosed, self.qt_app.quitOnLastWindowClosed())
        self.qt_app.setQuitOnLastWindowClosed(False)
        self.app = SearchKeyWindow()
        self.addCleanup(self.cleanup_window)
        self.qt_app.installEventFilter(self.app)
        self.addCleanup(self.qt_app.removeEventFilter, self.app)
        self.app.get_profile_region = Mock(return_value=("profile <test>", "region"))
        self.app._current_tab_key = Mock(return_value="ec2")
        self.app._idle_status_message = Mock(return_value="Credentials ready")
        self.app._setup_load_error_notifications()
        self.version = QLabel("v1.0")
        self.app.statusBar().addPermanentWidget(self.version)
        self.context = self.app._begin_automatic_load(self.app.get_profile_region())
        self.app.show()

    def cleanup_window(self):
        if self.app._load_errors_dialog is not None:
            self.app._load_errors_dialog.close()
        self.app.close()
        self.qt_app.processEvents()
        self.app.deleteLater()
        self.qt_app.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    def test_persistent_action_opens_reusable_plain_text_details_only_on_request(self):
        notify = self.app._load_error_notifier("ec2", self.context)
        notify("EC2 Error", "Error loading EC2: <denied>")
        self.app._set_status_message("Other resources are still loading")
        self.qt_app.processEvents()
        self.assertTrue(self.app._load_errors_button.isVisible())
        self.assertIsNone(self.app._load_errors_dialog)
        QTest.mouseClick(self.app._load_errors_button, Qt.MouseButton.LeftButton)
        dialog = self.app._load_errors_dialog
        self.assertTrue(dialog.isVisible())
        self.assertFalse(dialog.isModal())
        self.assertIs(dialog.parentWidget(), self.app)
        details = dialog.findChild(QPlainTextEdit)
        self.assertIn("profile <test>", details.toPlainText())
        self.assertIn("Error loading EC2: <denied>", details.toPlainText())
        with patch.object(self.app, "_show_non_modal_dialog", wraps=self.app._show_non_modal_dialog) as show:
            self.app._load_error_notifier("s3", self.context)(
                "S3 Error", "friendly explanation", detailed_text="original S3 diagnostic"
            )
            notify("EC2 Error", "Updated EC2 diagnostic")
            show.assert_not_called()
        self.assertEqual(len(self.app._load_errors), 2)
        self.assertIn("original S3 diagnostic", details.toPlainText())
        self.assertNotIn("<denied>", details.toPlainText())
        self.assertEqual(self.app.statusBar().currentMessage(), "Other resources are still loading")
        dialog.close()
        self.assertTrue(self.app._load_errors_button.isVisible())
        self.app._load_errors_button.click()
        self.assertIs(self.app._load_errors_dialog, dialog)
        self.assertEqual(len(self.app.findChildren(QDialog)), 1)
        self.app._clear_load_error("ec2", self.context)
        self.assertTrue(self.app._load_errors_button.isVisible())
        self.assertNotIn("Updated EC2 diagnostic", details.toPlainText())
        self.app._clear_load_error("s3", self.context)
        self.assertTrue(self.app._load_errors_button.isHidden())
        self.assertFalse(dialog.isVisible())

    def test_context_switch_clears_visible_details_and_ignores_old_errors(self):
        old_notify = self.app._load_error_notifier("ec2", self.context)
        old_notify("EC2 Error", "Old account failure")
        self.app._load_errors_button.click()
        dialog = self.app._load_errors_dialog
        self.app.get_profile_region.return_value = ("other", "other-region")
        self.app._begin_automatic_load(self.app.get_profile_region())
        old_notify("EC2 Error", "Late old account failure")
        self.assertEqual(self.app._load_errors, {})
        self.assertTrue(self.app._load_errors_button.isHidden())
        self.assertFalse(dialog.isVisible())
        self.assertEqual(dialog.findChild(QPlainTextEdit).toPlainText(), "")

    def test_status_action_keeps_native_keyboard_activation_without_filtering_resources(self):
        self.app._load_error_notifier("ec2", self.context)("EC2 Error", "denied")
        self.app.ec2_search_entry.setText("keep")
        self.app.activateWindow()
        self.app._load_errors_button.setFocus()
        self.qt_app.processEvents()
        QTest.keyClick(self.app._load_errors_button, Qt.Key.Key_Space)
        self.assertIsNotNone(self.app._load_errors_dialog)
        self.assertTrue(self.app._load_errors_dialog.isVisible())
        self.assertEqual(self.app.ec2_search_entry.text(), "keep")

    def test_notification_and_version_fit_native_minimum_size_with_larger_font(self):
        self.app._load_error_notifier("ec2", self.context)("EC2 Error", "denied")
        original_font = self.app.font()
        larger_font = QFont(original_font)
        larger_font.setPointSizeF(max(1, original_font.pointSizeF()) * 1.5)
        for font in (original_font, larger_font):
            with self.subTest(point_size=font.pointSizeF()):
                self.app.setFont(font)
                self.app.ensurePolished()
                self.qt_app.processEvents()
                target = self.app.minimumSizeHint().expandedTo(self.app.statusBar().minimumSizeHint())
                self.app.resize(target)
                self.app._set_status_message("Credentials ready")
                self.qt_app.processEvents()
                button = self.app._load_errors_button
                status = self.app.statusBar()
                self.assertTrue(status.rect().contains(button.geometry()))
                self.assertTrue(status.rect().contains(self.version.geometry()))
                self.assertLess(button.geometry().right(), self.version.geometry().left())
                self.assertEqual(status.currentMessage(), "Credentials ready")


class SearchKeyWindow(AWSConnectAppQt):
    def __init__(self):
        QMainWindow.__init__(self)
        self._current_tab_key = Mock(return_value="ec2")
        self.refresh_active_tab = Mock()
        central = QWidget(self)
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        self.ec2_search_entry = QLineEdit(central)
        self._configure_search_field(self.ec2_search_entry, "Search")
        layout.addWidget(self.ec2_search_entry)
        self.tree = QTreeWidget(central)
        self.tree.addTopLevelItem(QTreeWidgetItem(["matching-instance"]))
        layout.addWidget(self.tree)

    def closeEvent(self, event):
        QMainWindow.closeEvent(self, event)


class SearchKeyRoutingTests(QtTestCase):
    def setUp(self):
        self.addCleanup(self.qt_app.setQuitOnLastWindowClosed, self.qt_app.quitOnLastWindowClosed())
        self.qt_app.setQuitOnLastWindowClosed(False)
        self.window = SearchKeyWindow()
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.window.close)
        self.qt_app.installEventFilter(self.window)
        self.addCleanup(self.qt_app.removeEventFilter, self.window)
        self.window.show()
        self.window.activateWindow()
        self.window.ec2_search_entry.setText("matching")
        self.window.tree.setFocus()
        self.qt_app.processEvents()

    def _show_s3_tab(self):
        app = Mock()
        app._resource_trees = {}
        app._resource_base_columns = {}
        app._resource_tag_columns = {}
        app.settings = {"s3": {}}
        app._configure_search_field.side_effect = AppHarness()._configure_search_field
        with patch.object(s3_explorer, "_cleanup_stale_drag_temp_dirs"):
            widget = s3_explorer.S3ExplorerWidget(app)
        widget.reload = Mock()
        tabs = QTabWidget()
        tabs.addTab(self.window.takeCentralWidget(), "EC2")
        tabs.addTab(widget, "S3")
        self.window.setCentralWidget(tabs)
        self.window.s3_widget = widget
        self.window._current_tab_key.side_effect = lambda: "s3" if tabs.currentWidget() is widget else "ec2"
        tabs.setCurrentWidget(widget)
        widget.search_field.setText("keep")
        widget._tree.setFocus()
        self.qt_app.processEvents()
        return widget, tabs

    def test_s3_address_editing_is_not_forwarded_to_resource_filter(self):
        widget, _ = self._show_s3_tab()
        QTest.keyClick(widget._tree, Qt.Key.Key_L, Qt.KeyboardModifier.ControlModifier)
        editor = widget._address_bar._editor
        self.assertTrue(editor.hasFocus())
        QTest.keyClicks(editor, "s3://bucket/draft/")
        self.assertEqual(editor.text(), "s3://bucket/draft/")
        self.assertEqual(widget.search_field.text(), "keep")
        QTest.keyClick(editor, Qt.Key.Key_Escape)
        self.assertEqual(widget.search_field.text(), "keep")
        widget.reload.assert_not_called()
        QTest.keyClick(widget._tree, Qt.Key.Key_D, Qt.KeyboardModifier.AltModifier)
        QTest.keyClicks(editor, "s3://bucket/accepted/")
        QTest.keyClick(editor, Qt.Key.Key_Return)
        self.assertEqual((widget._bucket, widget._prefix), ("bucket", "accepted/"))
        self.assertEqual(widget.search_field.text(), "")
        widget.reload.assert_called_once_with(force=False)

    def test_s3_address_shortcuts_respect_popup_dialog_and_inactive_tab(self):
        widget, tabs = self._show_s3_tab()
        menu = QMenu(widget._tree)
        menu.addAction("Info")
        self.addCleanup(menu.close)
        menu.popup(widget._tree.mapToGlobal(widget._tree.rect().center()))
        self.qt_app.processEvents()
        QTest.keyClick(menu, Qt.Key.Key_L, Qt.KeyboardModifier.ControlModifier)
        self.assertTrue(widget._address_bar._editor.isHidden())
        menu.close()
        dialog = QDialog(self.window)
        self.addCleanup(dialog.close)
        dialog.show()
        dialog.activateWindow()
        self.qt_app.processEvents()
        QTest.keyClick(dialog, Qt.Key.Key_D, Qt.KeyboardModifier.AltModifier)
        self.assertTrue(widget._address_bar._editor.isHidden())
        dialog.close()
        self.window.activateWindow()
        tabs.setCurrentIndex(0)
        self.window.ec2_search_entry.setFocus()
        self.qt_app.processEvents()
        QTest.keyClick(self.window.ec2_search_entry, Qt.Key.Key_L, Qt.KeyboardModifier.ControlModifier)
        self.assertTrue(widget._address_bar._editor.isHidden())
        self.assertEqual(widget.search_field.text(), "keep")
        self.assertEqual(self.window.ec2_search_entry.text(), "matching")

    def test_escape_dismisses_context_menu_before_clearing_filter(self):
        menu = QMenu(self.window.tree)
        menu.addAction("Connect")
        self.addCleanup(menu.close)
        menu.popup(self.window.tree.mapToGlobal(self.window.tree.rect().center()))
        self.qt_app.processEvents()
        self.assertIs(self.qt_app.activePopupWidget(), menu)

        QTest.keyClick(menu, Qt.Key.Key_Escape)

        self.assertFalse(menu.isVisible())
        self.assertEqual(self.window.ec2_search_entry.text(), "matching")
        self.window.activateWindow()
        self.window.tree.setFocus()
        self.qt_app.processEvents()
        QTest.keyClick(self.window.tree, Qt.Key.Key_Escape)
        self.assertEqual(self.window.ec2_search_entry.text(), "")

    def test_escape_dismisses_dialog_before_clearing_filter(self):
        for modal in (False, True):
            with self.subTest(modal=modal):
                self.window.ec2_search_entry.setText("matching")
                dialog = QDialog(self.window)
                dialog.setWindowTitle("Settings")
                dialog.setModal(modal)
                button = QPushButton("Cancel", dialog)
                self.addCleanup(dialog.close)
                dialog.show()
                dialog.activateWindow()
                button.setFocus()
                self.qt_app.processEvents()
                self.assertIs(self.qt_app.activeWindow(), dialog)

                QTest.keyClick(button, Qt.Key.Key_Escape)

                self.assertFalse(dialog.isVisible())
                self.assertEqual(self.window.ec2_search_entry.text(), "matching")
                self.window.activateWindow()
                self.window.tree.setFocus()
                self.qt_app.processEvents()
                QTest.keyClick(self.window.tree, Qt.Key.Key_Escape)
                self.assertEqual(self.window.ec2_search_entry.text(), "")

    def test_escape_still_clears_filter_in_main_window(self):
        for target in (self.window.tree, self.window.ec2_search_entry):
            with self.subTest(target=type(target).__name__):
                self.window.ec2_search_entry.setText("matching")
                target.setFocus()
                self.qt_app.processEvents()

                QTest.keyClick(target, Qt.Key.Key_Escape)

                self.assertEqual(self.window.ec2_search_entry.text(), "")
                self.assertTrue(self.window.isVisible())

    def test_main_window_type_to_filter_and_refresh_still_work(self):
        QTest.keyClick(self.window.tree, Qt.Key.Key_Minus)
        self.assertTrue(self.window.ec2_search_entry.hasFocus())
        QTest.keyClicks(self.window.ec2_search_entry, "instance")

        self.assertEqual(self.window.ec2_search_entry.text(), "matching-instance")

        QTest.keyClick(self.window.ec2_search_entry, Qt.Key.Key_R, Qt.KeyboardModifier.ControlModifier)

        self.window.refresh_active_tab.assert_called_once_with(force_single=True)


class AppStateTests(QtTestCase):
    def setUp(self):
        self.app = AppHarness()
        self.app.settings = {"resources": {"column_prefs": {}}}
        self.app._resource_cache = {}
        self.app._last_refresh_times = {}
        self.app._apply_idle_status = Mock()
        self.app._initializing = False
        self.app._loading_tabs = set()
        self.app._current_tab_key = Mock(return_value="ec2")
        self.app._set_status_message = Mock()
        self.app._ensure_authenticated = Mock(return_value=True)
        self.app._current_profile_name = Mock(return_value="profile")
        self.app._mark_profile_known = Mock()
        self.app.change_aws_session = Mock()
        self.app.ec2_refresh_view = Mock(side_effect=lambda: self.app._loading_tabs.add("ec2"))
        self.app._resource_trees = {}

    def _show_region_popup(self):
        self.app.region_combo = FilterComboBox()
        self.addCleanup(self.app.region_combo.deleteLater)
        self.addCleanup(self.qt_app.processEvents)
        self.addCleanup(self.app.region_combo.close)
        self.app._update_minimum_window_width = Mock()
        self.app._populate_region_combo(
            [
                ("US East", [("us-east-1", "N. Virginia", "North America"), ("us-east-2", "Ohio", "North America")]),
                ("US West", [("us-west-2", "Oregon", "North America")]),
                ("Asia Pacific", [("ap-southeast-2", "Sydney", "Oceania")]),
            ],
            "us-west-2",
        )
        self.app.region_combo.show()
        self.app.region_combo.showPopup()
        popup = self.qt_app.activePopupWidget()
        self.assertIsNotNone(popup)
        self.addCleanup(popup.close)
        self.qt_app.processEvents()
        return popup, popup.findChild(QListView), popup.findChild(QLineEdit)

    def test_region_geography_headers_cannot_be_clicked(self):
        popup, view, _ = self._show_region_popup()
        changed = QSignalSpy(self.app.region_combo.currentIndexChanged)
        for row, flags in (
            (0, Qt.ItemFlag.NoItemFlags),
            (3, Qt.ItemFlag.NoItemFlags),
            (0, Qt.ItemFlag.ItemIsEnabled),
            (0, Qt.ItemFlag.ItemIsSelectable),
        ):
            with self.subTest(row=row, flags=flags):
                self.app.region_combo.model().item(row).setFlags(flags)
                index = view.model().index(row, 0)
                QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=view.visualRect(index).center())
                self.assertEqual(self.app.region_combo.currentData(), "us-west-2")
                self.assertEqual(len(changed), 0)
                self.assertTrue(popup.isVisible())
        index = view.model().index(2, 0)
        QTest.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=view.visualRect(index).center())
        self.assertEqual(self.app.region_combo.currentData(), "us-east-2")
        self.assertEqual(len(changed), 1)
        self.assertFalse(popup.isVisible())

    def test_region_filter_skips_geography_headers_on_enter(self):
        popup, view, field = self._show_region_popup()
        field.setText("East")
        self.assertEqual(view.currentIndex().data(Qt.ItemDataRole.UserRole), "us-east-1")
        QTest.keyClick(field, Qt.Key.Key_Return)
        self.assertEqual(self.app.region_combo.currentData(), "us-east-1")
        self.assertFalse(popup.isVisible())

    def test_region_filter_excludes_geography_headers_and_restores_them_on_clear(self):
        popup, view, field = self._show_region_popup()
        model = view.model()
        for text, codes in (
            ("Pacific", []),
            ("pacific", []),
            ("East", ["us-east-1", "us-east-2", "ap-southeast-2"]),
            ("Sydney", ["ap-southeast-2"]),
            ("ap-southeast", ["ap-southeast-2"]),
        ):
            with self.subTest(text=text):
                field.setText(text)
                self.assertEqual(
                    [model.index(row, 0).data(Qt.ItemDataRole.UserRole) for row in range(model.rowCount())], codes
                )
        field.clear()
        self.assertEqual(
            [
                model.index(row, 0).data()
                for row in range(model.rowCount())
                if model.index(row, 0).data(Qt.ItemDataRole.UserRole) is None
            ],
            ["US East", "US West", "Asia Pacific"],
        )
        self.assertEqual(self.app.region_combo.currentData(), "us-west-2")
        self.assertTrue(popup.isVisible())

    def test_region_filter_without_selectable_matches_cannot_commit(self):
        popup, view, field = self._show_region_popup()
        changed = QSignalSpy(self.app.region_combo.currentIndexChanged)
        for text, count in (("US East", 0), ("no matching region", 0)):
            field.setText(text)
            self.assertEqual(view.model().rowCount(), count)
            self.assertFalse(view.currentIndex().isValid())
            for key in (Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_PageUp, Qt.Key.Key_PageDown, Qt.Key.Key_Return):
                with self.subTest(text=text, key=key):
                    QTest.keyClick(field, key)
                    self.assertEqual(self.app.region_combo.currentData(), "us-west-2")
                    self.assertEqual(len(changed), 0)
                    self.assertTrue(popup.isVisible())

    def test_region_filter_arrow_navigation_skips_geography_headers(self):
        popup, view, field = self._show_region_popup()
        field.setText("East")
        field.clear()
        self.assertEqual(view.currentIndex().data(Qt.ItemDataRole.UserRole), "us-east-1")
        for key, code in (
            (Qt.Key.Key_Down, "us-east-2"),
            (Qt.Key.Key_Down, "us-west-2"),
            (Qt.Key.Key_Up, "us-east-2"),
            (Qt.Key.Key_Up, "us-east-1"),
        ):
            with self.subTest(key=key, code=code):
                QTest.keyClick(field, key)
                self.assertEqual(view.currentIndex().data(Qt.ItemDataRole.UserRole), code)
        QTest.keyClick(field, Qt.Key.Key_Return)
        self.assertEqual(self.app.region_combo.currentData(), "us-east-1")
        self.assertFalse(popup.isVisible())

    def test_expiration_formats_preserve_utc_instants_and_legacy_inputs(self):
        expected = datetime(2026, 9, 30, 10, tzinfo=timezone.utc)
        values = (
            "2026-09-30T10:00:00+0000",
            "2026-09-30T10:00:00+00:00",
            "2026-09-30T10:00:00Z",
            "2026-09-30T15:30:00+05:30",
            "2026-09-30T10:00:00",
            " 2026-09-30T10:00:00+0000 ",
            "2026-09-30T10:00:00UTC",
            "2026-09-30T10:00:00+00:00+0000",
            "2026-09-30T10:00:00-00:00+0000",
            "2026-09-30T10:00:00+00:00+0000Z",
            "2026-9-30T10:0:0+0000",
        )
        for value in values:
            with self.subTest(value=value):
                parsed = self.app._parse_expiration(value)
                self.assertEqual(parsed, expected)
                self.assertIsNotNone(parsed.tzinfo)
        self.assertEqual(
            self.app._parse_expiration("2026-09-30T10:00:00.123Z"),
            expected.replace(microsecond=123000),
        )

    def test_iso_expiration_uses_native_parser_without_strptime(self):
        for value in ("2026-09-30T10:00:00+0000", "2026-09-30T10:00:00Z"):
            with self.subTest(value=value), patch("aws_connect.app.datetime", wraps=datetime) as parser:
                self.assertEqual(self.app._parse_expiration(value), datetime(2026, 9, 30, 10, tzinfo=timezone.utc))
                parser.fromisoformat.assert_called_once_with(value)
                parser.strptime.assert_not_called()

    def test_invalid_expiration_returns_none(self):
        for value in (None, "", "broken", "2026-19-30T10:00:00Z"):
            with self.subTest(value=value):
                self.assertIsNone(self.app._parse_expiration(value))

    def test_login_session_status_uses_verification_not_shared_credentials_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            config_path = Path(temporary) / "config"
            config_path.write_text(
                "[profile profile]\nlogin_session=arn:aws:iam::123456789012:user/test\nregion=us-east-1\n",
                encoding="utf-8",
            )
            with patch.dict(os.environ, {"AWS_CONFIG_FILE": str(config_path)}):
                self.app._credential_verified_context = None
                self.app._auth_required = False
                self.assertEqual(self.app._profile_status_detail("profile")[0], "unknown")
                self.assertEqual(self.app._profiles_with_expired_credentials(["profile"]), ([], ["profile"]))
                self.app._credential_verified_context = ("profile", "us-east-1")
                self.assertEqual(self.app._profile_status_detail("profile")[0], "known")
                self.assertEqual(self.app._profiles_with_expired_credentials(["profile"]), ([], []))
                self.assertIsNone(self.app._profile_status_detail("profile")[2])

    def test_mixed_profiles_never_mark_unverified_non_sso_credentials_green(self):
        profiles = {
            "sso": "sso_start_url=https://example.awsapps.com/start\nsso_region=us-east-1\n",
            "region-only": "region=us-east-1\n",
            "console": "login_session=arn:aws:iam::123456789012:user/test\n",
            "static": "region=us-east-1\n",
            "temporary": "region=us-east-1\n",
            "incomplete": "region=us-east-1\n",
            "process": "credential_process=example-provider\n",
            "role": "role_arn=arn:aws:iam::123456789012:role/test\nsource_profile=static\n",
        }
        credentials = (
            "[sso]\naws_access_key_id=sso\naws_secret_access_key=sso\naws_session_expiration=2099-01-01T00:00:00Z\n"
            "[static]\naws_access_key_id=old\naws_secret_access_key=old\n"
            "[temporary]\naws_access_key_id=old\naws_secret_access_key=old\naws_session_token=expired\n"
            "[incomplete]\naws_access_key_id=old\n"
        )
        for saved_credentials in (None, credentials):
            with (
                self.subTest(credentials_file=saved_credentials is not None),
                tempfile.TemporaryDirectory() as temporary,
            ):
                config_path, credentials_path = Path(temporary) / "config", Path(temporary) / "credentials"
                config_path.write_text(
                    "".join(f"[profile {name}]\n{fields}\n" for name, fields in profiles.items()), encoding="utf-8"
                )
                if saved_credentials is not None:
                    credentials_path.write_text(saved_credentials, encoding="utf-8")
                self.app._credential_status = {}
                self.app._credential_verified_context = None
                self.app._auth_required = False
                self.app.account_combo = QComboBox()
                for name in profiles:
                    self.app.account_combo.addItem(name, name)
                with (
                    patch.dict(
                        os.environ,
                        {
                            "AWS_CONFIG_FILE": str(config_path),
                            "AWS_SHARED_CREDENTIALS_FILE": str(credentials_path),
                        },
                    ),
                    patch.object(self.app, "_sso_cache_status", return_value="valid"),
                    patch.object(
                        self.app,
                        "_sso_cache_details",
                        return_value=("valid", datetime.now(timezone.utc) + timedelta(hours=1)),
                    ),
                ):
                    failed, unknown = self.app._profiles_with_expired_credentials(list(profiles))
                    self.assertEqual(failed, [])
                    self.assertEqual(set(unknown), set(profiles) - {"sso"})
                    self.app._update_profile_statuses(failed, list(profiles), unknown)
                    self.assertTrue(self.app.account_combo.itemText(0).startswith(emojis.STATUS_OK))
                    for index in range(1, self.app.account_combo.count()):
                        name = self.app.account_combo.itemData(index)
                        self.assertTrue(self.app.account_combo.itemText(index).startswith(emojis.STATUS_UNKNOWN), name)
                        status, reason, _, _ = self.app._profile_status_detail(name)
                        self.assertEqual(status, "unknown", name)
                        self.assertNotIn("SSO", reason, name)
                    self.app._record_credential_status(("region-only", "us-east-1"), "known")
                    self.assertTrue(self.app.account_combo.itemText(1).startswith(emojis.STATUS_OK))
                    self.app._record_credential_status(("region-only", "us-east-1"), "failed")
                    self.assertTrue(self.app.account_combo.itemText(1).startswith(emojis.STATUS_ERROR))
                    failed, unknown = self.app._profiles_with_expired_credentials(list(profiles))
                    self.assertEqual(failed, ["region-only"])
                    self.assertNotIn("region-only", unknown)

    def test_console_account_metadata_never_starts_cli_or_sts_on_ui_thread(self):
        cases = (
            ({"login_session": "arn:aws:iam::111111111111:user/test"}, "111111111111"),
            ({"role_arn": "arn:aws:iam::222222222222:role/test", "source_profile": "source"}, "222222222222"),
            ({"source_profile": "source"}, None),
        )
        for config, expected in cases:
            self.app._account_id_cache = {}
            profiles = {"profile": config, "source": {"login_session": "arn:aws:iam::111111111111:user/test"}}
            with (
                self.subTest(config=config),
                patch(
                    "aws_connect.app.botocore.session.Session", return_value=Mock(full_config={"profiles": profiles})
                ),
                patch.object(self.app, "_create_aws_session") as create,
            ):
                self.assertEqual(self.app._get_account_id("profile", "region"), expected)
                create.assert_not_called()

    def test_refreshable_expiry_is_displayed_without_forcing_login_or_crossing_contexts(self):
        context = ("profile", "region")
        self.app.get_profile_region = Mock(return_value=context)
        self.app._credential_verified_context = context
        self.app._auth_required = False
        self.app._auth_prompt_active = False
        self.app._login_running = False
        self.app._expiry_warn_active = False
        self.app._expiry_warned_expiration = None
        self.app._show_expiry_warning_dialog = Mock()
        for delta in (timedelta(hours=1), -timedelta(hours=1)):
            expiration = datetime.now(timezone.utc) + delta
            self.app._credential_status = {context: {"status": "known", "method": "login", "expiration": expiration}}
            message = self.app._idle_status_message()
            self.assertIn(expiration.astimezone().strftime("%Y-%m-%d %H:%M %Z"), message)
            self.assertIn("refreshable", message)
            self.assertEqual(self.app._profile_status_detail("profile")[0], "known")
            self.assertIsNone(self.app._profile_status_detail("profile")[2])
            self.app._check_expiry_warning()
            self.app._show_expiry_warning_dialog.assert_not_called()
            self.assertFalse(self.app._auth_required)
        self.app.get_profile_region.return_value = ("profile", "other-region")
        self.assertNotIn(expiration.astimezone().strftime("%Y-%m-%d %H:%M %Z"), self.app._idle_status_message())
        self.app.get_profile_region.return_value = ("other-profile", "region")
        self.app._current_profile_name.return_value = "other-profile"
        self.assertNotIn(expiration.astimezone().strftime("%Y-%m-%d %H:%M %Z"), self.app._idle_status_message())

    def test_cache_context_isolated_and_previous_selection_retained(self):
        timestamp = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.app._cache_resource_items("ec2", "one", "region", [{"id": "first"}], timestamp)
        self.app._cache_resource_items("ec2", "two", "region", [{"id": "second"}])
        self.app.on_ec2_search = Mock()
        self.app.update_ec2_action_buttons = Mock()
        self.assertFalse(self.app._restore_cached_resource("ec2", "one", "other"))
        self.assertTrue(self.app._restore_cached_resource("ec2", "one", "region"))
        self.assertEqual(self.app.ec2_all_items, [{"id": "first"}])
        self.assertEqual(self.app._last_refresh_times["ec2"], timestamp)
        self.assertTrue(self.app._restore_cached_resource("ec2", "two", "region"))
        self.assertEqual(self.app.ec2_all_items, [{"id": "second"}])
        self.assertTrue(self.app._restore_cached_resource("ec2", "one", "region"))
        self.assertEqual(self.app.ec2_all_items, [{"id": "first"}])

    def test_empty_resource_cache_is_a_hit(self):
        self.app._cache_resource_items("rds", "profile", "region", [])
        self.app.on_rds_search = Mock()
        self.app.update_rds_action_buttons = Mock()
        self.assertTrue(self.app._restore_cached_resource("rds", "profile", "region"))
        self.assertEqual(self.app.rds_all_items, [])

    def test_repeated_refresh_starts_one_operation(self):
        self.app.refresh_active_tab(force_single=True)
        self.app.refresh_active_tab(force_single=True)
        self.app.ec2_refresh_view.assert_called_once()
        self.app._ensure_authenticated.assert_called_once()

    def test_refresh_during_initialization_or_failed_auth_is_silent(self):
        self.app._initializing = True
        self.app.refresh_active_tab(force_single=True)
        self.app._ensure_authenticated.assert_not_called()
        self.app._initializing = False
        self.app._ensure_authenticated.return_value = False
        self.app.refresh_active_tab(force_single=True)
        self.app.ec2_refresh_view.assert_not_called()

    def test_refresh_all_during_loading_is_guarded(self):
        self.app._loading_tabs.add("rds")
        self.app._refresh_all_tabs()
        self.app._ensure_authenticated.assert_not_called()

    def test_bulk_warning_uses_strict_threshold(self):
        self.assertFalse(self.app._bulk_warning_required(10))
        self.assertTrue(self.app._bulk_warning_required(11))
        self.app.settings["resources"]["bulk_action_warning"] = {"enabled": False, "threshold": 1}
        self.assertFalse(self.app._bulk_warning_required(100))

    def test_flat_count_uses_visible_rows_and_selection(self):
        tree = QTreeWidget()
        tree.setSelectionMode(QTreeWidget.SelectionMode.ExtendedSelection)
        rows = [QTreeWidgetItem(tree, [str(index)]) for index in range(3)]
        rows[0].setHidden(True)
        rows[1].setSelected(True)
        rows[2].setSelected(True)
        self.app._resource_trees["ec2"] = tree
        self.app.ec2_count_label = QLabel()
        self.app._update_flat_resource_count("ec2")
        self.assertEqual(self.app.ec2_count_label.text(), "2 instances | 2 selected")

    def test_drill_counts_exclude_hidden_disabled_placeholders(self):
        widget = QListWidget()
        widget.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        rows = [QListWidgetItem(str(index), widget) for index in range(4)]
        rows[0].setHidden(True)
        rows[1].setFlags(rows[1].flags() & ~Qt.ItemFlag.ItemIsEnabled)
        rows[2].setSelected(True)
        rows[3].setSelected(True)
        label = QLabel()
        self.app._ecs_lists = {"container": widget}
        self.app._ecs_level_labels = {"container": label}
        self.app._update_drill_level_count("ecs", "container")
        self.assertEqual(label.text(), "Container (2, 2 selected)")

    def test_column_preferences_round_trip_by_label(self):
        tree = QTreeWidget()
        tree.setHeaderLabels(["Name", "State", "Tag"])
        tree.header().setStretchLastSection(False)
        self.app._resource_trees["ec2"] = tree
        self.app._applying_header_state = False
        self.app.save_settings = Mock()
        tree.header().resizeSection(0, 173)
        tree.header().moveSection(2, 0)
        tree.setColumnHidden(1, True)
        tree.sortItems(0, Qt.SortOrder.DescendingOrder)
        self.app._persist_header_state("ec2")
        saved = self.app.settings["resources"]["column_prefs"]["ec2"]
        self.assertEqual(saved["column_order"], ["Tag", "Name", "State"])
        self.assertEqual(saved["hidden_columns"], ["State"])
        replacement = QTreeWidget()
        replacement.setHeaderLabels(["Name", "State", "Tag", "New"])
        replacement.header().setStretchLastSection(False)
        self.app._resource_trees["ec2"] = replacement
        self.app._apply_header_state("ec2")
        self.assertEqual(replacement.header().logicalIndex(0), 2)
        self.assertEqual(replacement.header().sectionSize(0), 173)
        self.assertEqual(replacement.header().sortIndicatorSection(), 0)
        self.assertEqual(replacement.header().sortIndicatorOrder(), Qt.SortOrder.DescendingOrder)
        self.app.save_settings.assert_called_once()

    def test_header_save_debounces_and_ignores_restore(self):
        timer = Mock()
        self.app._header_state_timers = {"ec2": timer}
        self.app._applying_header_state = False
        self.app._schedule_header_state_save("ec2")
        self.app._schedule_header_state_save("ec2")
        self.assertEqual(timer.start.call_args.args, (200,))
        self.app._applying_header_state = True
        self.app._schedule_header_state_save("ec2")
        self.assertEqual(timer.start.call_count, 2)

    def test_escape_clears_search_without_changing_other_inputs(self):
        field = QLineEdit()
        self.app._configure_search_field(field, "Search")
        field.setText("query")
        QTest.keyClick(field, Qt.Key.Key_Escape)
        self.assertEqual(field.text(), "")
        QTest.keyClicks(field, "new")
        self.assertEqual(field.text(), "new")

    def test_toolbar_unlock_schedules_focus_once(self):
        self.app._toolbar_unlocked = False
        self.app._set_toolbar_enabled = Mock()
        self.app._focus_active_search_field = Mock()
        with patch("aws_connect.app.QTimer.singleShot") as schedule:
            self.app._try_unlock_toolbar()
            self.app._try_unlock_toolbar()
        self.app._set_toolbar_enabled.assert_called_once_with(True)
        schedule.assert_called_once_with(0, self.app._focus_active_search_field)

    def test_help_reuses_one_dialog_without_credential_checks_or_refresh(self):
        self.app._help_dialog = None
        self.app._auth_required = True
        self.app._initializing = True
        self.app.get_profile_region = Mock(return_value=("initial-profile", "us-east-1"))
        with patch("aws_connect.app.HelpDialog") as factory:
            self.app._show_help()
            self.app.get_profile_region.return_value = ("new-profile", "eu-west-1")
            self.app._show_help()
        factory.assert_called_once_with()
        self.assertEqual(
            [entry.args for entry in factory.return_value.set_context.call_args_list],
            [
                (self.app.settings, ("initial-profile", "us-east-1")),
                (self.app.settings, ("new-profile", "eu-west-1")),
            ],
        )
        self.assertEqual(factory.return_value.show.call_count, 2)
        self.assertEqual(factory.return_value.raise_.call_count, 2)
        self.assertEqual(factory.return_value.activateWindow.call_count, 2)
        self.app._ensure_authenticated.assert_not_called()
        self.app.ec2_refresh_view.assert_not_called()
        self.assertTrue(self.app._auth_required)

    def test_data_toolbar_disable_leaves_help_enabled(self):
        for name in (
            "account_combo",
            "region_combo",
            "refresh_button",
            "port_forward_list_button",
            "ec2_search_entry",
            "rds_search_entry",
            "ecs_search_entry",
            "eks_search_entry",
            "help_button",
        ):
            setattr(self.app, name, QPushButton())
        self.app._set_toolbar_enabled(False)
        self.assertFalse(self.app.refresh_button.isEnabled())
        self.assertTrue(self.app.help_button.isEnabled())
