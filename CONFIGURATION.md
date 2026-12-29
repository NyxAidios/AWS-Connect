# Configuration

Set up AWS profiles, sign in, and choose your AWS Connect preferences.

[Overview](README.md) | [Configuration](CONFIGURATION.md) | [AWS Permissions](AWS_PERMISSIONS.md) | [License](LICENSE.md)

## Contents

- [Initial AWS Setup](#initial-aws-setup)
- [Credential Status](#credential-status)
- [Application Settings](#application-settings)
  - [SSH Over Session Manager](#ssh-over-session-manager)
  - [SFTP File Transfers](#sftp-file-transfers)
- [Settings And Log Files](#settings-and-log-files)
- [Advanced Settings](#advanced-settings)

## Initial AWS Setup

Install the [required tools](https://github.com/NyxAidios/AWS-Connect/wiki/Installation#prerequisites) before configuring
profiles. Signing in only provides the permissions granted to your identity;
it does not grant access to every app feature. See [AWS Permissions](AWS_PERMISSIONS.md)
for the permissions and target-side setup needed by each action.

### IAM Identity Center (SSO)

Ask your administrator for your organization's IAM Identity Center start URL,
SSO region, account assignment, and permission-set name. Configure a profile:

```bash
aws configure sso --profile development
aws sso login --profile development
```

Repeat `aws configure sso` for other accounts or permission sets. The CLI stores
profiles in `%UserProfile%\.aws\config` on Windows or `~/.aws/config` on
Linux/macOS; `AWS_CONFIG_FILE` overrides that location. Add to your existing
configuration rather than replacing unrelated profiles. For example:

```ini
[sso-session organization]
sso_start_url = https://example.awsapps.com/start
sso_region = us-east-1
sso_registration_scopes = sso:account:access

[profile development]
sso_session = organization
sso_account_id = 111122223333
sso_role_name = DeveloperAccess
region = us-east-1

[profile production-readonly]
sso_session = organization
sso_account_id = 444455556666
sso_role_name = ReadOnlyAccess
region = eu-west-1
```

Replace the example URL, account IDs, regions, and permission-set names with
your assigned values. Legacy profiles with inline `sso_start_url` and
`sso_region` are also supported. The SSO region hosts Identity Center; the
profile's ordinary `region` selects the initial resource region and can differ.

After SSO browser login succeeds, AWS Connect synchronizes configured SSO
profiles in parallel using the AWS SDK and the CLI's cached tokens. Named SSO
sessions can refresh their tokens when the cached registration supports it.
`AWS_SSO_CACHE_PATH` overrides the synchronization cache directory.

Temporary credentials are saved to the shared credentials file, honoring
`AWS_SHARED_CREDENTIALS_FILE`. Existing profiles and other profile options are
preserved. Each update is atomic; a failed profile keeps its previous values
and is reported separately in the login log. Non-SSO login does not perform
SSO synchronization.

### IAM User Console Login

Use AWS CLI **2.32.0 or newer** and an IAM identity with
[SignInLocalDevelopmentAccess](https://docs.aws.amazon.com/signin/latest/userguide/security-iam-awsmanpol.html)
permissions. Add a profile without SSO settings to your AWS config, for example:

```ini
[profile iam-user]
region = us-east-1
```

Select that profile in the app and click **AWS Login**, or authenticate first:

```bash
aws login --profile iam-user --region us-east-1
```

The CLI opens your browser and manages the profile's `login_session` and cached
temporary credentials. Profiles with any `sso_*` settings, including
`sso_session`, use `aws sso login`. Correct incomplete SSO settings rather than
trying to use IAM console login for that profile.

### Existing Profiles And Credentials

Existing valid access-key, role, and process credentials continue to work.
`aws login` is browser-based console authentication, not access-key setup. If
the CLI rejects conflicting credentials or requests an identity replacement,
resolve that explicitly in a terminal. The app does not delete keys or confirm
identity replacement automatically.

For assumed roles, authenticate the source profile first. See
[Assume A Role](AWS_PERMISSIONS.md#assume-a-role) for a profile example and
the required permission/trust relationship.

## Credential Status

The Account dropdown shows credential-status markers. Non-SSO profiles start
with an unknown marker, even when saved keys exist. They turn green after
successful credential verification; authentication failures mark them failed.
Select **AWS Login** when a profile needs a new browser login.

For expiring credentials, the status bar shows the latest verified credential
expiry for the selected account and region. A timestamp labelled
**refreshable** is not the browser login session's final deadline: those
credentials can renew automatically. Static credentials without an expiration
do not show an expiry timestamp.

If an operation needs renewed credentials, complete the login prompt to resume
it, or cancel to leave it unfinished. Check the status bar for the result.

Resource-list errors during initial loading or an Account/Region change,
including permission and network failures, are consolidated in the status-bar
**Loading errors (N)...** notification. Select it to open non-modal, copyable
details for the selected account and region; no error window opens automatically.
Closing the details window does not clear failures. Each failure remains until
that resource reloads successfully or the account/region changes. Other resources
finishing or switching tabs does not dismiss it.

This notification does not replace AWS Login prompts or change notifications
for manual refreshes, connections, Start/Stop, transfers, or port forwards.

## Application Settings

Open **Settings** to edit application preferences. These are separate from
your AWS CLI profiles.

**Apply** saves and applies changes on the current tab without closing Settings.
**Save** applies changes on all tabs and closes the dialog. **Cancel** discards
only changes you haven't saved or applied.

**Reset This Tab** restores defaults only for the current Settings tab, leaving
pending edits in other tabs untouched.
**Reset All Settings** asks for confirmation before restoring defaults across
all editable Settings tabs. Both actions change the dialog fields only. Choose
**Apply** to save the defaults on the current tab or **Save** to save them on all tabs.

Resets do not change AWS profiles or credentials, saved bookmarks, resource
column layouts, or saved window size and tab order. Resetting **Terminal** replaces your custom
terminal list with the current platform's defaults. EKS defaults enable the
browser only when `kubectl` is found on `PATH`.

Application, Python package, and tool versions are available under **Help > About**.
The **Python packages** section includes `awscrt`, or `(not installed)` if absent.

- In **Settings > Window**, choose **Button appearance** and **Resource tab
  appearance** independently: **Symbol only**, **Text only**, or **Symbol and
  text** (the default). In **Symbol only** mode, hover over a button or tab
  to read its label. **Context menu appearance** is separate and offers
  **Symbol and text** (the default) or **Text only**. Choose **Apply** on the
  Window tab or **Save** to update the interface without changing the selected
  tab or tab order. The next menu you open uses the saved appearance.

- Leave the AWS CLI, `kubectl`, and OpenSSH path fields blank for automatic
  discovery. An empty field shows **Detected:** followed by the path, or
  **Not found on PATH**. That text is not saved as a custom path. Settings
  and **Help > About** reuse the discovery results until AWS Connect restarts.
  Browse to choose an executable without restarting.

- In **Settings > S3**, set **Display order** to **Folders first**, **Files first**,
  or **Keep mixed** (the default). Grouping stays fixed when switching between
  ascending and descending column sorts; the column sort applies within each
  group. **Apply** on the S3 tab or **Save** reorders the current listing locally,
  preserving selection, filters, and column preferences.
  This setting does not change bucket-list sorting.

- In **Settings > Bookmarks**, **Use Connect for EC2 and containers on
  double-click** replaces **Go To** for those resource types. It uses the saved
  route without rechecking resource listings. Targets already known to be
  ineligible cannot connect. **Enable bookmarking for ephemeral resources**
  lets you bookmark ECS tasks and containers and EKS pods and containers.
  Both options are off by default. Disabling ephemeral bookmarking keeps
  existing entries. A replacement pod is not the original target, even if it
  has the same name.

- **Confirm bookmark removal** is on by default. It controls single removals
  in normal mode on the Bookmarks tab, including **Delete** in the list.
  Selecting **Don't show this again** disables the setting only after a successful
  removal. You can re-enable it in **Settings > Bookmarks**. [Selection mode](README.md#bookmarks)
  always asks for confirmation, even if only one row is selected.

- Use **Settings > Terminal** to choose and order terminals, set executable
  paths, and customize launch/title arguments. Leave a path empty for automatic
  discovery; an empty title template disables terminal titles. On macOS,
  Ghostty, iTerm2, kitty, WezTerm, Alacritty, Tabby, and Contour are found on `PATH`
  first, then in `/Applications`, then `~/Applications`. On Linux, kitty is found on `PATH` first, then at
  `~/.local/kitty.app/bin/kitty`. Set an explicit executable path for other
  installation locations. Your configured terminal order is preserved.
  Select a terminal to enable **Edit**, **Remove**, **Up**, and **Down**.
  These buttons are disabled when no terminal is selected; **Up** is also
  disabled at the top and **Down** at the bottom. Reorder entries with these
  buttons or by dragging them. Choose **Apply** on the Terminal tab or **Save**
  to keep the new order.

  Choose **Check** beside **Remove** to check every entry in the current list,
  including unsaved edits, without opening terminal windows. Found entries
  receive a checkmark at the end of the line, after launch arguments and any
  custom path. Hover over an entry for its status and, when found,
  the resolved executable path or command. Entries without a checkmark may
  be unchecked, not found, or unavailable in the current session.

  Found and not-found results are cached for the current program run, including
  after **Apply**, **Save**, **Cancel**, or reopening Settings. Reordering entries or
  changing launch/title arguments preserves results. New names or executable
  paths remain unchecked unless that combination was already checked.
  Click **Check** again after installing, removing, or relocating
  a terminal. Nothing is checked automatically, and results are not saved to
  the settings file or used to select a terminal for connections.

  A checkmark confirms discovery only, not a successful launch, valid launch
  arguments, or an AWS connection. Terminal executable paths and launch arguments are
  trusted local configuration: only use executables and templates you trust.

- Ghostty is supported on Linux and macOS. Linux discovery uses `PATH` or
  an explicit executable path. New Linux defaults try it before kitty and
  `x-terminal-emulator`; existing saved lists are unchanged. To add it, choose
  **Add** in **Settings > Terminal**, set **Name** to `ghostty`, **Exec flag**
  to `-e`, and **Title args** to `--title={title}`. Leave **Path** empty for
  automatic discovery, then drag the entry to your preferred position.

- kitty is supported on Linux and macOS, not Windows. New default terminal
  lists try it before `x-terminal-emulator` on Linux or `osascript` on macOS.
  Existing saved lists are unchanged. To add kitty, choose **Add** in
  **Settings > Terminal**, set **Name** to `kitty`, leave **Exec flag** empty,
  and set **Title args** to `--title={title}`. Leave **Path** empty for automatic
  discovery, then drag the entry to your preferred position. Successful
  connections close the window; failed connections leave it open.

- Enable automatic resource refresh only if you want it; it is off by default.
  You can always use **Refresh** to reload the current view.

- Adjust logging and single-instance preferences as needed. Resource column
  layouts and window preferences are retained between sessions.

The following terminals are also included in new default lists. Existing saved
lists are unchanged: add an entry in **Settings > Terminal** with the lowercase
name and arguments below, then drag it to your preferred position. Leave **Path**
empty for discovery, or set it to the terminal's executable.

| Name | Platforms | Exec flag | Title args |
| --- | --- | --- | --- |
| `wezterm` | Linux, macOS, Windows | `start --always-new-process --` | Leave empty |
| `alacritty` | Linux, macOS, Windows | `-e` | `--title={title}` |
| `foot` | Linux with Wayland | Leave empty | `--title={title}` |
| `tilix` | Linux | `-e` | `--title={title}` |
| `tabby` | Linux, macOS, Windows | `run` | Leave empty |
| `monstar` | Linux with Wayland | `-e` | `--title={title}` |
| `ptyxis` | Linux | `--standalone --new-window --` | `--title={title}` |
| `contour` | Linux, macOS, Windows | `terminal execute` | Leave empty |
| `qterminal` | Linux | `-e` | Leave empty |

On Windows, automatic discovery uses WezTerm's `wezterm-gui.exe`, Alacritty's
`alacritty.exe`, and Tabby's `Tabby.exe`. Standard Program Files installations
and Tabby's per-user installation under Local AppData are also checked when
`PATH` does not expose the GUI executable. Choose `wezterm-gui.exe` for an
explicit WezTerm path to avoid an extra console window.

For a custom Windows terminal, select its executable rather than a batch
file or shortcut. Installed PowerShell executables launch directly; the
Microsoft Store PowerShell alias is still supported.

Contour is discovered through `PATH` or an explicit executable path. On macOS,
`contour.app/Contents/MacOS/contour` is also checked in both Applications folders.
On Windows, use the GUI `contour.exe`; custom or portable installations may need
an explicit path. Older saved `terminal` entries are handled automatically;
no settings reset is needed.

The launcher does not set resource titles for WezTerm, Tabby, Contour, or
QTerminal. Alacritty, foot, and Monstar receive an initial title that the running
application may replace; Ptyxis receives an initial tab title. foot and Monstar
are skipped outside Linux/Wayland. Ptyxis launches a standalone instance with a
new window. Tilix may reuse an existing instance according
to its preferences; its title applies to the terminal pane, not necessarily the
OS window. Tabby opens a tab and asks you to confirm **Run** before
executing the command; cancel that prompt to leave the command unstarted.
Older saved Tabby entries with `run --` are handled automatically; no reset of
your terminal preferences is needed.
Successful commands close their terminal tab or window, while failed commands
remain readable; a terminal's own hold preferences may keep successful tabs
open too. A reused Tabby window can remain open after its command tab closes.

### SSH Over Session Manager

Open **Settings > SSH** and select **Enable SSH over Session Manager**.
The feature is off by default. With it enabled, running EC2 instances get a
second **🐡 SSH** action. Choose **Use SSH as the primary EC2 connection** to
make SSH the first action and the double-click behavior. In that case, the
regular shell remains available as **SSM**.

The EC2 right-click menu groups command copies below the start/stop actions.
It keeps **Copy AWS connect command** for the regular SSM shell and adds
**Copy SSH connect command** when SSH is enabled. The primary connection's
copy entry comes first, matching the connection buttons.

- **OpenSSH client path:** Leave blank to discover `ssh` on `PATH`, or browse
  to the executable. Use native `ssh.exe` and `aws.exe` on Windows. Check the
  detected OpenSSH path and version under **Help > About**.

- **SSH user** and **Identity file:** Set the remote OS username and a local
  key file if needed. Leave either blank to use OpenSSH's normal defaults
  and configuration. The app saves only the path, not the key.

- **Remote port:** Set the port SSH listens on at the EC2 instance. The
  default is `22`; no local port needs to be chosen.

- **Additional SSH options:** Enter options such as `-vv -o ServerAliveInterval=30`
  or `-o "SendEnv LANG LC_*"`. Use single or double quotes to group values
  containing spaces. Backslashes are literal, including in Windows paths.
  Additional options cannot replace the target, proxy, port, user, or identity
  file, select another config file, or reuse a multiplexed connection. Do not
  enter a destination or remote command.

AWS Connect supplies the Session Manager proxy for each command without editing
SSH config files or changing OpenSSH host-key checks. There is no direct
connection fallback. SSH still needs an SSM-managed instance running `sshd` and
credentials accepted by the target OS. See [SSH setup and permissions](AWS_PERMISSIONS.md#ssm-shells-and-tunnels).

### SFTP File Transfers

In **Settings > SSH**, browse to an **SFTP client path** (`sftp.exe` on Windows)
or leave it blank for automatic detection. When SSH is enabled, the empty field
shows the result of looking next to the resolved `ssh` executable, then on
`PATH`. **Help > About** shows the executable in use. Restart AWS Connect to
refresh automatic detection after installing the client, or choose the client
explicitly without restarting.

Choose **📂 SFTP** on EC2 for an interactive session in your
terminal. Ctrl-click it or use **Copy SFTP connect command** to copy the
interactive command. SFTP uses the same SSH user, identity file, remote port,
and AWS profile as the shell. Shell-only options such as terminal allocation
(`-t`) do not apply to SFTP.

For a guided transfer, select **exactly one running EC2 instance** and choose
**Download** or **Upload**:

- **Download:** Enter a named remote file or folder and choose an existing local
  destination folder. Folders download recursively; no trailing slash is required.
  To replace an existing local file, the remote source must also be a file.

- **Upload:** Drag files and folders from your file manager onto **Local
  sources**. When empty, the list shows **Drag files and folders here**.
  Or choose **Add Files and Folders…** to select several files and folders
  together. Review or remove items, then choose an existing
  remote destination folder (`.` means the remote starting directory) and
  click **Upload**. Each item keeps its name, and folders upload recursively.
  Choose distinct source names within a batch.

Paths are literal; the dialogs do not expand wildcards. Uploads run in one
session. If an item fails, earlier items may already have transferred and the
remaining items are not attempted. If the terminal reports a command length
limit, split the upload into smaller groups or use interactive SFTP.

By default, AWS Connect asks you to confirm the source and destination before
opening the terminal: existing files may be replaced and folders merged.
To skip future confirmations, select **Don't show SFTP transfer warnings** in
the warning and confirm the transfer, or enable the option in **Settings > SSH**.
Uncheck it in Settings to restore confirmations. This does not skip path checks,
SSH prompts, or transfer errors.

Use a trusted local destination, and do not change it while downloading.
The app rejects existing download targets that contain links or other unsafe
entries. OpenSSH handles authentication, progress, and transfer errors.
Cancelling or failing may leave partial files; transfers do not retry automatically.

## Settings And Log Files

| Platform | Settings file | Default log file |
| --- | --- | --- |
| Linux | `~/.config/aws-connect/settings.json` | `~/.local/state/aws-connect/aws-connect.log` |
| macOS | `~/Library/Application Support/aws-connect/settings.json` | `~/Library/Logs/aws-connect/aws-connect.log` |
| Windows | `%APPDATA%\aws-connect\settings.json` | `%LOCALAPPDATA%\aws-connect\logs\aws-connect.log` |

On Linux, non-empty `XDG_CONFIG_HOME` and `XDG_STATE_HOME` replace the default
configuration and log base directories, respectively. On Windows, if the
preferred app-data variable is unset, the other is used; if both are unset,
the home directory is used as the base.

## Advanced Settings

Prefer **Settings** for routine changes. When editing the JSON file manually,
merge changes into your existing file rather than replacing saved terminal
configurations, bookmarks, column layouts, or window preferences.

Settings are nested by category: `aws`, `eks`, `s3`, `bookmarks`, `ssh`,
`terminal`, `logging`, `window`, `resources`, and `port_forward`. Missing values
retain their defaults.
This partial example keeps platform-specific terminal and log-file defaults:

```json
{
   "aws": {
      "profile": "default",
      "region": "us-east-1",
      "cli_path": "",
      "sso_max_workers": 8,
      "auto_refresh_resources": false
   },
   "s3": {
      "item_order": "mixed"
   },
   "bookmarks": {
      "connect_on_double_click": false,
      "allow_ephemeral": false,
      "confirm_removal": true
   },
   "ssh": {
      "enabled": false,
      "use_by_default": false,
      "ssh_path": "",
      "sftp_path": "",
      "sftp_skip_transfer_warning": false,
      "user": "",
      "port": 22,
      "identity_file": "",
      "extra_options": ""
   },
   "logging": {
      "debug": false,
      "max_bytes": 5242880,
      "backup_count": 3,
      "rotate_on_start": true
   },
   "window": {
      "single_instance": true,
      "button_appearance": "symbol_and_text",
      "tab_appearance": "symbol_and_text",
      "menu_appearance": "symbol_and_text"
   },
   "port_forward": {
      "auto_restart_default": true
   }
}
```

- `aws.cli_path` overrides the AWS CLI executable location; an empty value
  searches `PATH`. `aws.sso_max_workers` limits concurrent SSO profile syncs.

- `s3.item_order` selects `"folders_first"`, `"files_first"`, or `"mixed"`
  (default). It is separate from the saved S3 column sort preferences.

- `window.button_appearance` and `window.tab_appearance` each accept
  `"symbol_only"`, `"text_only"`, or `"symbol_and_text"` (default).
  `window.menu_appearance` accepts `"text_only"` or `"symbol_and_text"` (default).

- `bookmarks.items` is the app-managed list of saved resources and searches
  in manual order. Leave it unchanged when editing bookmark options by hand.

- `port_forward.auto_restart_default` sets the default automatic-restart choice
  for new port forwards. Change it under **Settings > AWS > Port fwd auto-restart**;
  the saved choice is retained across launches.

- `terminal.configs` is an ordered list of terminal entries with `name`, `path`,
  `exec_flag`, and optional `title_args`. Configure it under **Settings > Terminal**
  or omit it to use platform defaults. An empty `path` uses
  [automatic discovery](#application-settings); an explicit path takes precedence.

- `logging.debug` enables verbose logging. Omitting `logging.file` uses the
  default log path above; set it to an absolute path to override it, or to an
  empty string to disable file logging. `max_bytes`, `backup_count`, and
  `rotate_on_start` inside `logging` control rotation.

- `window.single_instance` prevents multiple app instances when enabled.
