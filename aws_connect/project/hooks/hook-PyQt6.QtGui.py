import sys
from pathlib import PurePosixPath

from PyInstaller.utils.hooks.qt import add_qt6_dependencies


def _keep_plugin(entry):
    source, destination = entry
    plugin_type = PurePosixPath(destination.replace("\\", "/")).name
    name = PurePosixPath(source.replace("\\", "/")).stem.removeprefix("lib")
    if plugin_type == "platforms":
        native = "qwindows" if sys.platform.startswith("win") else "qcocoa"
        return name in {native, "qoffscreen"}
    if plugin_type == "imageformats":
        return name in {"qico", "qicns", "qsvg", "qpng"}
    return True


hiddenimports, binaries, datas = add_qt6_dependencies(__file__)
if sys.platform.startswith("win") or sys.platform == "darwin":
    binaries = [entry for entry in binaries if _keep_plugin(entry)]
