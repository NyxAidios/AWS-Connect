import json
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from botocore.exceptions import ClientError
from PyQt6.QtCore import QCoreApplication, QEvent, QEventLoop, QPointF, QSignalBlocker, Qt, QTimer
from PyQt6.QtGui import QDropEvent, QKeyEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QTabWidget,
    QTextEdit,
    QToolButton,
    QTreeWidget,
)

from aws_connect import app as app_module
from aws_connect.app import AWSConnectAppQt
from aws_connect.aws.bookmark_resolution import BookmarkListings, BookmarkNotFound, resolve_bookmark
from aws_connect.bookmarks import Bookmark, bookmark_for_row, bookmark_for_search, read_bookmarks
from aws_connect.constants import emojis, strings
from aws_connect.qt import s3_explorer
from aws_connect.terminal_commands import TerminalConnection
from qt_test_helpers import FakeWorker, QtTestCase

ACTIVE = ("active", "us-east-1")
SAVED = ("saved", "eu-west-1")
ROLE = Qt.ItemDataRole.UserRole
ACCOUNT_ID = "123456789012"
ECS = f"arn:aws:ecs:{SAVED[1]}:{ACCOUNT_ID}"
EKS = f"arn:aws:eks:{SAVED[1]}:{ACCOUNT_ID}"


def ec2_item(instance_id, state="running", name="Shared name"):
    return {"base": {"Instance ID": instance_id, "State": state, "Name": name, "_account_id": ACCOUNT_ID}, "tags": {}}


def drill_item(resource, name, **base):
    return {"base": {f"{resource} Resources": name, **base}, "tags": {}}


class BookmarkIdentityTests(unittest.TestCase):
    def test_real_row_kinds_and_stable_ancestry(self):
        ecs_cluster = drill_item("ECS", "cluster", ARN=f"{ECS}:cluster/cluster")
        service = drill_item("ECS", "service", ARN=f"{ECS}:service/cluster/service")
        task = drill_item("ECS", "task", ARN=f"{ECS}:task/cluster/id")
        eks_cluster = drill_item("EKS", "cluster", ARN=f"{EKS}:cluster/cluster")
        namespace = drill_item("EKS", "ns")
        deployment = drill_item("EKS", "deployment")
        pod = drill_item("EKS", "pod", _pod_uid="uid")
        rows = (
            ("ec2", "instance", ec2_item("i-target"), (), ("i-target",), False),
            ("rds", "instance", {"base": {"DB identifier": "db", "_resource_id": "db-ID"}}, (), ("db-ID",), False),
            ("ecs", "cluster", ecs_cluster, (), (f"{ECS}:cluster/cluster",), False),
            ("ecs", "service", service, (ecs_cluster,), (f"{ECS}:service/cluster/service",), False),
            ("ecs", "task", task, (ecs_cluster, service), (f"{ECS}:task/cluster/id",), True),
            (
                "ecs",
                "container",
                drill_item("ECS", "app"),
                (ecs_cluster, service, task),
                (f"{ECS}:task/cluster/id", "app"),
                True,
            ),
            ("eks", "cluster", eks_cluster, (), (f"{EKS}:cluster/cluster",), False),
            ("eks", "namespace", namespace, (eks_cluster,), ("ns",), False),
            ("eks", "deployment", deployment, (eks_cluster, namespace), ("ns", "deployment"), False),
            ("eks", "pod", pod, (eks_cluster, namespace, deployment), ("deployment", "pod", "uid"), True),
            (
                "eks",
                "container",
                drill_item("EKS", "app"),
                (eks_cluster, namespace, deployment, pod),
                ("pod", "uid", "app"),
                True,
            ),
            ("s3", "bucket", {"type": "bucket", "name": "bucket"}, (), ("bucket",), False),
            ("s3", "folder", {"type": "folder", "prefix": "a//"}, (), ("bucket", "a//"), False),
            ("s3", "file", {"type": "file", "key": "a//x%2F#? "}, (), ("bucket", "a//x%2F#? "), False),
        )
        for resource, kind, data, parents, suffix, ephemeral in rows:
            with self.subTest(resource=resource, kind=kind):
                entry = bookmark_for_row(resource, kind, SAVED, data, parents=parents, bucket="bucket")
                self.assertIsNotNone(entry)
                self.assertEqual(entry.path[-len(suffix) :], suffix)
                self.assertEqual(entry.ephemeral, ephemeral)
                self.assertEqual(Bookmark.from_record(entry.record()), entry)
        group = drill_item("EKS", "<standalone pods>", _standalone=True)
        self.assertIsNone(bookmark_for_row("eks", "deployment", SAVED, group, parents=(eks_cluster, namespace)))
        self.assertIsNone(
            bookmark_for_row("eks", "pod", SAVED, drill_item("EKS", "pod"), parents=(eks_cluster, namespace, group))
        )

    def test_duplicate_names_and_bad_records_do_not_change_saved_order(self):
        target = bookmark_for_row("ec2", "instance", SAVED, ec2_item("i-first"))
        duplicate = bookmark_for_row("ec2", "instance", SAVED, ec2_item("i-first", name="New name"))
        other_account = bookmark_for_row("ec2", "instance", ACTIVE, ec2_item("i-first"))
        with self.assertLogs("aws_connect.bookmarks", "WARNING"):
            loaded = read_bookmarks([target.record(), {"path": 1}, duplicate.record(), other_account.record()])
        self.assertEqual(loaded, [target, other_account])

    def test_search_records_keep_literal_text_and_reject_blank_filters(self):
        query = "arn:aws:ecs:eu-west-1:123456789012:service/Main/Api "
        search = bookmark_for_search("ec2", SAVED, query, "API filter")
        instance = bookmark_for_row("ec2", "instance", SAVED, ec2_item("i-first"))
        with self.assertLogs("aws_connect.bookmarks", "WARNING"):
            loaded = read_bookmarks([instance.record(), dict(search.record(), path=[" \t"]), search.record()])
        self.assertEqual(loaded, [instance, search])
        self.assertEqual(loaded[1].tooltip.splitlines()[-1], query)
        self.assertFalse(loaded[1].connectable)

    def test_s3_searches_with_the_same_filter_keep_distinct_breadcrumbs(self):
        entries = [
            bookmark_for_search("s3", SAVED, "api", "API", s3_address=address)
            for address in (None, "s3://", "s3://bucket/", "s3://bucket/with\nliteral%2F/")
        ]
        bad = dict(entries[0].record(), path=["api", "https://bucket/"])
        with self.assertLogs("aws_connect.bookmarks", "WARNING"):
            loaded = read_bookmarks([entry.record() for entry in entries] + [bad])
        self.assertEqual(loaded, entries)

    def test_replaced_pod_is_not_resolved_by_name(self):
        cluster = drill_item("EKS", "cluster", ARN=f"{EKS}:cluster/cluster")
        route = {"Context": cluster["base"]["ARN"], "Kubeconfig": "generated.kubeconfig"}
        ns = drill_item("EKS", "ns", _cache_key="ns", **route)
        group = drill_item("EKS", "deployment", _cache_key="dep", Namespace="ns", **route)
        pod = drill_item("EKS", "same-name", _cache_key="pod", _pod_uid="old-uid", **route)
        replacement = drill_item("EKS", "same-name", _cache_key="pod", _pod_uid="new-uid", **route)
        entry = bookmark_for_row("eks", "container", SAVED, drill_item("EKS", "app"), parents=(cluster, ns, group, pod))
        app = Mock()
        app._fetch_eks_clusters_data.return_value = [cluster]
        app.populate_eks_namespaces.return_value = [ns]
        app.populate_eks_deployments.return_value = [group]
        app.populate_eks_pods.return_value = [replacement]
        with self.assertRaises(BookmarkNotFound):
            resolve_bookmark(app, entry, BookmarkListings(), verify_account=True)
        app._eks_container_items.assert_not_called()


