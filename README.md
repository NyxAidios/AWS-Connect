# AWS Connect

AWS Connect is a cross-platform desktop application for working with AWS
resources across accounts and regions. Browse EC2 instances, RDS databases,
ECS services and tasks, EKS workloads, and S3 buckets from one window.

Start or stop eligible EC2/RDS instances, connect to instances and containers
in your terminal, transfer and sync S3 files, and manage SSM port-forwarding
sessions. Available for Linux, Windows 11, and macOS.

[Overview](README.md) | [Configuration](CONFIGURATION.md) | [AWS Permissions](AWS_PERMISSIONS.md) | [License](LICENSE.md)

## Contents

- [Getting Started](#getting-started)
- [Accounts And Login](#accounts-and-login)
- [Browsing Resources](#browsing-resources)
- [Bookmarks](#bookmarks)
- [EC2 And RDS Actions](#ec2-and-rds-actions)
- [Container Connections](#container-connections)
- [S3 Files And Transfers](#s3-files-and-transfers)
- [Port Forwarding](#port-forwarding)
- [Help And Troubleshooting](#help-and-troubleshooting)
- [Privacy](#privacy)
- [License](#license)

## Getting Started

1. Follow [Installation](https://github.com/NyxAidios/AWS-Connect/wiki/Installation) to install the app and connection tools.

1. Follow [Configuration](CONFIGURATION.md) to set up AWS profiles, sign in, and
   choose application preferences.

1. Ask your administrator to check [AWS Permissions](AWS_PERMISSIONS.md) for the
   resources and actions you need. Successful login alone does not grant access.

Windows and macOS packages are published independently on the same
[release page](https://github.com/NyxAidios/AWS-Connect/releases).

## Accounts And Login

Choose an AWS profile in **Account**, then select the resource **Region**.
Use **AWS Login** when your profile needs browser authentication. IAM Identity
Center (SSO), IAM console login, and existing AWS profiles are supported.
After SSO login, temporary credentials for configured SSO profiles are
synchronized in parallel; individual sync failures appear in the login log.

Check the status bar for loading progress, login results, and errors. The
[credential-status guide](CONFIGURATION.md#credential-status) explains account
markers and refreshable expiry timestamps.

On initial loading or an Account/Region change, resource-list failures are
grouped under **Loading errors (N)...** in the status bar instead of opening
separate error windows. Select it to view details for the selected account and
region. Each error clears when that resource reloads successfully or you change
account/region. Manual refresh and resource-action errors keep their usual
notifications.

## Browsing Resources

Open the **EC2**, **ECS**, **RDS**, **EKS**, or **S3** tab. Type in its search
field to filter results. Counts reflect the visible results and, where
applicable, the number selected. EC2 and RDS label their counts as instances.

Use [Settings > Window](CONFIGURATION.md#application-settings) to choose how
action buttons, resource tabs, and context menus are labeled. In **Symbol only**
mode for buttons or tabs, hover over the symbol to see its label. Context menus
always show text.

Press **Esc** to clear the active resource filter. When a context menu or
**Settings** is open, **Esc** closes it first without changing the filter.

Previously loaded results are reused when you return to an account and region.
Use **Refresh** to see changes made outside the app. Automatic refresh is
optional and off by default; change it in [Settings](CONFIGURATION.md#application-settings).

In tables, click column headers to sort. Right-click a header to choose visible
columns, or use **Columns...** for the full selection dialog. Column layouts
and sort preferences are saved.

## Bookmarks

Select resources and click **🔖 Bookmark** to add them to **🔖 Bookmarks**.
In ECS and EKS, the button uses the last selected column. Already bookmarked
rows are skipped. You can also right-click a single resource and choose
**Bookmark**. The list is saved locally and can include resources from different
accounts and regions, including S3 buckets, folders, and objects.

The count beside the **Bookmarks** search field shows how many bookmarks match
the current filter. Opening **Bookmarks** keeps the selected row. If nothing is
selected, the first visible row in the current sort order is selected.

Select a bookmark and choose **📝 Edit** from the button row or context menu to
rename it. The dialog has separate read-only **Type**, **Account**, **Region**,
and **Target** fields; only **Name** is editable.
Alternatively, press **F2** in the list to edit the **Name** cell
in-place, **Enter** to save, or **Escape** to cancel. Names cannot be blank.
Renaming keeps the saved resource or search target and list order unchanged.

To remove a bookmark from **Bookmarks**, press **Delete** in the list or choose
**🗑️ Remove**. The confirmation is on by default. Select **Don't show
this again** before confirming to skip future prompts, or change **Confirm
bookmark removal** in **Settings > Bookmarks**. Keyboard focus returns to the
list after removal. Removing a single bookmark selects the next visible row,
or the previous one if the removed row was last. You can also choose **🗑️ Remove**
in the resource's menu. Removing a bookmark doesn't change anything in AWS. Hover over a name
to see its resource path, with ARNs shortened to their final names or IDs.

To remove several bookmarks, select a row and **Ctrl-click Remove**
(**Command-click** on macOS). The current row stays selected. Use
**Ctrl-click** (**Command-click** on macOS) to toggle rows and **Shift-click**
to select a range. Search and sorting still work; rows hidden by the filter
are deselected. Choose **Remove Selected** or press **Delete** in the list to
review the count and confirm the removal, even if single-removal confirmation
is off. Other bookmark actions are unavailable in this mode. Choose **Cancel**
or switch tabs to leave without removing anything, keeping the filter and sort
order. **Esc** clears a nonempty filter first; press it again with the filter
empty to leave the mode. A successful removal also returns to normal mode
without changing the filter or sort order.

The **Type** column shows specific kinds for ECS, EKS, and S3, such as
**ECS Service**, **EKS Deployment**, **S3 Bucket**, **S3 Object**, and
**S3 Prefix**. EC2 and RDS resources are labeled **EC2 Instance** and
**RDS Instance**. You can filter bookmarks by these labels.

To save a search, enter a filter and click **🔖 Bookmark** beside the search field.
Enter a name or accept the search text as the name. Saved searches appear
as **EC2 Search**, **ECS Search**, **RDS Search**, **EKS Search**, or
**S3 Search**. **Go To** or double-click opens the saved account, region,
and tab and restores the filter. New S3 search bookmarks also return to the
saved breadcrumb, whether that's the bucket list, a bucket, or a folder.
Older S3 search bookmarks still restore just the filter.

Select a bookmark and choose **🎯 Go To**, or double-click, to switch to its
account, region, and resource tab immediately. For a resource bookmark,
the app clears the destination tab's filter and selects the row when its listing
is ready. In ECS and EKS, **Go To** also loads the selected row's children, just
like double-clicking that row.
For a container, **Go To** selects it without opening a connection.
**Connect** uses the saved route and configured EC2 connection method without
refreshing resource listings. It stays disabled for targets known to be stopped
or ineligible. EKS checks the pod UID as part of connecting to avoid opening
a shell in a replacement pod.
**Info**, **Connect**, and other resource actions keep the Bookmarks tab open.
If a resource no longer exists, remove its bookmark; failures never remove
bookmarks automatically.

New entries go at the end. Move a selected bookmark with **Up**, **Down**, or
drag-and-drop. Clear the filter and sort by **#** ascending to reorder. Use
[Settings > Bookmarks](CONFIGURATION.md#application-settings) to opt in to
bookmarking ECS tasks and containers or EKS pods and containers, or to connect
instead of navigating on double-click.

## EC2 And RDS Actions

Select one or more rows, then use an action button or right-click menu.
Separators group EC2 connections, file transfers, port forwarding, start/stop,
command copies, and **Info**. RDS has separate port forwarding, start/stop, and
**Info** groups.

**Info** shows details about the selected resource and can copy its describe
command. Paste copied describe commands into a POSIX shell on Linux/macOS or
PowerShell on Windows.

- For a running EC2 instance, choose **Connect** to open an SSM shell in your
  terminal.

- Enable [SSH over Session Manager](CONFIGURATION.md#ssh-over-session-manager)
  to add **🐡 SSH** to the EC2 buttons and right-click menu. If you make SSH
  the primary action, including for double-click, the regular shell stays
  available as **SSM**.

- Use **Copy AWS connect command** in the right-click menu for the regular SSM
  shell command. When SSH is enabled, the menu also offers
  **Copy SSH connect command**, with the primary connection's copy entry first.
  Hold **Ctrl** on either connection action to copy its command instead.
  Paste into a POSIX shell on Linux/macOS or PowerShell on Windows.

- With SSH enabled and OpenSSH `sftp` installed, use **📂 SFTP**
  to open an interactive file-transfer session. Use **Copy SFTP connect command**
  in the right-click menu or hold **Ctrl** while choosing the SFTP action to
  copy its command. For one running instance, [download a file or folder or
  upload multiple files and folders](CONFIGURATION.md#sftp-file-transfers).
  Use **Add Files and Folders…** or drag a mixed selection onto **Local sources**.
  Use **Settings > SSH** to choose a custom SFTP client or manage overwrite confirmations.

- Use **Start** for stopped instances and **Stop** for running EC2 or available
  RDS instances. Some instance and database configurations do not support these
  actions.

- With multiple rows selected, actions affect only eligible resources. Review
  the affected count and any confirmation before proceeding, especially when
  stopping workloads.

- **Port Forward** requires a single running EC2 or available RDS instance;
  an RDS instance also needs an endpoint. See [Port Forwarding](#port-forwarding).

If an action is unavailable, check the resource state, selection, and
[required permissions and target setup](AWS_PERMISSIONS.md).

## Container Connections

In **ECS**, select a cluster, service, task, and container. In **EKS**, select
a cluster and drill down to the container you need. Choose **Connect** to open
a shell in your terminal.

You can select multiple containers, while parent drill-down levels remain
single-selection. Only eligible running containers are connected. ECS requires
ECS Exec to be enabled and available; EKS requires Kubernetes access and
`kubectl`. See [ECS Exec](AWS_PERMISSIONS.md#ecs-exec) and
[EKS And Kubernetes](AWS_PERMISSIONS.md#eks-and-kubernetes) for setup requirements.

Hold **Ctrl** while choosing Connect to copy the connection commands instead of
opening terminals. Paste copied commands into a POSIX shell on Linux/macOS or
PowerShell on Windows. Windows commands with quoted executable paths start with
PowerShell's `&` call operator.

## S3 Files And Transfers

Open a bucket in **S3**, then browse its folders and files. Select objects and
choose **Download**, or use **Upload** to choose local files or a folder.
You can also drop local files into an open bucket to upload them.

Use **Settings > S3 > Display order** to choose **Folders first**, **Files first**,
or **Keep mixed** (the default). Column sorting applies within each group;
descending sorts do not reverse the chosen folder/file grouping. Choose **Save**
to apply the order to the current listing without reloading it.

Press **Ctrl+C** in the S3 list to copy the selected bucket, folder, or object
URLs. Buckets copy as `s3://bucket`, without a trailing slash; multiple
selections copy one URL per line.

To open a location directly, choose **Edit address**, click unused space in the
breadcrumb bar, or press **Ctrl+L** / **Alt+D**. Paste an address such as
`s3://example-application-data/app-data/reports/` and press **Enter**. Press
**Esc** to cancel editing without changing the location or resource filter.
Clickable breadcrumbs and **Up** remain available; `s3://` opens the bucket list.

Addresses use the selected AWS account and region and require the usual S3
permissions. A path without a trailing `/` first checks for an exact object.
If found, its whole containing folder is listed with that object selected.
Otherwise, the path is opened as a folder prefix.
End the address with `/` to open a folder directly, including when an object
has the same name. Key characters are literal: spaces and repeated slashes are
preserved, and `%2F` is not decoded.

Use **Sync** to synchronize a local directory with a bucket or folder. Check
the remote location, local directory, and transfer direction before starting.
Enable **Delete files at destination not present at source** only when you
intend to remove destination-only data; leave it unchecked to preserve it.

Transfers show progress without blocking the main window. Deleting a folder
also deletes the objects beneath it; review the confirmation carefully.
See [S3 Data Access](AWS_PERMISSIONS.md#s3-data-access) for read, write, delete,
and encryption permissions.

## Port Forwarding

Select a supported EC2 or RDS instance and choose **Port Forward**. Enter the
local and remote ports and, when needed, the remote host. For RDS, choose an
SSM-managed EC2 instance that can reach the database.

In the EC2 picker, use **Start** for an eligible stopped instance.
Start and Refresh run in the background; errors and AWS Login dialogs remain
usable while the picker is open. Use **Refresh** to update the instance's state,
then select it once it is running.

Use your normal client against the chosen local port while the tunnel is
running. Database credentials and network access are still required.

Open **Port Forwards** to inspect sessions, stop or restart tunnels, remove
entries, and manage automatic restart. Start, restart, and stop run in the
background; results appear in the status bar. Closing AWS Connect waits for its
tunnel cleanup. Remote cleanup can remain unconfirmed if AWS is unavailable or
session termination is denied.
See [SSM Shells And Tunnels](AWS_PERMISSIONS.md#ssm-shells-and-tunnels) for
instance roles, network access, and session permissions.

## Help And Troubleshooting

Open **Help** or press **F1** for the Overview, Configuration, and AWS Permissions
guides, plus the AGPLv3 license. These documents are available offline in
installed packages. Choose a tab and use **Find in document** to search the
current document.

For installation instructions, follow the **Installation** link under
[Getting Started](#getting-started) to open the online wiki in your browser.

The **About** tab in Help shows application, operating system, Python, package,
and command-line tool versions, plus configuration and log paths. **Python packages**
includes `awscrt`, shown as `(not installed)` if the optional package is absent.
Use **Copy info** to copy these diagnostics. Tool versions load in the background
when you open About; no AWS login is required.

If login succeeds but an operation fails, check the status bar and
[Verify Access](AWS_PERMISSIONS.md#verify-access). For connection failures,
check the [required tools](https://github.com/NyxAidios/AWS-Connect/wiki/Installation#prerequisites) and target-side setup.
For application preferences or diagnostic logs, see
[Configuration](CONFIGURATION.md#settings-and-log-files).

## Privacy

AWS Connect does not send telemetry or automatic crash reports to the maintainers.
The [Privacy Policy](https://github.com/NyxAidios/AWS-Connect/wiki/Privacy-Policy)
explains what the app stores locally and what it sends to AWS or the destinations
you select.

## License

AWS Connect is licensed under the [GNU Affero General Public License, version 3](LICENSE.md)
(AGPLv3; SPDX identifier: `AGPL-3.0-only`). You may redistribute and modify it
under those terms. It is provided without any warranty.

The complete license is bundled with the application and available in
**Help > License**. The bundled text is a verbatim copy of the
[GNU AGPLv3 Markdown](https://www.gnu.org/licenses/agpl-3.0.md).
