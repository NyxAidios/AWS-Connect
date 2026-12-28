import json
import os
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from threading import Event, get_ident
from types import MethodType
from unittest.mock import Mock, PropertyMock, call, patch

from PyQt6.QtCore import QCoreApplication, QEvent, QModelIndex, Qt
from PyQt6.QtTest import QSignalSpy
from PyQt6.QtWidgets import (
    QAbstractButton,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTabWidget,
)

from aws_connect import app as app_module
from aws_connect import constants, settings_store, terminals
from aws_connect.qt import terminal_availability
from aws_connect.qt.about import AboutWidget
from aws_connect.qt.appearance import set_button_appearance
from aws_connect.qt.help import HelpDialog
from aws_connect.qt.ssh_settings import SSHSettingsTab
from aws_connect.qt.terminal_availability import TerminalAvailabilityController
from aws_connect.qt.widgets import TerminalListWidget
from qt_test_helpers import AppHarness, QtTestCase

ROOT = Path(__file__).resolve().parents[1]


class SettingsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name) / "config"
        self.file = self.directory / "settings.json"
        for name, value in (("settings_path", self.directory), ("settings_file", str(self.file))):
            patcher = patch.object(settings_store, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def write_settings(self, data):
        self.directory.mkdir(exist_ok=True)
        self.file.write_text(json.dumps(data), encoding="utf-8")

    def test_missing_settings_use_defaults(self):
        self.assertEqual(settings_store.load_raw_settings(), {})
        self.assertEqual(settings_store.load_terminal_priority(), constants.DEFAULT_TERMINAL_PRIORITY)
        self.assertEqual(settings_store.load_terminal_configs(), constants.DEFAULT_TERMINAL_CONFIGS)
        self.assertEqual(settings_store.load_sso_max_workers(), 8)

    def test_deep_update_preserves_unedited_nested_settings(self):
        original = {"aws": {"profile": "custom", "cli_path": "aws"}, "window": {"size": [900, 600]}}
        settings_store._deep_update(original, {"aws": {"region": "eu-west-1"}})
        self.assertEqual(original["aws"]["profile"], "custom")
        self.assertEqual(original["aws"]["region"], "eu-west-1")
        self.assertEqual(original["window"]["size"], [900, 600])

    def test_invalid_window_appearance_modes_use_defaults(self):
        harness = AppHarness()
        harness._configure_logging = Mock()
        harness.load_settings = Mock(
            return_value={
                "window": {
                    "button_appearance": ["text_only"],
                    "tab_appearance": "unknown",
                    "menu_appearance": "symbol_only",
                }
            }
        )
        with self.assertLogs(app_module.logger.name, level="WARNING") as warnings:
            harness.init_settings()
        self.assertEqual(harness.settings["window"]["button_appearance"], "symbol_and_text")
        self.assertEqual(harness.settings["window"]["tab_appearance"], "symbol_and_text")
        self.assertEqual(harness.settings["window"]["menu_appearance"], "symbol_and_text")
        self.assertIn("Invalid window.button_appearance", "\n".join(warnings.output))
        self.assertIn("Invalid window.tab_appearance", "\n".join(warnings.output))
        self.assertIn("Invalid window.menu_appearance", "\n".join(warnings.output))

    def test_configuration_settings_example_uses_current_nested_schema(self):
        guide = (ROOT / "CONFIGURATION.md").read_text(encoding="utf-8")
        self.assertIn("## Advanced Settings\n", guide)
        configuration = guide.split("## Advanced Settings\n", 1)[1].split("\n## ", 1)[0]
        self.assertIn("```json\n", configuration)
        example = configuration.split("```json\n", 1)[1].split("```", 1)[0]
        try:
            settings = json.loads(example)
        except json.JSONDecodeError as error:
            self.fail(f"Invalid settings example in CONFIGURATION.md: {error}")
        self.assertIsInstance(settings, dict)
        self.assertTrue(settings)
        for category, values in settings.items():
            with self.subTest(category=category):
                self.assertIn(category, constants.DEFAULT_SETTINGS)
                self.assertIsInstance(values, dict)
                for key, value in values.items():
                    with self.subTest(key=key):
                        self.assertIn(key, constants.DEFAULT_SETTINGS[category])
                        self.assertIs(type(value), type(constants.DEFAULT_SETTINGS[category][key]))
        project_readme = (ROOT / "aws_connect/project/README.md").read_text(encoding="utf-8")
        self.assertIn("](../../CONFIGURATION.md)", project_readme)

    def test_saved_updates_are_indented_and_preserve_customizations(self):
        self.write_settings({"window": {"size": [1234, 700]}, "aws": {"profile": "custom"}})
        settings_store.update_raw_settings({"aws": {"region": "eu-west-1"}})
        self.assertIn('\n  "window"', self.file.read_text(encoding="utf-8"))
        data = settings_store.load_raw_settings()
        self.assertEqual(data["window"]["size"], [1234, 700])
        self.assertEqual(data["aws"]["profile"], "custom")

    def test_s3_item_order_defaults_and_saved_modes(self):
        harness = AppHarness()
        harness._configure_logging = Mock()
        with (
            patch.object(app_module, "settings_path", self.directory),
            patch.object(settings_store.shutil, "which", return_value=None),
        ):
            for s3_settings, expected in (
                ({}, "mixed"),
                ({"item_order": "folders_first"}, "folders_first"),
                ({"item_order": "files_first"}, "files_first"),
                ({"item_order": "mixed"}, "mixed"),
            ):
                with self.subTest(s3_settings=s3_settings):
                    harness.load_settings = Mock(
                        return_value={
                            "s3": {"enabled": False, "max_concurrent_transfers": 3, **s3_settings},
                        }
                    )
                    harness.init_settings()
                    self.assertEqual(harness.settings["s3"]["item_order"], expected)
                    self.assertFalse(harness.settings["s3"]["enabled"])
                    self.assertEqual(harness.settings["s3"]["max_concurrent_transfers"], 3)

    def test_invalid_s3_item_order_warns_and_uses_mixed(self):
        harness = AppHarness()
        harness._configure_logging = Mock()
        with (
            patch.object(app_module, "settings_path", self.directory),
            patch.object(app_module, "settings_file", str(self.file)),
            patch.object(settings_store.shutil, "which", return_value=None),
        ):
            for value in ("invalid", None, ["folders_first"]):
                with self.subTest(value=value):
                    harness.load_settings = Mock(return_value={"s3": {"item_order": value}})
                    with self.assertLogs(level="WARNING") as captured:
                        harness.init_settings()
                    self.assertEqual(harness.settings["s3"]["item_order"], "mixed")
                    self.assertIn(str(self.file), " ".join(captured.output))
                    self.assertIn("s3.item_order", " ".join(captured.output))

    def test_s3_preferences_survive_save_and_reload(self):
        self.directory.mkdir()
        harness = AppHarness()
        harness.settings = deepcopy(constants.DEFAULT_SETTINGS)
        harness.settings["s3"].update(
            item_order="files_first",
            max_concurrent_transfers=3,
            default_download_dir=str(self.directory),
        )
        column_prefs = {"sort_column": "Size", "sort_ascending": False, "hidden_columns": ["Storage Class"]}
        harness.settings["resources"]["column_prefs"]["s3"] = column_prefs
        harness._current_profile_name = Mock(return_value="profile")
        harness.region_combo = Mock()
        harness.region_combo.currentIndex.return_value = 0
        harness.region_combo.itemData.return_value = "eu-west-1"
        with (
            patch.object(app_module, "settings_file", str(self.file)),
            patch.object(app_module, "settings_path", self.directory),
            patch.object(settings_store.shutil, "which", return_value=None),
        ):
            harness.save_settings()
            self.assertEqual(settings_store.load_raw_settings()["s3"], harness.settings["s3"])
            reopened = AppHarness()
            reopened._configure_logging = Mock()
            reopened.init_settings()
        self.assertEqual(reopened.settings["s3"], harness.settings["s3"])
        self.assertEqual(reopened.settings["resources"]["column_prefs"]["s3"], column_prefs)

    def test_ssh_is_opt_in_and_saved_preferences_survive_reload(self):
        self.write_settings({"aws": {"profile": "legacy"}, "eks": {"enabled": False}})
        harness = AppHarness()
        harness._configure_logging = Mock()
        harness._current_profile_name = Mock(return_value="profile")
        harness.region_combo = Mock()
        harness.region_combo.currentIndex.return_value = 0
        harness.region_combo.itemData.return_value = "eu-west-1"
        with (
            patch.object(app_module, "settings_file", str(self.file)),
            patch.object(app_module, "settings_path", self.directory),
            patch.object(settings_store.shutil, "which", return_value="ssh") as lookup,
        ):
            harness.init_settings()
            self.assertFalse(harness.settings["ssh"]["enabled"])
            self.assertEqual(harness.settings["ssh"]["port"], 22)
            self.assertFalse(harness.settings["ssh"]["sftp_skip_transfer_warning"])
            lookup.assert_not_called()
            harness.settings["ssh"].update(
                enabled=True,
                use_by_default=True,
                user="ec2-user",
                port=2200,
                ssh_path="custom-ssh",
                sftp_path="custom-sftp",
                sftp_skip_transfer_warning=True,
                identity_file="my key",
                extra_options="-o ServerAliveInterval=30",
            )
            expected = harness.settings["ssh"].copy()
            harness.save_settings()
            harness.init_settings()
        self.assertEqual(harness.settings["ssh"], expected)

    def test_port_forward_preferences_survive_save_and_reload(self):
        self.directory.mkdir()
        harness = AppHarness()
        harness.settings = deepcopy(constants.DEFAULT_SETTINGS)
        harness._current_profile_name = Mock(return_value="profile")
        harness.region_combo = Mock()
        harness.region_combo.currentIndex.return_value = 0
        harness.region_combo.itemData.return_value = "eu-west-1"
        with (
            patch.object(app_module, "settings_file", str(self.file)),
            patch.object(app_module, "settings_path", self.directory),
            patch.object(settings_store.shutil, "which", return_value=None),
        ):
            for enabled in (False, True):
                with self.subTest(enabled=enabled):
                    harness.settings["port_forward"]["auto_restart_default"] = enabled
                    expected = deepcopy(harness.settings["port_forward"])
                    harness.save_settings()
                    self.assertEqual(settings_store.load_raw_settings().get("port_forward"), expected)
                    reopened = AppHarness()
                    reopened._configure_logging = Mock()
                    reopened.init_settings()
                    self.assertEqual(reopened.settings["port_forward"], expected)

    def test_update_creates_parent_directory(self):
        settings_store.update_raw_settings({"aws": {"profile": "new"}})
        self.assertEqual(settings_store.load_raw_settings()["aws"]["profile"], "new")

    def test_corrupt_json_warns_with_source_and_returns_empty(self):
        self.directory.mkdir()
        self.file.write_text("{broken", encoding="utf-8")
        with self.assertLogs("aws_connect.settings_store", level="WARNING") as captured:
            self.assertEqual(settings_store.load_raw_settings(), {})
        self.assertIn(str(self.file), " ".join(captured.output))

    def test_non_mapping_json_is_rejected(self):
        for value in ([], None, "text", 42):
            with self.subTest(value=value):
                self.write_settings(value)
                with self.assertLogs("aws_connect.settings_store", level="WARNING"):
                    self.assertEqual(settings_store.load_raw_settings(), {})
                self.assertEqual(settings_store.load_terminal_configs(), constants.DEFAULT_TERMINAL_CONFIGS)

    def test_legacy_terminal_priority_is_preserved(self):
        self.write_settings({"terminal": {"priority": ["konsole", "custom"]}})
        configs = settings_store.load_terminal_configs()
        self.assertEqual([entry["name"] for entry in configs], ["konsole", "custom"])
        self.assertEqual(configs[0]["title_args"], "-p LocalTabTitleFormat={title}")

    def test_kitty_defaults_match_platforms_and_cli_contract(self):
        for platform in ("linux", "darwin"):
            with self.subTest(platform=platform), patch.object(constants.sys, "platform", platform):
                configs = constants.get_default_terminal_configs()
                kitty = next(config for config in configs if config["name"] == "kitty")
                self.assertEqual(kitty, {"name": "kitty", "path": "", "exec_flag": "", "title_args": "--title={title}"})
        with patch.object(constants.sys, "platform", "win32"):
            self.assertNotIn("kitty", constants.get_default_terminal_priority())

    def test_ghostty_linux_defaults_include_exec_and_title_arguments(self):
        with patch.object(constants.sys, "platform", "linux"):
            configs = constants.get_default_terminal_configs()
            names = [config["name"] for config in configs]
            self.assertIn("ghostty", names)
            ghostty = next(config for config in configs if config["name"] == "ghostty")
            self.assertEqual(
                ghostty, {"name": "ghostty", "path": "", "exec_flag": "-e", "title_args": "--title={title}"}
            )
        with patch.object(constants.sys, "platform", "win32"):
            self.assertNotIn("ghostty", constants.get_default_terminal_priority())

    def test_added_terminal_defaults_match_supported_platforms(self):
        for platform, expected in (
            ("linux", ["alacritty", "wezterm", "foot", "tilix", "tabby"]),
            ("darwin", ["alacritty", "wezterm", "tabby"]),
            ("win32", ["wezterm", "alacritty", "tabby"]),
        ):
            with self.subTest(platform=platform), patch.object(constants.sys, "platform", platform):
                configs = constants.get_default_terminal_configs()
                added = [
                    config["name"]
                    for config in configs
                    if config["name"] in ("wezterm", "alacritty", "foot", "tilix", "tabby")
                ]
                self.assertCountEqual(added, expected)

    def test_more_terminal_defaults_match_platforms_and_cli_contracts(self):
        expected_flags = {
            "monstar": "-e",
            "ptyxis": "--standalone --new-window --",
            "contour": "terminal execute",
            "qterminal": "-e",
        }
        for platform, names in (
            ("linux", ["monstar", "ptyxis", "contour", "qterminal"]),
            ("darwin", ["contour"]),
            ("win32", ["contour"]),
        ):
            with self.subTest(platform=platform), patch.object(constants.sys, "platform", platform):
                configs = constants.get_default_terminal_configs()
                added = [config for config in configs if config["name"] in expected_flags]
                self.assertCountEqual([config["name"] for config in added], names)
                for config in added:
                    self.assertEqual(config["exec_flag"], expected_flags[config["name"]])
                    expected_title = "--title={title}" if config["name"] in ("monstar", "ptyxis") else ""
                    self.assertEqual(config["title_args"], expected_title)

    def test_kitty_legacy_priority_inherits_flags_and_titles_without_rewriting(self):
        terminal = {"priority": ["kitty", "custom"]}
        self.write_settings({"terminal": terminal})
        configs = settings_store.load_terminal_configs()
        self.assertEqual([config["name"] for config in configs], ["kitty", "custom"])
        self.assertEqual(configs[0], {"name": "kitty", "path": "", "exec_flag": "", "title_args": "--title={title}"})
        self.assertEqual(settings_store.load_raw_settings()["terminal"], terminal)

    def test_terminal_customizations_are_not_replaced(self):
        config = {"name": "konsole", "path": "/custom/konsole", "exec_flag": "--custom"}
        kitty = {"name": "kitty", "path": "/custom/kitty", "exec_flag": "--", "title_args": ""}
        ghostty = {"name": "ghostty", "path": "/custom/ghostty", "exec_flag": "-e", "title_args": ""}
        added = [
            {"name": name, "path": f"/custom/{name}", "exec_flag": "--custom", "title_args": ""}
            for name in ("wezterm", "alacritty", "foot", "tilix", "tabby", "monstar", "ptyxis", "contour", "qterminal")
        ]
        for configs in ([config], [config, kitty], [kitty, config], [ghostty, config], [config, ghostty, kitty], added):
            with self.subTest(configs=configs):
                self.write_settings({"terminal": {"configs": configs}})
                self.assertEqual(settings_store.load_terminal_configs(), configs)
                self.assertEqual(settings_store.load_raw_settings()["terminal"]["configs"], configs)

    def test_worker_count_is_clamped_or_defaulted(self):
        for value, expected in ((0, 1), (-5, 1), ("12", 12), ("broken", 8), (None, 8)):
            with self.subTest(value=value):
                self.write_settings({"aws": {"sso_max_workers": value}})
                self.assertEqual(settings_store.load_sso_max_workers(), expected)

    def test_cli_resolution_precedence(self):
        with (
            patch.object(settings_store, "is_valid_aws_cli_path", return_value=True),
            patch.object(settings_store.shutil, "which", return_value="path-aws") as lookup,
        ):
            self.assertEqual(
                settings_store.resolve_aws_cli_path(settings={"aws": {"cli_path": "configured"}}), "configured"
            )
            lookup.assert_not_called()

    def test_cli_prompt_persists_only_selected_valid_path(self):
        with (
            patch.object(settings_store.shutil, "which", return_value=None),
            patch.object(settings_store, "prompt_for_aws_cli_path", return_value="selected"),
        ):
            self.assertEqual(settings_store.resolve_aws_cli_path(settings={}, persist=True), "selected")
        self.assertEqual(settings_store.load_raw_settings()["aws"]["cli_path"], "selected")

    def test_cli_cancel_does_not_write_settings(self):
        with (
            patch.object(settings_store.shutil, "which", return_value=None),
            patch.object(settings_store, "prompt_for_aws_cli_path", return_value=""),
        ):
            self.assertEqual(settings_store.resolve_aws_cli_path(settings={}, persist=True), "")
        self.assertFalse(self.file.exists())


class SettingsDialogTests(QtTestCase):
    def setUp(self):
        self.window = QMainWindow()
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.finish_availability)
        self.window.settings = deepcopy(constants.DEFAULT_SETTINGS)
        self.window.settings["eks"]["enabled"] = False
        self.window.settings["logging"].pop("file")
        self.window.settings["aws"].update(profile="saved-profile", region="eu-west-1")
        self.window.settings["window"].update(size=[1100, 700], tab_order=["s3", "ec2"], active_tab="s3")
        self.window.settings["resources"]["column_prefs"]["ec2"] = {"visible": ["Name"]}
        self.window.get_profile_region = Mock(return_value=("saved-profile", "eu-west-1"))
        self.window._is_s3_enabled = lambda: self.window.settings["s3"]["enabled"]
        self.window._eks_items_data = {"cluster": ["loaded-cluster"]}
        for name in (
            "_configure_logging",
            "save_settings",
            "_update_tray_state",
            "_apply_eks_tab_visibility",
            "_apply_s3_tab_visibility",
            "_apply_ec2_connection_settings",
            "s3_refresh_view",
        ):
            setattr(self.window, name, Mock())

    def finish_availability(self):
        controller = getattr(self.window, "_terminal_availability", None)
        if controller is not None:
            controller.stop()
            if controller.busy:
                self.assertTrue(QSignalSpy(controller.settled).wait(5000))

    def open_dialog(self, inspect_dialog, kubectl=None, ssh=None):
        with (
            patch.object(QDialog, "exec", inspect_dialog),
            patch.object(
                settings_store.shutil,
                "which",
                side_effect=lambda name: {"kubectl": kubectl, "ssh": ssh, "ssh.exe": ssh}.get(name),
            ),
            patch.object(app_module.subprocess, "run", return_value=Mock(stdout="mock version", stderr="")),
        ):
            app_module.AWSConnectAppQt.open_settings_dialog(self.window)

    def reset_button(self, dialog, label):
        return next(button for button in dialog.findChildren(QPushButton) if button.text().endswith(label))

    def editable_inputs(self, tab):
        return [
            widget
            for widget in tab.findChildren(QLineEdit)
            if not widget.isReadOnly() and not isinstance(widget.parentWidget(), QSpinBox)
        ]

    def tab_state(self, tab):
        return {
            "checkboxes": [widget.isChecked() for widget in tab.findChildren(QCheckBox)],
            "combos": [widget.currentData() for widget in tab.findChildren(QComboBox)],
            "inputs": [(widget.text(), widget.isEnabled()) for widget in self.editable_inputs(tab)],
            "spinners": [(widget.value(), widget.isEnabled()) for widget in tab.findChildren(QSpinBox)],
            "terminals": [widget.get_configs() for widget in tab.findChildren(TerminalListWidget)],
        }

    def customize_tab(self, tab):
        for widget in tab.findChildren(QCheckBox):
            widget.setChecked(not widget.isChecked())
        for widget in tab.findChildren(QComboBox):
            widget.setCurrentIndex((widget.currentIndex() + 1) % widget.count())
        for widget in self.editable_inputs(tab):
            widget.setText("custom value")
        for widget in tab.findChildren(QSpinBox):
            widget.setValue(widget.value() + 1)
        for widget in tab.findChildren(TerminalListWidget):
            widget.set_configs([{"name": "custom", "path": "", "exec_flag": "--custom", "title_args": ""}])

    def test_current_tab_reset_preserves_other_pending_edits(self):
        original = deepcopy(self.window.settings)

        def inspect_dialog(dialog):
            tabs = dialog.findChild(QTabWidget)
            aws_tab = tabs.widget(1)
            workers = aws_tab.findChildren(QSpinBox)[0]
            remember_size = tabs.widget(0).findChildren(QCheckBox)[1]
            workers.setValue(32)
            remember_size.setChecked(False)
            tabs.setCurrentWidget(aws_tab)
            reset = next(
                (button for button in dialog.findChildren(QPushButton) if button.text().endswith("Reset This Tab")),
                None,
            )
            self.assertIsNotNone(reset)
            reset.click()
            self.assertEqual(workers.value(), constants.DEFAULT_SETTINGS["aws"]["sso_max_workers"])
            self.assertFalse(remember_size.isChecked())
            self.assertEqual(self.window.settings, original)
            dialog.reject()

        self.open_dialog(inspect_dialog)

    def test_apply_saves_only_the_current_tab_and_can_apply_a_reset(self):
        original = deepcopy(self.window.settings)
        self.window._current_profile_name = Mock(return_value=original["aws"]["profile"])
        self.window.region_combo = Mock(
            currentIndex=Mock(return_value=-1), currentText=Mock(return_value=original["aws"]["region"])
        )
        self.window.save_settings.side_effect = MethodType(app_module.AWSConnectAppQt.save_settings, self.window)

        def inspect_dialog(dialog):
            tabs = dialog.findChild(QTabWidget)
            aws_tab = tabs.widget(1)
            workers, bulk_threshold = aws_tab.findChildren(QSpinBox)
            auto_restart = aws_tab.findChildren(QCheckBox)[-1]
            ssh_tab = dialog.findChild(SSHSettingsTab)
            buttons = dialog.findChild(QDialogButtonBox)
            apply_button = buttons.button(QDialogButtonBox.StandardButton.Apply)
            self.assertIsNotNone(apply_button)
            finished = QSignalSpy(dialog.finished)
            tabs.setCurrentWidget(aws_tab)

            workers.setValue(32)
            bulk_threshold.setValue(42)
            auto_restart.setChecked(False)
            ssh_tab.enabled.setChecked(True)
            ssh_tab.ssh_path.setText("missing-ssh")
            apply_button.click()

            self.assertEqual(len(finished), 0)
            self.assertIs(tabs.currentWidget(), aws_tab)
            saved = settings_store.load_raw_settings()
            self.assertEqual(saved["aws"]["sso_max_workers"], 32)
            self.assertEqual(saved["resources"]["bulk_action_warning"]["threshold"], 42)
            self.assertEqual(saved["resources"]["column_prefs"], original["resources"]["column_prefs"])
            self.assertFalse(saved["port_forward"]["auto_restart_default"])
            self.assertEqual(saved["ssh"], original["ssh"])
            self.assertEqual(self.window.settings["aws"], saved["aws"])
            self.assertEqual(self.window.settings["ssh"], original["ssh"])
            self.assertTrue(ssh_tab.enabled.isChecked())
            self.assertEqual(ssh_tab.ssh_path.text(), "missing-ssh")

            self.reset_button(dialog, constants.strings.RESET_TAB).click()
            self.assertEqual(workers.value(), original["aws"]["sso_max_workers"])
            self.assertEqual(settings_store.load_raw_settings(), saved)
            apply_button.click()
            self.assertEqual(len(finished), 0)
            workers.setValue(40)
            buttons.button(QDialogButtonBox.StandardButton.Cancel).click()

        self.open_dialog(inspect_dialog)
        self.assertEqual(self.window.save_settings.call_count, 2)
        saved = settings_store.load_raw_settings()
        for category in ("aws", "resources", "port_forward", "ssh"):
            self.assertEqual(saved[category], original[category])
            self.assertEqual(self.window.settings[category], original[category])
        self.window._apply_ec2_connection_settings.assert_not_called()
        self.window._configure_logging.assert_not_called()

    def test_failed_apply_leaves_the_dialog_open_and_settings_unchanged(self):
        original = deepcopy(self.window.settings)
        self.window.save_settings.side_effect = PermissionError("read-only settings")

        def inspect_dialog(dialog):
            window_tab = dialog.findChild(QTabWidget).currentWidget()
            remember_size = window_tab.findChildren(QCheckBox)[1]
            remember_size.setChecked(False)
            buttons = dialog.findChild(QDialogButtonBox)
            finished = QSignalSpy(dialog.finished)
            with patch.object(QMessageBox, "warning") as warning:
                buttons.button(QDialogButtonBox.StandardButton.Apply).click()
            self.assertIn("read-only settings", warning.call_args.args[2])
            self.assertEqual(len(finished), 0)
            self.assertEqual(self.window.settings, original)
            self.assertFalse(remember_size.isChecked())
            self.window._update_tray_state.assert_not_called()

            self.window.save_settings.side_effect = None
            buttons.button(QDialogButtonBox.StandardButton.Apply).click()
            self.assertFalse(self.window.settings["window"]["remember_size"])
            buttons.button(QDialogButtonBox.StandardButton.Cancel).click()

        self.open_dialog(inspect_dialog)

    def test_each_editable_tab_reset_is_isolated(self):
        original = deepcopy(self.window.settings)
        for selected_index in range(7):
            with self.subTest(tab=selected_index):

                def inspect_dialog(dialog):
                    tabs = dialog.findChild(QTabWidget)
                    editable_tabs = [tabs.widget(index) for index in range(tabs.count())]
                    defaults = [self.tab_state(tab) for tab in editable_tabs]
                    for tab in editable_tabs:
                        self.customize_tab(tab)
                    expected = [self.tab_state(tab) for tab in editable_tabs]
                    expected[selected_index] = defaults[selected_index]
                    tabs.setCurrentIndex(selected_index)
                    with patch.object(QMessageBox, "question") as confirmation:
                        self.reset_button(dialog, "Reset This Tab").click()
                    confirmation.assert_not_called()
                    self.assertEqual([self.tab_state(tab) for tab in editable_tabs], expected)
                    self.assertEqual(self.window.settings, original)
                    dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Cancel).click()

                self.open_dialog(inspect_dialog)
        self.window.save_settings.assert_not_called()

    def test_all_reset_requires_confirmation_and_preserves_saved_settings(self):
        original = deepcopy(self.window.settings)

        def inspect_dialog(dialog):
            tabs = dialog.findChild(QTabWidget)
            editable_tabs = [tabs.widget(index) for index in range(tabs.count())]
            defaults = [self.tab_state(tab) for tab in editable_tabs]
            for tab in editable_tabs:
                self.customize_tab(tab)
            customized = [self.tab_state(tab) for tab in editable_tabs]
            tabs.setCurrentIndex(tabs.count() - 1)
            reset_all = self.reset_button(dialog, "Reset All Settings")
            self.assertTrue(reset_all.isEnabled())
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No) as confirmation:
                reset_all.click()
            confirmation.assert_called_once_with(
                dialog,
                constants.strings.RESET_ALL,
                constants.strings.RESET_ALL_CONFIRMATION,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            self.assertEqual([self.tab_state(tab) for tab in editable_tabs], customized)
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
                reset_all.click()
            self.assertEqual([self.tab_state(tab) for tab in editable_tabs], defaults)
            self.assertEqual(self.window.settings, original)
            dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Cancel).click()

        self.open_dialog(inspect_dialog)
        self.assertEqual(self.window.settings, original)
        self.window.save_settings.assert_not_called()

    def test_settings_contains_only_editable_tabs(self):
        def inspect_dialog(dialog):
            tabs = dialog.findChild(QTabWidget)
            reset = self.reset_button(dialog, "Reset This Tab")
            self.assertEqual(
                [tabs.tabText(index) for index in range(tabs.count())],
                ["Window", "AWS", "EKS", "S3", "Bookmarks", "SSH", "Terminal", "Logging"],
            )
            for index in range(tabs.count()):
                tabs.setCurrentIndex(index)
                self.assertTrue(reset.isEnabled())
            dialog.reject()

        self.open_dialog(inspect_dialog)

    def test_window_appearance_applies_live_and_persists_independently(self):
        emojis, strings = constants.emojis, constants.strings
        app_class = app_module.AWSConnectAppQt
        self.addCleanup(set_button_appearance, constants.DEFAULT_LABEL_APPEARANCE)
        with (
            patch.object(app_class, "_initialize_after_show"),
            patch.object(app_class, "new_aws_session"),
            patch.object(app_class, "_configure_logging"),
            patch.object(app_module, "detect_cli_path", return_value=None),
        ):
            window = app_class()
            self.addCleanup(window.deleteLater)
            help_dialog = HelpDialog()
            self.addCleanup(help_dialog.deleteLater)
            help_close = help_dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Close)
            tabs = window.tab_widget
            ecs = window.ecs_widget
            tabs.tabBar().moveTab(tabs.indexOf(ecs), 0)
            tabs.setCurrentWidget(ecs)
            window._set_tab_loading("ecs", True)
            self.assertEqual(window.refresh_button.text(), f"{emojis.REFRESH} {strings.REFRESH}")
            self.assertEqual(tabs.tabText(0), f"{emojis.STATUS_LOADING} {strings.ECS}")
            for button in (
                window.ecs_connect_button,
                window.eks_connect_button,
                window.bookmarks_widget.connect_button,
            ):
                self.assertEqual(button.text(), f"{emojis.CONNECT} Connect")

            def ec2_menu_labels(owner):
                menu = app_module.QMenu(owner)
                owner._populate_flat_menu(menu, "ec2", False)
                return [action.text() for action in menu.actions() if not action.isSeparator()]

            expected_text_only_menu = [
                "Connect",
                strings.PORT_FORWARD,
                "Start",
                "Stop",
                strings.COPY_AWS_COMMAND,
                strings.INFO,
            ]

            def inspect_dialog(dialog):
                window_page = dialog.findChild(QTabWidget).currentWidget()
                button_mode, tab_mode, menu_mode = window_page.findChildren(QComboBox)
                self.assertEqual(
                    [button_mode.itemText(index) for index in range(button_mode.count())],
                    ["Symbol only", "Text only", "Symbol and text"],
                )
                self.assertEqual(button_mode.currentText(), "Symbol and text")
                self.assertEqual(tab_mode.currentText(), "Symbol and text")
                self.assertEqual(
                    [menu_mode.itemText(index) for index in range(menu_mode.count())],
                    ["Symbol and text", "Text only"],
                )
                self.assertEqual(menu_mode.currentText(), "Symbol and text")
                reset_tab = self.reset_button(dialog, strings.RESET_TAB)
                reset_all = self.reset_button(dialog, strings.RESET_ALL)
                buttons = dialog.findChild(QDialogButtonBox)
                apply = buttons.button(QDialogButtonBox.StandardButton.Apply)
                finished = QSignalSpy(dialog.finished)

                button_mode.setCurrentIndex(button_mode.findData("symbol_only"))
                tab_mode.setCurrentIndex(tab_mode.findData("text_only"))
                menu_mode.setCurrentIndex(menu_mode.findData("text_only"))
                self.assertEqual(window.refresh_button.text(), f"{emojis.REFRESH} {strings.REFRESH}")
                self.assertEqual(ec2_menu_labels(window)[0], f"{emojis.CONNECT} Connect")
                apply.click()

                self.assertEqual(len(finished), 0)
                self.assertEqual(reset_tab.text(), emojis.RESET)
                self.assertEqual(reset_all.text(), "🔃")
                self.assertEqual(reset_all.toolTip(), strings.RESET_ALL)
                self.assertEqual(help_close.text(), emojis.CLOSE)
                self.assertEqual(help_close.accessibleName(), strings.CLOSE)
                self.assertEqual(window.help_button.shortcut().toString(), "F1")
                self.assertEqual(window.refresh_button.text(), emojis.REFRESH)
                self.assertIn("Refresh the ECS resource list", window.refresh_button.toolTip())
                self.assertIn("Ctrl-click to refresh all resources", window.refresh_button.toolTip())
                self.assertEqual(tabs.tabText(0), "ECS (loading…)")
                self.assertIs(tabs.currentWidget(), ecs)
                self.assertEqual(ec2_menu_labels(window), expected_text_only_menu)

                saved = settings_store.load_raw_settings()["window"]
                self.assertEqual((saved["button_appearance"], saved["tab_appearance"]), ("symbol_only", "text_only"))
                self.assertEqual(saved["menu_appearance"], "text_only")

                reset_tab.click()
                self.assertEqual(menu_mode.currentText(), "Symbol and text")
                self.assertEqual(ec2_menu_labels(window), expected_text_only_menu)

                button_mode.setCurrentIndex(button_mode.findData("text_only"))
                tab_mode.setCurrentIndex(tab_mode.findData("symbol_only"))
                menu_mode.setCurrentIndex(menu_mode.findData("text_only"))
                buttons.button(QDialogButtonBox.StandardButton.Save).click()
                self.assertEqual(len(finished), 1)

            with patch.object(QDialog, "exec", inspect_dialog):
                window.open_settings_dialog()

            self.assertEqual(window.refresh_button.text(), strings.REFRESH)
            self.assertEqual(tabs.tabText(0), f"{emojis.ECS} {emojis.STATUS_LOADING}")
            self.assertEqual(tabs.tabToolTip(0), "ECS (loading…)")
            self.assertEqual(tabs.tabBar().accessibleTabName(0), "ECS (loading…)")
            window._set_tab_loading("ecs", False)
            self.assertEqual(tabs.tabText(0), emojis.ECS)
            self.assertEqual(tabs.tabToolTip(0), strings.ECS)
            self.assertIs(tabs.currentWidget(), ecs)

            reopened = app_class()
            self.addCleanup(reopened.deleteLater)
            self.assertEqual(reopened.refresh_button.text(), strings.REFRESH)
            bookmarks_index = reopened.tab_widget.indexOf(reopened.bookmarks_widget)
            self.assertEqual(reopened.tab_widget.tabText(bookmarks_index), emojis.BOOKMARK)
            self.assertEqual(reopened.tab_widget.tabToolTip(bookmarks_index), strings.BOOKMARKS)
            self.assertEqual(ec2_menu_labels(reopened), expected_text_only_menu)

    def test_bookmark_settings_apply_and_reset_do_not_remove_the_saved_list(self):
        saved = [
            {
                "resource": "ec2",
                "kind": "instance",
                "profile": "saved-profile",
                "region": "eu-west-1",
                "path": ["i-bookmark"],
                "name": "Example",
            }
        ]
        self.window.settings["bookmarks"]["items"] = deepcopy(saved)
        self.window._current_profile_name = Mock(return_value="saved-profile")
        self.window.region_combo = Mock(currentIndex=Mock(return_value=-1), currentText=Mock(return_value="eu-west-1"))
        self.window.save_settings.side_effect = MethodType(app_module.AWSConnectAppQt.save_settings, self.window)

        def inspect_dialog(dialog):
            tabs = dialog.findChild(QTabWidget)
            tab = next(tabs.widget(index) for index in range(tabs.count()) if tabs.tabText(index) == "Bookmarks")
            tabs.setCurrentWidget(tab)
            connect, allow_ephemeral, confirm_removal = tab.findChildren(QCheckBox)
            self.assertFalse(connect.isChecked())
            self.assertFalse(allow_ephemeral.isChecked())
            self.assertTrue(confirm_removal.isChecked())
            connect.setChecked(True)
            allow_ephemeral.setChecked(True)
            confirm_removal.setChecked(False)
            buttons = dialog.findChild(QDialogButtonBox)
            apply = buttons.button(QDialogButtonBox.StandardButton.Apply)
            apply.click()
            self.assertEqual(
                self.window.settings["bookmarks"],
                {"connect_on_double_click": True, "allow_ephemeral": True, "confirm_removal": False, "items": saved},
            )
            self.assertFalse(settings_store.load_raw_settings()["bookmarks"]["confirm_removal"])
            self.reset_button(dialog, constants.strings.RESET_TAB).click()
            self.assertTrue(self.window.settings["bookmarks"]["allow_ephemeral"])
            apply.click()
            self.assertEqual(
                self.window.settings["bookmarks"],
                {"connect_on_double_click": False, "allow_ephemeral": False, "confirm_removal": True, "items": saved},
            )
            self.assertEqual(settings_store.load_raw_settings()["bookmarks"], self.window.settings["bookmarks"])
            dialog.reject()

        self.open_dialog(inspect_dialog)

    def test_ssh_settings_save_blocks_missing_client_and_invalid_options(self):
        original = deepcopy(self.window.settings)
        directory = Path(app_module.settings_file).parent
        suffix = ".exe" if os.name == "nt" else ""
        companion = directory / f"sftp{suffix}"
        companion.touch(mode=0o755)
        sftp = directory / "custom sftp.exe"
        sftp.touch(mode=0o755)

        def inspect_dialog(dialog):
            ssh_tab = dialog.findChild(SSHSettingsTab)
            ssh_tab.enabled.setChecked(True)
            save = dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Save)
            ssh_tab.ssh_path.setText("nonexistent-ssh")
            save.click()
            self.assertEqual(ssh_tab.error.text(), constants.strings.SSH_CLIENT_NOT_FOUND)
            self.assertIs(dialog.findChild(QTabWidget).currentWidget(), ssh_tab)
            self.assertEqual(self.window.settings, original)

            ssh_tab.ssh_path.clear()
            self.assertEqual(ssh_tab.sftp_path.placeholderText(), f"Detected: {companion}")
            self.assertEqual(ssh_tab.sftp_path.text(), "")
            ssh_tab.extra_options.setText("-o ProxyCommand=none")
            save.click()
            self.assertIn("ProxyCommand", ssh_tab.error.text())
            self.window.save_settings.assert_not_called()
            self.assertEqual(self.window.settings, original)

            ssh_tab.extra_options.setText("-o ServerAliveInterval=30")
            ssh_tab.sftp_path.setText("nonexistent-sftp.exe")
            save.click()
            self.assertEqual(ssh_tab.error.text(), constants.strings.SFTP_CLIENT_INVALID)
            self.assertEqual(self.window.settings, original)
            ssh_tab.sftp_path.setText(str(sftp))
            self.assertFalse(ssh_tab.skip_transfer_warning.isChecked())
            ssh_tab.skip_transfer_warning.setChecked(True)
            ssh_tab.user.setText("ec2-user")
            ssh_tab.port.setValue(2200)
            ssh_tab.primary.setChecked(True)
            save.click()
            self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)

        self.open_dialog(inspect_dialog, ssh=str(directory / f"ssh{suffix}"))
        self.assertEqual(
            self.window.settings["ssh"],
            dict(
                constants.DEFAULT_SETTINGS["ssh"],
                enabled=True,
                use_by_default=True,
                extra_options="-o ServerAliveInterval=30",
                sftp_path=str(sftp),
                sftp_skip_transfer_warning=True,
                user="ec2-user",
                port=2200,
            ),
        )
        self.window.save_settings.assert_called_once_with()
        self.window._apply_ec2_connection_settings.assert_called_once_with()

    def test_cli_path_hints_share_discovery_with_about_without_saving_paths(self):
        ssh = "ssh.exe" if os.name == "nt" else "ssh"
        executables = ("aws", "kubectl", ssh)
        for about_first, found in ((False, ("aws", ssh)), (True, ("kubectl",))):
            with self.subTest(about_first=about_first):
                settings_store.detect_cli_path.cache_clear()
                paths = {name: str(Path.cwd() / "test tools" / name) for name in found}

                def inspect_dialog(dialog):
                    tabs = dialog.findChild(QTabWidget)
                    fields = (
                        tabs.widget(1).findChild(QLineEdit),
                        tabs.widget(2).findChild(QLineEdit),
                        dialog.findChild(SSHSettingsTab).ssh_path,
                    )
                    for name, field in zip(executables, fields, strict=True):
                        expected = f"Detected: {paths[name]}" if name in paths else "Not found on PATH"
                        self.assertEqual(field.placeholderText(), expected)
                        self.assertEqual(field.text(), "")
                    dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Save).click()
                    self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)

                with (
                    patch.object(QDialog, "exec", inspect_dialog),
                    patch.object(settings_store.shutil, "which", side_effect=paths.get) as lookup,
                ):
                    about = AboutWidget() if about_first else None
                    app_module.AWSConnectAppQt.open_settings_dialog(self.window)
                    if about is None:
                        about = AboutWidget()
                    self.addCleanup(about.deleteLater)
                    about.set_context(self.window.settings, self.window.get_profile_region())

                for name in executables:
                    self.assertEqual(lookup.call_args_list.count(call(name)), 1)
                for path in paths.values():
                    self.assertIn(f"  Path: {path}\n", about.browser.toPlainText())
                self.assertEqual(self.window.settings["aws"]["cli_path"], "")
                self.assertEqual(self.window.settings["eks"]["kubectl_path"], "")
                self.assertEqual(self.window.settings["ssh"]["ssh_path"], "")

    def test_eks_reset_uses_kubectl_detection(self):
        for kubectl in (None, "kubectl"):
            with self.subTest(kubectl=kubectl):
                settings_store.detect_cli_path.cache_clear()

                def inspect_dialog(dialog):
                    tabs = dialog.findChild(QTabWidget)
                    tabs.setCurrentIndex(2)
                    eks_tab = tabs.currentWidget()
                    enabled = eks_tab.findChild(QCheckBox)
                    path_input = eks_tab.findChild(QLineEdit)
                    enabled.setChecked(kubectl is None)
                    path_input.setText("custom-kubectl")
                    self.reset_button(dialog, "Reset This Tab").click()
                    self.assertEqual(enabled.isChecked(), kubectl is not None)
                    self.assertEqual(path_input.text(), "")
                    self.assertEqual(path_input.isEnabled(), kubectl is not None)
                    self.assertEqual(eks_tab.findChild(QPushButton).isEnabled(), kubectl is not None)
                    dialog.reject()

                self.open_dialog(inspect_dialog, kubectl=kubectl)

    def test_eks_apply_keeps_the_selected_kubectl_path_without_restarting_a_load(self):
        kubectl = Path(app_module.settings_file).parent / "kubectl"
        kubectl.touch()
        self.window._eks_items_data = {}
        self.window._loading_tabs = set()
        self.window.eks_refresh_view = Mock(side_effect=lambda: self.window._loading_tabs.add("eks"))

        def inspect_dialog(dialog):
            tabs = dialog.findChild(QTabWidget)
            tabs.setCurrentIndex(2)
            eks_tab = tabs.currentWidget()
            eks_tab.findChild(QCheckBox).setChecked(True)
            buttons = dialog.findChild(QDialogButtonBox)
            apply_button = buttons.button(QDialogButtonBox.StandardButton.Apply)
            apply_button.click()
            self.assertEqual(eks_tab.findChild(QLineEdit).text(), str(kubectl))
            apply_button.click()
            buttons.button(QDialogButtonBox.StandardButton.Cancel).click()

        with patch.object(app_module, "prompt_for_kubectl_path", return_value=str(kubectl)) as prompt:
            self.open_dialog(inspect_dialog)
        prompt.assert_called_once()
        self.window.eks_refresh_view.assert_called_once_with()
        self.assertEqual(self.window.settings["eks"], {"enabled": True, "kubectl_path": str(kubectl)})

    def test_all_reset_save_preserves_preferences_outside_dialog(self):
        expected = deepcopy(self.window.settings)
        settings_store._deep_update(
            self.window.settings,
            {
                "window": {"single_instance": False, "remember_size": False, "use_systray": True},
                "aws": {"cli_path": "custom-aws", "sso_max_workers": 32, "auto_refresh_resources": True},
                "resources": {"bulk_action_warning": {"enabled": False, "threshold": 20}},
                "port_forward": {"auto_restart_default": False},
                "eks": {"enabled": True, "kubectl_path": "custom-kubectl"},
                "s3": {
                    "enabled": False,
                    "max_concurrent_transfers": 4,
                    "default_download_dir": "custom-dir",
                    "item_order": "files_first",
                },
                "terminal": {
                    "priority": ["custom"],
                    "configs": [{"name": "custom", "exec_flag": "--custom", "path": ""}],
                },
                "logging": {
                    "debug": True,
                    "file": "custom-log",
                    "max_bytes": 0,
                    "backup_count": 0,
                    "rotate_on_start": False,
                },
            },
        )

        def inspect_dialog(dialog):
            with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
                self.reset_button(dialog, "Reset All Settings").click()
            dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Save).click()
            self.assertEqual(dialog.result(), QDialog.DialogCode.Accepted)

        self.open_dialog(inspect_dialog)
        self.assertEqual(self.window.settings, expected)
        self.window.save_settings.assert_called_once_with()

    def test_applied_s3_item_order_is_restored_on_reopen(self):
        self.window.s3_widget = Mock()
        for action, value in (
            (QDialogButtonBox.StandardButton.Save, "folders_first"),
            (QDialogButtonBox.StandardButton.Apply, "files_first"),
            (QDialogButtonBox.StandardButton.Cancel, "mixed"),
            (QDialogButtonBox.StandardButton.Save, "mixed"),
        ):
            with self.subTest(action=action, value=value):
                original = deepcopy(self.window.settings)
                self.window.save_settings.reset_mock()
                self.window.s3_widget.apply_settings.reset_mock()

                def inspect_dialog(dialog):
                    tabs = dialog.findChild(QTabWidget)
                    tab = tabs.widget(3)
                    tabs.setCurrentWidget(tab)
                    combo = tab.findChild(QComboBox)
                    self.assertIsNotNone(combo)
                    self.assertEqual(combo.count(), 3)
                    self.assertEqual(combo.currentData(), original["s3"]["item_order"])
                    index = combo.findData(value)
                    self.assertGreaterEqual(index, 0)
                    combo.setCurrentIndex(index)
                    self.assertEqual(self.window.settings, original)
                    buttons = dialog.findChild(QDialogButtonBox)
                    button = buttons.button(action)
                    self.assertIsNotNone(button)
                    finished = QSignalSpy(dialog.finished)
                    button.click()
                    if action == QDialogButtonBox.StandardButton.Apply:
                        self.assertEqual(len(finished), 0)
                        self.assertEqual(self.window.settings["s3"]["item_order"], value)
                        buttons.button(QDialogButtonBox.StandardButton.Cancel).click()

                self.open_dialog(inspect_dialog)
                expected = deepcopy(original)
                if action != QDialogButtonBox.StandardButton.Cancel:
                    expected["s3"]["item_order"] = value
                    self.window.save_settings.assert_called_once_with()
                    self.window.s3_widget.apply_settings.assert_called_once_with()
                else:
                    self.window.save_settings.assert_not_called()
                    self.window.s3_widget.apply_settings.assert_not_called()
                self.assertEqual(self.window.settings, expected)
                self.window.s3_refresh_view.assert_not_called()

                def inspect_reopened(dialog):
                    combo = dialog.findChild(QTabWidget).widget(3).findChild(QComboBox)
                    self.assertEqual(combo.currentData(), expected["s3"]["item_order"])
                    dialog.reject()

                self.open_dialog(inspect_reopened)

    def test_terminal_reordering_is_applied_only_on_save(self):
        configs = [
            {"name": name, "exec_flag": "--custom", "title_args": "--caption={title}", "path": f"custom/{name}"}
            for name in ("first", "second")
        ]
        for action in (QDialogButtonBox.StandardButton.Save, QDialogButtonBox.StandardButton.Cancel):
            with self.subTest(action=action):
                self.window.settings["terminal"].update(configs=deepcopy(configs), priority=["first", "second"])
                original = deepcopy(self.window.settings)
                self.window.save_settings.reset_mock()

                def inspect_dialog(dialog):
                    widget = dialog.findChild(TerminalListWidget)
                    self.assertEqual(widget.parentWidget().layout().labelForField(widget).text(), "Priority")
                    widget._list.setCurrentRow(0)
                    widget._down_button.click()
                    self.assertEqual(widget.get_configs(), list(reversed(configs)))
                    self.assertEqual(self.window.settings, original)
                    dialog.findChild(QDialogButtonBox).button(action).click()

                self.open_dialog(inspect_dialog)
                if action == QDialogButtonBox.StandardButton.Save:
                    self.assertEqual(self.window.settings["terminal"]["configs"], list(reversed(configs)))
                    self.assertEqual(self.window.settings["terminal"]["priority"], ["second", "first"])
                    self.window.save_settings.assert_called_once_with()
                else:
                    self.assertEqual(self.window.settings, original)
                    self.window.save_settings.assert_not_called()

    def check_availability_survives_reopen(self, action):
        configs = [
            {"name": name, "path": "", "exec_flag": "--custom", "title_args": ""} for name in ("found", "missing")
        ]
        self.window.settings["terminal"].update(configs=configs, priority=[config["name"] for config in configs])
        original = deepcopy(self.window.settings)

        def resolve(entries):
            return ("found", "resolved/terminal", entries[0]) if entries[0]["name"] == "found" else (None, None, None)

        with patch.object(terminals, "_resolve_terminal_emulator", side_effect=resolve) as lookup:

            def first_open(dialog):
                widget = dialog.findChild(TerminalListWidget)
                lookup.assert_not_called()
                widget._check_button.click()
                self.assertTrue(QSignalSpy(widget._availability.settled).wait(5000))
                self.assertIs(widget._availability, getattr(self.window, "_terminal_availability", None))
                self.assertIn(constants.emojis.STATUS_OK, widget._list.item(0).text())
                self.assertEqual(widget._list.item(1).toolTip(), constants.strings.AVAILABILITY_MISSING)
                self.assertEqual(self.window.settings, original)
                dialog.findChild(QDialogButtonBox).button(action).click()

            self.open_dialog(first_open)
            self.assertEqual(self.window.settings, original)
            self.assertEqual(lookup.call_count, 2)

            def reopen(dialog):
                widget = dialog.findChild(TerminalListWidget)
                self.assertIs(widget._availability, self.window._terminal_availability)
                self.assertIn(constants.emojis.STATUS_OK, widget._list.item(0).text())
                self.assertIn("resolved/terminal", widget._list.item(0).toolTip())
                self.assertEqual(widget._list.item(1).toolTip(), constants.strings.AVAILABILITY_MISSING)
                self.assertEqual(widget.get_configs(), configs)
                self.assertEqual(lookup.call_count, 2)
                dialog.reject()

            self.open_dialog(reopen)
            self.assertEqual(lookup.call_count, 2)

    def test_terminal_availability_cache_survives_cancel_and_reopen(self):
        self.check_availability_survives_reopen(QDialogButtonBox.StandardButton.Cancel)
        self.window.save_settings.assert_not_called()

    def test_terminal_availability_cache_survives_save_and_reopen(self):
        self.check_availability_survives_reopen(QDialogButtonBox.StandardButton.Save)
        self.window.save_settings.assert_called_once_with()

    def test_settings_can_be_destroyed_and_reopened_while_discovery_continues(self):
        configs = [{"name": name, "path": "", "exec_flag": "", "title_args": ""} for name in ("first", "last")]
        unsaved = {"name": "unsaved", "path": "custom/path", "exec_flag": "", "title_args": ""}
        self.window.settings["terminal"].update(configs=configs, priority=[config["name"] for config in configs])
        original = deepcopy(self.window.settings)
        entered, release = Event(), Event()
        self.addCleanup(release.set)
        closed_dialogs = []

        def resolve(entries):
            entered.set()
            if not release.wait(5):
                raise TimeoutError("test did not release discovery")
            return entries[0]["name"], f"resolved/{entries[0]['name']}", entries[0]

        with patch.object(terminals, "_resolve_terminal_emulator", side_effect=resolve) as lookup:

            def first_open(dialog):
                closed_dialogs.append(dialog)
                widget = dialog.findChild(TerminalListWidget)
                widget._add_item(unsaved)
                widget._check_button.click()
                self.assertTrue(entered.wait(2))
                self.assertTrue(widget._availability.busy)
                dialog.reject()

            self.open_dialog(first_open)
            self.assertFalse(closed_dialogs[0].findChild(TerminalListWidget)._availability_connected)
            closed_dialogs[0].deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            self.assertTrue(self.window._terminal_availability.busy)

            def reopen(dialog):
                widget = dialog.findChild(TerminalListWidget)
                self.assertEqual(widget.get_configs(), configs)
                self.assertFalse(widget._check_button.isEnabled())
                self.assertEqual(widget._list.item(0).toolTip(), constants.strings.CHECKING_AVAILABILITY)
                release.set()
                self.assertTrue(QSignalSpy(widget._availability.settled).wait(5000))
                self.assertTrue(widget._check_button.isEnabled())
                for index in range(widget._list.count()):
                    self.assertIn(constants.emojis.STATUS_OK, widget._list.item(index).text())
                self.assertEqual(widget._availability.result(unsaved), ("found", "resolved/unsaved"))
                self.assertEqual(lookup.call_count, 3)
                dialog.reject()

            self.open_dialog(reopen)
        self.assertEqual(self.window.settings, original)
        self.window.save_settings.assert_not_called()

    def test_exit_during_scan_cancels_remaining_probes_without_blocking(self):
        controller = TerminalAvailabilityController(self.window)
        self.window._terminal_availability = controller
        self.window._is_shutting_down = False
        self.window._tray_icon = None
        self.window._port_forwards = []
        self.window._terminate_all_port_forwards = Mock()
        self.window._exit_application = MethodType(app_module.AWSConnectAppQt._exit_application, self.window)
        entered, release = Event(), Event()
        self.addCleanup(release.set)

        def resolve(entries):
            entered.set()
            if not release.wait(5):
                raise TimeoutError("test did not release discovery")
            return entries[0]["name"], "resolved/terminal", entries[0]

        with (
            patch.object(terminals, "_resolve_terminal_emulator", side_effect=resolve) as lookup,
            patch.object(app_module.QApplication, "quit") as quit_app,
        ):
            controller.scan([{"name": "first"}, {"name": "remaining"}])
            self.assertTrue(entered.wait(2))
            worker = controller._worker
            running_at_exit = []
            quit_app.side_effect = lambda: running_at_exit.append(worker.isRunning())
            event = Mock()
            app_module.AWSConnectAppQt.closeEvent(self.window, event)
            event.ignore.assert_called_once_with()
            event.accept.assert_not_called()
            self.window._exit_application()
            self.window.save_settings.assert_not_called()
            quit_app.assert_not_called()
            self.assertTrue(controller.busy)
            release.set()
            self.assertTrue(QSignalSpy(controller.settled).wait(5000))
            self.assertFalse(controller.busy)
            self.assertEqual(lookup.call_count, 1)
            self.assertEqual(running_at_exit, [False])
            self.window.save_settings.assert_called_once_with(save_window_size=True)
            quit_app.assert_called_once_with()
            self.assertFalse(controller.scan([{"name": "remaining"}]))