class BookmarksTests(QtTestCase):
    def setUp(self):
        with (
            patch.object(AWSConnectAppQt, "new_aws_session"),
            patch.object(AWSConnectAppQt, "_initialize_after_show", lambda _: None),
            patch.object(AWSConnectAppQt, "_configure_logging"),
            patch.object(s3_explorer, "_cleanup_stale_drag_temp_dirs"),
        ):
            self.app = AWSConnectAppQt()
        self.addCleanup(self.dispose_window)
        self.app.refresh_views = Mock()
        self.app._ensure_authenticated = Mock()
        self.app.run_command_in_new_terminal = Mock()
        self.app._wrap_interactive_terminal_command = lambda command: command
        self.app._ensure_aws_cli_path = Mock(return_value="fake-aws.exe")
        self.app._show_non_modal_message = Mock()
        self.app._fetch_ec2_items = Mock(return_value=[ec2_item("i-target")])
        self.app._fetch_region_groups = Mock(return_value=[("Test", [(SAVED[1], "Saved region", "")])])
        self.widget = self.app.bookmarks_widget
        self.tree = self.widget.tree
        FakeWorker.instances = []
        self.enterContext(patch.object(app_module, "WorkerThread", FakeWorker))
        with QSignalBlocker(self.app.account_combo), QSignalBlocker(self.app.region_combo):
            self.app.account_combo.addItem("Active account", ACTIVE[0])
            self.app.account_combo.addItem("Saved account", SAVED[0])
            self.app.region_combo.addItem("Active region", ACTIVE[1])
        self.app._initializing = False
        self.app.tab_widget.setCurrentWidget(self.widget)

    def dispose_window(self):
        self.app._is_shutting_down = True
        self.app.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        for worker in FakeWorker.instances:
            worker.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        FakeWorker.instances = []

    def set_entries(self, *entries):
        self.widget.change(list(entries))
        self.assertEqual(self.widget.entries, list(entries))

    def select(self, index=0):
        item = self.tree.topLevelItem(index)
        self.tree.setCurrentItem(item)
        return item

    def show_bookmarks(self):
        self.app.show()
        self.app.activateWindow()
        self.app._try_unlock_toolbar()
        self.qt_app.processEvents()

    def selected_bookmarks(self):
        return [item.data(0, ROLE) for item in self.tree.selectedItems()]

    def begin_multi_remove(self):
        QTest.mouseClick(self.widget.remove_button, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ControlModifier)
        QTest.keyRelease(self.widget.remove_button, Qt.Key.Key_Control)
        self.assertTrue(self.widget.removal.active)

    def begin_inline_rename(self):
        self.tree.setFocus()
        QTest.keyClick(self.tree, Qt.Key.Key_F2)
        editors = [editor for editor in self.tree.findChildren(QLineEdit) if editor.isVisible()]
        self.assertEqual(len(editors), 1)
        return editors[0]

    def wait_for(self, condition):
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
        deadline.start(2000)
        try:
            loop.exec()
        finally:
            poll.stop()
            deadline.stop()
        self.assertTrue(condition(), "Timed out waiting for bookmark edit completion.")

    def test_entering_bookmarks_keeps_selection_or_selects_first_visible_row(self):
        zeta = bookmark_for_search("ec2", ACTIVE, "zeta", "API Zeta")
        hidden = bookmark_for_search("rds", ACTIVE, "database", "Database")
        alpha = bookmark_for_search("ec2", ACTIVE, "alpha", "API Alpha")
        self.set_entries(zeta, hidden, alpha)
        self.show_bookmarks()
        self.widget.search.setText("api")

        for order, expected in (
            (Qt.SortOrder.AscendingOrder, alpha),
            (Qt.SortOrder.DescendingOrder, zeta),
        ):
            with self.subTest(order=order):
                self.tree.sortItems(1, order)
                previous = zeta if expected == alpha else alpha
                self.tree.restore_visible_selection(previous)
                self.app.tab_widget.setCurrentWidget(self.app.ec2_widget)
                self.app.tab_widget.setCurrentWidget(self.widget)
                self.assertEqual(self.selected_bookmarks(), [previous])

                self.tree.clearSelection()
                self.app.tab_widget.setCurrentWidget(self.app.ec2_widget)
                self.app.tab_widget.setCurrentWidget(self.widget)
                self.assertEqual(self.selected_bookmarks(), [expected])
                self.assertTrue(self.widget.remove_button.isEnabled())
                self.assertEqual(self.widget.search.text(), "api")
                self.assertEqual(self.tree.sortColumn(), 1)
                self.assertEqual(self.tree.header().sortIndicatorOrder(), order)
                self.begin_multi_remove()
                self.widget.removal.cancel_button.click()

        self.widget.search.setText("no matching bookmark")
        self.app.tab_widget.setCurrentWidget(self.app.ec2_widget)
        self.app.tab_widget.setCurrentWidget(self.widget)
        self.assertEqual(self.selected_bookmarks(), [])
        self.assertFalse(self.widget.remove_button.isEnabled())
        self.app._fetch_ec2_items.assert_not_called()
        self.app.run_command_in_new_terminal.assert_not_called()

    def test_restoring_bookmarks_as_startup_tab_selects_first_bookmark(self):
        entry = bookmark_for_search("ec2", ACTIVE, "api", "API instances")
        self.set_entries(entry)
        with (
            patch.object(AWSConnectAppQt, "new_aws_session"),
            patch.object(AWSConnectAppQt, "_initialize_after_show", lambda _: None),
            patch.object(AWSConnectAppQt, "_configure_logging"),
            patch.object(s3_explorer, "_cleanup_stale_drag_temp_dirs"),
        ):
            window = AWSConnectAppQt()
        self.addCleanup(window.deleteLater)
        self.assertIs(window.tab_widget.currentWidget(), window.bookmarks_widget)
        self.assertEqual(window.bookmarks_widget.selected(), entry)
        self.assertTrue(window.bookmarks_widget.remove_button.isEnabled())

    def test_edit_button_and_context_action_follow_selection_and_precede_remove(self):
        entry = bookmark_for_search("ec2", SAVED, "api", "API instances")
        self.set_entries(entry)
        self.assertFalse(self.widget.edit_button.isEnabled())
        self.select()
        self.assertTrue(self.widget.edit_button.isEnabled())
        row = self.widget.layout().itemAt(self.widget.layout().count() - 1).layout()
        self.assertEqual(row.indexOf(self.widget.edit_button) + 1, row.indexOf(self.widget.remove_button))
        self.assertEqual(row.indexOf(self.widget.remove_button) + 1, row.indexOf(self.widget.removal.cancel_button))
        for appearance in ("text_only", "symbol_and_text"):
            with self.subTest(appearance=appearance):
                self.app.settings["window"]["menu_appearance"] = appearance
                menu = self.app._build_bookmarked_menu(entry, self.tree)
                actions = [action for action in menu.actions() if not action.isSeparator()]
                prefix = f"{emojis.EDIT} " if appearance == "symbol_and_text" else ""
                self.assertEqual(actions[-2].text(), prefix + strings.EDIT)
                actions[-2].trigger()
                dialog = next(dialog for dialog in self.widget.findChildren(QDialog) if dialog.isVisible())
                self.assertFalse(dialog.isModal())
                dialog.reject()
                menu.deleteLater()
        self.tree.clearSelection()
        self.assertFalse(self.widget.edit_button.isEnabled())
        self.assertFalse(FakeWorker.instances)

    def test_edit_dialog_shows_full_details_and_changes_only_the_captured_bookmark_name(self):
        cases = (
            (
                Bookmark(
                    "ecs", "service", *SAVED, (f"{ECS}:cluster/main", f"{ECS}:service/main/api"), "<API>", ACCOUNT_ID
                ),
                "ECS Service",
                f"{ECS}:cluster/main → {ECS}:service/main/api",
            ),
            (
                Bookmark("s3", "file", *SAVED, ("bucket", "a//literal%2F#? /file"), "Object", ACCOUNT_ID),
                "S3 Object",
                "s3://bucket/a//literal%2F#? /file",
            ),
            (
                bookmark_for_search(
                    "s3", SAVED, "  Prod/API#1  ", "API filter", account_id=ACCOUNT_ID, s3_address="s3://bucket/a//"
                ),
                "S3 Search",
                "s3://bucket/a//\n  Prod/API#1  ",
            ),
            (bookmark_for_search("ec2", SAVED, "  api  ", "API filter"), "EC2 Search", "  api  "),
        )
        other = bookmark_for_search("ec2", ACTIVE, "other", "Other")
        self.app.show()
        self.app.activateWindow()
        self.qt_app.processEvents()
        for entry, type_label, target in cases:
            with self.subTest(resource=entry.resource, kind=entry.kind):
                self.set_entries(entry, other)
                self.select()
                self.widget.edit_button.click()
                dialog = next(dialog for dialog in self.widget.findChildren(QDialog) if dialog.isVisible())
                field = dialog.findChild(QLineEdit)
                self.assertEqual(field.text(), entry.name)
                self.assertEqual(field.selectedText(), entry.name)
                fields = dialog.findChildren(QLineEdit)
                details = [field for field in fields if field.isReadOnly()]
                self.assertEqual(len(details), 4)
                self.assertEqual([field for field in fields if not field.isReadOnly()], [field])
                account = f"{entry.profile} ({entry.account_id})" if entry.account_id else entry.profile
                self.assertEqual(
                    [(field.accessibleName(), field.text()) for field in details],
                    [
                        (strings.TYPE, type_label),
                        (strings.ACCOUNT, account),
                        (strings.REGION, entry.region),
                        (strings.TARGET, target),
                    ],
                )
                self.assertEqual(
                    [label.text() for label in dialog.findChildren(QLabel)],
                    [
                        f"{label}:"
                        for label in (strings.NAME, strings.TYPE, strings.ACCOUNT, strings.REGION, strings.TARGET)
                    ],
                )
                self.assertEqual(details[-1].toolTip(), target)
                self.assertFalse(dialog.findChildren(QPlainTextEdit))
                self.select(1)
                renamed = replace(entry, name=" Renamed <API> ")
                field.setText(renamed.name)
                dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Save).click()
                self.assertFalse(dialog.isVisible())
                self.assertEqual(self.widget.entries, [renamed, other])
                self.assertEqual(self.widget.selected(), other)
                self.assertEqual(self.tree.topLevelItem(0).toolTip(1), renamed.tooltip)
                stored = json.loads(Path(app_module.settings_file).read_text(encoding="utf-8"))
                self.assertEqual(read_bookmarks(stored["bookmarks"]["items"]), [renamed, other])
                self.assertEqual(self.app.get_profile_region(), ACTIVE)
                self.assertEqual(self.app._current_tab_key(), "bookmarks")
        self.assertFalse(FakeWorker.instances)

    def test_edit_dialog_rejects_blank_names_and_cancel_preserves_the_saved_bookmark(self):
        entry = bookmark_for_search("ec2", SAVED, "api", "API instances")
        self.set_entries(entry)
        self.select()
        original = Path(app_module.settings_file).read_text(encoding="utf-8")
        self.widget.edit_button.click()
        dialog = next(dialog for dialog in self.widget.findChildren(QDialog) if dialog.isVisible())
        field = dialog.findChild(QLineEdit)
        save = dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Save)
        for invalid in ("", " \t ", "invalid\0name"):
            field.setText(invalid)
            self.assertFalse(save.isEnabled())
            self.assertTrue(field.toolTip())
        field.setText("Valid replacement")
        self.assertTrue(save.isEnabled())
        dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Cancel).click()
        self.assertEqual(self.widget.entries, [entry])
        self.assertEqual(Path(app_module.settings_file).read_text(encoding="utf-8"), original)

    def test_f2_edits_only_the_name_without_the_resource_symbol_and_persists_on_enter(self):
        entry = Bookmark("s3", "file", *SAVED, ("bucket", "a//literal%2F#? "), "Old name", ACCOUNT_ID)
        other = bookmark_for_search("ec2", ACTIVE, "api", "Other")
        self.set_entries(entry, other)
        self.app.show()
        self.app.activateWindow()
        self.qt_app.processEvents()
        self.tree.setCurrentItem(self.tree.topLevelItem(0), 4)
        editor = self.begin_inline_rename()
        self.assertEqual(self.tree.currentColumn(), 1)
        self.assertEqual(editor.text(), entry.name)
        self.assertEqual(editor.selectedText(), entry.name)
        renamed = replace(entry, name="New <name> & literal%")
        editor.setText(renamed.name)
        QTest.keyClick(editor, Qt.Key.Key_Return)
        self.wait_for(lambda: self.widget.entries == [renamed, other])
        self.assertEqual(self.widget.entries, [renamed, other])
        self.assertEqual(self.widget.selected(), renamed)
        self.assertEqual(self.tree.topLevelItem(0).text(1), f"{emojis.S3} {renamed.name}")
        stored = json.loads(Path(app_module.settings_file).read_text(encoding="utf-8"))
        self.assertEqual(read_bookmarks(stored["bookmarks"]["items"]), [renamed, other])
        self.assertEqual(self.app._current_tab_key(), "bookmarks")
        self.assertFalse(FakeWorker.instances)

    def test_pending_inline_rename_is_disconnected_when_the_widget_is_deleted(self):
        entry = bookmark_for_search("ec2", SAVED, "api", "API instances")
        self.set_entries(entry)
        self.select()
        with patch.object(self.app, "_save_bookmarks") as save:
            self.tree.rename_requested.emit(entry, "Pending rename")
            with QSignalBlocker(self.app.tab_widget):
                self.widget.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            self.qt_app.processEvents()
            save.assert_not_called()

    def test_f2_cancel_preserves_filter_and_delete_edits_text_without_removing_the_bookmark(self):
        entry = bookmark_for_search("ec2", SAVED, "api", "API instances")
        self.set_entries(entry)
        self.app.show()
        self.app.activateWindow()
        self.qt_app.processEvents()
        self.widget.search.setText("api")
        self.select()
        editor = self.begin_inline_rename()
        with patch.object(QMessageBox, "exec") as confirm:
            QTest.keyClick(editor, Qt.Key.Key_Delete)
            self.assertEqual(editor.text(), "")
            QTest.keyClick(editor, Qt.Key.Key_Return)
            self.assertTrue(editor.isVisible())
            QTest.keyClick(editor, Qt.Key.Key_Escape)
            confirm.assert_not_called()
        self.qt_app.processEvents()
        self.assertEqual(self.widget.search.text(), "api")
        self.assertEqual(self.widget.entries, [entry])
        self.assertEqual(self.tree.topLevelItem(0).text(1), f"{emojis.EC2} {entry.name}")
        self.tree.clearSelection()
        QTest.keyClick(self.tree, Qt.Key.Key_F2)
        self.widget.search.setFocus()
        QTest.keyClick(self.widget.search, Qt.Key.Key_F2)
        self.assertFalse(any(editor.isVisible() for editor in self.tree.findChildren(QLineEdit)))

    def test_rename_save_failure_preserves_the_table_settings_and_dialog(self):
        entry = bookmark_for_search("ec2", SAVED, "api", "API instances")
        self.set_entries(entry)
        self.app.show()
        self.app.activateWindow()
        self.qt_app.processEvents()
        original = Path(app_module.settings_file).read_text(encoding="utf-8")
        for inline in (False, True):
            with self.subTest(inline=inline):
                self.select()
                if inline:
                    editor = self.begin_inline_rename()
                else:
                    self.widget.edit_button.click()
                    dialog = next(dialog for dialog in self.widget.findChildren(QDialog) if dialog.isVisible())
                    editor = dialog.findChild(QLineEdit)
                editor.setText("Unsaved replacement")
                with patch("aws_connect.settings_store.os.replace", side_effect=PermissionError("read-only")):
                    if inline:
                        QTest.keyClick(editor, Qt.Key.Key_Return)
                    else:
                        dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Save).click()
                    self.wait_for(lambda: self.app._show_non_modal_message.called)
                self.assertEqual(self.widget.entries, [entry])
                self.assertEqual(self.widget.selected(), entry)
                self.assertEqual(self.tree.topLevelItem(0).text(1), f"{emojis.EC2} {entry.name}")
                self.assertEqual(read_bookmarks(self.app.settings["bookmarks"]["items"]), [entry])
                self.assertEqual(Path(app_module.settings_file).read_text(encoding="utf-8"), original)
                self.app._show_non_modal_message.assert_called_once()
                self.app._show_non_modal_message.reset_mock()
                if not inline:
                    self.assertTrue(dialog.isVisible())
                    dialog.reject()

    def test_type_column_distinguishes_resource_kinds_and_filters_by_them(self):
        cases = (
            ("ec2", "instance", ("i-01",), "EC2 Instance"),
            ("rds", "instance", ("db-ID",), "RDS Instance"),
            ("ecs", "cluster", (f"{ECS}:cluster/main",), "ECS Cluster"),
            ("ecs", "service", (f"{ECS}:cluster/main", f"{ECS}:service/main/api"), "ECS Service"),
            ("eks", "deployment", (f"{EKS}:cluster/main", "ns", "api"), "EKS Deployment"),
            ("s3", "bucket", ("bucket",), "S3 Bucket"),
            ("s3", "folder", ("bucket", "api/"), "S3 Prefix"),
            ("s3", "file", ("bucket", "api"), "S3 Object"),
        )
        self.set_entries(*(Bookmark(resource, kind, *SAVED, path, "Same name") for resource, kind, path, _ in cases))
        rows = [self.tree.topLevelItem(index) for index in range(len(cases))]
        self.assertEqual([row.text(2) for row in rows], [label for *_, label in cases])

        self.widget.search.setText("s3 PREFIX")
        self.assertEqual([row.text(2) for row in rows if not row.isHidden()], ["S3 Prefix"])

    def test_bookmark_count_tracks_filter_and_entry_changes(self):
        label = self.widget.count_label
        self.assertEqual(label.text(), "0 bookmarks")
        api = bookmark_for_search("ec2", ACTIVE, "api", "API servers")
        database = bookmark_for_search("rds", ACTIVE, "database", "Database")
        self.set_entries(api, database)
        self.assertEqual(label.text(), "2 bookmarks")

        self.widget.search.setText("api")
        self.assertEqual(label.text(), "1 bookmark")
        self.set_entries(database)
        self.assertEqual(label.text(), "0 bookmarks")
        self.widget.search.clear()
        self.assertEqual(label.text(), "1 bookmark")

    def test_ec2_and_rds_search_label_counts_instances(self):
        cases = (
            ("ec2", [ec2_item("i-alpha"), ec2_item("i-beta")]),
            ("rds", [{"base": {"DB identifier": name}, "tags": {}} for name in ("db-alpha", "db-beta")]),
        )
        for resource, items in cases:
            with self.subTest(resource=resource):
                label = getattr(self.app, f"{resource}_count_label")
                field = getattr(self.app, f"{resource}_search_entry")
                self.assertEqual(label.text(), "0 instances")
                setattr(self.app, f"{resource}_all_items", items)
                getattr(self.app, f"on_{resource}_search")()
                self.assertEqual(label.text(), "2 instances")

                field.setText("alpha")
                self.assertEqual(label.text(), "1 instance")
                field.setText("no match")
                self.assertEqual(label.text(), "0 instances")
                field.clear()
                self.assertEqual(label.text(), "2 instances")

    def test_search_buttons_offer_to_save_only_active_filters_and_use_the_prompted_name(self):
        query = "  Prod/API#1  "
        resources = ("ec2", "ecs", "rds", "eks", "s3")
        for index, resource in enumerate(resources):
            with self.subTest(resource=resource):
                if resource == "s3":
                    field = self.app.s3_widget.search_field
                    search_row = self.app.s3_widget.layout().itemAt(1).layout()
                else:
                    field = getattr(self.app, f"{resource}_search_entry")
                    search_row = getattr(self.app, f"{resource}_widget").layout().itemAt(0).layout()
                self.assertIs(search_row.itemAt(0).widget(), field)
                button = search_row.itemAt(1).widget()
                self.assertIsInstance(button, QToolButton)
                self.assertEqual(button.accessibleName(), strings.BOOKMARK_SAVE_SEARCH)
                self.assertEqual(button.text(), f"{emojis.BOOKMARK} {strings.BOOKMARK}")
                self.assertEqual(button.toolTip(), "Save the current search filter as a bookmark.")
                self.assertFalse(button.isEnabled())
                field.setText("  ")
                self.assertFalse(button.isEnabled())
                field.setText(query)
                self.assertTrue(button.isEnabled())
                name = "Dashboard" if index else ""
                with patch.object(
                    app_module.QInputDialog, "getText", side_effect=[(name, False), (name, True)]
                ) as prompt:
                    button.click()
                    self.assertEqual(len(self.widget.entries), index)
                    button.click()
                    self.assertEqual(prompt.call_args.kwargs["text"], query)
                expected_path = (query, "s3://") if resource == "s3" else (query,)
                self.assertEqual(
                    self.widget.entries[-1],
                    Bookmark(resource, "search", *ACTIVE, expected_path, name or query.strip()),
                )
                if resource == "ec2":
                    with patch.object(app_module.QInputDialog, "getText", return_value=("Duplicate", True)):
                        button.click()
                    self.assertEqual(len(self.widget.entries), 1)
                    self.app._show_non_modal_message.assert_called_once_with(
                        strings.BOOKMARKS, strings.BOOKMARK_SEARCH_EXISTS
                    )
                field.clear()
                self.assertFalse(button.isEnabled())
        stored = json.loads(Path(app_module.settings_file).read_text(encoding="utf-8"))
        self.assertEqual(read_bookmarks(stored["bookmarks"]["items"]), self.widget.entries)
        self.assertEqual(
            [self.tree.topLevelItem(index).text(2) for index in range(len(resources))],
            [f"{resource.upper()} Search" for resource in resources],
        )
        self.assertFalse(FakeWorker.instances)

    def test_saved_search_changes_context_and_filters_the_normal_resource_load(self):
        entry = bookmark_for_search("ec2", SAVED, "  Api  ", "API servers")
        self.set_entries(entry)
        self.app.settings["bookmarks"]["connect_on_double_click"] = True
        self.app._region_cache[SAVED[0]] = [("Europe", [(SAVED[1], "Ireland", "")])]
        self.app._cache_resource_items("ecs", *SAVED, [])
        self.app._cache_resource_items("rds", *SAVED, [])
        self.app._is_eks_effectively_enabled = Mock(return_value=False)
        self.app.change_aws_session = Mock()
        self.app._mark_profile_known = Mock()
        self.app._refresh_s3_session = Mock()
        self.app._resolve_bookmark = Mock()
        self.app.refresh_views.side_effect = lambda **kwargs: AWSConnectAppQt.refresh_views(self.app, **kwargs)
        self.app._fetch_ec2_items.return_value = [ec2_item("i-api", name="prod API"), ec2_item("i-db", name="db")]

        item = self.select()
        self.assertFalse(self.widget.connect_button.isEnabled())
        self.assertFalse(self.widget.info_button.isEnabled())
        actions = self.app._build_bookmarked_menu(entry, self.tree).actions()
        self.assertEqual(
            [action.text() for action in actions if not action.isSeparator()],
            [
                f"{emojis.GO_TO} {strings.GO_TO}",
                f"{emojis.EDIT} {strings.EDIT}",
                f"{emojis.DELETE} {strings.REMOVE_BOOKMARK_MENU}",
            ],
        )
        self.app.refresh_active_tab(force_single=True)
        self.assertFalse(FakeWorker.instances)
        self.tree.itemDoubleClicked.emit(item, 0)
        self.assertEqual(self.app.get_profile_region(), SAVED)
        self.assertEqual(self.app._current_tab_key(), "ec2")
        self.assertEqual(self.app.ec2_search_entry.text(), "  Api  ")
        self.assertEqual(len(FakeWorker.instances), 1)
        FakeWorker.instances[0].complete()
        self.app._fetch_ec2_items.assert_called_once_with(*SAVED)
        self.assertEqual(self.app.ec2_tree.topLevelItemCount(), 1)
        self.assertEqual(self.app.ec2_tree.topLevelItem(0).data(0, ROLE)["base"]["Instance ID"], "i-api")
        self.assertEqual(self.app.ec2_tree.selectedItems(), [])
        self.app._resolve_bookmark.assert_not_called()
        self.app.run_command_in_new_terminal.assert_not_called()
        self.app._show_non_modal_message.assert_not_called()

    def test_legacy_s3_search_reuses_the_current_listing_in_the_same_context(self):
        s3 = self.app.s3_widget
        client = Mock()
        client.list_prefix.return_value = ([], [{"Name": name, "Key": f"path/{name}"} for name in ("app", "other")])
        with patch.object(s3, "make_client", return_value=client):
            s3.set_session(*ACTIVE)
            s3.navigate_to("bucket", "path/")
        FakeWorker.instances[0].complete()
        self.set_entries(bookmark_for_search("s3", ACTIVE, "app", "Current apps"))
        self.select()
        self.widget.go_button.click()
        self.assertEqual(self.app._current_tab_key(), "s3")
        self.assertEqual(s3.search_field.text(), "app")
        self.assertEqual(s3._address_bar.address, "s3://bucket/path/")
        self.assertEqual(s3._count_label.text(), "1 item")
        self.assertEqual(len(FakeWorker.instances), 1)

    def test_saved_s3_bucket_list_search_returns_to_the_bucket_list(self):
        s3 = self.app.s3_widget
        client = Mock()
        client.list_buckets_in_region.return_value = [{"Name": "reports"}, {"Name": "logs"}]
        client.list_prefix.return_value = ([], [])
        with patch.object(s3, "make_client", return_value=client):
            s3.set_session(*ACTIVE)
            s3.navigate_to("reports", "folder/")
            FakeWorker.instances[-1].complete()
        self.set_entries(bookmark_for_search("s3", ACTIVE, "report", "Reports bucket", s3_address="s3://"))
        self.select()
        self.widget.go_button.click()
        self.assertEqual(s3._address_bar.address, "s3://")
        self.assertEqual(s3.search_field.text(), "report")
        FakeWorker.instances[-1].complete()
        client.list_buckets_in_region.assert_called_once_with(ACTIVE[1])
        self.assertEqual(s3._count_label.text(), "1 bucket")

    def test_saved_s3_search_loads_its_literal_breadcrumb_and_filter_in_the_saved_context(self):
        s3 = self.app.s3_widget
        prefix = "Projects//a %2F?# /"
        client = Mock()
        client.list_prefix.return_value = ([], [{"Name": name, "Key": prefix + name} for name in ("api", "other")])
        with patch.object(s3, "make_client", return_value=client) as make_client:
            s3.set_session(*ACTIVE)
            s3.navigate_to("reports", prefix)
            FakeWorker.instances[-1].complete()
            self.app.tab_widget.setCurrentWidget(s3)
            s3.search_field.setText("  Api  ")
            button = s3.layout().itemAt(1).layout().itemAt(1).widget()
            with patch.object(app_module.QInputDialog, "getText", return_value=("Reports", True)):
                button.click()
            stored = json.loads(Path(app_module.settings_file).read_text(encoding="utf-8"))["bookmarks"]["items"]
            [saved] = read_bookmarks(stored)
            self.assertEqual(saved.path, ("  Api  ", f"s3://reports/{prefix}"))
            self.assertIn(f"s3://reports/{prefix}", saved.tooltip)

            self.app.tab_widget.setCurrentWidget(self.widget)
            with QSignalBlocker(self.app.account_combo), QSignalBlocker(self.app.region_combo):
                self.app.account_combo.setCurrentIndex(1)
                self.app.region_combo.addItem("Other region", SAVED[1])
                self.app.region_combo.setCurrentIndex(1)
            s3.set_session(*SAVED)
            self.app._resource_cache["s3"].clear()  # Exercise a cold listing after restoring the saved record.
            self.app._region_cache[ACTIVE[0]] = [("Test", [(ACTIVE[1], "", "")])]
            self.app._cache_resource_items("ecs", *ACTIVE, [])
            self.app._cache_resource_items("rds", *ACTIVE, [])
            self.app.ec2_refresh_view = Mock()
            self.app._is_eks_effectively_enabled = Mock(return_value=False)
            self.app.change_aws_session = Mock()
            self.app._mark_profile_known = Mock()
            self.app.refresh_views.side_effect = lambda **kwargs: AWSConnectAppQt.refresh_views(self.app, **kwargs)
            self.app._ensure_authenticated.return_value = False
            self.set_entries(saved)
            self.select()
            client.reset_mock()
            make_client.reset_mock()
            worker_count = len(FakeWorker.instances)
            self.widget.go_button.click()
            self.assertEqual(self.app.get_profile_region(), ACTIVE)
            self.assertEqual(self.app._current_tab_key(), "s3")
            self.assertEqual(s3._address_bar.address, f"s3://reports/{prefix}")
            self.assertEqual(s3.search_field.text(), "  Api  ")
            self.assertEqual(len(FakeWorker.instances), worker_count)
            make_client.assert_not_called()
            self.app._ensure_authenticated.return_value = True
            self.app._ensure_authenticated.call_args.kwargs["on_verified"]()
            make_client.assert_called_once_with(*ACTIVE)
            self.assertEqual(len(FakeWorker.instances), worker_count + 1)
            FakeWorker.instances[-1].complete()
        client.list_prefix.assert_called_once_with("reports", prefix)
        client.list_buckets_in_region.assert_not_called()
        self.assertEqual(s3._count_label.text(), "1 item")
        self.assertEqual(s3._tree.selectedItems(), [])

    def test_s3_bookmark_does_not_save_the_previous_accounts_breadcrumb(self):
        s3 = self.app.s3_widget
        s3.set_session(*SAVED, defer_client=True)
        s3.set_listing_location("other-accounts-bucket", "folder/")
        s3.search_field.setText("api")
        button = s3.layout().itemAt(1).layout().itemAt(1).widget()
        with patch.object(app_module.QInputDialog, "getText") as prompt:
            button.click()
        prompt.assert_not_called()
        self.assertEqual(self.widget.entries, [])
        self.app._show_non_modal_message.assert_called_once_with(strings.BOOKMARKS, strings.BOOKMARK_SEARCH_S3_CONTEXT)

    def test_tooltip_shortens_arn_ancestors_but_preserves_literal_s3_keys(self):
        cluster = drill_item("ECS", "main", ARN=f"{ECS}:cluster/main")
        service = drill_item("ECS", "api", ARN=f"{ECS}:service/main/api")
        ecs = bookmark_for_row("ecs", "service", SAVED, service, parents=(cluster,))
        rds = bookmark_for_row(
            "rds",
            "instance",
            SAVED,
            {"base": {"DB identifier": "primary", "ARN": f"arn:aws:rds:{SAVED[1]}:{ACCOUNT_ID}:db:primary"}},
        )
        key = f"{ECS}:service/main/api"
        s3 = bookmark_for_row("s3", "file", SAVED, {"type": "file", "key": key}, bucket="bucket")
        self.set_entries(ecs, rds, s3)
        for index, (entry, expected) in enumerate(((ecs, "main → api"), (rds, "primary"), (s3, f"s3://bucket/{key}"))):
            with self.subTest(resource=entry.resource):
                item = self.tree.topLevelItem(index)
                self.assertEqual(item.toolTip(1).splitlines()[-1], expected)
                self.assertEqual(item.data(0, ROLE).path, entry.path)

    def test_position_column_fits_its_contents_after_layout_and_restore(self):
        self.app.show()
        self.set_entries(*(bookmark_for_row("ec2", "instance", SAVED, ec2_item(f"i-{index}")) for index in range(12)))
        self.qt_app.processEvents()
        header = self.tree.header()

        def assert_fitted():
            width = max(header.minimumSectionSize(), header.sectionSizeHint(0), self.tree.sizeHintForColumn(0))
            self.assertEqual(header.sectionSize(0), width)

        assert_fitted()
        compact_width = header.sectionSize(0)
        name_width = header.sectionSize(1)
        self.assertLess(compact_width, name_width)
        self.app.settings["resources"]["column_prefs"]["bookmarks"] = {
            "column_widths": {"#": name_width, "Name": name_width},
        }
        self.app._sync_resource_columns("bookmarks")
        self.qt_app.processEvents()
        assert_fitted()
        self.assertEqual(header.sectionSize(1), name_width)

        font = self.tree.font()
        font.setPixelSize(self.tree.fontMetrics().height() * 2)
        self.tree.setFont(font)
        header.setFont(font)
        self.qt_app.processEvents()
        assert_fitted()
        self.assertGreater(header.sectionSize(0), compact_width)

    def test_numeric_order_up_down_drop_and_failed_save(self):
        self.app.show()
        self.qt_app.processEvents()
        entries = [
            bookmark_for_row("ec2", "instance", SAVED, ec2_item(f"i-target{number}", name=f"Row {number:02}"))
            for number in range(1, 13)
        ]
        self.set_entries(*entries)
        self.assertEqual(
            [self.tree.topLevelItem(index).data(0, Qt.ItemDataRole.DisplayRole) for index in range(12)],
            list(range(1, 13)),
        )
        self.select(11)
        self.widget.up_button.click()
        self.assertEqual(self.widget.entries[-2:], [entries[-1], entries[-2]])
        self.widget.down_button.click()
        self.assertEqual(self.widget.entries, entries)

        anchor = self.tree.topLevelItem(1)
        self.tree.scrollToItem(anchor)
        rect = self.tree.visualItemRect(anchor)
        place = rect.center()
        place.setY(rect.top())
        mime = self.tree.mimeData(self.tree.selectedItems())

        class Drop(QDropEvent):
            def source(self):
                return source

        source = self.app
        event = Drop(
            QPointF(place), Qt.DropAction.MoveAction, mime, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier
        )
        self.tree.dropEvent(event)
        self.assertFalse(event.isAccepted())
        source = self.tree
        self.tree.dropEvent(event)
        self.assertTrue(event.isAccepted())
        reordered = [entries[0], entries[-1], *entries[1:-1]]
        self.assertEqual(self.widget.entries, reordered)
        self.assertEqual(self.widget.selected(), entries[-1])
        self.assertTrue(all(self.tree.topLevelItem(index).childCount() == 0 for index in range(12)))

        self.tree.sortItems(1, Qt.SortOrder.DescendingOrder)
        self.assertFalse(self.widget.up_button.isEnabled())
        self.widget.move_to(0)
        self.tree.sortItems(0, Qt.SortOrder.AscendingOrder)
        self.widget.search.setText("Row 12")
        self.assertFalse(self.tree.dragEnabled())
        self.widget.drop(0)
        self.widget.search.clear()
        self.assertEqual(self.widget.entries, reordered)

        raw = Path(app_module.settings_file).read_text(encoding="utf-8")
        self.assertEqual(read_bookmarks(json.loads(raw)["bookmarks"]["items"]), reordered)

        def confirm_with_opt_out(dialog):
            dialog.checkBox().setChecked(True)
            return QMessageBox.StandardButton.Yes

        with (
            patch.object(QMessageBox, "exec", confirm_with_opt_out),
            patch("aws_connect.settings_store.os.replace", side_effect=PermissionError("read-only")),
        ):
            self.widget.remove_button.click()
        self.assertEqual(self.widget.entries, reordered)
        self.assertTrue(self.app.settings["bookmarks"]["confirm_removal"])
        self.assertEqual(Path(app_module.settings_file).read_text(encoding="utf-8"), raw)
        self.app._show_non_modal_message.assert_called_once()

    def test_remove_bookmark_returns_focus_to_the_list_even_when_empty(self):
        self.set_entries(
            bookmark_for_row("ec2", "instance", ACTIVE, ec2_item("i-api")),
            bookmark_for_search("ec2", ACTIVE, "api", "API instances"),
        )
        self.app.show()
        self.app.activateWindow()
        self.app._try_unlock_toolbar()
        self.qt_app.processEvents()

        execute = QMessageBox.exec

        def confirm(dialog):
            QTimer.singleShot(0, dialog.button(QMessageBox.StandardButton.Yes).click)
            return execute(dialog)

        self.select()
        for remaining in (1, 0):
            with self.subTest(remaining=remaining):
                self.widget.remove_button.setFocus()
                self.assertIs(self.qt_app.focusWidget(), self.widget.remove_button)
                with patch.object(QMessageBox, "exec", confirm):
                    QTest.mouseClick(self.widget.remove_button, Qt.MouseButton.LeftButton)
                self.assertIs(self.app.focusWidget(), self.tree)
                self.app.activateWindow()
                self.qt_app.processEvents()
                self.assertEqual(self.tree.topLevelItemCount(), remaining)
                self.assertIs(self.qt_app.focusWidget(), self.tree)
                self.assertEqual(self.widget.selected(), self.widget.entries[0] if remaining else None)
                self.assertEqual(self.widget.remove_button.isEnabled(), bool(remaining))

    def test_single_removal_selects_next_visible_row_or_previous_when_last(self):
        alpha = bookmark_for_search("ec2", ACTIVE, "alpha", "API Alpha")
        hidden_first = bookmark_for_search("rds", ACTIVE, "first", "A hidden")
        charlie = bookmark_for_search("ec2", ACTIVE, "charlie", "API Charlie")
        bravo = bookmark_for_search("ec2", ACTIVE, "bravo", "API Bravo")
        hidden_last = bookmark_for_search("rds", ACTIVE, "last", "Z hidden")
        self.set_entries(alpha, hidden_first, charlie, bravo, hidden_last)
        self.show_bookmarks()
        self.app.settings["bookmarks"]["confirm_removal"] = False
        self.widget.search.setText("api")
        self.tree.sortItems(1, Qt.SortOrder.DescendingOrder)
        self.tree.restore_visible_selection(bravo)
        self.assertEqual(self.widget.selected(), bravo)

        QTest.mouseClick(self.widget.remove_button, Qt.MouseButton.LeftButton)

        self.assertEqual(self.widget.selected(), alpha)
        self.assertTrue(self.widget.remove_button.isEnabled())
        self.assertEqual(self.widget.entries, [alpha, hidden_first, charlie, hidden_last])

        QTest.keyClick(self.tree, Qt.Key.Key_Delete)

        self.assertEqual(self.widget.selected(), charlie)
        self.assertTrue(self.widget.remove_button.isEnabled())
        self.assertEqual(self.widget.entries, [hidden_first, charlie, hidden_last])

        QTest.mouseClick(self.widget.remove_button, Qt.MouseButton.LeftButton)

        self.assertIsNone(self.widget.selected())
        self.assertFalse(self.widget.remove_button.isEnabled())
        self.assertEqual(self.widget.entries, [hidden_first, hidden_last])
        self.assertEqual(self.widget.search.text(), "api")
        self.assertEqual(self.tree.sortColumn(), 1)
        self.assertEqual(self.tree.header().sortIndicatorOrder(), Qt.SortOrder.DescendingOrder)
        stored = json.loads(Path(app_module.settings_file).read_text(encoding="utf-8"))
        self.assertEqual(read_bookmarks(stored["bookmarks"]["items"]), [hidden_first, hidden_last])

    def test_delete_confirms_only_from_the_list_with_a_selection(self):
        entry = bookmark_for_search("ec2", ACTIVE, "api", "API instances")
        self.set_entries(entry)
        self.app.show()
        self.app.activateWindow()
        self.app._try_unlock_toolbar()
        self.qt_app.processEvents()

        self.widget.search.setText("api")
        self.select()
        self.widget.search.setFocus()
        self.widget.search.setCursorPosition(2)
        with patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.Yes) as confirm:
            QTest.keyClick(self.widget.search, Qt.Key.Key_Delete)
            self.assertEqual(self.widget.search.text(), "ap")
            self.assertEqual(self.widget.selected(), entry)
            self.tree.clearSelection()
            self.tree.setFocus()
            QTest.keyClick(self.tree, Qt.Key.Key_Delete)
            confirm.assert_not_called()
            self.select()
            QTest.keyClick(self.tree, Qt.Key.Key_Delete)
            confirm.assert_called_once()
        self.assertEqual(self.widget.entries, [])
        self.assertIs(self.qt_app.focusWidget(), self.tree)

    def test_confirmed_removal_saves_opt_out_but_cancel_does_not(self):
        target = bookmark_for_row("ec2", "instance", ACTIVE, ec2_item("i-api", name="<api>"))
        other = bookmark_for_search("ec2", ACTIVE, "api", "API instances")
        self.set_entries(target, other)
        self.select()
        settings_file = Path(app_module.settings_file)
        original = settings_file.read_text(encoding="utf-8")
        result = QMessageBox.StandardButton.Cancel
        prompts = []

        def inspect_dialog(dialog):
            self.assertIn(target.name, dialog.text())
            self.assertEqual(dialog.textFormat(), Qt.TextFormat.PlainText)
            self.assertIs(dialog.defaultButton(), dialog.button(QMessageBox.StandardButton.Cancel))
            checkbox = dialog.checkBox()
            self.assertEqual(checkbox.text(), strings.DONT_SHOW_AGAIN)
            self.assertFalse(checkbox.isChecked())
            checkbox.setChecked(True)
            prompts.append(dialog)
            return result

        with patch.object(QMessageBox, "exec", inspect_dialog):
            self.widget.remove_button.click()
            self.assertEqual(self.widget.entries, [target, other])
            self.assertEqual(self.widget.selected(), target)
            self.assertTrue(self.app.settings["bookmarks"]["confirm_removal"])
            self.assertEqual(settings_file.read_text(encoding="utf-8"), original)

            result = QMessageBox.StandardButton.Yes
            self.widget.remove_button.click()
            stored = json.loads(settings_file.read_text(encoding="utf-8"))["bookmarks"]
            self.assertFalse(stored["confirm_removal"])
            self.assertFalse(self.app.settings["bookmarks"]["confirm_removal"])
            self.assertEqual(read_bookmarks(stored["items"]), [other])
            self.select()
            self.widget.remove_button.click()
        self.assertEqual(len(prompts), 2)
        self.assertEqual(self.widget.entries, [])

    def test_modified_remove_does_not_delete_and_cancel_preserves_filter(self):
        entry = bookmark_for_search("ec2", ACTIVE, "api", "API instances")
        self.set_entries(entry)
        self.show_bookmarks()
        self.widget.search.setText("api")
        self.select()
        removal = self.widget.removal
        with patch.object(QMessageBox, "exec") as confirm, patch.object(self.app, "_save_bookmarks") as save:
            QTest.mouseClick(self.widget.remove_button, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ControlModifier)
            self.assertTrue(removal.active)
            self.assertEqual(self.selected_bookmarks(), [entry])
            self.assertEqual(self.widget.remove_button.accessibleName(), strings.BOOKMARK_REMOVE_SELECTED)
            self.assertTrue(self.widget.status.text().startswith("1 selected."))
            self.assertIs(self.qt_app.focusWidget(), self.tree)
            QTest.mouseClick(self.widget.remove_button, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ControlModifier)
            QTest.mouseClick(removal.cancel_button, Qt.MouseButton.LeftButton)
            self.assertFalse(removal.active)
            self.assertEqual(self.selected_bookmarks(), [entry])
            self.assertIs(self.qt_app.focusWidget(), self.tree)
            self.assertEqual(self.widget.search.text(), "api")

            self.widget.search.clear()
            for focus in (self.tree, self.widget.search):
                with self.subTest(focus=type(focus).__name__):
                    self.select()
                    self.begin_multi_remove()
                    self.tree.clearSelection()
                    self.assertFalse(self.widget.remove_button.isEnabled())
                    self.assertTrue(self.widget.status.text().startswith("0 selected."))
                    focus.setFocus()
                    QTest.keyClick(focus, Qt.Key.Key_Escape)
                    self.assertFalse(removal.active)
                    self.assertEqual(self.selected_bookmarks(), [entry])
                    self.assertEqual(self.widget.search.text(), "")
                    self.assertIs(self.qt_app.focusWidget(), self.tree)
        confirm.assert_not_called()
        save.assert_not_called()
        self.assertEqual(self.widget.entries, [entry])

    def test_escape_clears_filter_before_exiting_multi_remove_without_changing_selection(self):
        entries = [bookmark_for_search("ec2", ACTIVE, query, f"API {query}") for query in ("alpha", "beta")] + [
            bookmark_for_search("rds", ACTIVE, "database", "Database")
        ]
        self.set_entries(*entries)
        self.show_bookmarks()
        removal = self.widget.removal
        clear_button = self.widget.search.findChild(QToolButton)
        self.assertIsNotNone(clear_button)

        with patch.object(self.app, "_save_bookmarks") as save:
            for focus in (self.tree, self.widget.search, removal.cancel_button):
                with self.subTest(focus=type(focus).__name__):
                    self.widget.search.setText("api")
                    self.select()
                    self.begin_multi_remove()
                    self.tree.topLevelItem(1).setSelected(True)
                    self.assertTrue(self.tree.topLevelItem(2).isHidden())
                    focus.setFocus()
                    self.wait_for(clear_button.isVisible)

                    QTest.keyClick(focus, Qt.Key.Key_Escape)

                    self.assertTrue(removal.active)
                    self.assertEqual(self.widget.search.text(), "")
                    self.assertEqual(self.selected_bookmarks(), entries[:2])
                    self.assertFalse(self.tree.topLevelItem(2).isHidden())
                    self.wait_for(lambda: not clear_button.isVisible())
                    QCoreApplication.sendEvent(
                        focus,
                        QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier, "", True),
                    )
                    self.assertTrue(removal.active)

                    QTest.keyClick(focus, Qt.Key.Key_Escape)

                    self.assertFalse(removal.active)
                    self.assertEqual(self.selected_bookmarks(), entries[:1])
                    self.assertIs(self.qt_app.focusWidget(), self.tree)
        save.assert_not_called()
        self.assertEqual(self.widget.entries, entries)

    def test_multi_remove_disables_actions_and_preserves_native_visible_selection(self):
        entries = [
            bookmark_for_row("ec2", "instance", ACTIVE, ec2_item("i-api", name="Server")),
            *(
                bookmark_for_search("ec2", ACTIVE, query, f"API {query}")
                for query in ("alpha", "beta", "spare", "echo")
            ),
        ]
        self.set_entries(*entries)
        self.show_bookmarks()
        first = self.select()
        self.begin_multi_remove()
        for button in (
            self.widget.go_button,
            self.widget.connect_button,
            self.widget.info_button,
            self.widget.edit_button,
            self.widget.up_button,
            self.widget.down_button,
            self.app.refresh_button,
        ):
            self.assertFalse(button.isEnabled(), button.accessibleName())
        self.assertFalse(self.tree.dragEnabled())
        self.assertFalse(self.tree.acceptDrops())

        def point(index):
            return self.tree.visualItemRect(self.tree.topLevelItem(index)).center()

        QTest.mouseClick(self.tree.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier, point(2))
        self.assertCountEqual(self.selected_bookmarks(), entries[:3])
        QTest.mouseClick(self.tree.viewport(), Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ControlModifier, point(4))
        QTest.mouseClick(self.tree.viewport(), Qt.MouseButton.RightButton, pos=point(3))
        self.assertCountEqual(self.selected_bookmarks(), [*entries[:3], entries[4]])
        self.assertTrue(self.widget.status.text().startswith("4 selected."))

        with (
            patch.object(self.app, "_build_bookmarked_menu") as menu,
            patch.object(self.app, "_resolve_bookmark") as resolve,
            patch.object(self.app, "_connect_bookmark") as connect,
            patch("aws_connect.qt.bookmarks.start_bookmark_navigation") as navigate,
        ):
            self.app._show_resource_menu("bookmarks", point(3))
            self.assertCountEqual(self.selected_bookmarks(), [*entries[:3], entries[4]])
            QTest.keyClick(self.tree, Qt.Key.Key_F2)
            QTest.keyClick(self.tree, Qt.Key.Key_R, Qt.KeyboardModifier.ControlModifier)
            self.widget.connect_target()
            QTest.mouseDClick(
                self.tree.viewport(), Qt.MouseButton.LeftButton, pos=self.tree.visualItemRect(first).center()
            )
        for action in (menu, resolve, connect, navigate):
            action.assert_not_called()
        self.assertFalse(any(editor.isVisible() for editor in self.tree.findChildren(QLineEdit)))

        self.widget.search.setText("api")
        self.tree.sortItems(1, Qt.SortOrder.DescendingOrder)
        self.assertNotIn(entries[0], self.selected_bookmarks())
        with patch.object(self.app, "_initializing", True):
            self.app.tab_widget.setCurrentWidget(self.app.ec2_widget)
        self.assertFalse(self.widget.removal.active)
        self.assertFalse(self.tree.hasFocus())
        self.app.tab_widget.setCurrentWidget(self.widget)
        self.assertEqual(self.selected_bookmarks(), [entries[3]])
        self.assertEqual(self.widget.search.text(), "api")
        self.assertEqual(self.tree.sortColumn(), 1)
        self.assertEqual(self.tree.header().sortIndicatorOrder(), Qt.SortOrder.DescendingOrder)
        self.assertTrue(self.app.refresh_button.isEnabled())
        self.assertEqual(self.widget.entries, entries)

    def test_batch_remove_always_confirms_once_and_saves_only_visible_selected_bookmarks(self):
        first = bookmark_for_search("ec2", ACTIVE, "first", "API first")
        target = bookmark_for_row("ec2", "instance", ACTIVE, ec2_item("i-api", name="API server"))
        hidden = bookmark_for_search("rds", ACTIVE, "hidden", "Database")
        other_target = bookmark_for_row("ec2", "instance", SAVED, ec2_item("i-api", name="API server"))
        last = bookmark_for_search("ec2", ACTIVE, "last", "API last")
        self.app.settings["bookmarks"]["confirm_removal"] = False
        self.set_entries(first, target, hidden, other_target, last)
        self.show_bookmarks()
        self.select()
        self.begin_multi_remove()
        self.tree.clearSelection()
        for index in (1, 2, 3):
            self.tree.topLevelItem(index).setSelected(True)
        self.widget.search.setText("api")
        self.tree.sortItems(1, Qt.SortOrder.DescendingOrder)
        self.widget.search.setFocus()
        QTest.keyClick(self.widget.search, Qt.Key.Key_Return)
        self.assertIs(self.qt_app.focusWidget(), self.tree)
        self.assertCountEqual(self.selected_bookmarks(), [target, other_target])
        self.assertTrue(self.widget.status.text().startswith("2 selected."))

        settings_file = Path(app_module.settings_file)
        before = json.loads(settings_file.read_text(encoding="utf-8"))["bookmarks"]
        execute = QMessageBox.exec
        approve = False
        prompts = 0
        dismissal = None

        def confirm(dialog):
            nonlocal prompts, dismissal
            prompts += 1
            self.assertIn("Remove 2 selected bookmarks?", dialog.text())
            self.assertIn("does not delete any AWS resources", dialog.text())
            self.assertEqual(dialog.textFormat(), Qt.TextFormat.PlainText)
            self.assertIs(dialog.defaultButton(), dialog.button(QMessageBox.StandardButton.Cancel))
            self.assertIsNone(dialog.checkBox())
            if approve:
                return QMessageBox.StandardButton.Yes
            deadline = QTimer(dialog)
            deadline.setSingleShot(True)
            deadline.timeout.connect(lambda: dialog.done(-1))
            deadline.start(2000)
            QTimer.singleShot(0, lambda: QTest.keyClick(dialog, Qt.Key.Key_Escape))
            dismissal = execute(dialog)
            deadline.stop()
            return dismissal

        with (
            patch.object(QMessageBox, "exec", confirm),
            patch.object(self.app, "_save_bookmarks", wraps=self.app._save_bookmarks) as save,
        ):
            self.widget.remove_button.click()
            self.assertEqual(prompts, 1)
            self.assertEqual(dismissal, QMessageBox.StandardButton.Cancel)
            save.assert_not_called()
            self.assertTrue(self.widget.removal.active)
            self.assertCountEqual(self.selected_bookmarks(), [target, other_target])
            self.assertEqual(json.loads(settings_file.read_text(encoding="utf-8"))["bookmarks"], before)

            approve = True
            self.tree.setFocus()
            QTest.keyClick(self.tree, Qt.Key.Key_Delete)
            self.assertEqual(prompts, 2)
            save.assert_called_once()
        self.assertFalse(self.widget.removal.active)
        self.assertEqual(self.widget.entries, [first, hidden, last])
        self.assertEqual(self.selected_bookmarks(), [first])
        self.assertEqual(self.widget.search.text(), "api")
        self.assertIs(self.app.focusWidget(), self.tree)
        stored = json.loads(settings_file.read_text(encoding="utf-8"))["bookmarks"]
        self.assertEqual(read_bookmarks(stored["items"]), [first, hidden, last])
        self.assertFalse(stored["confirm_removal"])

    def test_batch_remove_write_failure_leaves_mode_selection_and_settings_unchanged(self):
        entry = bookmark_for_search("ec2", ACTIVE, "api", "API instances")
        self.set_entries(entry)
        self.show_bookmarks()
        self.select()
        self.begin_multi_remove()
        settings_file = Path(app_module.settings_file)
        before = settings_file.read_bytes()

        def confirm(dialog):
            self.assertIn("Remove 1 selected bookmark?", dialog.text())
            self.assertIsNone(dialog.checkBox())
            return QMessageBox.StandardButton.Yes

        with (
            patch.object(QMessageBox, "exec", confirm),
            patch.object(app_module, "write_settings", side_effect=OSError("cannot write settings")) as write,
        ):
            self.widget.remove_button.click()
            write.assert_called_once()
        self.app._show_non_modal_message.assert_called_once()
        self.assertIn("cannot write settings", self.app._show_non_modal_message.call_args.args[1])
        self.assertTrue(self.widget.removal.active)
        self.assertTrue(self.widget.remove_button.isEnabled())
        self.assertEqual(self.selected_bookmarks(), [entry])
        self.assertEqual(self.widget.entries, [entry])
        self.assertEqual(read_bookmarks(self.app.settings["bookmarks"]["items"]), [entry])
        self.assertTrue(self.app.settings["bookmarks"]["confirm_removal"])
        self.assertEqual(settings_file.read_bytes(), before)

    def test_replacing_entries_drops_the_bulk_selection_and_preserves_original_identity(self):
        first = bookmark_for_search("ec2", ACTIVE, "first", "First")
        other = bookmark_for_search("ec2", ACTIVE, "other", "Other")
        self.set_entries(first, other)
        self.show_bookmarks()
        self.select()
        self.begin_multi_remove()
        self.tree.topLevelItem(1).setSelected(True)
        renamed = replace(first, name="Renamed")

        self.widget.change([renamed, other])

        self.assertFalse(self.widget.removal.active)
        self.assertEqual(self.selected_bookmarks(), [renamed])
        self.assertEqual(self.widget.entries, [renamed, other])

    def test_ephemeral_opt_in_changes_only_new_bookmarks(self):
        cluster = drill_item("ECS", "cluster", ARN=f"{ECS}:cluster/cluster")
        service = drill_item("ECS", "service", ARN=f"{ECS}:service/cluster/service")
        task = drill_item("ECS", "task", ARN=f"{ECS}:task/cluster/id")
        entry = bookmark_for_row("ecs", "task", SAVED, task, parents=(cluster, service))
        menu = app_module.QMenu(self.widget)
        self.app._append_bookmark_action(menu, entry)
        self.assertTrue(menu.isEmpty())
        self.widget.toggle(entry)
        self.assertEqual(self.widget.entries, [])
        self.app.settings["bookmarks"]["allow_ephemeral"] = True
        self.app._append_bookmark_action(menu, entry)
        menu.actions()[0].trigger()
        self.app.settings["bookmarks"]["allow_ephemeral"] = False
        self.assertEqual(self.widget.entries, [entry])
        menu.clear()
        self.app._append_bookmark_action(menu, entry)
        self.assertEqual(menu.actions()[0].text(), f"{emojis.DELETE} {strings.REMOVE_BOOKMARK_MENU}")
        self.assertEqual(self.widget.remove_button.text(), f"{emojis.DELETE} {strings.REMOVE_BOOKMARK}")
        self.assertEqual(self.widget.go_button.text(), f"🎯 {strings.GO_TO}")
        with patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.Yes) as confirm:
            menu.actions()[0].trigger()
        confirm.assert_called_once()
        self.assertEqual(self.widget.entries, [])

    def test_native_menu_toggles_only_the_clicked_row_of_a_multiple_selection(self):
        tree = self.app.ec2_tree
        one, two = ec2_item("i-one", name="One"), ec2_item("i-two", name="Two")
        self.app.ec2_all_items = [one, two]
        self.app._note_displayed_resource("ec2", ACTIVE)
        self.app.tab_widget.setCurrentWidget(self.app.ec2_widget)
        self.app.on_ec2_search()
        self.app.show()
        self.qt_app.processEvents()
        rows = [tree.topLevelItem(index) for index in range(2)]
        tree.setCurrentItem(rows[0])
        for item in rows:
            item.setSelected(True)
        clicked = rows[1]

        def toggle(label):
            def choose(menu, _position):
                action = next(action for action in menu.actions() if action.text().endswith(label))
                action.trigger()

            with patch.object(app_module.QMenu, "exec", choose):
                self.app._show_resource_menu("ec2", tree.visualItemRect(clicked).center())

        toggle(strings.BOOKMARK)
        self.assertEqual(len(self.widget.entries), 1)
        self.assertEqual(self.widget.entries[0].path, (clicked.data(0, ROLE)["base"]["Instance ID"],))
        self.assertEqual(self.widget.entries[0].context, ACTIVE)
        self.assertEqual(len(tree.selectedItems()), 2)
        with patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.Cancel) as confirm:
            toggle(strings.REMOVE_BOOKMARK_MENU)
        confirm.assert_not_called()
        self.assertEqual(self.widget.entries, [])

    def test_flat_bookmark_buttons_append_only_unsaved_selected_rows_in_one_save(self):
        for resource, rows in (
            ("ec2", [ec2_item(f"i-{index}", state="stopped", name=f"EC2 {index}") for index in range(4)]),
            ("rds", [{"base": {"DB identifier": f"db-{index}", "Status": "available"}} for index in range(4)]),
        ):
            with self.subTest(resource=resource):
                tab = getattr(self.app, f"{resource}_widget")
                tree = getattr(self.app, f"{resource}_tree")
                button = getattr(self.app, f"{resource}_bookmark_button")
                self.app.tab_widget.setCurrentWidget(tab)
                setattr(self.app, f"{resource}_all_items", rows)
                self.app._note_displayed_resource(resource, ACTIVE)
                getattr(self.app, f"on_{resource}_search")()
                self.assertEqual(button.text(), f"{emojis.BOOKMARK} {strings.BOOKMARK}")
                self.assertFalse(button.isEnabled())

                bookmarks = [bookmark_for_row(resource, "instance", ACTIVE, row) for row in rows]
                self.widget.toggle(bookmarks[0])
                for index in range(tree.topLevelItemCount()):
                    item = tree.topLevelItem(index)
                    item.setSelected(item.data(0, ROLE)["base"] in [row["base"] for row in rows[:3]])
                self.assertTrue(button.isEnabled())
                previous = self.widget.entries.copy()
                with patch.object(self.app, "_save_bookmarks", wraps=self.app._save_bookmarks) as save:
                    button.click()
                    self.assertFalse(button.isEnabled())
                    button.click()
                    save.assert_called_once()
                self.assertEqual(self.widget.entries[: len(previous)], previous)
                self.assertCountEqual(self.widget.entries[len(previous) :], bookmarks[1:3])
                self.assertEqual(read_bookmarks(self.app.settings["bookmarks"]["items"]), self.widget.entries)
                self.assertIs(self.app.tab_widget.currentWidget(), tab)
                self.assertEqual(len(tree.selectedItems()), 3)

                self.widget.toggle(bookmarks[0])
                self.assertTrue(button.isEnabled())
        self.assertFalse(FakeWorker.instances)

    def test_drill_bookmark_buttons_use_the_last_selected_column_and_ephemeral_setting(self):
        for resource, parents, parent_level, expected_path in (
            (
                "ecs",
                {
                    "cluster": drill_item("ECS", "main", ARN=f"{ECS}:cluster/main"),
                    "service": drill_item("ECS", "service", ARN=f"{ECS}:service/main/service"),
                    "task": drill_item("ECS", "task", ARN=f"{ECS}:task/main/task"),
                },
                "service",
                (f"{ECS}:cluster/main", f"{ECS}:service/main/service", f"{ECS}:task/main/task"),
            ),
            (
                "eks",
                {
                    "cluster": drill_item("EKS", "main", ARN=f"{EKS}:cluster/main"),
                    "namespace": drill_item("EKS", "ns", _cache_key="ns"),
                    "deployment": drill_item("EKS", "dep", _cache_key="dep"),
                    "pod": drill_item("EKS", "pod", _cache_key="pod", _pod_uid="uid"),
                },
                "deployment",
                (f"{EKS}:cluster/main", "ns", "dep", "pod", "uid"),
            ),
        ):
            with self.subTest(resource=resource):
                tab = getattr(self.app, f"{resource}_widget")
                self.app.tab_widget.setTabVisible(self.app.tab_widget.indexOf(tab), True)
                self.app._note_displayed_resource(resource, ACTIVE)
                columns = getattr(self.app, f"_{resource}_lists")
                render = getattr(self.app, f"_render_{resource}_level")
                button = getattr(self.app, f"{resource}_bookmark_button")
                self.app.settings["bookmarks"]["allow_ephemeral"] = False
                for level, row in parents.items():
                    render(level, [row])
                    columns[level].setCurrentRow(0)
                render("container", [drill_item(resource.upper(), name) for name in ("api", "worker")])
                containers = columns["container"]
                self.app.tab_widget.setCurrentWidget(tab)
                containers.setCurrentRow(0)
                containers.item(1).setSelected(True)
                self.assertFalse(button.isEnabled())

                def allow_ephemeral(dialog):
                    tabs = dialog.findChild(QTabWidget)
                    tabs.setCurrentIndex(next(i for i in range(tabs.count()) if tabs.tabText(i) == strings.BOOKMARKS))
                    option = next(
                        check
                        for check in tabs.currentWidget().findChildren(QCheckBox)
                        if check.text() == strings.BOOKMARK_EPHEMERAL
                    )
                    option.setChecked(True)
                    dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Apply).click()
                    dialog.reject()

                with patch.object(QDialog, "exec", allow_ephemeral):
                    self.app.open_settings_dialog()
                self.assertTrue(button.isEnabled())
                prior_count = len(self.widget.entries)
                button.click()
                self.assertCountEqual(
                    [entry.path for entry in self.widget.entries[prior_count:]],
                    [(*expected_path, "api"), (*expected_path, "worker")],
                )
                self.assertFalse(button.isEnabled())

                self.app.show()
                self.qt_app.processEvents()
                parent = columns[parent_level]
                self.assertTrue(parent.item(0).isSelected())
                QTest.mouseClick(
                    parent.viewport(), Qt.MouseButton.LeftButton, pos=parent.visualItemRect(parent.item(0)).center()
                )
                self.assertTrue(button.isEnabled())
                button.click()
                self.assertEqual(self.widget.entries[-1].kind, parent_level)
                self.assertEqual(len(self.widget.entries), prior_count + 3)
                if resource == "eks":
                    render("deployment", [drill_item("EKS", "Standalone", _standalone=True)])
                    columns["deployment"].setCurrentRow(0)
                    self.assertFalse(button.isEnabled())

    def test_s3_bookmark_button_saves_literal_selection_and_rejects_stale_rows(self):
        s3 = self.app.s3_widget
        with patch.object(s3, "make_client", return_value=Mock()), patch.object(s3, "ensure_loaded"):
            self.app.tab_widget.setCurrentWidget(s3)
        self.assertFalse(s3.bookmark_button.isEnabled())
        bucket, prefix = "bucket", "parent//"
        s3._bucket, s3._prefix = bucket, prefix
        folder, obj, hidden = f"{prefix}report/", f"{prefix}report%2F#? ", f"{prefix}other"
        s3._on_prefix_loaded(
            (
                [{"Name": "report", "Prefix": folder}],
                [{"Name": "report%2F#? ", "Key": obj}, {"Name": "other", "Key": hidden}],
            ),
            bucket,
            prefix,
        )
        for index in range(3):
            s3._tree.topLevelItem(index).setSelected(True)
        s3.search_field.setText("report")
        s3.bookmark_button.click()
        self.assertCountEqual([entry.path for entry in self.widget.entries], [(bucket, folder), (bucket, obj)])
        self.assertTrue(all(entry.context == ACTIVE for entry in self.widget.entries))

        s3.search_field.clear()
        for index in range(3):
            s3._tree.topLevelItem(index).setSelected(True)
        self.assertTrue(s3.bookmark_button.isEnabled())
        self.app.region_combo.addItem("Other region", SAVED[1])
        self.app.region_combo.setCurrentIndex(1)
        self.assertFalse(s3.bookmark_button.isEnabled())
        self.app._bookmark_selected_resources("s3")
        self.assertEqual(len(self.widget.entries), 2)
        self.assertFalse(FakeWorker.instances)

    def test_cross_account_rds_forward_picker_uses_only_the_saved_ec2_cache(self):
        self.app.ec2_all_items = [ec2_item("i-decoy")]
        self.app._cache_resource_items("ec2", *SAVED, [ec2_item("i-bastion")])

        def inspect_picker(dialog):
            tree = dialog.findChild(QTreeWidget)
            self.assertEqual(tree.topLevelItemCount(), 1)
            self.assertEqual(tree.topLevelItem(0).data(0, ROLE)["Instance ID"], "i-bastion")
            return QDialog.DialogCode.Rejected

        with patch.object(QDialog, "exec", inspect_picker):
            self.assertIsNone(self.app._open_ec2_picker_for_rds(*SAVED, "rds-endpoint", 5432))
        self.assertEqual(self.app.get_profile_region(), ACTIVE)
        self.assertEqual(self.app._current_tab_key(), "bookmarks")

    def test_cross_account_go_to_selects_an_ecs_service_and_loads_its_tasks(self):
        cluster = drill_item("ECS", "cluster", ARN=f"{ECS}:cluster/cluster")
        service = drill_item("ECS", "service", ARN=f"{ECS}:service/cluster/service")
        other = drill_item("ECS", "service", ARN=f"{ECS}:service/cluster/other")
        task = drill_item("ECS", "current-task", ARN=f"{ECS}:task/cluster/current-task")
        service_arn = service["base"]["ARN"]
        self.app._ecs_drill_cache[self.app._resource_cache_key(*SAVED)] = {
            service_arn: [drill_item("ECS", "old-task", ARN=f"{ECS}:task/cluster/old-task")]
        }
        self.app._fetch_ecs_clusters_data = Mock(return_value=[cluster])
        self.app.populate_services = Mock(return_value=[other, service])
        self.app.populate_tasks = Mock(return_value=[task])
        entry = bookmark_for_row("ecs", "service", SAVED, service, parents=(cluster,))
        self.set_entries(entry)
        self.app.ecs_search_entry.setText("other")
        self.select()
        self.assertFalse(FakeWorker.instances)
        self.widget.go_button.click()
        self.assertEqual(self.app._current_tab_key(), "ecs")
        self.assertEqual(self.app.get_profile_region(), SAVED)
        self.app._fetch_region_groups.assert_not_called()
        worker_count = len(FakeWorker.instances)
        FakeWorker.instances[0].complete()
        self.assertEqual(self.app.ecs_search_entry.text(), "")
        self.assertEqual(self.app._ecs_lists["service"].currentItem().data(ROLE), service)
        self.assertEqual(self.app._ecs_lists["service"].count(), 2)
        self.app.populate_services.assert_called_once_with(cluster["base"]["ARN"], *SAVED)
        self.assertEqual(len(FakeWorker.instances), worker_count + 1)
        FakeWorker.instances[-1].complete()
        self.app.populate_tasks.assert_called_once_with(service_arn, cluster["base"]["ARN"], *SAVED)
        tasks = self.app._ecs_lists["task"]
        self.assertEqual(tasks.count(), 1)
        self.assertEqual(tasks.item(0).data(ROLE), task)
        self.assertEqual(tasks.selectedItems(), [])
        self.app.refresh_views.assert_called_once()
        self.assertEqual(self.app.refresh_views.call_args.kwargs["preserve"], "ecs")
        self.app.run_command_in_new_terminal.assert_not_called()
        self.assertFalse(self.app._auth_prompt_active)
        self.assertEqual(self.app._ecs_lists["service"].currentItem().data(ROLE), service)

    def test_go_to_eks_pod_loads_its_containers_but_go_to_container_only_selects_it(self):
        cluster_arn = f"arn:aws:eks:{ACTIVE[1]}:{ACCOUNT_ID}:cluster/cluster"
        cluster = drill_item("EKS", "cluster", ARN=cluster_arn)
        namespace = drill_item("EKS", "ns", _cache_key="ns")
        deployment = drill_item("EKS", "deployment", _cache_key="deployment")
        pod = drill_item(
            "EKS",
            "pod",
            Namespace="ns",
            Status="Running",
            Context=cluster_arn,
            Kubeconfig="test.kubeconfig",
            _cache_key="pod",
            _pod_uid="pod-uid",
            _containers=["api"],
            _container_states={"api": {"running": {}}},
        )
        [container] = self.app._eks_container_items(pod["base"], "pod")
        self.app._cache_resource_items("eks", *ACTIVE, [cluster])
        self.app._eks_drill_cache[self.app._resource_cache_key(*ACTIVE)] = {
            cluster_arn: [namespace],
            "ns": [deployment],
            "deployment": [pod],
        }
        self.app.settings["eks"]["enabled"] = True
        self.app._ensure_kubectl_path = Mock(return_value="kubectl")
        self.app._apply_eks_tab_visibility()
        ancestors = (cluster, namespace, deployment)
        self.set_entries(
            bookmark_for_row("eks", "pod", ACTIVE, pod, parents=ancestors),
            bookmark_for_row("eks", "container", ACTIVE, container, parents=(*ancestors, pod)),
        )
        columns = self.app._eks_lists
        for index, level, row in ((0, "pod", pod), (1, "container", container)):
            with self.subTest(level=level):
                self.app.tab_widget.setCurrentWidget(self.widget)
                self.select(index)
                self.widget.go_button.click()
                self.assertEqual(self.app._current_tab_key(), "eks")
                FakeWorker.instances[-1].complete()
                self.assertEqual(columns[level].currentItem().data(ROLE), row)
                self.assertEqual(columns["container"].count(), 1)
                self.assertEqual(columns["container"].item(0).data(ROLE), container)
                self.assertEqual(bool(columns["container"].selectedItems()), level == "container")
                self.app.run_command_in_new_terminal.assert_not_called()

    def test_go_to_clears_flat_resource_filters_and_their_native_clear_buttons(self):
        self.show_bookmarks()
        resources = (
            ("ec2", ec2_item("i-target", name="target"), ec2_item("i-other", name="other"), "Instance ID"),
            (
                "rds",
                {"base": {"DB identifier": "db-target", "Status": "available", "_resource_id": "db-target-id"}},
                {"base": {"DB identifier": "db-other", "Status": "available", "_resource_id": "db-other-id"}},
                "DB identifier",
            ),
        )
        for resource, target, other, identity_column in resources:
            for query in ("other", "target"):
                with self.subTest(resource=resource, query=query):
                    self.app.tab_widget.setCurrentWidget(self.widget)
                    self.app._show_non_modal_message.reset_mock()
                    entry = bookmark_for_row(resource, "instance", ACTIVE, target)
                    self.set_entries(entry)
                    self.widget.search.setText("target")
                    self.select()
                    self.app._cache_resource_items(resource, *ACTIVE, [target, other])
                    self.app._restore_cached_resource(resource, *ACTIVE)
                    field = getattr(self.app, f"{resource}_search_entry")
                    field.setText(query)
                    unrelated = self.app.rds_search_entry if resource == "ec2" else self.app.ec2_search_entry
                    unrelated.setText("unrelated filter")
                    tree = self.app._resource_trees[resource]
                    self.assertEqual(tree.topLevelItemCount(), 1)
                    self.app.tab_widget.setCurrentWidget(self.app._bookmark_tab(entry))
                    clear_button = field.findChild(QToolButton)
                    self.assertIsNotNone(clear_button)
                    self.wait_for(clear_button.isVisible)
                    self.app.tab_widget.setCurrentWidget(self.widget)

                    self.widget.go_button.click()
                    FakeWorker.instances[-1].complete()

                    self.app._show_non_modal_message.assert_not_called()
                    self.assertEqual(field.text(), "")
                    self.wait_for(lambda: not clear_button.isVisible())
                    self.assertEqual(tree.topLevelItemCount(), 2)
                    self.assertEqual(
                        [item.data(0, ROLE)["base"][identity_column] for item in tree.selectedItems()],
                        [target["base"][identity_column]],
                    )
                    self.assertEqual(self.widget.search.text(), "target")
                    self.assertEqual(unrelated.text(), "unrelated filter")
        self.app._fetch_ec2_items.assert_not_called()

    def test_go_to_uses_a_cached_listing_and_keeps_the_exact_region(self):
        item = ec2_item("i-target")
        self.app._cache_resource_items("ec2", *SAVED, [item])
        refreshed_at = self.app._resource_cache["ec2"][self.app._resource_cache_key(*SAVED)]["refreshed_at"]
        self.app._region_cache[SAVED[0]] = [("Other regions", [(ACTIVE[1], "", "")])]
        self.app.ec2_search_entry.setText("other")
        self.set_entries(bookmark_for_row("ec2", "instance", SAVED, item))
        self.select()
        self.widget.go_button.click()
        self.assertEqual(self.app.get_profile_region(), SAVED)
        self.assertEqual(self.app._current_tab_key(), "ec2")
        FakeWorker.instances[0].complete()
        self.assertEqual(self.app.ec2_tree.currentItem().data(0, ROLE)["base"]["Instance ID"], "i-target")
        self.assertEqual(self.app.ec2_search_entry.text(), "")
        self.assertEqual(self.app._last_refresh_times["ec2"], refreshed_at)
        self.app._fetch_ec2_items.assert_not_called()
        self.app._fetch_region_groups.assert_not_called()

    def test_older_region_discovery_does_not_redirect_a_pending_go_to(self):
        target = ec2_item("i-target")
        destination = (ACTIVE[0], SAVED[1])
        self.app.load_regions()
        old_region_request = FakeWorker.instances[-1]
        self.set_entries(bookmark_for_row("ec2", "instance", destination, target))
        self.select()
        self.widget.go_button.click()
        destination_request = FakeWorker.instances[1]
        old_region_request.finished.emit([("Old regions", [(ACTIVE[1], "", "")])])
        self.assertEqual(self.app.get_profile_region(), destination)
        destination_request.complete()
        self.app._fetch_ec2_items.assert_called_once_with(*destination)
        self.assertEqual(self.app.ec2_tree.currentItem().data(0, ROLE)["base"]["Instance ID"], "i-target")

    def test_go_to_suggests_removal_only_when_target_is_missing(self):
        entry = bookmark_for_row("ec2", "instance", SAVED, ec2_item("i-target"))
        self.set_entries(entry)
        # A cached miss alone isn't evidence that the target has been removed.
        self.app._cache_resource_items("ec2", *SAVED, [ec2_item("i-other")])
        self.app._region_cache[SAVED[0]] = [("Test", [(SAVED[1], "", "")])]
        denied = ClientError({"Error": {"Code": "AccessDenied"}}, "DescribeInstances")
        self.app._fetch_ec2_items.return_value = []
        for error, missing in ((None, True), (denied, False)):
            with self.subTest(missing=missing):
                self.app.tab_widget.setCurrentWidget(self.widget)
                self.select()
                self.app._fetch_ec2_items.side_effect = error
                self.app._fetch_ec2_items.reset_mock()
                self.widget.go_button.click()
                FakeWorker.instances[-1].complete()
                self.app._fetch_ec2_items.assert_called_once_with(*SAVED)
                _, message = self.app._show_non_modal_message.call_args.args
                self.assertEqual(strings.BOOKMARK_REMOVE_HINT in message, missing)
                self.assertEqual(self.widget.entries, [entry])

    def test_go_to_completion_is_ignored_after_manual_tab_change(self):
        self.set_entries(bookmark_for_row("ec2", "instance", SAVED, ec2_item("i-target")))
        self.select()
        self.widget.go_button.click()
        worker = FakeWorker.instances[0]
        self.app.tab_widget.setCurrentWidget(self.app.rds_widget)
        worker.complete()
        self.assertEqual(self.app.get_profile_region(), SAVED)
        self.assertEqual(self.app._current_tab_key(), "rds")
        self.assertFalse(self.app.ec2_tree.selectedItems())
        self.app.refresh_views.assert_called_once_with(load_context=self.app._load_error_context)

    def test_connect_launches_from_the_saved_route_without_listing(self):
        target = ec2_item("i-0123456789abcdef0")
        self.set_entries(bookmark_for_row("ec2", "instance", SAVED, target))
        self.select()
        self.assertFalse(FakeWorker.instances)
        self.assertTrue(self.widget.connect_button.isEnabled())
        self.widget.connect_button.click()
        self.app.run_command_in_new_terminal.assert_called_once()
        connection = self.app.run_command_in_new_terminal.call_args.args[0]
        self.assertIsInstance(connection, TerminalConnection)
        self.assertEqual(
            connection.argv[-6:],
            ["--profile", SAVED[0], "--region", SAVED[1], "--target", target["base"]["Instance ID"]],
        )
        self.app._fetch_ec2_items.assert_not_called()
        self.app._ensure_authenticated.assert_not_called()
        self.assertFalse(FakeWorker.instances)
        self.assertEqual(self.app.get_profile_region(), ACTIVE)
        self.assertEqual(self.app._current_tab_key(), "bookmarks")

    def test_ecs_menu_connect_uses_task_arn_without_loading_its_ancestors(self):
        cluster, service, task = f"{ECS}:cluster/cluster", f"{ECS}:service/cluster/service", f"{ECS}:task/cluster/id"
        entry = Bookmark("ecs", "container", *SAVED, (cluster, service, task, "app"), "app")
        self.set_entries(entry)
        self.select()
        menu = self.app._build_bookmarked_menu(entry, self.tree)
        connect = menu.actions()[0]
        self.assertTrue(connect.isEnabled())
        connect.trigger()
        connection = self.app.run_command_in_new_terminal.call_args.args[0]
        for flag, value in (
            ("--profile", SAVED[0]),
            ("--region", SAVED[1]),
            ("--cluster", cluster),
            ("--task", task),
            ("--container", "app"),
        ):
            self.assertEqual(connection.argv[connection.argv.index(flag) + 1], value)
        self.assertFalse(FakeWorker.instances)

    def test_eks_connect_uses_scoped_config_and_checks_the_uid_in_the_terminal(self):
        cluster = f"{EKS}:cluster/cluster"
        entry = Bookmark("eks", "container", *SAVED, (cluster, "ns", "dep", "pod", "original-uid", "app"), "app")
        self.app.tab_widget.setTabVisible(self.app.tab_widget.indexOf(self.app.eks_widget), True)
        self.app._ensure_kubectl_path = Mock(return_value="kubectl")
        path = self.app._eks_kubeconfig_path(*SAVED, cluster)
        path.touch()
        self.set_entries(entry)
        self.select()
        self.widget.connect_button.click()
        self.assertFalse(FakeWorker.instances)
        connection = self.app.run_command_in_new_terminal.call_args.args[0]
        probe, expected = connection.identity_check
        self.assertEqual(
            probe,
            [
                "kubectl",
                "--kubeconfig",
                str(path),
                "--context",
                cluster,
                "-n",
                "ns",
                "get",
                "pod",
                "pod",
                "-o",
                "jsonpath={.metadata.uid}",
            ],
        )
        self.assertEqual(expected, "original-uid")
        self.assertEqual(connection.argv[connection.argv.index("-c") + 1], "app")

        path.unlink()
        self.app.run_command_in_new_terminal.reset_mock()
        self.app._write_eks_kubeconfig = Mock(return_value=path)
        self.widget.connect_button.click()
        self.app.run_command_in_new_terminal.assert_not_called()
        self.assertEqual(len(FakeWorker.instances), 1)
        FakeWorker.instances[0].complete()
        self.app._write_eks_kubeconfig.assert_called_once_with("cluster", cluster, *SAVED)
        self.app.run_command_in_new_terminal.assert_called_once()

    def test_connect_and_info_use_saved_target_and_stopped_cannot_activate(self):
        instance_id = "i-0123456789abcdef0"
        target = ec2_item(instance_id, state="stopped")
        self.app._fetch_ec2_items.return_value = [target]
        self.app.ec2_all_items = [ec2_item("i-decoy")]
        self.app.on_ec2_search()
        self.app.ec2_tree.setCurrentItem(self.app.ec2_tree.topLevelItem(0))
        entry = bookmark_for_row("ec2", "instance", SAVED, target)
        self.app._cache_resource_items("ec2", *SAVED, [target])
        self.set_entries(entry)
        item = self.select()
        menu = self.app._build_bookmarked_menu(entry, self.tree)
        ec2_connect = menu.actions()[0]
        self.app.settings["bookmarks"]["connect_on_double_click"] = True
        self.app._fetch_ec2_items.reset_mock()
        self.assertFalse(self.widget.connect_button.isEnabled())
        self.assertFalse(ec2_connect.isEnabled())
        self.tree.itemDoubleClicked.emit(item, 1)
        self.app._fetch_ec2_items.assert_not_called()
        self.app.run_command_in_new_terminal.assert_not_called()
        self.assertEqual(self.app._current_tab_key(), "bookmarks")

        self.app._fetch_ec2_items.return_value = [ec2_item(instance_id)]
        self.app.refresh_active_tab(force_single=True)
        FakeWorker.instances[-1].complete()
        self.assertTrue(self.widget.connect_button.isEnabled())
        self.widget.connect_button.click()
        command = self.app.run_command_in_new_terminal.call_args.args[0].argv
        self.assertEqual(command[command.index("--profile") + 1], SAVED[0])
        self.assertEqual(command[command.index("--region") + 1], SAVED[1])
        self.assertEqual(command[command.index("--target") + 1], instance_id)
        self.app._ensure_authenticated.assert_not_called()

        self.app.settings["ssh"].update(enabled=True, use_by_default=True)
        with patch.object(app_module, "resolve_ssh_path", return_value="/fake/ssh"):
            self.widget.connect_button.click()
        ssh_command = self.app.run_command_in_new_terminal.call_args.args[0].argv
        self.assertIn("/fake/ssh", ssh_command)
        self.assertIn(instance_id, ssh_command)
        self.assertTrue(any(SAVED[0] in part and SAVED[1] in part for part in ssh_command))
        self.app._show_non_modal_dialog = Mock()
        self.widget.info_button.click()
        FakeWorker.instances[-1].complete()
        dialog = self.app._show_non_modal_dialog.call_args.args[0]
        info = dialog.findChild(QTextEdit).toPlainText()
        self.assertIn(f"Instance ID: {instance_id}", info)
        self.assertIn(f"Account name: {SAVED[0]}", info)
        self.assertNotIn("i-decoy", info)
        self.assertEqual(self.app.get_profile_region(), ACTIVE)
        self.assertEqual(self.app._current_tab_key(), "bookmarks")
        self.assertTrue(self.widget.connect_button.isEnabled())
        self.app._fetch_ec2_items.return_value = [target]
        self.app.refresh_active_tab(force_single=True)
        FakeWorker.instances[-1].complete()
        self.assertFalse(self.widget.connect_button.isEnabled())
        self.widget.connect_button.click()
        self.assertEqual(self.app.run_command_in_new_terminal.call_count, 2)

    def test_s3_menu_binds_the_literal_key_and_go_to_selects_it_in_parent(self):
        self.app.settings["window"]["menu_appearance"] = "text_only"
        widget = self.app.s3_widget
        self.app.tab_widget.setTabVisible(self.app.tab_widget.indexOf(widget), True)
        client = Mock()
        prefix, key = "a//", "a//name%2F#? "
        listing = ([{"Name": "name%2F#? ", "Prefix": key + "/"}], [{"Name": "name%2F#? ", "Key": key}])
        client.list_prefix.return_value = listing
        row = {"type": "file", "name": "name%2F#? ", "key": key}
        entry = bookmark_for_row("s3", "file", SAVED, row, bucket="saved-bucket")
        self.set_entries(entry)
        with patch("aws_connect.aws.bookmark_resolution.S3Client", return_value=client):
            self.select()
            menu = self.app._build_bookmarked_menu(entry, self.tree)
            actions = {action.text(): action for action in menu.actions() if not action.isSeparator()}
            self.assertEqual(
                list(actions),
                [
                    strings.DOWNLOAD,
                    strings.DELETE,
                    strings.COPY_S3_URL,
                    strings.INFO,
                    strings.EDIT,
                    strings.REMOVE_BOOKMARK_MENU,
                ],
            )
            copy, delete = actions[strings.COPY_S3_URL], actions[strings.DELETE]
            self.addCleanup(self.qt_app.clipboard().clear)
            copy.trigger()
            FakeWorker.instances[-1].complete()
            self.assertEqual(self.qt_app.clipboard().text(), f"s3://saved-bucket/{key}")
            self.assertEqual(self.app.get_profile_region(), ACTIVE)
            with patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.No):
                delete.trigger()
                FakeWorker.instances[-1].complete()
            client.delete_keys.assert_not_called()
            with patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.Yes):
                delete.trigger()
                FakeWorker.instances[-1].complete()
            FakeWorker.instances[-1].complete()
            client.delete_keys.assert_called_once_with("saved-bucket", [key])
            self.assertEqual(self.app._current_tab_key(), "bookmarks")
            widget.search_field.setText("hidden")
            next_worker = len(FakeWorker.instances)
            self.widget.go_button.click()
            self.assertEqual(self.app._current_tab_key(), "s3")
            FakeWorker.instances[next_worker].complete()
        client.list_prefix.assert_called_with("saved-bucket", prefix)
        self.assertEqual(self.app._current_tab_key(), "s3")
        self.assertEqual(self.app.get_profile_region(), SAVED)
        self.assertEqual(widget._tree.currentItem().data(0, ROLE)["key"], key)
        self.assertEqual(widget._tree.topLevelItemCount(), 2)
        self.assertEqual(widget.search_field.text(), "")
