"""Shared Qt captions for action buttons, tabs, menus, and search counts."""

from collections.abc import Mapping
from dataclasses import dataclass

from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QAbstractButton, QApplication, QPushButton, QTreeWidget, QWidget

from ..constants import DEFAULT_LABEL_APPEARANCE, strings

LABEL_APPEARANCES = {
    "symbol_only": strings.SYMBOL_ONLY,
    "text_only": strings.TEXT_ONLY,
    DEFAULT_LABEL_APPEARANCE: strings.SYMBOL_AND_TEXT,
}
_APPEARANCE_PROPERTY = "awsConnectButtonAppearance"
_LABEL_PROPERTY = "awsConnectButtonLabel"


@dataclass(frozen=True)
class _ButtonLabel:
    symbol: str
    text: str
    tooltip: str


def format_label(symbol: str, text: str, appearance: str) -> str:
    if appearance == "symbol_only":
        return symbol
    if appearance == "text_only":
        return text
    return f"{symbol} {text}"


def format_tree_count(tree: QTreeWidget, noun: str, *, include_selection: bool = True) -> str:
    count = sum(
        not item.isHidden()
        for index in range(tree.topLevelItemCount())
        if (item := tree.topLevelItem(index)) is not None
    )
    text = f"{count} {noun}{'s' if count != 1 else ''}"
    selected = len(tree.selectedItems()) if include_selection else 0
    return f"{text} | {selected} selected" if selected > 1 else text


def _application() -> QApplication:
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    return app


def _render_button(button: QAbstractButton, label: _ButtonLabel, appearance: str) -> None:
    # Qt replaces the shortcut when setting text, even if it was assigned explicitly.
    shortcut = button.shortcut()
    button.setText(format_label(label.symbol, label.text, appearance))
    if not shortcut.isEmpty():
        button.setShortcut(shortcut)
    tooltip = label.tooltip
    if appearance == "symbol_only" and tooltip != label.text:
        tooltip = f"{label.text}\n{tooltip}" if tooltip else label.text
    button.setToolTip(tooltip)


def set_button_label(
    button: QAbstractButton,
    symbol: str,
    text: str,
    *,
    tooltip: str = "",
    accessible_name: str = "",
) -> None:
    label = _ButtonLabel(symbol, text, tooltip)
    button.setProperty(_LABEL_PROPERTY, label)
    button.setIcon(QIcon())
    button.setAccessibleName(accessible_name or text)
    appearance = _application().property(_APPEARANCE_PROPERTY) or DEFAULT_LABEL_APPEARANCE
    _render_button(button, label, appearance)


def action_button(symbol: str, text: str, parent: QWidget | None = None, *, tooltip: str = "") -> QPushButton:
    button = QPushButton(parent)
    set_button_label(button, symbol, text, tooltip=tooltip)
    return button


def menu_label(settings: Mapping[str, Mapping[str, object]], symbol: str, text: str) -> str:
    appearance = settings.get("window", {}).get("menu_appearance")
    return format_label(symbol, text, "text_only" if appearance == "text_only" else DEFAULT_LABEL_APPEARANCE)


def button_menu_label(settings: Mapping[str, Mapping[str, object]], button: QAbstractButton) -> str:
    label = button.property(_LABEL_PROPERTY)
    return menu_label(settings, label.symbol, label.text) if isinstance(label, _ButtonLabel) else button.text()


def set_button_appearance(appearance: str) -> None:
    app = _application()
    if app.property(_APPEARANCE_PROPERTY) == appearance:
        return
    app.setProperty(_APPEARANCE_PROPERTY, appearance)
    for widget in QApplication.allWidgets():
        if isinstance(widget, QAbstractButton) and isinstance(label := widget.property(_LABEL_PROPERTY), _ButtonLabel):
            _render_button(widget, label, appearance)
