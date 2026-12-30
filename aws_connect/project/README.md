# Build And Development

Source-only build configuration, PyInstaller hooks, and desktop/icon assets for
AWS Connect. For app usage, see the [overview](../../README.md); for user setup,
see [Installation](https://github.com/NyxAidios/AWS-Connect/wiki/Installation) and [Configuration](../../CONFIGURATION.md).

## Requirements
- Python 3.12 or later
- PyQt6
- boto3 and botocore; optional CRT for native console-login support
- AWS CLI v2 (2.32.0 or newer for IAM console login)
- Optional OpenSSH clients for [EC2 SSH](../../CONFIGURATION.md#ssh-over-session-manager)
  and [SFTP transfers](../../CONFIGURATION.md#sftp-file-transfers) over Session Manager

## Install

From the repository root, use a virtual environment and install an editable checkout:

```bash
python -m pip install -e ".[login]"
```

The `login` extra installs boto3 1.41+ with CRT. Plain `pip install -e .` keeps
the existing SDK dependency requirements. When native console-login support is
unavailable, the app uses the installed AWS CLI as a refreshable credential
provider without changing your AWS configuration. Frozen builds use the native
login dependencies in `requirements.txt`; Linux packages retain system SDKs.

`aws_connect/aws_login.py` owns profile-aware CLI login and cancellation for
both SSO and console login. `aws_connect/aws/sso.py` uses botocore's SSO and
token providers for legacy and named-session profiles, parallel synchronization,
and serialized atomic shared-credential updates. Other profile options and
non-SSO profiles are preserved. No separate SSO package is required. Sensitive
SSO and SSM SDK request/response logging is hidden only within the owning
thread's call by `logging_utils.hide_sensitive_sdk_logs`.

For profile setup and login, use [Configuration](../../CONFIGURATION.md#initial-aws-setup).
For IAM permissions and target-side roles, use [AWS Permissions](../../AWS_PERMISSIONS.md).
Credential-provider and background status-ownership conventions are documented
in the [repository instructions](../../.github/copilot-instructions.md).

## Run
```bash
aws-connect
```

## Build (PyInstaller)

This directory contains source-only build configuration, PyInstaller hooks, and
desktop/icon assets.
Required build inputs are included in source archives, but the directory is
excluded from installed application packages. Native and frozen builds copy
their required desktop/icon assets explicitly.
Launchpad's Debian build installs its launcher under `/usr/bin` and Python
modules under `/usr/lib/python3/dist-packages`, not `/usr/local`.
Native Linux builds install `assets/icons/hicolor/<size>/apps/aws-connect.png`
as `/usr/share/icons/hicolor/<size>/apps/aws-connect.png` for each supplied size,
preserving the source tree's relative paths. They also install
`assets/icons/hicolor/scalable/apps/aws-connect.svg` at
`/usr/share/icons/hicolor/scalable/apps/aws-connect.svg`, with mode `0644`
for both kinds of icon.

The spec uses `assets/icons/hicolor/1024x1024/apps/aws-connect.png` for Linux and
bundles that PNG as `aws-connect.png` at the resource root for Qt fallback on
every platform. Source-mode PNG fallback reads that same hicolor asset. Windows
uses `aws-connect.ico` for its EXE; macOS uses `aws-connect.icns` for its app bundle.

This spec produces a single-file executable on Linux/Windows and a macOS app
bundle.

```bash
pyinstaller --clean aws-connect.spec
```

Outputs are placed under `dist/`: `aws-connect` on Linux, `aws-connect.exe` on
Windows, and `aws-connect.app` on macOS.

Windows/macOS freezing retains SDK service data only for `ec2`, `ecs`, `eks`,
`rds`, `s3`, `ssm`, `sts`, `sso`, `sso-oidc`, and `signin`. All data for those services,
shared top-level SDK metadata, and CA certificates are preserved. The external
AWS CLI supplies its own service data for terminal and login commands. The app
uses the SSM SDK model to create port-forward sessions and retain their IDs before
launching the external Session Manager plugin.

The [QtGui hook](hooks/hook-PyQt6.QtGui.py) filters plugins before PyInstaller
scans their native dependencies. It retains the native Windows/Cocoa platform
and offscreen platform, PNG/ICO/ICNS/SVG image support, and all styles, platform
themes, accessibility, and TLS plugins. Other platform/image plugins and Qt
translation catalogs are omitted. PNG support is normally built into QtGui.
Linux freezing and native RPM/DEB dependencies are unchanged; bytecode
optimization remains `0` and symbol stripping remains disabled.

When adding an AWS service or a new image-format requirement, update the spec
or hook and the regressions in [the build tests](../../tests/test_build_scripts.py).
Offline collection/model tests do not replace native frozen-app checks for
startup, authentication refresh, transfers, Help, and icons.

## Configuration

See [Configuration](../../CONFIGURATION.md) for the
current settings schema, platform-specific settings and log paths, and an
example. Use **Settings** to edit application preferences.
