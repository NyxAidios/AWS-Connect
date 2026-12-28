import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PyQt6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
from PyQt6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent
from PyQt6.QtTest import QSignalSpy, QTest
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QTabWidget,
    QTreeView,
    QTreeWidget,
    QTreeWidgetItem,
    QWidget,
)

from aws_connect import settings_store
from aws_connect.constants import DEFAULT_SETTINGS, emojis, strings
from aws_connect.qt.sftp_transfer import SFTPTransferDialog
from qt_test_helpers import AppHarness


def _menu_groups(menu: QMenu):
    groups = [[]]
    for action in menu.actions():
        if action.isSeparator():
            groups.append([])
        else:
            groups[-1].append(action)
    return groups


class ResourceActionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt_app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.app = AppHarness()
        self.app.settings = {}
        self.app.ec2_tree = QTreeWidget()
        self.app.rds_tree = QTreeWidget()
        for tree in (self.app.ec2_tree, self.app.rds_tree):
            tree.setSelectionMode(QTreeWidget.SelectionMode.ExtendedSelection)
        self.app._bulk_actions_in_progress = set()
        self.app._update_flat_resource_count = Mock()
        self.app.ec2_sftp_bar = QWidget()
        sftp_lookup = patch("aws_connect.app.resolve_sftp_path", return_value=None)
        self.sftp_lookup = sftp_lookup.start()
        self.addCleanup(sftp_lookup.stop)
        for name in (
            "start_ec2_button",
            "stop_ec2_button",
            "ec2_connect_button",
            "ec2_alternate_connect_button",
            "ec2_sftp_button",
            "ec2_sftp_download",
            "ec2_sftp_upload",
            "ec2_port_forward_button",
            "ec2_info_button",
            "start_rds_button",
            "stop_rds_button",
            "rds_port_forward_button",
            "rds_info_button",
            "ecs_connect_button",
            "ecs_info_button",
            "eks_connect_button",
            "eks_info_button",
        ):
            setattr(self.app, name, QPushButton())
        self.app._apply_ec2_connection_settings()
        self.app.get_profile_region = Mock(return_value=("profile", "region"))
        self.app._confirm_bulk_action = Mock(return_value=True)
        self.app._confirm_stop_action = Mock(return_value=True)
        self.app._start_bulk_resource_action = Mock()
        self.app._open_port_forward_dialog = Mock()
        self.app._open_ec2_picker_for_rds = Mock(return_value=("i-hop", "hop"))
        self.app.run_command_in_new_terminal = Mock()
        self.app._copy_connect_commands = Mock()
        self.app._build_ec2_connect_command = Mock(return_value="connect-command")
        self.app._build_ecs_connect_command = Mock(return_value="connect-command")
        self.app._build_eks_connect_command = Mock(return_value="connect-command")
        self.app._should_copy_connect_command = Mock(return_value=False)
        self.app._wrap_interactive_terminal_command = Mock(side_effect=lambda command: command)
        self.app._update_drill_level_count = Mock()
        self.app._ensure_kubectl_path = Mock(return_value="kubectl")
        self.app._subprocess_creationflags = Mock(return_value=0)
        self.app._eks_drilling = False
        self.app._eks_drill_cache = {}
        self.app._clear_drill_levels = Mock()
        self.app._resource_cache_key = Mock(return_value="cache-key")
        self.app._eks_invalidate_children = Mock()
        self.app._render_eks_level = Mock()
        self.app._resource_trees = {"ec2": self.app.ec2_tree, "rds": self.app.rds_tree}
        self.app._resource_base_columns = {"ec2": ["Instance ID", "State"], "rds": ["DB identifier", "Status"]}
        self.app._resource_tag_columns = {"ec2": [], "rds": []}
        self.app._header_state_initialized = {"ec2", "rds"}
        self.app._ensure_resource_columns = Mock()
        self.app._apply_column_preferences = Mock()
        self.app._reassert_header_interactive = Mock()
        self.app._schedule_header_state_save = Mock()
        self.app._get_visible_column_labels = Mock(return_value=["Instance ID", "State", "DB identifier", "Status"])
        self.app.ec2_search_entry = QLineEdit()
        self.app.rds_search_entry = QLineEdit()
        self.app._resource_cache = {}
        self.app._last_refresh_times = {}
        self.app._apply_idle_status = Mock()
        self.app._set_tab_loading = Mock()
        self.app._start_worker = Mock()

    def select_containers(self, resource, parent_base, *container_bases):
        levels = (
            ("cluster", "service", "task", "container")
            if resource == "ecs"
            else ("cluster", "namespace", "deployment", "pod", "container")
        )
        lists = {level: QListWidget() for level in levels}
        setattr(self.app, f"_{resource}_lists", lists)
        for level, base in (("cluster", {"ARN": "cluster-arn"}), ("task" if resource == "ecs" else "pod", parent_base)):
            item = QListWidgetItem("display text", lists[level])
            item.setData(Qt.ItemDataRole.UserRole, {"base": base})
            lists[level].setCurrentItem(item)
        lists["container"].setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        for base in container_bases:
            item = QListWidgetItem("display text", lists["container"])
            item.setData(Qt.ItemDataRole.UserRole, {"base": base})
            item.setSelected(True)

    def select(self, resource, *bases):
        tree = getattr(self.app, f"{resource}_tree")
        tree.clear()
        for base in bases:
            item = QTreeWidgetItem(tree, ["display text"])
            item.setData(0, Qt.ItemDataRole.UserRole, {"base": base})
            item.setSelected(True)

    def test_ecs_runtime_prerequisites(self):
        task = {"_task_status": "RUNNING", "_exec_enabled": True}
        container = {"_container_status": "RUNNING", "_exec_agent_status": "RUNNING", "Health Status": "UNHEALTHY"}
        self.assertTrue(self.app._ecs_action_allowed(task, container))
        for changes in (
            {"_task_status": "PENDING"},
            {"_task_status": "STOPPED"},
            {"_exec_enabled": False},
            {"_exec_enabled": None},
        ):
            self.assertFalse(self.app._ecs_action_allowed({**task, **changes}, container))
        for changes in (
            {"_container_status": "STOPPED"},
            {"_container_status": "PENDING"},
            {"_exec_agent_status": "STOPPED"},
            {"_exec_agent_status": ""},
        ):
            self.assertFalse(self.app._ecs_action_allowed(task, {**container, **changes}))

    def test_ecs_mixed_selection_and_silent_callbacks(self):
        task = {"ARN": "task-arn", "_task_status": "RUNNING", "_exec_enabled": True}
        running = {"ECS Resources": "good", "_container_status": "RUNNING", "_exec_agent_status": "RUNNING"}
        stopped = {**running, "ECS Resources": "bad", "_container_status": "STOPPED"}
        self.select_containers("ecs", task, running, stopped)
        self.app.update_ecs_action_buttons()
        self.assertTrue(self.app.ecs_connect_button.isEnabled())
        self.assertEqual(self.app._selected_ecs_containers(), (["good"], "task-arn", "cluster-arn"))
        self.app.ecs_connect_to_container(None)
        self.app.ecs_copy_connect_command()
        self.app._build_ecs_connect_command.assert_called_with("good", "task-arn", "cluster-arn", "profile", "region")
        self.app.run_command_in_new_terminal.assert_called_once()
        self.app._copy_connect_commands.assert_called_once_with(["connect-command"])
        self.app.run_command_in_new_terminal.reset_mock()
        self.app._copy_connect_commands.reset_mock()
        with patch("aws_connect.app.QMessageBox.warning") as warning:
            for parent, containers in (
                (task, []),
                (task, [stopped]),
                ({**task, "_exec_enabled": False}, [running]),
                ({**task, "ARN": ""}, [running]),
            ):
                self.select_containers("ecs", parent, *containers)
                self.app.update_ecs_action_buttons()
                self.assertFalse(self.app.ecs_connect_button.isEnabled())
                self.assertTrue(self.app.ecs_info_button.isEnabled())
                self.app.ecs_connect_to_container(None)
                self.app.ecs_copy_connect_command()
            warning.assert_not_called()
        self.app.run_command_in_new_terminal.assert_not_called()
        self.app._copy_connect_commands.assert_not_called()

    def test_ecs_prefetched_and_fallback_metadata(self):
        container = {
            "name": "good",
            "lastStatus": "RUNNING",
            "managedAgents": [{"name": "ExecuteCommandAgent", "lastStatus": "RUNNING"}],
        }
        task = {"taskArn": "task-arn", "lastStatus": "RUNNING", "enableExecuteCommand": True, "containers": [container]}
        with patch("aws_connect.aws.session.boto3.Session") as session:
            client = session.return_value.client.return_value
            client.get_paginator.return_value.paginate.return_value = [{"taskArns": ["task-arn"]}]
            client.describe_tasks.return_value = {"tasks": [task]}
            task_base = self.app.populate_tasks("service", "cluster", "profile", "region")[0]["base"]
            prefetched = self.app.populate_containers(
                "task-arn", "cluster", "profile", "region", task_base["_containers"]
            )
            fallback = self.app.populate_containers("task-arn", "cluster", "profile", "region")
        self.assertEqual(prefetched, fallback)
        self.assertTrue(self.app._ecs_action_allowed(task_base, prefetched[0]["base"]))

    def test_eks_runtime_state_not_readiness(self):
        running = {"_container_state": {"running": {}}, "Ready": False}
        for phase in ("Running", "Pending", "Unknown"):
            self.assertTrue(self.app._eks_action_allowed({"Status": phase}, running))
        for phase in ("Succeeded", "Failed"):
            self.assertFalse(self.app._eks_action_allowed({"Status": phase}, running))
        for state in ({}, {"waiting": {}}, {"terminated": {}}, {"running": None}):
            self.assertFalse(self.app._eks_action_allowed({"Status": "Running"}, {"_container_state": state}))

    def test_eks_mixed_selection_and_silent_callbacks(self):
        pod = {
            "EKS Resources": "pod",
            "Namespace": "ns",
            "Context": "context",
            "Kubeconfig": "config",
            "Status": "Running",
        }
        running = {"EKS Resources": "good", "_container_state": {"running": {}}}
        waiting = {"EKS Resources": "bad", "_container_state": {"waiting": {}}}
        self.select_containers("eks", pod, running, waiting)
        self.app.update_eks_action_buttons()
        self.assertTrue(self.app.eks_connect_button.isEnabled())
        self.assertEqual(self.app._selected_eks_containers(), (["good"], "pod", "ns", "context", "config"))
        self.app.eks_connect_to_container(None)
        self.app.eks_copy_connect_command()
        self.app._build_eks_connect_command.assert_called_with("good", "pod", "ns", "context", "config")
        self.app.run_command_in_new_terminal.assert_called_once()
        self.app._copy_connect_commands.assert_called_once_with(["connect-command"])
        self.app.run_command_in_new_terminal.reset_mock()
        self.app._copy_connect_commands.reset_mock()
        with patch("aws_connect.app.QMessageBox.warning") as warning:
            for parent, containers in (
                (pod, []),
                (pod, [waiting]),
                ({**pod, "Status": "Failed"}, [running]),
                ({**pod, "Context": ""}, [running]),
            ):
                self.select_containers("eks", parent, *containers)
                self.app.update_eks_action_buttons()
                self.assertFalse(self.app.eks_connect_button.isEnabled())
                self.assertTrue(self.app.eks_info_button.isEnabled())
                self.app.eks_connect_to_container(None)
                self.app.eks_copy_connect_command()
            warning.assert_not_called()
        self.app.run_command_in_new_terminal.assert_not_called()
        self.app._copy_connect_commands.assert_not_called()

    def test_eks_prefetched_and_fallback_metadata(self):
        pod = {
            "metadata": {"name": "pod", "deletionTimestamp": "2026-09-30T00:00:00Z"},
            "spec": {"containers": [{"name": "good"}, {"name": "bad"}]},
            "status": {
                "phase": "Running",
                "containerStatuses": [
                    {"name": "good", "ready": False, "state": {"running": {}}},
                    {"name": "bad", "state": {"terminated": {"exitCode": 1}}},
                ],
            },
        }
        with patch("aws_connect.app.subprocess.run") as run:
            run.return_value.stdout = json.dumps({"items": [pod]})
            pod_base = self.app.populate_eks_pods("ns", None, "context", "config")[0]["base"]
            self.select_containers("eks", pod_base)
            self.app._eks_drill_containers(self.app._eks_lists["pod"].currentItem())
            prefetched = self.app._render_eks_level.call_args.args[1]
            run.return_value.stdout = json.dumps(pod)
            fallback = self.app._fetch_eks_pod_containers("pod", "ns", "context", "config", pod_base["_cache_key"])
        self.assertEqual(prefetched, fallback)
        self.assertTrue(self.app._eks_action_allowed(pod_base, prefetched[0]["base"]))
        self.assertFalse(self.app._eks_action_allowed(pod_base, prefetched[1]["base"]))

    def test_eks_corrupt_json_has_safe_empty_result(self):
        with patch("aws_connect.app.subprocess.run") as run, patch("aws_connect.app.logger.warning") as warning:
            run.return_value.stdout = "not json"
            self.assertEqual(self.app.populate_eks_pods("ns", None, "context", "config"), [])
            self.assertEqual(self.app._fetch_eks_pod_containers("pod", "ns", "context", "config", "key"), [])
            self.assertEqual(warning.call_count, 2)

    def test_ec2_state_matrix(self):
        for state in ("stopped", "running", "pending", "stopping", "shutting-down", "terminated", "", None):
            base = {"Instance ID": "i-1", "State": state}
            for action, expected in (
                ("start", state == "stopped"),
                ("stop", state == "running"),
                ("connect", state == "running"),
                ("port_forward", state == "running"),
            ):
                with self.subTest(state=state, action=action):
                    self.assertEqual(self.app._ec2_action_allowed(base, action), expected)

    def test_ec2_instance_store_does_not_block_connect(self):
        base = {"Instance ID": "i-1", "State": "running", "_root_device_type": "instance-store"}
        self.assertFalse(self.app._ec2_action_allowed(base, "stop"))
        self.assertTrue(self.app._ec2_action_allowed(base, "connect"))
        self.assertFalse(self.app._ec2_action_allowed({**base, "State": "stopped"}, "start"))

    def test_rds_state_matrix(self):
        for status in (
            "stopped",
            "available",
            "starting",
            "stopping",
            "modifying",
            "backing-up",
            "rebooting",
            "",
            None,
        ):
            base = {"DB identifier": "db-1", "Status": status, "Engine": "postgres", "Endpoint": "db.example"}
            for action, expected in (
                ("start", status == "stopped"),
                ("stop", status == "available"),
                ("port_forward", status == "available"),
            ):
                with self.subTest(status=status, action=action):
                    self.assertEqual(self.app._rds_action_allowed(base, action), expected)

    def test_rds_capability_exclusions_keep_port_forward(self):
        base = {"DB identifier": "db-1", "Status": "available", "Engine": "postgres", "Endpoint": "db.example"}
        for capabilities in (
            {"_cluster_id": "cluster"},
            {"Engine": "aurora-postgresql"},
            {"_replica_source": "primary"},
            {"_replica_source_cluster": "primary-cluster"},
            {"_replicas": ["replica"]},
            {"Engine": "sqlserver-se", "_multi_az": True},
        ):
            with self.subTest(capabilities=capabilities):
                restricted = {**base, **capabilities}
                self.assertFalse(self.app._rds_action_allowed(restricted, "stop"))
                self.assertTrue(self.app._rds_action_allowed(restricted, "port_forward"))
        self.assertTrue(self.app._rds_action_allowed({**base, "_multi_az": True}, "stop"))

    def test_rds_cluster_start_and_missing_endpoint(self):
        base = {"DB identifier": "db-1", "Status": "stopped", "Engine": "aurora-mysql"}
        self.assertFalse(self.app._rds_action_allowed(base, "start"))
        self.assertFalse(
            self.app._rds_action_allowed({**base, "Engine": "postgres", "_cluster_id": "cluster"}, "start")
        )
        self.assertFalse(self.app._rds_action_allowed({**base, "Status": "available", "Endpoint": " "}, "port_forward"))

    def test_missing_identifiers_and_unknown_actions(self):
        self.assertFalse(self.app._ec2_action_allowed({"State": "running"}, "connect"))
        self.assertFalse(self.app._rds_action_allowed({"Status": "available"}, "stop"))
        self.assertFalse(self.app._ec2_action_allowed({"Instance ID": "i-1", "State": "running"}, "unknown"))

    def test_button_states_and_bulk_lock(self):
        for resource, identity, state_key, active in (
            ("ec2", "Instance ID", "State", "running"),
            ("rds", "DB identifier", "Status", "available"),
        ):
            update = getattr(self.app, f"update_{resource}_action_buttons")
            start = getattr(self.app, f"start_{resource}_button")
            stop = getattr(self.app, f"stop_{resource}_button")
            forward = getattr(self.app, f"{resource}_port_forward_button")
            info = getattr(self.app, f"{resource}_info_button")
            for states, can_start, can_stop in (
                ([], False, False),
                (["stopped"], True, False),
                ([active], False, True),
                (["stopped", active], True, True),
                (["stopping"], False, False),
            ):
                with self.subTest(resource=resource, states=states):
                    self.select(
                        resource,
                        *[
                            {identity: str(index), state_key: state, "Endpoint": "db.example"}
                            for index, state in enumerate(states)
                        ],
                    )
                    update()
                    self.assertEqual(start.isEnabled(), can_start)
                    self.assertEqual(stop.isEnabled(), can_stop)
                    self.assertEqual(info.isEnabled(), bool(states))
                    self.assertEqual(forward.isEnabled(), states == [active])
            self.select(resource, {identity: "1", state_key: "stopped"}, {identity: "2", state_key: active})
            self.app._bulk_actions_in_progress.add(resource)
            update()
            self.assertFalse(start.isEnabled())
            self.assertFalse(stop.isEnabled())
            self.app._bulk_actions_in_progress.clear()

    def test_render_recomputes_actions_for_selected_state_changes(self):
        for resource, identity, state_key, active in (
            ("ec2", "Instance ID", "State", "running"),
            ("rds", "DB identifier", "Status", "available"),
        ):
            with self.subTest(resource=resource):
                self.select(resource, {identity: "same-id", state_key: "stopped"})
                getattr(self.app, f"update_{resource}_action_buttons")()
                self.app._render_flat_items(resource, [{"base": {identity: "same-id", state_key: active}, "tags": {}}])
                self.assertFalse(getattr(self.app, f"start_{resource}_button").isEnabled())
                self.assertTrue(getattr(self.app, f"stop_{resource}_button").isEnabled())

    def test_search_removal_disables_actions(self):
        for resource, identity, state_key in (
            ("ec2", "Instance ID", "State"),
            ("rds", "DB identifier", "Status"),
        ):
            with self.subTest(resource=resource):
                base = {identity: "same-id", state_key: "stopped"}
                self.select(resource, base)
                getattr(self.app, f"update_{resource}_action_buttons")()
                setattr(self.app, f"{resource}_all_items", [{"base": base, "tags": {}}])
                getattr(self.app, f"{resource}_search_entry").setText("no matching rows")
                getattr(self.app, f"on_{resource}_search")()
                self.assertEqual(getattr(self.app, f"{resource}_tree").selectedItems(), [])
                self.assertFalse(getattr(self.app, f"start_{resource}_button").isEnabled())
                self.assertFalse(getattr(self.app, f"{resource}_info_button").isEnabled())

    def test_cached_resource_restore_recomputes_actions(self):
        for resource, identity, state_key, active in (
            ("ec2", "Instance ID", "State", "running"),
            ("rds", "DB identifier", "Status", "available"),
        ):
            with self.subTest(resource=resource):
                self.select(resource, {identity: "same-id", state_key: "stopped"})
                getattr(self.app, f"update_{resource}_action_buttons")()
                self.app._cache_resource_items(
                    resource, "profile", "region", [{"base": {identity: "same-id", state_key: active}, "tags": {}}]
                )
                self.assertTrue(self.app._restore_cached_resource(resource, "profile", "region"))
                self.assertFalse(getattr(self.app, f"start_{resource}_button").isEnabled())
                self.assertTrue(getattr(self.app, f"stop_{resource}_button").isEnabled())

    def test_flat_resource_button_order(self):
        self.app.tab_widget = QTabWidget()
        self.app._tab_keys = {}
        self.app._setup_resource_tree = Mock()
        for resource, names in (
            (
                "ec2",
                (
                    "ec2_connect_button",
                    "ec2_port_forward_button",
                    "start_ec2_button",
                    "stop_ec2_button",
                    "ec2_info_button",
                    "ec2_bookmark_button",
                ),
            ),
            (
                "rds",
                (
                    "rds_port_forward_button",
                    "start_rds_button",
                    "stop_rds_button",
                    "rds_info_button",
                    "rds_bookmark_button",
                ),
            ),
        ):
            with self.subTest(resource=resource):
                getattr(self.app, f"setup_{resource}_tab")()
                layout = getattr(self.app, f"{resource}_widget").layout().itemAt(2).layout()
                buttons = [
                    layout.itemAt(index).widget()
                    for index in range(layout.count())
                    if layout.itemAt(index).widget() is not None and not layout.itemAt(index).widget().isHidden()
                ]
                self.assertEqual(buttons, [getattr(self.app, name) for name in names])
                self.assertEqual(getattr(self.app, f"start_{resource}_button").text(), f"{emojis.START} Start")
                self.assertEqual(getattr(self.app, f"stop_{resource}_button").text(), f"{emojis.STOP} Stop")

    def test_flat_resource_context_menu_groups(self):
        connect = f"{emojis.CONNECT} Connect"
        forward = f"{emojis.PORT_FORWARD} {strings.PORT_FORWARD}"
        copy = f"{emojis.CLIPBOARD} Copy AWS connect command"
        start = f"{emojis.START} Start"
        stop = f"{emojis.STOP} Stop"
        info = f"{emojis.INFO} {strings.INFO}"
        for resource, expected in (
            ("ec2", [[connect], [forward], [start, stop], [copy], [info]]),
            ("rds", [[forward], [start, stop], [info]]),
        ):
            with self.subTest(resource=resource):
                menu = QMenu()
                with patch("aws_connect.app.QMenu", return_value=menu), patch.object(menu, "exec"):
                    self.app._show_resource_menu(resource, QPoint())
                self.assertEqual([[action.text() for action in group] for group in _menu_groups(menu)], expected)

    def test_ec2_ssh_as_an_alternate_then_primary_connection(self):
        self.app.tab_widget = QTabWidget()
        self.app._tab_keys = {}
        self.app._setup_resource_tree = Mock(
            side_effect=lambda resource, tree, _columns: self.app._resource_trees.update({resource: tree})
        )
        self.app.setup_ec2_tab()
        self.select(
            "ec2",
            {"Instance ID": "i-123", "State": "running", "Name": "Example server"},
            {"Instance ID": "i-456", "State": "stopped"},
        )
        self.app._ensure_aws_cli_path = Mock(return_value=os.path.abspath("custom AWS/aws.exe"))
        self.app.settings["ssh"] = dict(DEFAULT_SETTINGS["ssh"], enabled=True, port=2200)
        self.app._apply_ec2_connection_settings()
        self.assertFalse(self.app.ec2_alternate_connect_button.isHidden())
        self.assertTrue(self.app.ec2_alternate_connect_button.isEnabled())
        self.assertEqual(self.app.ec2_connect_button.text(), f"{emojis.CONNECT} Connect")
        self.assertEqual(self.app.ec2_alternate_connect_button.text(), f"{emojis.SSH} SSH")

        with patch("aws_connect.app.resolve_ssh_path", return_value="resolved-ssh"):
            self.app.ec2_alternate_connect_button.click()
            self.app._confirm_bulk_action.assert_called_once_with("Connect", 1)
            command = self.app.run_command_in_new_terminal.call_args.args[0]
            self.assertEqual(command[-1], "i-123")
            proxy = next(arg for arg in command if arg.startswith("ProxyCommand="))
            for expected in ("custom AWS", "--profile=profile", "--region=region", "portNumber=2200"):
                self.assertIn(expected, proxy)
            self.app.run_command_in_new_terminal.assert_called_once_with(command, terminal_title="Example server")
            self.app._build_ec2_connect_command.assert_not_called()

            def connection_menu(item):
                menu = QMenu()
                with (
                    patch("aws_connect.app.QMenu", return_value=menu),
                    patch.object(menu, "exec"),
                    patch.object(self.app.ec2_tree, "itemAt", return_value=item),
                ):
                    self.app._show_resource_menu("ec2", QPoint())
                return menu

            item = self.app.ec2_tree.topLevelItem(0)
            copy_aws = f"{emojis.CLIPBOARD} Copy AWS connect command"
            copy_ssh = f"{emojis.CLIPBOARD} Copy SSH connect command"
            alternate_menu = connection_menu(item)
            self.assertEqual([action.text() for action in _menu_groups(alternate_menu)[-2]], [copy_aws, copy_ssh])

            self.app.settings["ssh"]["use_by_default"] = True
            self.app._apply_ec2_connection_settings()
            self.app.run_command_in_new_terminal.reset_mock()
            self.app.ec2_tree.itemDoubleClicked.emit(item, 0)
            self.app.run_command_in_new_terminal.assert_called_once_with(command, terminal_title="Example server")

            menu = connection_menu(item)
            connections, _, _, copies, _ = _menu_groups(menu)
            self.assertEqual(
                [action.text() for action in connections],
                [
                    f"{emojis.SSH} SSH",
                    f"{emojis.CONNECT} SSM",
                ],
            )
            self.assertEqual([action.text() for action in copies], [copy_ssh, copy_aws])
            copies[0].trigger()
            self.app._copy_connect_commands.assert_called_once_with([command], protocol="SSH")
            self.app._copy_connect_commands.reset_mock()
            copies[1].trigger()
            self.app._copy_connect_commands.assert_called_once_with(["connect-command"], protocol="AWS")
            self.app._copy_connect_commands.reset_mock()
            self.app._should_copy_connect_command.return_value = True
            connections[1].trigger()
            self.app._copy_connect_commands.assert_called_once_with(["connect-command"], protocol="AWS")

            item.setSelected(False)
            stopped_menu = connection_menu(self.app.ec2_tree.topLevelItem(1))
            self.assertEqual(
                [(action.text(), action.isEnabled()) for action in _menu_groups(stopped_menu)[-2]],
                [(copy_ssh, False), (copy_aws, False)],
            )

    def test_ec2_ssh_with_missing_client_never_falls_back_to_shell(self):
        self.app.settings["ssh"] = dict(DEFAULT_SETTINGS["ssh"], enabled=True, use_by_default=True)
        self.app._set_status_message = Mock()
        self.app._ensure_aws_cli_path = Mock()
        self.select("ec2", {"Instance ID": "i-123", "State": "stopped"})
        with patch("aws_connect.app.resolve_ssh_path", return_value=None) as resolve:
            self.app.ec2_connect_to_instance()
            resolve.assert_not_called()
            self.select("ec2", {"Instance ID": "i-123", "State": "running"})
            self.app.ec2_connect_to_instance()
        self.app._set_status_message.assert_called_once_with(
            strings.SSH_SETUP_FAILED.format(error=strings.SSH_CLIENT_NOT_FOUND), context=("profile", "region")
        )
        self.app._ensure_aws_cli_path.assert_not_called()
        self.app._build_ec2_connect_command.assert_not_called()
        self.app.run_command_in_new_terminal.assert_not_called()

    def test_ec2_sftp_actions_follow_ssh_availability_and_selection(self):
        self.app.tab_widget = QTabWidget()
        self.app._tab_keys = {}
        self.app._setup_resource_tree = Mock(
            side_effect=lambda resource, tree, _columns: self.app._resource_trees.update({resource: tree})
        )
        self.app.setup_ec2_tab()
        self.app._ensure_aws_cli_path = Mock(return_value=os.path.abspath("custom AWS/aws.exe"))
        self.assertTrue(self.app.ec2_sftp_bar.isHidden())
        self.sftp_lookup.assert_not_called()

        self.app.settings["ssh"] = dict(DEFAULT_SETTINGS["ssh"], enabled=True, port=2200)
        with patch("aws_connect.app.resolve_ssh_path", return_value="resolved-ssh"):
            self.app._apply_ec2_connection_settings()
            self.assertTrue(self.app.ec2_sftp_bar.isHidden())
            self.assertFalse(self.app.ec2_alternate_connect_button.isHidden())
            self.app.settings["ssh"]["sftp_path"] = "custom-sftp"
            self.sftp_lookup.return_value = "resolved-sftp"
            self.app._apply_ec2_connection_settings()
            self.sftp_lookup.assert_called_with("resolved-ssh", "custom-sftp")
            self.assertFalse(self.app.ec2_sftp_bar.isHidden())
            self.assertFalse(self.app.ec2_sftp_button.isEnabled())

            running = {"Instance ID": "i-123", "State": "running", "Name": "Example"}
            self.select("ec2", running, {"Instance ID": "i-456", "State": "stopped"})
            self.assertTrue(self.app.ec2_sftp_button.isEnabled())
            self.assertFalse(self.app.ec2_sftp_download.isEnabled())
            self.assertFalse(self.app.ec2_sftp_upload.isEnabled())
            self.app.ec2_transfer_sftp(upload=False)
            self.app._ensure_aws_cli_path.assert_not_called()

            self.app.ec2_sftp_button.click()
            self.app._confirm_bulk_action.assert_called_once_with("Connect", 1)
            command = self.app.run_command_in_new_terminal.call_args.args[0]
            self.assertEqual(command[-1], "i-123")
            self.assertIn("resolved-sftp", command)
            self.app.run_command_in_new_terminal.assert_called_once_with(command, terminal_title="Example")

            self.select("ec2", running)
            item = self.app.ec2_tree.topLevelItem(0)
            menu = QMenu()
            with (
                patch("aws_connect.app.QMenu", return_value=menu),
                patch.object(menu, "exec"),
                patch.object(self.app.ec2_tree, "itemAt", return_value=item),
            ):
                self.app._show_resource_menu("ec2", QPoint())
            groups = _menu_groups(menu)
            self.assertEqual(
                [[action.text() for action in group] for group in groups],
                [
                    [
                        f"{emojis.CONNECT} Connect",
                        f"{emojis.SSH} SSH",
                        f"{emojis.BROWSE} SFTP",
                    ],
                    [self.app.ec2_sftp_download.text(), self.app.ec2_sftp_upload.text()],
                    [f"{emojis.PORT_FORWARD} {strings.PORT_FORWARD}"],
                    [f"{emojis.START} Start", f"{emojis.STOP} Stop"],
                    [
                        f"{emojis.CLIPBOARD} {strings.COPY_AWS_COMMAND}",
                        f"{emojis.CLIPBOARD} {strings.COPY_SSH_COMMAND}",
                        f"{emojis.CLIPBOARD} {strings.COPY_SFTP_COMMAND}",
                    ],
                    [f"{emojis.INFO} {strings.INFO}"],
                ],
            )
            self.assertTrue(all(action.isEnabled() for action in groups[1]))
            copy_sftp = groups[-2][-1]
            self.assertTrue(copy_sftp.isEnabled())
            copy_sftp.trigger()
            self.app._copy_connect_commands.assert_called_once_with([command], protocol="SFTP")
            self.app._should_copy_connect_command.return_value = True
            self.app.ec2_sftp_button.click()
            self.assertEqual(self.app._copy_connect_commands.call_count, 2)
            self.app.run_command_in_new_terminal.assert_called_once()

            self.app.settings["ssh"]["enabled"] = False
            self.app._apply_ec2_connection_settings()
            self.assertTrue(self.app.ec2_sftp_bar.isHidden())
            self.app.ec2_open_sftp(copy=True)
            self.assertEqual(self.app._copy_connect_commands.call_count, 2)

    def test_sftp_upload_dialog_accepts_multiple_files_and_folders_with_one_confirmation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            files = [root / "first file.txt", root / "second file.txt"]
            for filename in files:
                filename.touch()
            folder = root / "upload folder"
            folder.mkdir()
            other_folder = root / "other folder"
            other_folder.mkdir()
            dialog = SFTPTransferDialog(None, "Example", upload=True)
            self.addCleanup(dialog.deleteLater)
            controls = dialog.findChildren(QPushButton)
            add_sources = next(button for button in controls if strings.SFTP_ADD_SOURCES in button.text())
            remove = next(button for button in controls if strings.REMOVE in button.text())
            buttons = dialog.findChild(QDialogButtonBox)
            transfer_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
            self.assertTrue(all(button.icon().isNull() for button in buttons.buttons()))
            with patch.object(QMessageBox, "exec") as confirmation:
                transfer_button.click()
            confirmation.assert_not_called()
            self.assertEqual(dialog.error.text(), strings.SFTP_NO_UPLOAD_SOURCES)

            paths = [files[0], folder, files[1], other_folder]

            def pick_sources(picker):
                view = picker.findChild(QTreeView)
                model = view.model()
                loaded = QSignalSpy(model.directoryLoaded)
                picker.show()
                location = picker.findChild(QLineEdit)
                location.setText(str(root / "missing"))
                QTest.keyClick(location, Qt.Key.Key_Return)
                self.assertTrue(picker.isVisible())
                self.assertEqual(Path(model.filePath(view.rootIndex())), root)
                location.setText(str(root))
                QTest.keyClick(location, Qt.Key.Key_Return)
                if model.rowCount(view.rootIndex()) < len(paths):
                    self.assertTrue(loaded.wait(5000))
                picker_buttons = picker.findChild(QDialogButtonBox)
                add = picker_buttons.button(QDialogButtonBox.StandardButton.Ok)
                cancel = picker_buttons.button(QDialogButtonBox.StandardButton.Cancel)
                self.assertEqual(cancel.text(), f"{emojis.CANCEL} {strings.CANCEL}")
                self.assertTrue(all(button.icon().isNull() for button in picker_buttons.buttons()))
                self.assertFalse(add.isEnabled())
                for row, path in enumerate(paths):
                    index = model.index(path.as_posix())
                    modifier = Qt.KeyboardModifier.ControlModifier if row else Qt.KeyboardModifier.NoModifier
                    QTest.mouseClick(
                        view.viewport(), Qt.MouseButton.LeftButton, modifier, view.visualRect(index).center()
                    )
                add.click()
                self.assertEqual(picker.result(), QDialog.DialogCode.Accepted)
                return picker.result()

            with patch.object(Path, "home", return_value=root), patch.object(QDialog, "exec", pick_sources):
                add_sources.click()
            sources = dialog.findChild(QListWidget)
            self.assertCountEqual([Path(sources.item(row).text()) for row in range(sources.count())], paths)
            for row in range(sources.count()):
                item = sources.item(row)
                item.setSelected(Path(item.text()) in (files[1], other_folder))
            remove.click()
            self.assertCountEqual(
                [Path(sources.item(row).text()) for row in range(sources.count())], [files[0], folder]
            )
            self.assertEqual(dialog.remote_path.text(), ".")

            def cancel(box):
                box.checkBox().setChecked(True)
                return QMessageBox.StandardButton.Cancel

            with patch.object(QMessageBox, "exec", cancel):
                transfer_button.click()
            self.assertIsNone(dialog.transfer)
            self.assertFalse(dialog.skip_warning)

            def confirm(box):
                self.assertIn(strings.SFTP_OVERWRITE_WARNING, box.text())
                self.assertIn("2 selected items", box.text())
                self.assertCountEqual(list(map(Path, box.detailedText().splitlines())), [files[0], folder])
                checkbox = box.checkBox()
                self.assertEqual(checkbox.text(), strings.SFTP_SKIP_TRANSFER_WARNING)
                self.assertFalse(checkbox.isChecked())
                checkbox.setChecked(True)
                return QMessageBox.StandardButton.Yes

            with patch.object(QMessageBox, "exec", confirm):
                transfer_button.click()
            self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)
            self.assertCountEqual(list(map(Path, dialog.transfer.sources)), [files[0], folder])
            self.assertTrue(dialog.skip_warning)

    def test_sftp_upload_drop_queues_mixed_local_paths_without_starting_a_transfer(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            file = root / "report #1.txt"
            file.touch()
            folder = root / "local folder"
            folder.mkdir()
            dialog = SFTPTransferDialog(None, "Example", upload=True)
            self.addCleanup(dialog.deleteLater)
            dialog.show()
            self.addCleanup(dialog.close)
            sources = dialog.findChild(QListWidget)
            viewport = sources.viewport()
            hint = viewport.findChild(QLabel)
            self.assertIsNotNone(hint)
            self.assertEqual(hint.text(), strings.SFTP_DROP_SOURCES_HINT)
            self.assertTrue(hint.isVisibleTo(dialog))
            self.assertTrue(viewport.rect().contains(hint.geometry()))
            form = dialog.findChild(QFormLayout)
            label_edges = [form.itemAt(row, QFormLayout.ItemRole.LabelRole).geometry().right() for row in range(3)]
            self.assertEqual(len(set(label_edges)), 1)

            pos = viewport.rect().center()
            actions = Qt.DropAction.CopyAction | Qt.DropAction.MoveAction
            button, modifier = Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ShiftModifier
            external_url = QUrl("https://example.invalid/report.txt")
            mime = QMimeData()
            mime.setUrls([external_url])
            enter = QDragEnterEvent(pos, actions, mime, button, modifier)
            QApplication.sendEvent(viewport, enter)
            self.assertFalse(enter.isAccepted())
            self.assertEqual(sources.count(), 0)

            local_file = QUrl.fromLocalFile(file.as_posix())
            mime.setUrls([local_file, QUrl.fromLocalFile(folder.as_posix()), local_file, external_url])
            for event in (
                QDragEnterEvent(pos, actions, mime, button, modifier),
                QDragMoveEvent(pos, actions, mime, button, modifier),
                QDropEvent(QPointF(pos), actions, mime, button, modifier),
            ):
                QApplication.sendEvent(viewport, event)
                self.assertTrue(event.isAccepted())
                self.assertEqual(event.dropAction(), Qt.DropAction.CopyAction)

            self.assertEqual([Path(sources.item(row).text()) for row in range(sources.count())], [file, folder])
            self.assertIsNone(dialog.transfer)
            self.assertFalse(hint.isVisibleTo(dialog))

            sources.selectAll()
            remove = next(
                button for button in dialog.findChildren(QPushButton) if button.text().endswith(strings.REMOVE)
            )
            remove.click()
            self.assertEqual(sources.count(), 0)
            self.assertTrue(hint.isVisibleTo(dialog))

    def test_sftp_skip_warning_does_not_skip_path_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            dialog = SFTPTransferDialog(None, "Example", upload=False, skip_warning=True)
            self.addCleanup(dialog.deleteLater)
            dialog.local_path.setText(directory)
            buttons = dialog.findChild(QDialogButtonBox)
            transfer_button = buttons.button(QDialogButtonBox.StandardButton.Ok)
            self.assertTrue(all(button.icon().isNull() for button in buttons.buttons()))
            with patch.object(QMessageBox, "exec") as confirmation:
                dialog.remote_path.setText("./")
                transfer_button.click()
                self.assertIsNone(dialog.transfer)
                self.assertEqual(dialog.error.text(), strings.SFTP_NAMED_SOURCE)
                dialog.remote_path.setText("folder/")
                transfer_button.click()
            confirmation.assert_not_called()
            self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)

    def test_ec2_sftp_transfer_preserves_the_route_captured_before_the_dialog(self):
        self.select("ec2", {"Instance ID": "i-123", "State": "running", "Name": "Example"})
        self.app.settings["ssh"] = dict(DEFAULT_SETTINGS["ssh"], enabled=True, port=2200)
        self.app._sftp_bin = "resolved-sftp"
        self.app._ensure_aws_cli_path = Mock(return_value=os.path.abspath("aws.exe"))
        settings_store.update_raw_settings({"ssh": {"port": 2200}})

        def inspect_dialog():
            self.app.get_profile_region.return_value = ("other-profile", "other-region")
            return QDialog.DialogCode.Accepted

        with (
            patch("aws_connect.app.resolve_ssh_path", return_value="resolved-ssh"),
            patch("aws_connect.app.SFTPTransferDialog") as dialog,
        ):
            dialog.return_value.exec.side_effect = inspect_dialog
            dialog.return_value.transfer.checked_batch.return_value = "progress\nget -- report.txt\n"
            dialog.return_value.skip_warning = True
            self.app.ec2_transfer_sftp(upload=False)
            dialog.assert_called_once_with(self.app, "Example", upload=False, skip_warning=False)
            self.assertEqual(
                settings_store.load_raw_settings()["ssh"], {"port": 2200, "sftp_skip_transfer_warning": True}
            )
            self.app.ec2_transfer_sftp(upload=True)
            dialog.assert_called_with(self.app, "Example", upload=True, skip_warning=True)

        first = self.app._start_worker.call_args_list[0]
        work, launch = first.args[:2]
        self.assertEqual(first.kwargs["context"], ("profile", "region"))
        self.assertFalse(first.kwargs["handle_auth"])
        launch(work())
        batch = self.app.run_command_in_new_terminal.call_args.args[0]
        proxy = next(arg for arg in batch.argv if arg.startswith("ProxyCommand="))
        self.assertIn("--profile=profile", proxy)
        self.assertIn("--region=region", proxy)
        self.assertIn("--target i-123", proxy)
        self.assertEqual(batch.text, "progress\nget -- report.txt\n")
        self.app.run_command_in_new_terminal.assert_called_once_with(batch, terminal_title="Example")

    def test_context_actions_mirror_buttons(self):
        for name in (
            "start_ec2_button",
            "stop_ec2_button",
            "ec2_connect_button",
            "ec2_port_forward_button",
            "start_rds_button",
            "stop_rds_button",
            "rds_port_forward_button",
            "ecs_connect_button",
            "eks_connect_button",
        ):
            for enabled in (False, True):
                with self.subTest(button=name, enabled=enabled):
                    button = getattr(self.app, name)
                    button.setEnabled(enabled)
                    menu = QMenu()
                    self.app._add_resource_action(menu, "Action", Mock(), button)
                    self.assertEqual(menu.actions()[0].isEnabled(), enabled)
                    self.app._add_resource_action(menu, "Action", Mock(), button, False)
                    self.assertFalse(menu.actions()[1].isEnabled())

    def test_double_click_signals_cannot_bypass_disabled_actions(self):
        with patch("aws_connect.app.QMessageBox.warning") as warning:
            self.select("ec2", {"Instance ID": "i-1", "State": "stopped"})
            self.app.ec2_tree.itemDoubleClicked.connect(self.app.ec2_connect_to_instance)
            self.app.ec2_tree.itemDoubleClicked.emit(self.app.ec2_tree.topLevelItem(0), 0)
            self.select("rds", {"DB identifier": "db-1", "Status": "stopped"})
            self.app.rds_tree.itemDoubleClicked.connect(self.app.rds_open_port_forward)
            self.app.rds_tree.itemDoubleClicked.emit(self.app.rds_tree.topLevelItem(0), 0)
            warning.assert_not_called()
        self.app.run_command_in_new_terminal.assert_not_called()
        self.app._open_port_forward_dialog.assert_not_called()
        self.app._open_ec2_picker_for_rds.assert_not_called()

    def test_fetch_retains_private_capability_metadata(self):
        with patch("aws_connect.aws.session.boto3.Session") as session:
            paginator = session.return_value.client.return_value.get_paginator.return_value
            paginator.paginate.return_value = [
                {
                    "Reservations": [
                        {
                            "Instances": [
                                {
                                    "InstanceId": "i-1",
                                    "State": {"Name": "running"},
                                    "InstanceType": "m5.large",
                                    "RootDeviceType": "instance-store",
                                }
                            ]
                        }
                    ]
                }
            ]
            ec2_base = self.app._fetch_ec2_items("profile", "region")[0]["base"]
            self.assertFalse(self.app._ec2_action_allowed(ec2_base, "stop"))
            paginator.paginate.return_value = [
                {
                    "DBInstances": [
                        {
                            "DBInstanceIdentifier": "db-1",
                            "DBInstanceStatus": "available",
                            "Engine": "postgres",
                            "DBClusterIdentifier": "cluster",
                            "MultiAZ": True,
                            "ReadReplicaSourceDBInstanceIdentifier": "source",
                            "ReadReplicaSourceDBClusterIdentifier": "source-cluster",
                            "ReadReplicaDBInstanceIdentifiers": ["replica"],
                            "ReadReplicaDBClusterIdentifiers": ["replica-cluster"],
                        }
                    ]
                }
            ]
            self.app.rds_refresh_view()
            rds_base = self.app._start_worker.call_args.args[0]()[0]["base"]
        self.assertEqual(rds_base["_cluster_id"], "cluster")
        self.assertEqual(rds_base["_replica_source"], "source")
        self.assertEqual(rds_base["_replica_source_cluster"], "source-cluster")
        self.assertEqual(rds_base["_replicas"], ["replica", "replica-cluster"])
        self.assertTrue(rds_base["_multi_az"])

    def test_bulk_handlers_submit_only_eligible_ids(self):
        for resource, identity, state_key, active in (
            ("ec2", "Instance ID", "State", "running"),
            ("rds", "DB identifier", "Status", "available"),
        ):
            for action, expected in (("start", "stopped-id"), ("stop", "active-id")):
                with self.subTest(resource=resource, action=action):
                    self.select(
                        resource,
                        {identity: "stopped-id", state_key: "stopped"},
                        {identity: "active-id", state_key: active},
                    )
                    self.app._start_bulk_resource_action.reset_mock()
                    getattr(self.app, f"{resource}_{action}_instance")()
                    args = self.app._start_bulk_resource_action.call_args.args
                    self.assertEqual(args[:3], (resource, action, [expected]))
                    if action == "start":
                        self.app._confirm_bulk_action.assert_called_with("Start", 1)
                    else:
                        self.assertEqual(self.app._confirm_stop_action.call_args.args[1], [expected])
                    with patch("aws_connect.aws.session.boto3.Session") as session:
                        args[3]()
                        client = session.return_value.client.return_value
                        operation = getattr(
                            client, f"{action}_instances" if resource == "ec2" else f"{action}_db_instance"
                        )
                        operation.assert_called_once_with(
                            **({"InstanceIds": [expected]} if resource == "ec2" else {"DBInstanceIdentifier": expected})
                        )

    def test_ineligible_and_busy_handlers_are_silent(self):
        with patch("aws_connect.app.QMessageBox.warning") as warning:
            for resource, identity, state_key in (
                ("ec2", "Instance ID", "State"),
                ("rds", "DB identifier", "Status"),
            ):
                for bases in ([], [{identity: "1", state_key: "stopping"}]):
                    self.select(resource, *bases)
                    for action in ("start", "stop"):
                        getattr(self.app, f"{resource}_{action}_instance")()
                self.select(resource, {identity: "1", state_key: "stopped"})
                self.app._bulk_actions_in_progress.add(resource)
                getattr(self.app, f"{resource}_start_instance")()
            self.app.ec2_connect_to_instance(None, None)
            self.app.ec2_copy_connect_command()
            warning.assert_not_called()
        self.app._confirm_bulk_action.assert_not_called()
        self.app._confirm_stop_action.assert_not_called()
        self.app._start_bulk_resource_action.assert_not_called()
        self.app.run_command_in_new_terminal.assert_not_called()
        self.app._copy_connect_commands.assert_not_called()

    def test_port_forward_single_selection_guards(self):
        with patch("aws_connect.app.QMessageBox.warning") as warning:
            for resource, identity, state_key, active in (
                ("ec2", "Instance ID", "State", "running"),
                ("rds", "DB identifier", "Status", "available"),
            ):
                handler = getattr(self.app, f"{resource}_open_port_forward")
                for states in ([], ["stopped"], [active, active], [active, "stopped"]):
                    self.select(
                        resource,
                        *[
                            {identity: str(index), state_key: state, "Endpoint": "db.example"}
                            for index, state in enumerate(states)
                        ],
                    )
                    handler()
                self.app._open_port_forward_dialog.assert_not_called()
                self.app._open_ec2_picker_for_rds.assert_not_called()
                self.select(resource, {identity: "valid-id", state_key: active, "Endpoint": "db.example"})
                handler()
                self.app._open_port_forward_dialog.assert_called_once()
                self.app._open_port_forward_dialog.reset_mock()
                self.app._open_ec2_picker_for_rds.reset_mock()
            warning.assert_not_called()

    def test_mixed_selection_filters_targets(self):
        for resource, identity, state_key, active in (
            ("ec2", "Instance ID", "State", "running"),
            ("rds", "DB identifier", "Status", "available"),
        ):
            with self.subTest(resource=resource):
                self.select(
                    resource, {identity: "stopped-id", state_key: "stopped"}, {identity: "active-id", state_key: active}
                )
                for action, target in (("start", "stopped-id"), ("stop", "active-id")):
                    items = self.app._selected_action_items(resource, action)
                    self.assertEqual(
                        [item.data(0, Qt.ItemDataRole.UserRole)["base"][identity] for item in items], [target]
                    )
                getattr(self.app, f"{resource}_tree").clearSelection()
                self.assertEqual(self.app._selected_action_items(resource, "start"), [])


if __name__ == "__main__":
    unittest.main()
