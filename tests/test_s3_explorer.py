import tempfile
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock, patch

from PyQt6.QtCore import QEventLoop, QPoint, QSignalBlocker, Qt, QTimer
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QToolButton

from aws_connect.constants import strings
from aws_connect.qt import s3_explorer, s3_navigation
from qt_test_helpers import AppHarness, QtTestCase


class S3AddressBarTests(QtTestCase):
    def setUp(self):
        self.bar = s3_navigation.S3AddressBar()
        self.addCleanup(self.bar.close)
        self.bar.resize(600, self.bar.sizeHint().height())
        self.bar.show()
        self.qt_app.processEvents()

    def test_address_parser_preserves_literal_prefixes(self):
        for address, expected in (
            ("s3://", (None, "")),
            ("s3://bucket", ("bucket", "")),
            ("s3://bucket/", ("bucket", "")),
            ("s3://bucket/one/two", ("bucket", "one/two")),
            ("s3://bucket/a//.././space %2F?x#y/", ("bucket", "a//.././space %2F?x#y/")),
            ("s3://bucket/\u00e9/", ("bucket", "\u00e9/")),
            ("s3://bucket/key ", ("bucket", "key ")),
            ("s3://Old_Bucket/Case/", ("Old_Bucket", "Case/")),
        ):
            with self.subTest(address=address):
                self.assertEqual(s3_navigation.parse_s3_address(address), expected)

    def test_address_parser_rejects_invalid_locations(self):
        for address in (
            "",
            "bucket/prefix",
            "https://bucket/prefix",
            "s3:///prefix",
            "s3://user@bucket/",
            "s3://bucket:443/",
            "s3://buck et/",
            "s3://bucket/prefix\n",
            "s3://bucket/\x00prefix",
        ):
            with self.subTest(address=address), self.assertRaises(ValueError):
                s3_navigation.parse_s3_address(address)

    def test_object_address_keeps_exact_key_without_adding_slash(self):
        for key in ("repo/noarch/repodata/repomd.xml", "extensionless", "folder/a%2F#? "):
            with self.subTest(key=key):
                self.assertEqual(s3_navigation.parse_s3_address(f"s3://bucket/{key}"), ("bucket", key))

    def test_enter_submits_address_and_returns_to_breadcrumbs(self):
        requested = Mock()
        self.bar.navigationRequested.connect(requested)
        self.bar.set_location("bucket", "old/")
        self.bar.start_edit()
        self.assertEqual(self.bar._editor.selectedText(), "s3://bucket/old/")
        self.bar._editor.setText("s3://other/deep/path")
        QTest.keyClick(self.bar._editor, Qt.Key.Key_Return)
        requested.assert_called_once_with("other", "deep/path")
        self.assertEqual(self.bar.address, "s3://other/deep/path")
        self.assertTrue(self.bar._editor.isHidden())

    def test_refocusing_address_keeps_unsubmitted_draft(self):
        self.bar.start_edit()
        self.bar._editor.setText("s3://bucket/unsubmitted/")
        self.bar.start_edit()
        self.assertEqual(self.bar._editor.selectedText(), "s3://bucket/unsubmitted/")
        self.assertEqual(self.bar.address, "s3://")

    def test_invalid_address_and_empty_escape_do_not_navigate(self):
        requested, invalid = Mock(), Mock()
        self.bar.navigationRequested.connect(requested)
        self.bar.invalidAddress.connect(invalid)
        self.bar.set_location("bucket", "old/")
        self.bar.start_edit()
        self.bar._editor.setText("https://other/path")
        QTest.keyClick(self.bar._editor, Qt.Key.Key_Return)
        invalid.assert_called_once()
        requested.assert_not_called()
        self.assertTrue(self.bar._editor.isVisible())
        self.assertEqual(self.bar.address, "s3://bucket/old/")
        self.bar._editor.clear()
        QTest.keyClick(self.bar._editor, Qt.Key.Key_Escape)
        self.assertTrue(self.bar._editor.isHidden())
        self.assertEqual(self.bar._editor.text(), "s3://bucket/old/")
        requested.assert_not_called()

    def test_breadcrumbs_preserve_empty_and_special_segments(self):
        requested = Mock()
        self.bar.navigationRequested.connect(requested)
        self.bar.set_location("bucket", "one//two&more/")
        actions = self.bar._crumbs.actions()
        self.assertEqual(
            [action.data() for action in actions],
            [
                (None, ""),
                ("bucket", ""),
                ("bucket", "one/"),
                ("bucket", "one//"),
                ("bucket", "one//two&more/"),
            ],
        )
        self.assertEqual(
            [action.text() for action in actions],
            [
                "s3://",
                "bucket/",
                "one/",
                "/",
                "two&&more/",
            ],
        )
        self.assertTrue(all(action.icon().isNull() for action in actions))
        self.assertTrue(actions[-1].font().bold())
        self.assertEqual(self.bar._crumbs.toolButtonStyle(), Qt.ToolButtonStyle.ToolButtonTextOnly)
        actions[3].trigger()
        requested.assert_called_once_with("bucket", "one//")

    def test_object_breadcrumb_preserves_the_final_key_component(self):
        self.bar.set_location("bucket", "folder/repomd.xml")
        self.assertEqual(
            [action.data() for action in self.bar._crumbs.actions()],
            [
                (None, ""),
                ("bucket", ""),
                ("bucket", "folder/"),
                ("bucket", "folder/repomd.xml"),
            ],
        )
        self.assertEqual(
            [action.text() for action in self.bar._crumbs.actions()],
            [
                "s3://",
                "bucket/",
                "folder/",
                "repomd.xml",
            ],
        )

    def test_blank_breadcrumb_space_opens_selected_address(self):
        self.bar.set_location("bucket", "folder/")
        toolbar = self.bar._crumbs
        QTest.mouseClick(
            toolbar,
            Qt.MouseButton.LeftButton,
            pos=QPoint(toolbar.width() - 5, toolbar.height() // 2),
        )
        self.assertTrue(self.bar._editor.isVisible())
        self.assertEqual(self.bar._editor.selectedText(), "s3://bucket/folder/")

    def test_long_addresses_fit_both_modes_with_larger_fonts(self):
        default_size = self.bar.font().pointSize()
        for point_size in (default_size, 20):
            font = self.bar.font()
            font.setPointSize(point_size)
            self.bar.setFont(font)
            self.bar.set_location("example-bucket", "long-prefix-name/" * 16)
            self.bar.ensurePolished()
            self.qt_app.processEvents()
            minimum = self.bar.minimumSizeHint()
            height = minimum.height()
            narrow_width = max(360, minimum.width())
            for width in (narrow_width, max(900, narrow_width)):
                with self.subTest(point_size=point_size, width=width):
                    self.bar.set_editable(False)
                    self.bar.resize(width, height)
                    self.qt_app.processEvents()
                    self.assertEqual(self.bar.width(), width)
                    self.assertTrue(self.bar.rect().contains(self.bar._stack.geometry()))
                    self.assertTrue(self.bar.rect().contains(self.bar._edit_button.geometry()))
                    self.assertFalse(self.bar._stack.geometry().intersects(self.bar._edit_button.geometry()))
                    extension = self.bar._crumbs.findChild(QToolButton, "qt_toolbar_ext_button")
                    self.assertIsNotNone(extension)
                    self.assertTrue(extension.isVisible())
                    before = self.bar.size()
                    self.bar.set_editable(True)
                    self.qt_app.processEvents()
                    self.assertEqual(self.bar.size(), before)
                    self.assertTrue(self.bar._stack.rect().contains(self.bar._editor.geometry()))


class S3ExplorerTests(QtTestCase):
    def setUp(self):
        self.app = Mock()
        self.app._resource_trees = {}
        self.app._resource_base_columns = {}
        self.app._resource_tag_columns = {}
        self.app.settings = {"s3": {}}
        self.app._configure_search_field.side_effect = AppHarness()._configure_search_field
        with patch.object(s3_explorer, "_cleanup_stale_drag_temp_dirs"):
            self.widget = s3_explorer.S3ExplorerWidget(self.app)
        self.addCleanup(self.widget.close)

    def _wait_for(self, condition, timeout_ms=2000):
        if condition():
            return
        loop = QEventLoop()
        poll = QTimer(loop)
        poll.setInterval(10)
        poll.timeout.connect(lambda: loop.quit() if condition() else None)
        deadline = QTimer(loop)
        deadline.setSingleShot(True)
        deadline.timeout.connect(loop.quit)
        poll.start()
        deadline.start(timeout_ms)
        try:
            loop.exec()
        finally:
            poll.stop()
            deadline.stop()
        self.assertTrue(condition(), "Timed out waiting for Qt widget state.")

    def test_bucket_filter_counts_and_selection(self):
        self.widget._on_buckets_loaded([{"Name": "alpha"}, {"Name": "beta"}, {"Name": "gamma"}])
        self.assertEqual(self.widget._count_label.text(), "3 buckets")
        for name, clear_filter in (
            ("input", self.widget.search_field.clear),
            ("navigation", self.widget._clear_filter),
        ):
            with self.subTest(clear=name):
                self.widget.search_field.setText("aLPh")
                self.assertEqual(self.widget._count_label.text(), "1 bucket")
                clear_filter()
                self.assertEqual(self.widget._count_label.text(), "3 buckets")
                self.assertTrue(
                    all(
                        not self.widget._tree.topLevelItem(index).isHidden()
                        for index in range(self.widget._tree.topLevelItemCount())
                    )
                )
        self.widget._tree.topLevelItem(0).setSelected(True)
        self.widget._tree.topLevelItem(1).setSelected(True)
        self.assertEqual(self.widget._count_label.text(), "3 buckets | 2 selected")
        self.assertFalse(self.widget._download_button.isEnabled())

    def test_prefix_rows_metadata_buttons_and_stale_response(self):
        self.widget._bucket = "bucket"
        self.widget._prefix = "folder/"
        files = [{"Name": "file", "Key": "folder/file", "Size": 1024, "StorageClass": "STANDARD"}]
        self.widget._on_prefix_loaded(([], files), "bucket", "folder/")
        row = self.widget._tree.topLevelItem(0)
        row.setSelected(True)
        self.assertEqual(row.text(1), "1.0 KB")
        self.assertEqual(self.widget._count_label.text(), "1 item")
        self.assertTrue(self.widget._download_button.isEnabled())
        self.assertTrue(self.widget._delete_button.isEnabled())
        self.widget._on_prefix_loaded(([], []), "old-bucket", "old/")
        self.assertEqual(self.widget._tree.topLevelItemCount(), 1)

    def test_navigation_clears_search_and_handles_bucket_root(self):
        self.widget.reload = Mock()
        self.widget.show()
        self.qt_app.processEvents()
        field = self.widget.search_field
        clear_button = field.findChild(QToolButton)
        self.assertIsNotNone(clear_button)
        self.assertTrue(clear_button.isHidden())
        self.widget.navigate_to("bucket", "one/two/")
        for name, clear_filter, prefix, bucket in (
            ("parent", self.widget.navigate_up, "one/", "bucket"),
            ("bucket", self.widget.navigate_up, "", "bucket"),
            ("up to root", self.widget.navigate_up, "", None),
            ("folder", lambda: self.widget.navigate_to("bucket", "folder/"), "folder/", "bucket"),
            ("breadcrumb root", self.widget._go_root, "", None),
            ("clear button", clear_button.click, "", None),
            ("escape", lambda: QTest.keyClick(field, Qt.Key.Key_Escape), "", None),
        ):
            with self.subTest(clear=name):
                QTest.keyClicks(field, "query")
                self._wait_for(clear_button.isVisible)
                self.assertTrue(clear_button.isVisible())
                clear_filter()
                self._wait_for(clear_button.isHidden)
                self.assertEqual(self.widget._prefix, prefix)
                self.assertEqual(self.widget._bucket, bucket)
                self.assertEqual(field.text(), "")
                self.assertTrue(clear_button.isHidden())

    def test_clear_button_wait_rejects_stale_visible_state(self):
        self.widget.show()
        self.qt_app.processEvents()
        field = self.widget.search_field
        clear_button = field.findChild(QToolButton)
        self.assertIsNotNone(clear_button)
        field.setText("query")
        self._wait_for(clear_button.isVisible)
        with QSignalBlocker(field):
            field.clear()
        self.assertEqual(field.text(), "")
        with self.assertRaisesRegex(AssertionError, "Timed out"):
            self._wait_for(clear_button.isHidden, timeout_ms=250)
        self.assertTrue(clear_button.isVisible())

    def test_session_change_resets_navigation_not_same_session(self):
        with patch.object(s3_explorer, "S3Client") as factory:
            self.widget.set_session("one", "region")
            self.widget._bucket = "selected"
            self.widget.set_session("one", "region")
            self.assertEqual(self.widget._bucket, "selected")
            self.widget.set_session("two", "region")
            self.assertIsNone(self.widget._bucket)
            self.assertEqual(factory.call_count, 2)

    def test_address_submission_clears_filter_and_previous_selection(self):
        self.widget.reload = Mock()
        self.widget.navigate_to("bucket", "old/")
        self.widget._on_prefix_loaded(([], [{"Name": "old", "Key": "old/file"}]), "bucket", "old/")
        self.widget._tree.topLevelItem(0).setSelected(True)
        self.widget.search_field.setText("old")
        self.assertTrue(self.widget._download_button.isEnabled())
        bar = self.widget._address_bar
        bar.set_editable(True)
        bar._editor.setText("s3://other/deep//prefix%2F#? /")
        QTest.keyClick(bar._editor, Qt.Key.Key_Return)
        self.assertEqual((self.widget._bucket, self.widget._prefix), ("other", "deep//prefix%2F#? /"))
        self.assertEqual(bar.address, "s3://other/deep//prefix%2F#? /")
        self.assertEqual(self.widget.search_field.text(), "")
        self.assertEqual(self.widget._tree.topLevelItemCount(), 0)
        self.assertEqual(self.widget._count_label.text(), "0 items")
        self.assertFalse(self.widget._download_button.isEnabled())
        self.assertFalse(self.widget._delete_button.isEnabled())
        self.widget.reload.assert_called_with(force=False)

    def test_address_shortcuts_and_escape_preserve_filter(self):
        self.widget.reload = Mock()
        self.widget.navigate_to("bucket", "old/")
        self.widget.reload.reset_mock()
        self.widget.search_field.setText("keep")
        self.widget.show()
        self.qt_app.processEvents()
        for field, key, modifiers in (
            (self.widget._tree, Qt.Key.Key_L, Qt.KeyboardModifier.ControlModifier),
            (self.widget.search_field, Qt.Key.Key_D, Qt.KeyboardModifier.AltModifier),
        ):
            with self.subTest(key=key):
                field.setFocus()
                QTest.keyClick(field, key, modifiers)
                editor = self.widget._address_bar._editor
                self.assertTrue(editor.hasFocus())
                self.assertEqual(editor.selectedText(), "s3://bucket/old/")
                editor.setText("s3://draft/elsewhere/")
                QTest.keyClick(editor, Qt.Key.Key_Escape)
                self.assertEqual(self.widget.search_field.text(), "keep")
                self.assertEqual(self.widget._address_bar.address, "s3://bucket/old/")
                self.assertTrue(self.widget._tree.hasFocus())
        self.widget.reload.assert_not_called()

    def test_invalid_address_keeps_listing_and_does_not_reload(self):
        self.widget.reload = Mock()
        self.widget.search_field.setText("keep")
        bar = self.widget._address_bar
        bar.set_editable(True)
        bar._editor.setText("https://bucket/prefix")
        QTest.keyClick(bar._editor, Qt.Key.Key_Return)
        self.app._set_status_message.assert_called_once()
        self.widget.reload.assert_not_called()
        self.assertEqual(self.widget.search_field.text(), "keep")
        self.assertEqual((self.widget._bucket, self.widget._prefix), (None, ""))

    def test_up_navigation_preserves_repeated_slash_levels(self):
        self.widget.reload = Mock()
        self.widget.navigate_to("bucket", "one///")
        for prefix in ("one//", "one/", ""):
            with self.subTest(prefix=prefix):
                self.widget.navigate_up()
                self.assertEqual(self.widget._prefix, prefix)
                self.assertEqual(self.widget._address_bar.address, f"s3://bucket/{prefix}")

    def test_numeric_size_sorting_not_formatted_text(self):
        self.widget._bucket = "bucket"
        self.widget._on_prefix_loaded(
            (
                [],
                [
                    {"Name": "large", "Key": "large", "Size": 1024},
                    {"Name": "small", "Key": "small", "Size": 10},
                ],
            ),
            "bucket",
            "",
        )
        self.widget._tree.sortItems(1, Qt.SortOrder.AscendingOrder)
        first = self.widget._tree.topLevelItem(0).data(0, Qt.ItemDataRole.UserRole)
        self.assertEqual(first["name"], "small")

    def test_item_order_groups_names_in_both_sort_directions(self):
        for item_order, ascending, descending in (
            ("folders_first", ["bravo", "delta", "alpha", "charlie"], ["delta", "bravo", "charlie", "alpha"]),
            ("files_first", ["alpha", "charlie", "bravo", "delta"], ["charlie", "alpha", "delta", "bravo"]),
            ("mixed", ["alpha", "bravo", "charlie", "delta"], ["delta", "charlie", "bravo", "alpha"]),
        ):
            self.app.settings["s3"]["item_order"] = item_order
            with patch.object(s3_explorer, "_cleanup_stale_drag_temp_dirs"):
                widget = s3_explorer.S3ExplorerWidget(self.app)
            self.addCleanup(widget.close)
            widget._bucket = "bucket"
            widget._on_prefix_loaded(
                (
                    [
                        {"Name": "bravo", "Prefix": "bravo/"},
                        {"Name": "delta", "Prefix": "delta/"},
                    ],
                    [
                        {"Name": "alpha", "Key": "alpha"},
                        {"Name": "charlie", "Key": "charlie"},
                    ],
                ),
                "bucket",
                "",
            )
            for direction, expected in (
                (Qt.SortOrder.AscendingOrder, ascending),
                (Qt.SortOrder.DescendingOrder, descending),
            ):
                with self.subTest(item_order=item_order, direction=direction):
                    widget._tree.sortByColumn(0, direction)
                    self.assertEqual(
                        [
                            widget._tree.topLevelItem(row).data(0, Qt.ItemDataRole.UserRole)["name"]
                            for row in range(widget._tree.topLevelItemCount())
                        ],
                        expected,
                    )
            widget._bucket = None
            widget._on_buckets_loaded([{"Name": "alpha"}, {"Name": "charlie"}])
            for direction, expected in (
                (Qt.SortOrder.AscendingOrder, ["alpha", "charlie"]),
                (Qt.SortOrder.DescendingOrder, ["charlie", "alpha"]),
            ):
                with self.subTest(buckets=True, item_order=item_order, direction=direction):
                    widget._tree.sortByColumn(0, direction)
                    self.assertEqual(
                        [
                            widget._tree.topLevelItem(row).data(0, Qt.ItemDataRole.UserRole)["name"]
                            for row in range(widget._tree.topLevelItemCount())
                        ],
                        expected,
                    )

    def test_item_order_preserves_group_priority_when_sorting_metadata(self):
        self.widget._bucket = "bucket"
        self.widget._on_prefix_loaded(
            (
                [
                    {"Name": "folder-a", "Prefix": "folder-a/"},
                    {"Name": "folder-b", "Prefix": "folder-b/"},
                ],
                [
                    {
                        "Name": "large",
                        "Key": "large",
                        "Size": 1024,
                        "StorageClass": "STANDARD",
                        "LastModified": datetime(2026, 2, 1, tzinfo=UTC),
                    },
                    {
                        "Name": "small",
                        "Key": "small",
                        "Size": 10,
                        "StorageClass": "GLACIER",
                        "LastModified": datetime(2026, 1, 1, tzinfo=UTC),
                    },
                ],
            ),
            "bucket",
            "",
        )
        for item_order, expected_types in (
            ("folders_first", ["folder", "folder", "file", "file"]),
            ("files_first", ["file", "file", "folder", "folder"]),
        ):
            self.app.settings["s3"]["item_order"] = item_order
            self.widget.apply_settings()
            for column in (1, 2, 3):
                for direction, expected_files in (
                    (Qt.SortOrder.AscendingOrder, ["small", "large"]),
                    (Qt.SortOrder.DescendingOrder, ["large", "small"]),
                ):
                    with self.subTest(item_order=item_order, column=column, direction=direction):
                        self.widget._tree.sortItems(column, direction)
                        rows = [
                            self.widget._tree.topLevelItem(row).data(0, Qt.ItemDataRole.UserRole)
                            for row in range(self.widget._tree.topLevelItemCount())
                        ]
                        self.assertEqual([row["type"] for row in rows], expected_types)
                        self.assertEqual(
                            [row["name"] for row in rows if row["type"] == "file"],
                            expected_files,
                        )

    def test_applying_item_order_preserves_listing_selection_filter_and_sort(self):
        self.widget._bucket = "bucket"
        self.widget._prefix = "folder/"
        self.widget._on_prefix_loaded(
            (
                [
                    {"Name": "z-folder", "Prefix": "folder/z-folder/"},
                ],
                [
                    {"Name": "a-file", "Key": "folder/a-file", "Size": 10},
                ],
            ),
            "bucket",
            "folder/",
        )
        self.widget._tree.sortByColumn(1, Qt.SortOrder.DescendingOrder)
        selected = self.widget._tree.topLevelItem(0)
        self.assertEqual(selected.data(0, Qt.ItemDataRole.UserRole)["type"], "file")
        self.widget._tree.setCurrentItem(selected)
        self.widget.search_field.setText("a-file")
        self.widget.reload = Mock()
        self.app.settings["s3"]["item_order"] = "folders_first"

        self.widget.apply_settings()

        self.assertEqual(
            [
                self.widget._tree.topLevelItem(row).data(0, Qt.ItemDataRole.UserRole)["name"]
                for row in range(self.widget._tree.topLevelItemCount())
            ],
            ["z-folder", "a-file"],
        )
        self.assertEqual(self.widget._tree.selectedItems(), [selected])
        self.assertEqual(self.widget.search_field.text(), "a-file")
        self.assertTrue(self.widget._tree.topLevelItem(0).isHidden())
        self.assertEqual((self.widget._bucket, self.widget._prefix), ("bucket", "folder/"))
        self.assertEqual(self.widget._tree.sortColumn(), 1)
        self.assertEqual(self.widget._tree.header().sortIndicatorOrder(), Qt.SortOrder.DescendingOrder)
        self.widget.reload.assert_not_called()
        self.app._start_worker.assert_not_called()

    def test_keyboard_delete_back_and_copy_route_to_handlers(self):
        for key, modifiers, name in (
            (Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier, "_delete_handler"),
            (Qt.Key.Key_Backspace, Qt.KeyboardModifier.NoModifier, "_backspace_handler"),
            (Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier, "_copy_handler"),
        ):
            handler = Mock()
            setattr(self.widget._tree, name, handler)
            QTest.keyClick(self.widget._tree, key, modifiers)
            handler.assert_called_once()

    def test_ctrl_c_copies_selected_bucket_urls(self):
        self.widget._on_buckets_loaded([{"Name": "alpha"}, {"Name": "beta"}])
        clipboard = self.qt_app.clipboard()
        self.addCleanup(clipboard.clear)
        clipboard.setText("unchanged")
        for rows, expected in (
            ((), "unchanged"),
            ((0,), "s3://alpha"),
            ((0, 1), "s3://alpha\ns3://beta"),
        ):
            with self.subTest(rows=rows):
                self.widget._tree.clearSelection()
                for row in rows:
                    self.widget._tree.topLevelItem(row).setSelected(True)
                QTest.keyClick(
                    self.widget._tree,
                    Qt.Key.Key_C,
                    Qt.KeyboardModifier.ControlModifier,
                )
                self.assertEqual(clipboard.text(), expected)

    def test_ctrl_c_preserves_literal_folder_and_file_urls(self):
        self.widget._bucket = "bucket"
        self.widget._prefix = "folder/"
        self.widget._on_prefix_loaded(
            (
                [
                    {"Name": "sub/", "Prefix": "folder/sub// %2F?x#y/"},
                ],
                [
                    {"Name": "report", "Key": "folder/report %2F?x#y"},
                ],
            ),
            "bucket",
            "folder/",
        )
        clipboard = self.qt_app.clipboard()
        self.addCleanup(clipboard.clear)
        for row in range(self.widget._tree.topLevelItemCount()):
            self.widget._tree.topLevelItem(row).setSelected(True)
        QTest.keyClick(
            self.widget._tree,
            Qt.Key.Key_C,
            Qt.KeyboardModifier.ControlModifier,
        )
        self.assertEqual(
            clipboard.text(),
            "s3://bucket/folder/report %2F?x#y\ns3://bucket/folder/sub// %2F?x#y/",
        )

    def test_bucket_context_menu_copies_bucket_url(self):
        self.app.settings["window"] = {"menu_appearance": "text_only"}
        self.widget._on_buckets_loaded([{"Name": "alpha"}])
        self.widget._tree.topLevelItem(0).setSelected(True)
        clipboard = self.qt_app.clipboard()
        self.addCleanup(clipboard.clear)
        clipboard.setText("unchanged")
        with patch.object(s3_explorer.QMenu, "exec"):
            self.widget._show_tree_context_menu(QPoint())
        menu = self.widget._tree.findChild(s3_explorer.QMenu)
        self.assertIsNotNone(menu)
        actions = {action.text(): action for action in menu.actions() if not action.isSeparator()}
        self.assertEqual(list(actions), [strings.SYNC, strings.COPY_S3_URL, strings.INFO])
        actions[strings.COPY_S3_URL].trigger()
        self.assertEqual(clipboard.text(), "s3://alpha")

    def test_stale_drag_cleanup_only_removes_owned_directories(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            owned = root / "aws-connect-s3-owned"
            other = root / "other"
            owned.mkdir()
            other.mkdir()
            (root / "aws-connect-s3-file").write_text("keep")
            with patch.object(s3_explorer.tempfile, "gettempdir", return_value=temporary):
                s3_explorer._cleanup_stale_drag_temp_dirs()
            self.assertFalse(owned.exists())
            self.assertTrue(other.exists())
            self.assertTrue((root / "aws-connect-s3-file").exists())

    def test_summary_and_size_formatting(self):
        self.assertEqual(s3_explorer.human_size(None), "")
        self.assertEqual(s3_explorer.human_size(1024**3), "1.0 GB")
        self.assertIn("Cancelled", self.widget._summary_text({"cancelled": True, "files": 2}))
        self.assertIn("3 unchanged", self.widget._summary_text({"files": 2, "skipped": 3}))
