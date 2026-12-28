"""Offline, single-source Markdown documentation viewer."""

import re
import sys
from importlib.resources import files
from pathlib import Path

from PyQt6.QtCore import QEvent, QUrl
from PyQt6.QtGui import (
    QDesktopServices,
    QKeySequence,
    QShortcut,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
)
from PyQt6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QStyle,
    QTabWidget,
    QTextBrowser,
    QToolButton,
    QToolTip,
    QVBoxLayout,
)

from ..constants import emojis, strings
from ..logging_utils import logger
from .about import AboutWidget
from .appearance import set_button_label

DOCUMENTS = ("README.md", "INSTALLATION.md", "CONFIGURATION.md", "AWS_PERMISSIONS.md", "LICENSE.md")


def read_document(name):
    if name not in DOCUMENTS:
        raise ValueError("Unknown documentation resource")
    try:
        try:
            return files("aws_connect").joinpath("docs", *name.split("/")).read_text(encoding="utf-8")
        except FileNotFoundError:
            root = Path(__file__).resolve().parents[2]
            if getattr(sys, "frozen", False) or not (root / "setup.py").is_file():
                raise
            return root.joinpath(*name.split("/")).read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        logger.warning("Cannot load documentation %s: %s", name, error)
        return strings.DOCUMENTATION_UNAVAILABLE


def _add_heading_anchors(browser):
    anchors = set()
    block = browser.document().begin()
    while block.isValid():
        if block.blockFormat().headingLevel() and block.text():
            base = re.sub(r"[^\w-]", "", block.text().lower().replace(" ", "-"))
            slug, suffix = base, 0
            while slug in anchors:
                suffix += 1
                slug = f"{base}-{suffix}"
            anchors.add(slug)
            cursor = QTextCursor(block)
            cursor.movePosition(QTextCursor.MoveOperation.NextCharacter, QTextCursor.MoveMode.KeepAnchor)
            formatting = QTextCharFormat()
            formatting.setAnchor(True)
            formatting.setAnchorNames([slug])
            cursor.mergeCharFormat(formatting)
        block = block.next()
    return anchors


class _DocumentBrowser(QTextBrowser):
    def loadResource(self, resource_type, name):
        return None

    def viewportEvent(self, event):
        if event.type() != QEvent.Type.ToolTip:
            return super().viewportEvent(event)
        url = QUrl(self.anchorAt(event.pos()))
        if url.scheme().lower() in ("http", "https"):
            QToolTip.showText(event.globalPos(), url.toString(), self.viewport())
        else:
            QToolTip.hideText()
        event.accept()
        return True


class HelpDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(strings.HELP)
        self.setModal(False)
        available = self.screen().availableGeometry()
        self.resize(min(900, available.width() - 40), min(700, available.height() - 40))
        self.setMinimumSize(min(480, available.width() - 40), min(320, available.height() - 40))
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget(self)
        self.browsers, self.anchors = [], []
        for name, title in zip(
            DOCUMENTS,
            (
                strings.OVERVIEW,
                strings.INSTALLATION,
                strings.CONFIGURATION,
                strings.PERMISSIONS,
                strings.LICENSE,
            ),
        ):
            browser = _DocumentBrowser(self)
            browser.setOpenLinks(False)
            browser.setOpenExternalLinks(False)
            browser.document().setBaseUrl(QUrl(f"help://docs/{name}"))
            browser.setMarkdown(read_document(name))
            self.anchors.append(_add_heading_anchors(browser))
            browser.anchorClicked.connect(lambda url, document=name: self._open_link(document, url))
            self.browsers.append(browser)
            self.tabs.addTab(browser, title)
        self.about = AboutWidget(self)
        self.tabs.addTab(self.about, strings.ABOUT)
        layout.addWidget(self.tabs)
        find_layout = QHBoxLayout()
        self.search = QLineEdit(self)
        self.search.setPlaceholderText(strings.FIND_IN_DOCUMENT)
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(lambda _: self._find())
        self.search.returnPressed.connect(self._find)
        find_layout.addWidget(self.search)
        for backwards, tooltip, icon in (
            (True, strings.FIND_PREVIOUS, QStyle.StandardPixmap.SP_ArrowUp),
            (False, strings.FIND_NEXT, QStyle.StandardPixmap.SP_ArrowDown),
        ):
            button = QToolButton(self)
            button.setIcon(self.style().standardIcon(icon))
            button.setToolTip(tooltip)
            button.clicked.connect(lambda _, reverse=backwards: self._find(reverse))
            find_layout.addWidget(button)
        layout.addLayout(find_layout)
        self.notice = QLabel(self)
        self.notice.setWordWrap(True)
        layout.addWidget(self.notice)
        self.tabs.currentChanged.connect(lambda _: self.notice.clear())
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, self)
        close_button = buttons.button(QDialogButtonBox.StandardButton.Close)
        set_button_label(close_button, emojis.CLOSE, strings.CLOSE)
        close_button.setAutoDefault(False)
        close_button.setDefault(False)
        buttons.rejected.connect(self.close)
        layout.addWidget(buttons)
        self.find_shortcut = QShortcut(QKeySequence(QKeySequence.StandardKey.Find), self)
        self.find_shortcut.activated.connect(lambda: (self.search.setFocus(), self.search.selectAll()))

    def showEvent(self, event):
        super().showEvent(event)
        self._current_browser().setFocus()

    def set_context(self, settings, context):
        self.about.set_context(settings, context)

    def _current_browser(self):
        return self.about.browser if self.tabs.currentWidget() is self.about else self.tabs.currentWidget()

    def _find(self, backwards=False):
        self.notice.clear()
        text = self.search.text()
        if not text:
            return
        browser = self._current_browser()
        flags = QTextDocument.FindFlag.FindBackward if backwards else QTextDocument.FindFlag(0)
        if not browser.find(text, flags):
            browser.moveCursor(QTextCursor.MoveOperation.End if backwards else QTextCursor.MoveOperation.Start)
            if not browser.find(text, flags):
                self.notice.setText(strings.NO_MATCHES)

    def _open_link(self, document, url):
        self.notice.clear()
        if url.isValid() and url.scheme().lower() in ("http", "https") and url.host() and not url.userInfo():
            if not QDesktopServices.openUrl(url):
                self.notice.setText(strings.HELP_LINK_UNAVAILABLE)
            return
        if url.authority() and not url.scheme():
            self.notice.setText(strings.HELP_LINK_UNAVAILABLE)
            return
        resolved = QUrl(f"help://docs/{document}").resolved(url)
        name = resolved.path(QUrl.ComponentFormattingOption.FullyDecoded).lstrip("/")
        if (
            resolved.scheme() != "help"
            or resolved.authority() != "docs"
            or resolved.hasQuery()
            or name not in DOCUMENTS
        ):
            self.notice.setText(strings.HELP_LINK_UNAVAILABLE)
            return
        index = DOCUMENTS.index(name)
        self.tabs.setCurrentIndex(index)
        fragment = resolved.fragment(QUrl.ComponentFormattingOption.FullyDecoded)
        if fragment:
            if fragment not in self.anchors[index]:
                self.notice.setText(strings.HELP_LINK_UNAVAILABLE)
                return
            self.browsers[index].scrollToAnchor(fragment)
        else:
            self.browsers[index].moveCursor(QTextCursor.MoveOperation.Start)