class TerminalAvailabilityTests(QtTestCase):
    def setUp(self):
        self.controller = TerminalAvailabilityController()
        self.addCleanup(self.finish_controller)

    def wait_for_scan(self):
        if self.controller.busy:
            self.assertTrue(QSignalSpy(self.controller.settled).wait(5000))
        self.assertFalse(self.controller.busy)

    def finish_controller(self):
        self.controller.stop()
        self.wait_for_scan()
        self.controller.deleteLater()

    def test_scan_checks_every_identity_off_thread_and_keeps_results_in_memory(self):
        configs = [
            {"name": "first", "path": "", "exec_flag": "-e"},
            {"name": "missing", "path": ""},
            {"name": "last", "path": "custom/path"},
            {"name": "first", "path": "", "exec_flag": "--custom"},
        ]
        original = deepcopy(configs)
        probe_threads, update_threads = [], []
        main_thread = get_ident()
        self.controller.changed.connect(lambda: update_threads.append(get_ident()))

        def resolve(entries):
            self.assertEqual(len(entries), 1)
            config = entries[0]
            probe_threads.append(get_ident())
            if config["name"] == "missing":
                return None, None, None
            return config["name"], config.get("path") or f"/bin/{config['name']}", config

        with (
            patch.object(terminals, "_resolve_terminal_emulator", side_effect=resolve) as lookup,
            patch.object(terminals.subprocess, "Popen") as launch,
        ):
            self.assertTrue(self.controller.scan(configs))
            self.assertTrue(self.controller.busy)
            self.assertFalse(self.controller.scan(configs))
            self.assertEqual(self.controller.result(configs[0]), ("checking", ""))
            self.wait_for_scan()
            self.assertEqual(lookup.call_count, 3)
            launch.assert_not_called()
            self.assertEqual(self.controller.result(configs[0]), ("found", "/bin/first"))
            self.assertEqual(self.controller.result(configs[1]), ("missing", ""))
            self.assertEqual(self.controller.result(configs[2]), ("found", "custom/path"))
            self.assertEqual(self.controller.result({**configs[0], "title_args": "--caption"}), ("found", "/bin/first"))
            self.assertFalse(self.controller.scan([]))
            self.assertEqual(lookup.call_count, 3)
        self.assertEqual(configs, original)
        self.assertTrue(all(thread != main_thread for thread in probe_threads))
        self.assertEqual(set(update_threads), {main_thread})
        other = TerminalAvailabilityController()
        self.addCleanup(other.deleteLater)
        self.assertEqual(other.result(configs[0]), ("unchecked", ""))

    def test_recheck_replaces_positive_and_negative_cache_entries(self):
        configs = [{"name": "first"}, {"name": "second"}]
        available = {"first"}

        def resolve(entries):
            name = entries[0]["name"]
            return (name, f"/bin/{name}", entries[0]) if name in available else (None, None, None)

        with patch.object(terminals, "_resolve_terminal_emulator", side_effect=resolve) as lookup:
            self.controller.scan(configs)
            self.wait_for_scan()
            self.assertEqual(self.controller.result(configs[0])[0], "found")
            self.assertEqual(self.controller.result(configs[1])[0], "missing")
            available.clear()
            available.add("second")
            self.assertEqual(self.controller.result(configs[0])[0], "found")
            self.assertEqual(self.controller.result(configs[1])[0], "missing")
            self.controller.scan(configs)
            self.assertEqual(self.controller.result(configs[0])[0], "checking")
            self.wait_for_scan()
            self.assertEqual(self.controller.result(configs[0])[0], "missing")
            self.assertEqual(self.controller.result(configs[1]), ("found", "/bin/second"))
            self.assertEqual(lookup.call_count, 4)

    def test_discovery_errors_do_not_stop_other_entries_or_leave_stale_success(self):
        configs = [{"name": "broken"}, {"name": "working"}]
        with patch.object(terminals, "_resolve_terminal_emulator", return_value=("broken", "wt", {})):
            self.controller.scan(configs)
            self.wait_for_scan()
        with (
            self.assertLogs(terminal_availability.__name__, level="WARNING"),
            patch.object(
                terminals, "_resolve_terminal_emulator", side_effect=[OSError("lookup failed"), ("working", "wt", {})]
            ),
        ):
            self.controller.scan(configs)
            self.wait_for_scan()
        self.assertEqual(self.controller.result(configs[0]), ("failed", "lookup failed"))
        self.assertEqual(self.controller.result(configs[1]), ("found", "wt"))
        self.assertEqual(self.controller.error, "")

    def test_worker_failure_recovers_the_button_and_allows_an_explicit_retry(self):
        config = {"name": "custom", "title_args": ""}
        widget = TerminalListWidget(configs=[config], availability=self.controller)
        self.addCleanup(widget.deleteLater)
        with (
            self.assertLogs(terminal_availability.__name__, level="WARNING"),
            patch.object(terminal_availability, "_check_terminals", side_effect=RuntimeError("scan failed")),
        ):
            widget._check_button.click()
            self.wait_for_scan()
        self.assertTrue(widget._check_button.isEnabled())
        self.assertEqual(
            widget._availability_error.text(), constants.strings.AVAILABILITY_FAILED.format(error="scan failed")
        )
        self.assertIn("scan failed", widget._list.item(0).toolTip())
        self.assertNotIn(constants.emojis.STATUS_OK, widget._list.item(0).text())
        with patch.object(terminals, "_resolve_terminal_emulator", return_value=("custom", "custom", {})):
            widget._check_button.click()
            self.wait_for_scan()
        self.assertEqual(widget._availability_error.text(), "")
        self.assertIn(constants.emojis.STATUS_OK, widget._list.item(0).text())

    def test_worker_start_failure_does_not_leave_the_controller_busy(self):
        with (
            self.assertLogs(terminal_availability.__name__, level="WARNING"),
            patch.object(terminal_availability.WorkerThread, "start", side_effect=RuntimeError("cannot start")),
        ):
            self.assertTrue(self.controller.scan([{"name": "custom"}]))
        self.assertFalse(self.controller.busy)
        self.assertEqual(self.controller.result({"name": "custom"}), ("failed", "cannot start"))

    def test_pending_results_follow_configuration_identity_after_edits_and_reordering(self):
        configs = [
            {"name": name, "path": "", "exec_flag": "--custom", "title_args": ""} for name in ("first", "second")
        ]
        widget = TerminalListWidget(configs=configs, availability=self.controller)
        self.addCleanup(widget.deleteLater)
        entered, release = Event(), Event()
        self.addCleanup(release.set)

        def resolve(entries):
            entered.set()
            if not release.wait(5):
                raise TimeoutError("test did not release discovery")
            name = entries[0]["name"]
            return name, f"/bin/{name}", entries[0]

        with patch.object(terminals, "_resolve_terminal_emulator", side_effect=resolve) as lookup:
            widget._check_button.click()
            self.assertTrue(entered.wait(2))
            self.assertFalse(widget._check_button.isEnabled())
            self.assertEqual(widget._list.item(0).toolTip(), constants.strings.CHECKING_AVAILABILITY)
            edited = {**configs[1], "exec_flag": "--changed", "title_args": "--title={title}"}
            renamed = {**configs[0], "name": "renamed"}
            widget.set_configs([renamed, edited, configs[0]])
            release.set()
            self.wait_for_scan()
            self.assertNotIn(constants.emojis.STATUS_OK, widget._list.item(0).text())
            self.assertEqual(widget._list.item(0).toolTip(), constants.strings.AVAILABILITY_UNCHECKED)
            for index in (1, 2):
                self.assertIn(constants.emojis.STATUS_OK, widget._list.item(index).text())
            self.assertEqual(widget.get_configs(), [renamed, edited, configs[0]])
            widget.set_configs(configs)
            self.assertTrue(widget._list.model().moveRow(QModelIndex(), 0, QModelIndex(), 2))
            self.assertEqual(widget.get_configs(), list(reversed(configs)))
            self.assertIn("/bin/second", widget._list.item(0).toolTip())
            widget._list.setCurrentRow(0)
            for changed, expected_state in (
                ({**configs[1], "title_args": "--caption"}, "found"),
                ({**configs[1], "path": "different/path"}, "unchecked"),
            ):
                with patch("aws_connect.qt.widgets.TerminalEditDialog") as dialog:
                    dialog.return_value.exec.return_value = QDialog.DialogCode.Accepted
                    dialog.return_value.get_config.return_value = changed
                    widget._edit_button.click()
                self.assertEqual(self.controller.result(changed)[0], expected_state)
                self.assertEqual(constants.emojis.STATUS_OK in widget._list.item(0).text(), expected_state == "found")
            widget._remove_button.click()
            widget._add_item(configs[1])
            self.assertIn(constants.emojis.STATUS_OK, widget._list.item(1).text())
            self.assertEqual(lookup.call_count, 2)


