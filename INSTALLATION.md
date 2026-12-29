# Installation

Install AWS Connect and the tools needed to connect to your AWS resources.

[Overview](README.md) | [Installation](INSTALLATION.md) | [Configuration](CONFIGURATION.md) | [AWS Permissions](AWS_PERMISSIONS.md) | [License](LICENSE.md)

## Contents

- [Prerequisites](#prerequisites)
- [Pre-built Packages](#pre-built-packages)
- [Fedora Copr Repositories](#fedora-copr-repositories)
- [Source Installation](#source-installation)
- [Next Steps](#next-steps)
- [Ubuntu PPA Repositories](#ubuntu-ppa-repositories)
- [Installation Troubleshooting](#installation-troubleshooting)

## Prerequisites

- [AWS CLI version 2](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html). IAM console login requires **2.32.0 or newer**.

- [Session Manager plugin](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-working-with-install-plugin.html) for EC2/SSM connections, ECS Exec, and port forwarding.

- Optional: [kubectl](https://kubernetes.io/docs/tasks/tools/) for EKS connections.

- Optional: OpenSSH client (`ssh`) for
  [EC2 SSH over Session Manager](CONFIGURATION.md#ssh-over-session-manager).
  Check with `ssh -V`. On Linux, install your distribution's OpenSSH client
  package if needed; macOS includes it. On Windows 11, enable the
  [OpenSSH Client optional feature](https://learn.microsoft.com/en-us/windows/terminal/tutorials/ssh#access-windows-ssh-client-and-ssh-server)
  if it is not installed. SSH over Session Manager also requires AWS CLI v2
  and the Session Manager plugin.

- Optional: OpenSSH `sftp` for [EC2 file transfers](CONFIGURATION.md#sftp-file-transfers).
  It is usually included with the OpenSSH client. Look for **SFTP path** under
  **Help > About** when SSH is enabled, or browse to the client in **Settings > SSH**.

A terminal emulator is needed for interactive connections.
[Ghostty](https://ghostty.org/download) and
[kitty](https://sw.kovidgoyal.net/kitty/binary/) are options on Linux and macOS.
[WezTerm](https://wezterm.org/installation.html), [Alacritty](https://alacritty.org/),
and [Tabby](https://tabby.sh/) support Linux, macOS, and Windows, as does
[Contour](https://github.com/contour-terminal/contour).
[foot](https://codeberg.org/dnkl/foot) and
[Monstar](https://github.com/rockorager/monstar) support Linux/Wayland.
[Tilix](https://github.com/gnunn1/tilix),
[Ptyxis](https://gitlab.gnome.org/chergert/ptyxis), and
[QTerminal](https://github.com/lxqt/qterminal) support Linux. Choose and order
installed terminals in [Settings](CONFIGURATION.md#application-settings),
where **Check** checks discovery without opening terminal windows.

Install these tools on the computer running AWS Connect. AWS profiles and login
are covered in [Configuration](CONFIGURATION.md#initial-aws-setup); resource
permissions and target-side setup are covered in [AWS Permissions](AWS_PERMISSIONS.md).

## Pre-built Packages

Download the package matching your operating system and distribution release
from the [Releases](https://github.com/NyxAidios/AWS-Connect/releases) page.

| Platform | Package | Installation |
| --- | --- | --- |
| Fedora 44 and 45 | RPM | Install the downloaded RPM with your package manager. |
| Ubuntu 24.04 LTS | `ubuntu2404` DEB | Install the downloaded DEB with your package manager. |
| Ubuntu 26.04 LTS and 26.10 | Shared `ubuntu26` DEB | Install the same DEB on either release. |
| Windows 11 | EXE | Run the downloaded executable. |
| macOS | App bundle | Extract the download, move the app to Applications, and open it. |

Linux package managers install the required Python and Qt dependencies. The
Windows and macOS packages do not require a separate Python installation.
The external tools listed under [Prerequisites](#prerequisites) are still needed.

On Linux, open **AWS Connect** from the applications menu or run `aws-connect`.
On Windows and macOS, launch the executable or app bundle.
If an existing taskbar or Dock shortcut still points to an older build, pin the
new executable or bundle again. The app identifier changed, but settings and AWS
profiles stay in the same locations.

## Fedora Copr Repositories

On Fedora 44 or 45 (x86_64), install from the
[stable Copr repository](https://copr.fedorainfracloud.org/coprs/nyxaidios/AWS-Connect/)
once a build is available. If `dnf copr` is not available, install `dnf5-plugins`
first.

```bash
sudo dnf copr enable nyxaidios/AWS-Connect
sudo dnf install aws-connect
```

For pre-release testing, use the
[test Copr repository](https://copr.fedorainfracloud.org/coprs/nyxaidios/AWS-Connect-test/)
instead: replace `nyxaidios/AWS-Connect` with `nyxaidios/AWS-Connect-test` in the
enable command. Keep only one channel enabled; DNF may otherwise install the
newer test package instead of the stable one.

## Source Installation

Requires [Python](https://www.python.org/downloads/) **3.12 or later**, including
virtual-environment support. The commands below use the virtual environment
directly; activation is not required.

1. Download the source tarball (`.tar.gz`) from the [Releases](https://github.com/NyxAidios/AWS-Connect/releases) page.

1. Extract it and enter the directory:

   Replace `SOURCE_ARCHIVE.tar.gz` and `EXTRACTED_DIRECTORY` with the actual
   archive and directory names from your download. Use the extracted directory
   containing `setup.py`.

   ```bash
   tar -xzpf SOURCE_ARCHIVE.tar.gz
   cd EXTRACTED_DIRECTORY
   ```

1. Create a virtual environment:

   Linux and macOS:

   ```bash
   python3 -m venv .venv
   ```

   Windows (PowerShell):

   ```powershell
   py -3 -m venv .venv
   ```

1. Install the application with optional native login support:

   Linux and macOS:

   ```bash
   .venv/bin/python -m pip install ".[login]"
   ```

   Windows (PowerShell):

   ```powershell
   .\.venv\Scripts\python.exe -m pip install ".[login]"
   ```

   Replace `".[login]"` with `.` to install without the optional login extra.
   IAM console login remains available through the AWS CLI.

1. Run it:

   Linux and macOS:

   ```bash
   .venv/bin/aws-connect
   ```

   Windows (PowerShell):

   ```powershell
   .\.venv\Scripts\aws-connect.exe
   ```

## Next Steps

Set up your [AWS profiles and application preferences](CONFIGURATION.md), then
follow the [everyday workflows](README.md#browsing-resources). Ask your
administrator to check [AWS Permissions](AWS_PERMISSIONS.md) if login succeeds
but resource access fails.

## Ubuntu PPA Repositories

On Ubuntu 24.04 LTS, 26.04 LTS, or 26.10, use the
[stable Launchpad PPA](https://launchpad.net/~nyxaidios/+archive/ubuntu/aws-connect)
once it has a published package for your release. If `add-apt-repository` is
unavailable, install `software-properties-common` first.

```bash
sudo add-apt-repository ppa:nyxaidios/aws-connect
sudo apt update
sudo apt install aws-connect
```

For pre-release testing, use the
[test PPA](https://launchpad.net/~nyxaidios/+archive/ubuntu/aws-connect-test)
instead by substituting `ppa:nyxaidios/aws-connect-test`. Keep only one channel
enabled. If a PPA does not yet have a package for your Ubuntu release, use the
[GitHub DEB](#pre-built-packages).

## Installation Troubleshooting

- If a connection tool is not found, check that it is installed and available
  on `PATH`. After installing AWS CLI, kubectl, or OpenSSH on `PATH`, restart
   AWS Connect to refresh detection, or browse to the executable in
   [Settings](CONFIGURATION.md#application-settings). On macOS, Ghostty, iTerm2,
   kitty, WezTerm, Alacritty, Tabby, and Contour are also discovered in `/Applications`
   and `~/Applications` without `PATH` changes. On Linux, kitty is also discovered
   at `~/.local/kitty.app/bin/kitty`; foot and Monstar require a Wayland session. Standard
   Windows WezTerm/Alacritty/Tabby installation directories are checked too.
   For portable or custom installations, configure the GUI executable path.

- Tabby requires confirmation in its own **Run** prompt before starting a
   connection. This is expected; AWS Connect does not disable that security prompt.

- If a remote shell reports an unknown `xterm-kitty` or `xterm-ghostty` terminal,
   or keys do not work correctly, the target may lack that terminal's terminfo.
   See [kitty's troubleshooting](https://sw.kovidgoyal.net/kitty/faq/) or
   [Ghostty's terminfo guide](https://ghostty.org/docs/help/terminfo).
   AWS Connect does not install terminfo or change terminal settings on your
   remote instances or containers.

- If Python cannot create the virtual environment, install your distribution's
  Python virtual-environment support and retry the source-install commands.

- Upgrading an older Ubuntu DEB may produce dpkg warnings such as
  `unable to delete old directory ... Directory not empty` for `/usr/local`.
  These mean dpkg kept non-empty shared directories. Do not remove
  `/usr/local` or its contents to silence the warning.
