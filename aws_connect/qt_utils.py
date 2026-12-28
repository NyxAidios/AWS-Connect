"""Qt application helpers."""

import sys
from pathlib import Path

from PyQt6.QtGui import QGuiApplication, QIcon
from PyQt6.QtWidgets import QApplication


def get_app_icon():
    """Return the best available application icon."""
    # On Windows, prefer .ico which contains multiple sizes for proper taskbar display.
    if sys.platform == "win32":
        bundle_root = Path(getattr(sys, "_MEIPASS", ""))
        ico_candidates = [
            bundle_root / "aws-connect.ico" if bundle_root else None,
            Path(__file__).resolve().parent / "project" / "assets" / "icons" / "aws-connect.ico",
        ]
        for candidate in ico_candidates:
            if candidate and candidate.exists():
                return QIcon(str(candidate))

    icon = QIcon.fromTheme("aws-connect")
    if not icon.isNull():
        return icon

    bundle_root = Path(getattr(sys, "_MEIPASS", ""))
    bundle_icon = bundle_root / "aws-connect.png" if bundle_root else None

    icon_candidates = [
        Path("/usr/share/icons/hicolor/512x512/apps/aws-connect.png"),
        Path("/usr/local/share/icons/hicolor/512x512/apps/aws-connect.png"),
        Path(__file__).resolve().parent
        / "project"
        / "assets"
        / "icons"
        / "hicolor"
        / "1024x1024"
        / "apps"
        / "aws-connect.png",
    ]

    if bundle_icon:
        icon_candidates.insert(0, bundle_icon)

    for candidate in icon_candidates:
        if candidate.exists():
            return QIcon(str(candidate))

    return QIcon()


def ensure_qt_app():
    """Return a QApplication instance, creating it if needed."""
    app = QApplication.instance()
    if app is None:
        if sys.platform == "win32":
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("io.github.nyxaidios.awsconnect")
        app = QApplication(sys.argv)
    if sys.platform.startswith("linux"):
        # Wayland uses the desktop file name for app-id/icon mapping.
        QGuiApplication.setDesktopFileName("aws-connect")
    icon = get_app_icon()
    if not icon.isNull():
        app.setWindowIcon(icon)
    return app
