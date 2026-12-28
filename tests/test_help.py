import tempfile
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock, call, patch

from PyQt6.QtCore import QEvent, Qt, QUrl
from PyQt6.QtGui import QHelpEvent, QTextDocument
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QDialogButtonBox, QPushButton, QStyle

from aws_connect.constants import DEFAULT_SETTINGS, emojis, strings
from aws_connect.qt import about as about_viewer
from aws_connect.qt import help as help_viewer
from qt_test_helpers import AppHarness, FakeWorker, QtTestCase

ROOT = Path(__file__).resolve().parents[1]


class HelpTests(QtTestCase):
    def dialog(self):
        dialog = help_viewer.HelpDialog()
        self.addCleanup(dialog.close)
        return dialog

    def test_help_is_an_independent_nonmodal_window(self):
        window = AppHarness()
        window._help_dialog = None
        window.settings = deepcopy(DEFAULT_SETTINGS)
        window.get_profile_region = lambda: (None, None)
        window._show_help()
        dialog = window._help_dialog
        self.addCleanup(dialog.close)
        self.qt_app.processEvents()
        self.assertFalse(dialog.isModal())
        self.assertIsNone(dialog.parentWidget())
        self.assertIsNone(dialog.windowHandle().transientParent())
        self.assertTrue(dialog.isVisible())

    def test_document_has_initial_focus_and_enter_does_not_close_help(self):
        dialog = self.dialog()
        dialog.show()
        dialog.activateWindow()
        self.qt_app.processEvents()
        button = dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Close)
        self.assertIs(dialog.focusWidget(), dialog.browsers[0])
        self.assertFalse(button.autoDefault())
        self.assertFalse(button.isDefault())
        QTest.keyClick(dialog.browsers[0], Qt.Key.Key_Return)
        self.assertTrue(dialog.isVisible())
        dialog.search.setFocus()
        dialog.search.setText("AWS")
        QTest.keyClick(dialog.search, Qt.Key.Key_Return)
        self.assertTrue(dialog.isVisible())
        self.assertEqual(dialog.browsers[0].textCursor().selectedText(), "AWS")

    def test_source_documents_are_read_verbatim_independently_of_working_directory(self):
        self.assertEqual(
            help_viewer.DOCUMENTS,
            ("README.md", "INSTALLATION.md", "CONFIGURATION.md", "AWS_PERMISSIONS.md", "LICENSE.md"),
        )
        with tempfile.TemporaryDirectory() as temporary, patch("os.getcwd", return_value=temporary):
            for name in help_viewer.DOCUMENTS:
                self.assertEqual(help_viewer.read_document(name), (ROOT / name).read_text(encoding="utf-8"))

    def test_packaged_resources_take_precedence_and_unknown_files_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "docs").mkdir()
            (root / "docs/README.md").write_text("# Packaged overview", encoding="utf-8")
            with patch.object(help_viewer, "files", return_value=root):
                self.assertEqual(help_viewer.read_document("README.md"), "# Packaged overview")
            with self.assertRaises(ValueError):
                help_viewer.read_document("../../secrets")

    def test_missing_frozen_resources_warn_and_display_inline_fallback(self):
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(help_viewer, "files", return_value=Path(temporary)),
            patch.object(help_viewer.sys, "frozen", True, create=True),
            self.assertLogs(help_viewer.logger.name, level="WARNING") as captured,
        ):
            dialog = self.dialog()
        self.assertEqual(dialog.browsers[0].toPlainText(), strings.DOCUMENTATION_UNAVAILABLE)
        self.assertIn("README.md", " ".join(captured.output))
        self.assertFalse(dialog.isModal())

    def test_document_tabs_render_real_markdown_and_cross_document_links(self):
        dialog = self.dialog()
        self.assertEqual(dialog.tabs.count(), 6)
        self.assertEqual(
            [dialog.tabs.tabText(index) for index in range(dialog.tabs.count())],
            [
                strings.OVERVIEW,
                strings.INSTALLATION,
                strings.CONFIGURATION,
                strings.PERMISSIONS,
                strings.LICENSE,
                strings.ABOUT,
            ],
        )
        for index, text in enumerate(
            ("AWS Connect", "Source Installation", "Initial AWS Setup", "Feature Permission Matrix")
        ):
            with self.subTest(document=help_viewer.DOCUMENTS[index]):
                self.assertIn(text, dialog.browsers[index].toPlainText())
                self.assertIn("Contents", dialog.browsers[index].toPlainText())
        self.assertIn("feature-permission-matrix", dialog.anchors[3])
        dialog._open_link("README.md", QUrl("AWS_PERMISSIONS.md#s3-data-access"))
        self.assertEqual(dialog.tabs.currentIndex(), 3)
        self.assertFalse(dialog.notice.text())
        dialog._open_link("AWS_PERMISSIONS.md", QUrl("CONFIGURATION.md#initial-aws-setup"))
        self.assertEqual(dialog.tabs.currentIndex(), 2)
        self.assertFalse(dialog.notice.text())

    def test_license_is_available_offline_searchable_and_linked_from_overview(self):
        dialog = self.dialog()
        with patch.object(help_viewer.QDesktopServices, "openUrl") as open_url:
            dialog._open_link("README.md", QUrl("LICENSE.md"))
        self.assertFalse(dialog.notice.text())
        self.assertEqual(dialog.tabs.currentIndex(), 4)
        open_url.assert_not_called()
        browser = dialog.browsers[4]
        text = browser.toPlainText()
        self.assertIn("gnu affero general public license", text.lower())
        self.assertIn("Version 3, 19 November 2007", text)
        self.assertIn("How to Apply These Terms", text)
        dialog.search.setText("Remote Network Interaction")
        self.assertEqual(browser.textCursor().selectedText(), "Remote Network Interaction")

    def test_all_rendered_guide_links_have_allowed_destinations_and_valid_anchors(self):
        dialog = self.dialog()
        for name, browser in zip(help_viewer.DOCUMENTS, dialog.browsers):
            links = set()
            block = browser.document().begin()
            while block.isValid():
                iterator = block.begin()
                while not iterator.atEnd():
                    target = iterator.fragment().charFormat().anchorHref()
                    if target:
                        links.add(target)
                    iterator += 1
                block = block.next()
            if name != "LICENSE.md":
                self.assertTrue(any(target.startswith("#") for target in links), name)
                for destination in help_viewer.DOCUMENTS:
                    self.assertIn(destination, links, name)
            for target in sorted(links):
                with (
                    self.subTest(document=name, target=target),
                    patch.object(help_viewer.QDesktopServices, "openUrl", return_value=True) as open_url,
                ):
                    url = QUrl(target)
                    dialog._open_link(name, url)
                    self.assertFalse(dialog.notice.text(), dialog.notice.text())
                    if url.scheme() in ("http", "https"):
                        open_url.assert_called_once_with(url)
                    else:
                        open_url.assert_not_called()
            if name == "INSTALLATION.md":
                self.assertIn("https://github.com/NyxAidios/AWS-Connect/releases", links)

    def test_source_installation_renders_steps_with_nested_code_blocks(self):
        document = self.dialog().browsers[1].document()
        numbered_list = document.find("Download the source tarball").block().textList()
        self.assertIsNotNone(numbered_list)
        self.assertEqual(
            [numbered_list.item(index).text() for index in range(numbered_list.count())],
            [
                "Download the source tarball (.tar.gz) from the Releases page.",
                "Extract it and enter the directory:",
                "Create a virtual environment:",
                "Install the application with optional native login support:",
                "Run it:",
            ],
        )
        self.assertNotIn("```", document.toPlainText())
        for step, command in (
            (1, "tar -xzpf SOURCE_ARCHIVE.tar.gz"),
            (1, "cd EXTRACTED_DIRECTORY"),
            (2, "python3 -m venv .venv"),
            (2, "py -3 -m venv .venv"),
            (3, '.venv/bin/python -m pip install ".[login]"'),
            (3, r'.\.venv\Scripts\python.exe -m pip install ".[login]"'),
            (4, ".venv/bin/aws-connect"),
            (4, r".\.venv\Scripts\aws-connect.exe"),
        ):
            with self.subTest(command=command):
                block = document.find(command, numbered_list.item(step).position()).block()
                self.assertEqual(block.text(), command)
                self.assertIsNone(block.textList())
                self.assertTrue(block.blockFormat().nonBreakableLines())
        note = document.find('Replace ".[login]" with .').block()
        self.assertTrue(note.isValid())
        self.assertIsNone(note.textList())
        self.assertFalse(note.blockFormat().nonBreakableLines())

    def test_contents_anchors_scroll_and_heading_slug_collisions_are_unique(self):
        dialog = self.dialog()
        dialog.show()
        dialog.tabs.setCurrentIndex(3)
        self.qt_app.processEvents()
        dialog._open_link("AWS_PERMISSIONS.md", QUrl("#s3-data-access"))
        self.assertGreater(dialog.browsers[3].verticalScrollBar().value(), 0)
        with patch.object(help_viewer, "read_document", return_value="# Same\n\n# Same-1\n\n# Same\n"):
            duplicate = self.dialog()
        self.assertEqual(duplicate.anchors[0], {"same", "same-1", "same-2"})

    def test_explicit_external_links_preserve_encoding_and_local_resources_are_blocked(self):
        dialog = self.dialog()
        url = QUrl("https://example.com/docs?value=a%2Fb#section")
        with patch.object(help_viewer.QDesktopServices, "openUrl", return_value=True) as open_url:
            dialog._open_link("README.md", url)
            open_url.assert_called_once_with(url)
        for target in (
            "file:///etc/passwd",
            "../../releases",
            "//example.com/docs",
            "javascript:alert(1)",
            "README.md?query=1",
        ):
            with self.subTest(target=target), patch.object(help_viewer.QDesktopServices, "openUrl") as open_url:
                dialog._open_link("README.md", QUrl(target))
                self.assertEqual(dialog.notice.text(), strings.HELP_LINK_UNAVAILABLE)
                open_url.assert_not_called()
        self.assertIsNone(
            dialog.browsers[0].loadResource(QTextDocument.ResourceType.ImageResource, QUrl("file:///etc/passwd"))
        )

    def test_link_tooltips_show_external_urls_and_skip_local_links(self):
        external = "https://example.com/docs?value=a%2Fb#section"
        markdown = (
            f'[External]({external} "Link title")\n\n'
            "[Remote Markdown](https://example.com/guide.md)\n\n"
            "[Local](AWS_PERMISSIONS.md#s3-data-access)\n\n"
            "[Heading](#overview)\n\nPlain text"
        )
        with patch.object(help_viewer, "read_document", return_value=markdown):
            dialog = self.dialog()
        dialog.show()
        for index, browser in enumerate(dialog.browsers):
            dialog.tabs.setCurrentIndex(index)
            self.qt_app.processEvents()
            for label, destination in (
                ("External", external),
                ("Remote Markdown", "https://example.com/guide.md"),
                ("Local", None),
                ("Heading", None),
                ("Plain text", None),
            ):
                with self.subTest(document=index, label=label):
                    cursor = browser.document().find(label)
                    cursor.setPosition(cursor.selectionStart() + len(label) // 2)
                    position = browser.cursorRect(cursor).center()
                    event = QHelpEvent(QEvent.Type.ToolTip, position, browser.viewport().mapToGlobal(position))
                    with (
                        patch("PyQt6.QtWidgets.QToolTip.showText") as show_tooltip,
                        patch("PyQt6.QtWidgets.QToolTip.hideText") as hide_tooltip,
                    ):
                        self.qt_app.sendEvent(browser.viewport(), event)
                    if destination:
                        self.assertEqual(show_tooltip.call_count, 1)
                        self.assertEqual(show_tooltip.call_args.args[1], destination)
                        hide_tooltip.assert_not_called()
                    else:
                        show_tooltip.assert_not_called()
                        hide_tooltip.assert_called_once_with()

    def test_find_wraps_forward_and_backward_and_reports_missing_matches(self):
        with patch.object(help_viewer, "read_document", return_value="# Overview\n\nmatch one\n\nmatch two"):
            dialog = self.dialog()
        dialog.search.setText("match")
        first = dialog.browsers[0].textCursor().selectionStart()
        dialog._find()
        self.assertGreater(dialog.browsers[0].textCursor().selectionStart(), first)
        dialog._find()
        self.assertEqual(dialog.browsers[0].textCursor().selectionStart(), first)
        dialog._find(True)
        self.assertGreater(dialog.browsers[0].textCursor().selectionStart(), first)
        dialog.search.setText("absent")
        self.assertEqual(dialog.notice.text(), strings.NO_MATCHES)

    def test_close_preserves_selected_document_for_reopening(self):
        dialog = self.dialog()
        dialog.tabs.setCurrentIndex(1)
        dialog.show()
        dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Close).setFocus()
        dialog.close()
        self.assertFalse(dialog.isVisible())
        dialog.show()
        self.assertEqual(dialog.tabs.currentIndex(), 1)
        self.assertIs(dialog.focusWidget(), dialog.browsers[1])

    def test_close_button_clears_native_icon_and_keeps_the_shared_label(self):
        class NativeIconButtonBox(QDialogButtonBox):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self.button(self.StandardButton.Close).setIcon(
                    self.style().standardIcon(QStyle.StandardPixmap.SP_DialogCloseButton)
                )

        with patch.object(help_viewer, "QDialogButtonBox", NativeIconButtonBox):
            dialog = self.dialog()
        button = dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Close)
        self.assertTrue(button.icon().isNull())
        self.assertEqual(button.text(), f"{emojis.CLOSE} {strings.CLOSE}")
        dialog.show()
        button.click()
        self.assertFalse(dialog.isVisible())

    def test_about_is_read_only_searchable_copyable_and_keeps_reopen_focus(self):
        with (
            patch.object(about_viewer.shutil, "which", return_value=None),
            patch.object(about_viewer.subprocess, "run") as run,
        ):
            dialog = self.dialog()
            dialog.set_context(DEFAULT_SETTINGS, ("saved-profile", "eu-west-1"))
            dialog.tabs.setCurrentWidget(dialog.about)
            browser = dialog.about.browser
            self.assertTrue(browser.isReadOnly())
            text = browser.toPlainText()
            for expected in (
                "aws-connect version",
                "Operating system",
                "Python packages",
                "AWS CLI",
                "session-manager-plugin",
                "kubectl",
                "OpenSSH",
                "Settings file",
                "Crash log file",
            ):
                self.assertIn(expected, text)
            self.assertNotIn("Active profile:", text)
            self.assertNotIn("Active region:", text)
            dialog.show()
            self.qt_app.processEvents()
            dialog.search.setText("Settings file")
            self.assertEqual(browser.textCursor().selectedText(), "Settings file")
            dialog.about.findChild(QPushButton).click()
            self.assertEqual(QApplication.clipboard().text(), text)
            dialog.close()
            dialog.show()
            self.qt_app.processEvents()
            self.assertIs(dialog.tabs.currentWidget(), dialog.about)
            self.assertIs(dialog.focusWidget(), browser)
            run.assert_not_called()

    def test_about_reports_optional_awscrt_version_under_python_packages(self):
        for module, expected in (
            (Mock(__version__="0.42.0"), "0.42.0"),
            (None, "(not installed)"),
        ):
            with (
                self.subTest(installed=module is not None),
                patch.dict("sys.modules", {"awscrt": module}),
                patch.object(about_viewer.shutil, "which", return_value=None),
            ):
                dialog = self.dialog()
                dialog.tabs.setCurrentWidget(dialog.about)
                text = dialog.about.browser.toPlainText()
                packages = text.split("Python packages", 1)[1].split("AWS CLI", 1)[0]
                self.assertIn(f"  awscrt: {expected}\n", packages)
                dialog.about.findChild(QPushButton).click()
                self.assertEqual(QApplication.clipboard().text(), text)

    def test_about_reports_sftp_path_only_when_ssh_is_enabled(self):
        with (
            patch.object(about_viewer, "resolve_ssh_path", return_value="ssh"),
            patch.object(about_viewer, "resolve_sftp_path", side_effect=[None, "sftp-client"]) as detect_sftp,
        ):
            dialog = self.dialog()
            about = dialog.about
            settings = deepcopy(DEFAULT_SETTINGS)
            self.assertIn("SFTP path: (SSH disabled)", about.browser.toPlainText())
            detect_sftp.assert_not_called()
            settings["ssh"]["enabled"] = True
            about.set_context(settings, ("profile", "region"))
            self.assertIn("SFTP path: (not found)", about.browser.toPlainText())
            settings["ssh"]["sftp_path"] = "sftp-client"
            about.set_context(settings, ("profile", "region"))
            self.assertIn("SFTP path: sftp-client", about.browser.toPlainText())
            detect_sftp.assert_called_with("ssh", "sftp-client")

    def test_about_version_checks_are_lazy_and_reject_outdated_paths(self):
        FakeWorker.instances.clear()
        self.addCleanup(FakeWorker.instances.clear)
        settings = deepcopy(DEFAULT_SETTINGS)
        settings["aws"]["cli_path"] = "old-aws"
        with (
            patch.object(about_viewer.shutil, "which", return_value=None),
            patch.object(about_viewer, "WorkerThread", FakeWorker),
            patch.object(about_viewer.subprocess, "run") as run,
        ):
            dialog = self.dialog()
            dialog.set_context(settings, ("old-profile", "us-east-1"))
            dialog.show()
            self.qt_app.processEvents()
            self.assertEqual(FakeWorker.instances, [])
            run.assert_not_called()
            dialog.tabs.setCurrentWidget(dialog.about)
            self.qt_app.processEvents()
            self.assertEqual(len(FakeWorker.instances), 1)
            first = FakeWorker.instances[0]
            self.assertTrue(first.started)
            run.assert_not_called()
            dialog.close()
            dialog.show()
            self.qt_app.processEvents()
            self.assertEqual(len(FakeWorker.instances), 1)
            settings["aws"]["cli_path"] = "new-aws"
            dialog.set_context(settings, ("new-profile", "eu-west-1"))
            self.assertEqual(len(FakeWorker.instances), 2)
            run.return_value = Mock(stdout="aws-cli/new-version", stderr="")
            FakeWorker.instances[1].complete()
            run.return_value = Mock(stdout="aws-cli/old-version", stderr="")
            first.complete()
            text = dialog.about.browser.toPlainText()
            self.assertIn("aws-cli/new-version", text)
            self.assertNotIn("aws-cli/old-version", text)
            self.assertNotIn("Active profile:", text)
            self.assertNotIn("Active region:", text)

    def test_about_version_checks_preserve_cli_arguments_and_error_details(self):
        paths = {
            "aws": "aws-cli",
            "kubectl": "kubectl-cli",
            "session-manager-plugin": "ssm-plugin",
            "ssh": "ssh-client",
        }
        with patch.object(
            about_viewer.subprocess,
            "run",
            side_effect=[
                Mock(stdout="aws-cli/2.33", stderr=""),
                Mock(stdout="Client Version: v1.35\nKustomize Version: v5.8\nExtra details", stderr=""),
                Mock(stdout="", stderr="plugin-version"),
                Mock(stdout="", stderr="OpenSSH_9.9"),
            ],
        ) as run:
            versions = about_viewer._tool_versions(paths)
        flags = dict(
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=getattr(about_viewer.subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.assertEqual(
            run.call_args_list,
            [
                call(["aws-cli", "--version"], **flags),
                call(["kubectl-cli", "version", "--client"], **flags),
                call(["ssm-plugin", "--version"], **flags),
                call(["ssh-client", "-V"], **flags),
            ],
        )
        self.assertEqual(versions["session-manager-plugin"], "plugin-version")
        self.assertEqual(versions["ssh"], "OpenSSH_9.9")
        self.assertEqual(
            about_viewer._kubectl_details(versions["kubectl"]),
            [
                ("Client", "v1.35"),
                ("Kustomize", "v5.8"),
                ("Details", "Extra details"),
            ],
        )
        for error, expected in (
            (FileNotFoundError(), "(not found)"),
            (OSError("version check failed"), "(error: version check failed)"),
        ):
            with (
                self.subTest(error=type(error).__name__),
                patch.object(about_viewer.subprocess, "run", side_effect=error),
            ):
                self.assertEqual(about_viewer._tool_versions({"aws": "aws-cli"}), {"aws": expected})
