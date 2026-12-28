# -*- mode: python ; coding: utf-8 -*-
import os
import sys
from pathlib import PurePosixPath

from PyInstaller.utils.hooks import collect_submodules

FROZEN_AWS_SERVICES = {"ec2", "ecs", "eks", "rds", "s3", "ssm", "sts", "sso", "sso-oidc", "signin"}


def _keep_frozen_data(entry):
    parts = PurePosixPath(entry[0].replace("\\", "/")).parts
    if len(parts) > 3 and parts[:2] in {("botocore", "data"), ("boto3", "data")}:
        return parts[2] in FROZEN_AWS_SERVICES
    if parts[:3] in {("PyQt6", "Qt6", "translations"), ("PyQt6", "Qt", "translations")}:
        return False
    return True


spec_path = globals().get("__file__") or sys.argv[0]
project_root = os.path.dirname(os.path.abspath(spec_path))
repo_root = os.path.dirname(os.path.dirname(project_root))
is_linux = sys.platform.startswith("linux")
is_macos = sys.platform == "darwin"
is_windows = sys.platform.startswith("win")

app_entry = os.path.join(repo_root, "aws_connect", "entrypoint.py")
icon_dir = os.path.join(project_root, "assets", "icons")
fallback_icon = os.path.join(icon_dir, "hicolor", "1024x1024", "apps", "aws-connect.png")

if is_windows:
    icon_path = os.path.join(icon_dir, "aws-connect.ico")
elif is_macos:
    icon_path = os.path.join(icon_dir, "aws-connect.icns")
else:
    icon_path = fallback_icon

if not os.path.exists(icon_path):
    icon_path = None

data_files = []
for name in ("README.md", "INSTALLATION.md", "CONFIGURATION.md", "AWS_PERMISSIONS.md", "LICENSE.md"):
    source = os.path.join(repo_root, name)
    if not os.path.isfile(source):
        raise FileNotFoundError(source)
    data_files.append((source, os.path.join("aws_connect", "docs", os.path.dirname(name))))
if os.path.exists(fallback_icon):
    data_files.append((fallback_icon, "."))
win_ico = os.path.join(icon_dir, "aws-connect.ico")
if is_windows and os.path.exists(win_ico):
    data_files.append((win_ico, "."))

a = Analysis(  # noqa: F821 - PyInstaller injects this name.
    [app_entry],
    pathex=[repo_root],
    binaries=[],
    datas=data_files,
    hiddenimports=collect_submodules("aws_connect"),
    hookspath=[os.path.join(project_root, "hooks")] if is_windows or is_macos else [],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
if is_windows or is_macos:
    a.datas = [entry for entry in a.datas if _keep_frozen_data(entry)]
pyz = PYZ(a.pure)  # noqa: F821 - PyInstaller injects this name.

exe = EXE(  # noqa: F821 - PyInstaller injects this name.
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    name="aws-connect",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=is_linux,
    disable_windowed_traceback=False,
    argv_emulation=is_macos,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=icon_path,
)

if is_macos:
    app = BUNDLE(  # noqa: F821 - PyInstaller injects this name.
        exe,
        name="aws-connect.app",
        icon=icon_path,
        bundle_identifier="io.github.nyxaidios.awsconnect",
    )
else:
    app = exe