class TerminalListWidgetTests(QtTestCase):
    def test_terminal_button_labels(self):
        widget = TerminalListWidget()
        self.addCleanup(widget.deleteLater)
        self.assertEqual(
            [button.text() for button in widget.findChildren(QAbstractButton)],
            [
                "\u2795 Add",
                "\U0001f4dd Edit",
                "\U0001f53c Up",
                "\U0001f53d Down",
                "\U0001f5d1\ufe0f Remove",
                f"{constants.emojis.REFRESH} Check",
            ],
        )

    def test_available_checkmark_follows_all_terminal_details(self):
        configs = [
            {"name": name, "exec_flag": flag, "path": path, "title_args": ""}
            for name, flag, path in (
                ("konsole", "-e", ""),
                ("wezterm", "start --always-new-process --", ""),
                ("custom", "--custom", "custom/terminal path"),
                ("plain", "", ""),
            )
        ]
        widget = TerminalListWidget()
        self.addCleanup(widget.deleteLater)
        with patch.object(widget._availability, "result", return_value=("found", "resolved/terminal")):
            widget.set_configs(configs)
        self.assertEqual(
            [widget._list.item(index).text() for index in range(widget._list.count())],
            [
                f"konsole  [-e]  {constants.emojis.STATUS_OK}",
                f"wezterm  [start --always-new-process --]  {constants.emojis.STATUS_OK}",
                f"custom  [--custom]  (custom/terminal path)  {constants.emojis.STATUS_OK}",
                f"plain  {constants.emojis.STATUS_OK}",
            ],
        )
        self.assertEqual(widget.get_configs(), configs)

    def test_terminal_buttons_share_one_row_without_resizing_while_checking(self):
        for large_font, mixed_heights in ((False, False), (True, False), (True, True)):
            with self.subTest(large_font=large_font, mixed_heights=mixed_heights):
                widget = TerminalListWidget(configs=[{"name": "custom"}])
                self.addCleanup(widget.deleteLater)
                if large_font:
                    font = widget.font()
                    font.setPointSize(20)
                    widget.setFont(font)
                buttons = widget.findChildren(QAbstractButton)
                self.assertIsInstance(widget._check_button, QPushButton)
                button_row = widget.layout().itemAt(1).layout()
                widget.ensurePolished()
                if mixed_heights:
                    even_height = max(button.sizeHint().height() for button in buttons)
                    even_height += even_height % 2
                    for index, button in enumerate(buttons):
                        button.setFixedHeight(even_height + index % 2)
                requested_width = max(520, widget.minimumSizeHint().width())
                sizes = []
                for busy in (False, True):
                    with (
                        self.subTest(busy=busy),
                        patch.object(
                            TerminalAvailabilityController, "busy", new_callable=PropertyMock, return_value=busy
                        ),
                    ):
                        widget._update_availability()
                        widget.resize(requested_width, 240)
                        widget.show()
                        self.qt_app.processEvents()
                        sizes.append([button.size() for button in buttons])
                        centers = [button_row.itemAt(index).geometry().center().y() for index in range(len(buttons))]
                        self.assertLessEqual(max(centers) - min(centers), 1)
                        self.assertEqual(widget.width(), requested_width)
                        for button in buttons:
                            self.assertTrue(widget.rect().contains(button.geometry()))
                            self.assertGreaterEqual(button.width(), button.sizeHint().width())
                        for previous, following in zip(buttons, buttons[1:]):
                            self.assertLess(previous.geometry().right(), following.geometry().left())
                        self.assertEqual(widget._check_button.accessibleName(), constants.strings.CHECK_AVAILABILITY)
                        tooltip_label = (
                            constants.strings.CHECKING_AVAILABILITY if busy else constants.strings.CHECK_AVAILABILITY
                        )
                        self.assertIn(tooltip_label, widget._check_button.toolTip())
                        self.assertEqual(widget._check_button.text(), f"{constants.emojis.REFRESH} Check")
                self.assertEqual(sizes[0], sizes[1])

    def test_availability_check_is_manual_and_starts_unchecked(self):
        configs = [{"name": "custom", "exec_flag": "--custom", "title_args": "", "path": "custom/path"}]
        with patch("aws_connect.terminals._resolve_terminal_emulator") as resolve:
            widget = TerminalListWidget(configs=configs)
            self.addCleanup(widget.deleteLater)
            self.qt_app.processEvents()
        resolve.assert_not_called()
        button = next(
            (
                button
                for button in widget.findChildren(QAbstractButton)
                if button.accessibleName() == constants.strings.CHECK_AVAILABILITY
            ),
            None,
        )
        self.assertIsNotNone(button)
        self.assertTrue(button.isEnabled())
        self.assertNotIn(constants.emojis.STATUS_OK, widget._list.item(0).text())
        self.assertEqual(widget._list.item(0).toolTip(), "Not checked.")
        self.assertEqual(widget.get_configs(), configs)
        widget.set_configs([])
        self.assertFalse(button.isEnabled())

    def test_terminal_actions_follow_selection_and_list_changes(self):
        configs = [{"name": "kitty", "exec_flag": "", "path": ""}]
        widget = TerminalListWidget(configs=configs)
        self.addCleanup(widget.deleteLater)
        edit = widget._edit_button
        remove = widget._remove_button
        up = widget._up_button
        down = widget._down_button
        self.assertFalse(edit.isEnabled())
        self.assertFalse(remove.isEnabled())
        self.assertFalse(up.isEnabled())
        self.assertFalse(down.isEnabled())

        widget._list.setCurrentRow(0)
        self.assertTrue(edit.isEnabled())
        self.assertTrue(remove.isEnabled())
        self.assertFalse(up.isEnabled())
        self.assertFalse(down.isEnabled())

        widget._list.clearSelection()
        self.assertIsNotNone(widget._list.currentItem())
        self.assertFalse(edit.isEnabled())
        self.assertFalse(remove.isEnabled())
        self.assertFalse(up.isEnabled())
        self.assertFalse(down.isEnabled())

        widget._list.item(0).setSelected(True)
        self.assertTrue(edit.isEnabled())
        self.assertTrue(remove.isEnabled())
        widget.set_configs(configs)
        self.assertFalse(edit.isEnabled())
        self.assertFalse(remove.isEnabled())
        self.assertFalse(up.isEnabled())
        self.assertFalse(down.isEnabled())

        widget._list.setCurrentRow(0)
        remove.click()
        self.assertEqual(widget._list.count(), 0)
        self.assertFalse(edit.isEnabled())
        self.assertFalse(remove.isEnabled())
        self.assertFalse(up.isEnabled())
        self.assertFalse(down.isEnabled())

    def test_move_buttons_preserve_selection_and_terminal_configuration(self):
        configs = [
            {"name": name, "exec_flag": "--custom", "title_args": "--caption={title}", "path": f"custom/{name}"}
            for name in ("first", "second", "third")
        ]
        widget = TerminalListWidget(configs=configs)
        self.addCleanup(widget.deleteLater)
        widget._list.setCurrentRow(0)
        selected = widget._list.currentItem()
        self.assertFalse(widget._up_button.isEnabled())
        self.assertTrue(widget._down_button.isEnabled())

        widget._down_button.click()
        self.assertEqual(widget.get_configs(), [configs[1], configs[0], configs[2]])
        self.assertEqual(widget._list.selectedItems(), [selected])
        self.assertTrue(widget._up_button.isEnabled())
        self.assertTrue(widget._down_button.isEnabled())

        widget._down_button.click()
        self.assertEqual(widget.get_configs(), [configs[1], configs[2], configs[0]])
        self.assertEqual(widget._list.selectedItems(), [selected])
        self.assertTrue(widget._up_button.isEnabled())
        self.assertFalse(widget._down_button.isEnabled())
        widget._down_button.click()
        self.assertEqual(widget._list.currentRow(), 2)

        widget._up_button.click()
        widget._up_button.click()
        self.assertEqual(widget.get_configs(), configs)
        self.assertEqual(widget._list.selectedItems(), [selected])
        self.assertFalse(widget._up_button.isEnabled())
        self.assertTrue(widget._down_button.isEnabled())

        widget._list.clearSelection()
        self.assertFalse(widget._up_button.isEnabled())
        self.assertFalse(widget._down_button.isEnabled())
        widget._down_button.click()
        self.assertEqual(widget.get_configs(), configs)

    def test_move_buttons_follow_drag_moves_and_row_changes(self):
        configs = [{"name": name, "exec_flag": "", "title_args": "", "path": ""} for name in ("first", "second")]
        widget = TerminalListWidget(configs=configs[:1])
        self.addCleanup(widget.deleteLater)
        widget._list.setCurrentRow(0)
        self.assertFalse(widget._down_button.isEnabled())
        widget._add_item(configs[1])
        self.assertTrue(widget._down_button.isEnabled())
        self.assertEqual(widget._list.dragDropMode(), widget._list.DragDropMode.InternalMove)
        self.assertEqual(widget._list.defaultDropAction(), Qt.DropAction.MoveAction)

        selected = widget._list.currentItem()
        self.assertTrue(widget._list.model().moveRow(QModelIndex(), 0, QModelIndex(), 2))
        self.assertEqual(widget.get_configs(), list(reversed(configs)))
        self.assertEqual(widget._list.selectedItems(), [selected])
        self.assertTrue(widget._up_button.isEnabled())
        self.assertFalse(widget._down_button.isEnabled())

        widget._list.takeItem(0)
        self.assertFalse(widget._up_button.isEnabled())
        self.assertFalse(widget._down_button.isEnabled())
        widget._list.clear()
        self.assertFalse(widget._edit_button.isEnabled())
        self.assertFalse(widget._remove_button.isEnabled())
        self.assertFalse(widget._up_button.isEnabled())
        self.assertFalse(widget._down_button.isEnabled())


class PlatformPathTests(unittest.TestCase):
    def test_configuration_documents_current_default_settings_and_log_paths(self):
        guide = (ROOT / "CONFIGURATION.md").read_text(encoding="utf-8")
        for platform, environment, separator in (
            ("win32", {"APPDATA": "%APPDATA%", "LOCALAPPDATA": "%LOCALAPPDATA%"}, "\\"),
            ("darwin", {}, "/"),
            ("linux", {"XDG_CONFIG_HOME": "", "XDG_STATE_HOME": ""}, "/"),
        ):
            with (
                self.subTest(platform=platform),
                patch.object(constants.sys, "platform", platform),
                patch.dict(constants.os.environ, environment),
                patch.object(constants.Path, "home", return_value=Path("~")),
            ):
                for path in (
                    constants._get_config_dir() / "settings.json",
                    constants._get_log_dir() / "aws-connect.log",
                ):
                    self.assertIn(f"`{path.as_posix().replace('/', separator)}`", guide)

    def test_windows_missing_appdata_falls_back_to_home(self):
        with (
            patch.object(constants.sys, "platform", "win32"),
            patch.dict(constants.os.environ, {}, clear=True),
            patch.object(constants.Path, "home", return_value=Path("/home/test")),
        ):
            self.assertEqual(constants._get_config_dir(), Path("/home/test/aws-connect"))
            self.assertEqual(constants._get_log_dir(), Path("/home/test/aws-connect/logs"))

    def test_windows_appdata_precedence(self):
        with (
            patch.object(constants.sys, "platform", "win32"),
            patch.dict(constants.os.environ, {"APPDATA": "/roaming", "LOCALAPPDATA": "/local"}, clear=True),
        ):
            self.assertEqual(constants._get_config_dir(), Path("/roaming/aws-connect"))
            self.assertEqual(constants._get_log_dir(), Path("/local/aws-connect/logs"))

    def test_linux_empty_xdg_uses_home_defaults(self):
        with (
            patch.object(constants.sys, "platform", "linux"),
            patch.dict(constants.os.environ, {"XDG_CONFIG_HOME": "", "XDG_STATE_HOME": ""}, clear=True),
            patch.object(constants.Path, "home", return_value=Path("/home/test")),
        ):
            self.assertEqual(constants._get_config_dir(), Path("/home/test/.config/aws-connect"))
            self.assertEqual(constants._get_log_dir(), Path("/home/test/.local/state/aws-connect"))

    def test_linux_xdg_overrides(self):
        with (
            patch.object(constants.sys, "platform", "linux"),
            patch.dict(constants.os.environ, {"XDG_CONFIG_HOME": "/config", "XDG_STATE_HOME": "/state"}, clear=True),
        ):
            self.assertEqual(constants._get_config_dir(), Path("/config/aws-connect"))
            self.assertEqual(constants._get_log_dir(), Path("/state/aws-connect"))

    def test_macos_platform_paths(self):
        with (
            patch.object(constants.sys, "platform", "darwin"),
            patch.object(constants.Path, "home", return_value=Path("/home/test")),
        ):
            self.assertEqual(constants._get_config_dir(), Path("/home/test/Library/Application Support/aws-connect"))
            self.assertEqual(constants._get_log_dir(), Path("/home/test/Library/Logs/aws-connect"))
