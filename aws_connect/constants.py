"""Shared constants and default settings."""

import os
import sys
from pathlib import Path
from types import SimpleNamespace


def get_default_terminal_priority():
    """Return OS-specific terminal emulator defaults."""
    if sys.platform.startswith("win"):
        return [
            "wt",
            "alacritty",
            "wezterm",
            "tabby",
            "contour",
            "pwsh",
            "powershell",
            "cmd",
            "ConEmu64.exe",
            "ConEmu.exe",
            "Cmder.exe",
            "mintty.exe",
            "git-bash.exe",
        ]
    if sys.platform == "darwin":
        return [
            "ghostty",
            "iTerm2",
            "alacritty",
            "kitty",
            "wezterm",
            "tabby",
            "iTerm",
            "contour",
            "osascript",
        ]
    return [
        "konsole",
        "gnome-terminal",
        "xfce4-terminal",
        "ghostty",
        "alacritty",
        "kitty",
        "wezterm",
        "foot",
        "tilix",
        "tabby",
        "terminator",
        "monstar",
        "ptyxis",
        "contour",
        "qterminal",
        "x-terminal-emulator",
    ]


# Default exec flags for known terminal emulators.
# Empty string means the terminal uses special invocation logic (osascript, wt inner shell, etc.)
KNOWN_TERMINAL_EXEC_FLAGS = {
    "konsole": "-e",
    "terminator": "-e",
    "gnome-terminal": "--",
    "xfce4-terminal": "-e",
    "x-terminal-emulator": "--",
    "kitty": "",
    "ghostty": "-e",
    "wezterm": "start --always-new-process --",
    "alacritty": "-e",
    "foot": "",
    "tilix": "-e",
    "tabby": "run",
    "monstar": "-e",
    "ptyxis": "--standalone --new-window --",
    "contour": "terminal execute",
    "qterminal": "-e",
    "iTerm2": "",
    "iTerm": "",
    "osascript": "",
    "wt": "",
    "pwsh": "",
    "powershell": "",
    "cmd": "",
    "ConEmu64.exe": "-run",
    "ConEmu.exe": "-run",
    "Cmder.exe": "/task",
    "mintty.exe": "-e",
    "git-bash.exe": "-c",
}

KITTY_LINUX_RELATIVE_PATH = Path(".local") / "kitty.app" / "bin" / "kitty"

KNOWN_MACOS_TERMINAL_BUNDLES = {
    "ghostty": ("Ghostty.app", "ghostty"),
    "iTerm2": ("iTerm.app", "iTerm2"),
    "iTerm": ("iTerm.app", "iTerm2"),
    "kitty": ("kitty.app", "kitty"),
    "wezterm": ("WezTerm.app", "wezterm-gui"),
    "alacritty": ("Alacritty.app", "alacritty"),
    "tabby": ("Tabby.app", "Tabby"),
    "contour": ("contour.app", "contour"),
}

KNOWN_WINDOWS_TERMINALS = {
    "wezterm": ("wezterm-gui.exe", (("ProgramFiles", "WezTerm"),)),
    "alacritty": ("alacritty.exe", (("ProgramFiles", "Alacritty"),)),
    "tabby": ("Tabby.exe", (("LOCALAPPDATA", "Programs", "Tabby"), ("ProgramFiles", "Tabby"))),
    "contour": ("contour.exe", ()),
}

KNOWN_TERMINAL_TITLE_ARGS = {
    "konsole": "-p LocalTabTitleFormat={title}",
    "terminator": "-T {title}",
    "gnome-terminal": "--title={title}",
    "xfce4-terminal": "--title={title}",
    "x-terminal-emulator": "--title={title}",
    "ghostty": "--title={title}",
    "kitty": "--title={title}",
    "alacritty": "--title={title}",
    "foot": "--title={title}",
    "tilix": "--title={title}",
    "monstar": "--title={title}",
    "ptyxis": "--title={title}",
}


def get_default_terminal_configs():
    """Return OS-specific terminal emulator defaults as config dicts.

    Each entry has:
      - name: terminal identifier/display name
      - exec_flag: flag used to pass command (e.g. '-e', '--')
            - title_args: optional argument template with {title} for connect sessions
      - path: path to executable (empty = search in PATH)
    """
    names = get_default_terminal_priority()
    return [
        {
            "name": name,
            "exec_flag": KNOWN_TERMINAL_EXEC_FLAGS.get(name, "-e"),
            "title_args": KNOWN_TERMINAL_TITLE_ARGS.get(name, ""),
            "path": "",
        }
        for name in names
    ]


def terminal_configs_to_priority(configs):
    """Extract a plain priority list from terminal configs (for backward compat)."""
    return [c["name"] for c in configs]


def priority_to_terminal_configs(priority_list):
    """Convert a legacy priority list to terminal config dicts."""
    return [
        {
            "name": name,
            "exec_flag": KNOWN_TERMINAL_EXEC_FLAGS.get(name, "-e"),
            "title_args": KNOWN_TERMINAL_TITLE_ARGS.get(name, ""),
            "path": "",
        }
        for name in priority_list
    ]


def _get_config_dir() -> Path:
    if sys.platform.startswith("win"):
        location = os.environ.get("APPDATA") or os.environ.get("LOCALAPPDATA")
        base = Path(location) if location else Path.home()
        return base / "aws-connect"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "aws-connect"
    base = Path(os.environ["XDG_CONFIG_HOME"]) if os.environ.get("XDG_CONFIG_HOME") else Path.home() / ".config"
    return base / "aws-connect"


def _get_log_dir() -> Path:
    if sys.platform.startswith("win"):
        location = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
        base = Path(location) if location else Path.home()
        return base / "aws-connect" / "logs"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Logs" / "aws-connect"
    base = Path(os.environ["XDG_STATE_HOME"]) if os.environ.get("XDG_STATE_HOME") else Path.home() / ".local" / "state"
    return base / "aws-connect"


settings_path = _get_config_dir()
settings_filename = "settings.json"
settings_file = str(settings_path / settings_filename)
log_path = _get_log_dir()

# Platform-neutral paths for AWS CLI files (resolved via pathlib).
default_aws_config = str(Path.home() / ".aws" / "config")
default_aws_credentials = str(Path.home() / ".aws" / "credentials")
default_aws_sso_cache = str(Path.home() / ".aws" / "sso" / "cache")

default_profile = "default"
default_region = "us-east-1"
default_log_file = str(log_path / "aws-connect.log")

# Resolved AWS paths (honour environment overrides)
aws_sso_cache_path = os.getenv("AWS_SSO_CACHE_PATH") or default_aws_sso_cache
aws_config_file = os.getenv("AWS_CONFIG_FILE") or default_aws_config
aws_shared_credentials_file = os.getenv("AWS_SHARED_CREDENTIALS_FILE") or default_aws_credentials

DEFAULT_TERMINAL_PRIORITY = get_default_terminal_priority()
DEFAULT_TERMINAL_CONFIGS = get_default_terminal_configs()

# How many seconds before credential expiry to start showing the warning dialog.
EXPIRY_WARNING_THRESHOLD_SECONDS = 15 * 60  # 15 minutes

DEFAULT_LABEL_APPEARANCE = "symbol_and_text"

DEFAULT_SETTINGS = {
    "aws": {
        "profile": default_profile,
        "region": default_region,
        "cli_path": "",
        "sso_max_workers": 8,
        "auto_refresh_resources": False,
    },
    "eks": {
        "enabled": True,  # overridden at startup by auto-detection when not persisted
        "kubectl_path": "",
    },
    "ssh": {
        "enabled": False,
        "use_by_default": False,
        "ssh_path": "",
        "sftp_path": "",
        "sftp_skip_transfer_warning": False,
        "user": "",
        "port": 22,
        "identity_file": "",
        "extra_options": "",
    },
    "s3": {
        "enabled": True,
        "item_order": "mixed",
        "max_concurrent_transfers": 8,
        "default_download_dir": "",
    },
    "bookmarks": {
        "connect_on_double_click": False,
        "allow_ephemeral": False,
        "confirm_removal": True,
        "items": [],
    },
    "terminal": {
        "priority": DEFAULT_TERMINAL_PRIORITY,
        "configs": DEFAULT_TERMINAL_CONFIGS,
        "platform": sys.platform,
        "disable_flow_control": not sys.platform.startswith("win"),
    },
    "logging": {
        "debug": False,
        "file": default_log_file,
        "max_bytes": 5 * 1024 * 1024,
        "backup_count": 3,
        "rotate_on_start": True,
    },
    "window": {
        "single_instance": True,
        "remember_size": True,
        "size": [],
        "use_systray": False,
        "tab_order": [],
        "active_tab": "",
        "button_appearance": DEFAULT_LABEL_APPEARANCE,
        "tab_appearance": DEFAULT_LABEL_APPEARANCE,
        "menu_appearance": DEFAULT_LABEL_APPEARANCE,
    },
    "resources": {
        "bulk_action_warning": {
            "enabled": True,
            "threshold": 10,
        },
        "column_prefs": {
            "ec2": {},
            "rds": {},
            "ecs": {},
            "bookmarks": {},
        },
    },
    "port_forward": {
        "auto_restart_default": True,
    },
}

# ---------------------------------------------------------------------------
# Label components — split into emoji and text parts.
# Compose labels freely: f"{emojis.KEY} {strings.KEY}" or with custom text.
# Status indicators are emoji-only (no matching entry in `strings`).
# ---------------------------------------------------------------------------

emojis = SimpleNamespace(
    # Confirmation / navigation
    OK="✔️",
    CANCEL="✖️",
    SAVE="💾",
    CLOSE="❌",
    BROWSE="📂",
    RESET="↩️",
    RESET_ALL="🔃",
    ADD="➕",
    EDIT="📝",
    UP="🔼",
    DOWN="🔽",
    GO_TO="🎯",
    # Toolbar
    REFRESH="⟳",
    PORT_FORWARDS="🔀",
    LOGIN="🔐",
    SETTINGS="⚙️",
    HELP="❔",
    # Resource actions
    START="▶️",
    STOP="⏹️",  # shared by stop-instance and PF stop
    CONNECT="⚡",  # shared by connect-instance and connect-container
    SSH="🐡",
    PORT_FORWARD="⇄",
    INFO="ℹ️",
    # S3 explorer actions
    DOWNLOAD="⬇️",
    UPLOAD="⬆️",
    SYNC="🔄",
    FOLDER="📁",
    NEW_FOLDER="🗂️",
    DELETE="🗑️",
    FILE="📄",
    UP_DIR="↰",
    # Port forward manager
    RESTART="🔁",
    REMOVE="➖",
    SWEEP="🧹",
    # Clipboard / info dialogs
    CLIPBOARD="📋",  # copy info
    DOCUMENT="📄",  # copy JSON
    COMMAND="💻",  # shared by AWS CLI and kubectl commands
    # Tab labels
    EC2="🖥️",
    RDS="🛢️",
    ECS="📦",
    EKS="☸️",
    S3="🪣",
    BOOKMARK="🔖",
    # Status indicators (emoji-only, no matching entry in `strings`)
    STATUS_OK="✅",
    STATUS_ERROR="❌",
    STATUS_UNKNOWN="⚪",
    STATUS_LOADING="⏳",
)

strings = SimpleNamespace(
    # Confirmation / navigation
    OK="OK",
    CANCEL="Cancel",
    SAVE="Save",
    APPLY="Apply",
    CLOSE="Close",
    BROWSE="Browse",
    BROWSE_PROMPT="Browse…",
    RESET="Reset to defaults",
    ADD="Add",
    EDIT="Edit",
    NAME="Name",
    TYPE="Type",
    ACCOUNT="Account",
    REGION="Region",
    TARGET="Target",
    UP="Up",
    UP_ONE_LEVEL="Up one level",
    DOWN="Down",
    GO_TO="Go To",
    CONNECT="Connect",
    BOOKMARKS="Bookmarks",
    BOOKMARK="Bookmark",
    REMOVE_BOOKMARK="Remove",
    REMOVE_BOOKMARK_MENU="Remove",
    BOOKMARK_REMOVE_SELECTED="Remove Selected",
    BOOKMARK_REMOVE_MODIFIER_HINT="{modifier}-click to select multiple bookmarks.",
    BOOKMARK_REMOVAL_MODE=(
        "{count} selected. {modifier}-click to toggle rows, Shift-click to select a range. "
        "Esc clears the filter, or exits if it is empty."
    ),
    EDIT_BOOKMARK="Edit bookmark",
    BOOKMARK_NAME_REQUIRED="Enter a non-blank bookmark name without null characters.",
    BOOKMARK_NOT_SAVED="This bookmark is no longer saved.",
    BOOKMARK_CONFIRM_REMOVAL="Confirm bookmark removal",
    BOOKMARK_CONFIRM_REMOVAL_TOOLTIP="Removing bookmarks in selection mode always asks for confirmation.",
    BOOKMARK_REMOVE_CONFIRMATION='Remove the bookmark "{name}"?',
    BOOKMARK_REMOVE_ONE_SELECTED_CONFIRMATION="Remove 1 selected bookmark?",
    BOOKMARK_REMOVE_SELECTED_CONFIRMATION="Remove {count} selected bookmarks?",
    BOOKMARK_REMOVE_LOCAL_ONLY="This does not delete any AWS resources.",
    DONT_SHOW_AGAIN="Don't show this again",
    BOOKMARK_CONNECT_DEFAULT="Use Connect for EC2 and containers on double-click",
    BOOKMARK_EPHEMERAL="Enable bookmarking for ephemeral resources",
    BOOKMARK_EPHEMERAL_TOOLTIP="Allow new bookmarks for ECS tasks and containers and EKS pods and containers.",
    BOOKMARK_SEARCH="Type to filter bookmarks…",
    BOOKMARK_SAVE_SEARCH="Bookmark search",
    BOOKMARK_SAVE_SEARCH_TOOLTIP="Save the current search filter as a bookmark.",
    BOOKMARK_SEARCH_NAME="Name (leave blank to use the search text):",
    BOOKMARK_SEARCH_EXISTS="This search is already bookmarked for this account and region.",
    BOOKMARK_SEARCH_INVALID="A saved search needs a non-blank filter and a valid name.",
    BOOKMARK_SEARCH_S3_CONTEXT="Wait for S3 to load for the selected account and region before bookmarking this folder search.",
    BOOKMARK_EMPTY="Bookmark a resource or use the bookmark button beside a search field.",
    BOOKMARK_REORDER_HINT="Clear the filter and sort by # ascending to reorder bookmarks.",
    BOOKMARK_CHECKING="Checking bookmarked resource…",
    BOOKMARK_UNAVAILABLE="The bookmark action could not be completed.",
    BOOKMARK_NOT_FOUND="The bookmarked resource no longer appears in its original location.",
    BOOKMARK_REMOVE_HINT="If the resource no longer exists, you can remove its bookmark from AWS Connect.",
    BOOKMARK_POD_REPLACED="The bookmarked pod was replaced. No connection was opened.",
    BOOKMARK_PROFILE_MISSING="The bookmarked AWS profile is not configured.",
    BOOKMARK_ACCOUNT_CHANGED="The bookmarked AWS profile now points to a different account.",
    BOOKMARK_TAB_DISABLED="The bookmarked resource's tab is disabled in Settings.",
    COPY_S3_URL="Copy S3 URL",
    ADDRESS="Address",
    EDIT_ADDRESS="Edit address",
    ADDRESS_PLACEHOLDER="s3://bucket/prefix/",
    INVALID_ADDRESS="Enter an S3 address such as s3://bucket/prefix/.",
    CHECK="Check",
    PRIORITY="Priority",
    DISPLAY_ORDER="Display order",
    FOLDERS_FIRST="Folders first",
    FILES_FIRST="Files first",
    KEEP_MIXED="Keep mixed",
    DISPLAY_ORDER_HELP="Choose folder/file grouping; the selected column and sort direction apply within each group.",
    BUTTON_APPEARANCE="Button appearance",
    TAB_APPEARANCE="Resource tab appearance",
    MENU_APPEARANCE="Context menu appearance",
    SYMBOL_ONLY="Symbol only",
    TEXT_ONLY="Text only",
    SYMBOL_AND_TEXT="Symbol and text",
    TAB_LOADING="{name} (loading…)",
    RESET_TAB="Reset This Tab",
    RESET_ALL="Reset All Settings",
    RESET_ALL_CONFIRMATION="Reset the settings on every tab to defaults?\nNothing is saved until you choose Apply or Save.",
    APPLY_TAB_TOOLTIP="Apply and save changes in the current tab without closing Settings.",
    CLI_PATH_DETECTED="Detected: {path}",
    CLI_PATH_NOT_FOUND="Not found on PATH",
    CLI_PATH_HINT_HELP="Leave blank to use PATH, or browse to choose an executable.",
    TERMINAL_TITLE_ARGS="Title args",
    TERMINAL_TITLE_ARGS_EXAMPLE="e.g. --title or -p LocalTabTitleFormat={title}",
    TERMINAL_TITLE_ARGS_HELP="Use {title} for inline values; otherwise the title follows the flag.",
    CHECK_AVAILABILITY="Check availability",
    CHECKING_AVAILABILITY="Checking availability...",
    AVAILABILITY_TOOLTIP="Find configured terminals without launching them.",
    AVAILABILITY_UNCHECKED="Not checked.",
    AVAILABILITY_FOUND="Found: {path}\nDiscovery only; launch has not been tested.",
    AVAILABILITY_MISSING="Not found or unavailable in this session.",
    AVAILABILITY_FAILED="Availability check failed: {error}",
    # Toolbar
    REFRESH="Refresh",
    PORT_FORWARDS="Port Forwards",
    LOGIN="AWS Login",
    LOGIN_REQUIRED="AWS Login Required",
    LOGIN_REQUIRED_DETAIL="AWS credentials appear invalid or expired. Run AWS Login to retry?",
    LOGIN_PROFILE_CONTEXT="Profile: {profile} · Region: {region}",
    LOGIN_OTHER_PROFILE="Another AWS profile is signing in. Retry this action after that login finishes.",
    LOGIN_CANCELLED="AWS login cancelled.",
    LOGIN_FAILED="AWS login failed. Check output.",
    LOGIN_TOOLTIP="Sign in to AWS using the selected profile.",
    LOGIN_NEEDED_STATUS="AWS login required. Use AWS Login to continue.",
    LOGIN_RUNNING="Running AWS login...",
    LOGIN_STARTING="Starting AWS login...",
    LOGIN_CLI_REQUIRED="AWS CLI not configured. Please set the AWS CLI path in Settings.",
    LOGIN_SYNC_WARNING="AWS login succeeded. {count} profiles failed to sync.",
    CANCEL_LOGIN="Cancel Login",
    CONTINUE_LOGIN="Continue Login",
    CANCEL_LOGIN_TITLE="Cancel Login?",
    CANCEL_LOGIN_DETAIL="AWS login is waiting for browser confirmation.\nClosing will cancel the login.",
    LOGIN_IN_PROGRESS="Login In Progress",
    LOGIN_IN_PROGRESS_DETAIL="AWS credentials were received. Verification or credential sync is still running.\nDo you want to close this window?",
    CREDENTIALS_VERIFIED="AWS credentials verified.",
    CHECKING_CREDENTIALS="Checking AWS credentials...",
    CREDENTIALS_UNVERIFIED="AWS credentials not yet verified.",
    CREDENTIALS_FAILED="AWS credential verification failed.",
    CREDENTIALS_EXPIRY="Credentials expire {expiration} (refreshable).",
    CREDENTIALS_RECORDED_EXPIRY="Recorded credential expiry {expiration} (refreshable).",
    LOADING_ERRORS="Loading errors ({count})...",
    LOADING_ERRORS_TITLE="Resource loading errors",
    LOADING_ERRORS_TOOLTIP="View loading errors for the selected account and region.",
    LOADING_ERRORS_CONTEXT="Profile: {profile}\nRegion: {region}",
    SETTINGS="Settings",
    SETTINGS_SAVE_FAILED="Unable to save settings: {error}",
    HELP="Help",
    HELP_TOOLTIP="Open documentation (F1)",
    ABOUT="About",
    VERSION_CHECKING="(checking...)",
    OVERVIEW="Overview",
    INSTALLATION="Installation",
    CONFIGURATION="Configuration",
    PERMISSIONS="AWS Permissions",
    LICENSE="License",
    FIND_IN_DOCUMENT="Find in document",
    FIND_PREVIOUS="Previous match",
    FIND_NEXT="Next match",
    NO_MATCHES="No matches.",
    DOCUMENTATION_UNAVAILABLE="Documentation is unavailable in this installation.",
    HELP_LINK_UNAVAILABLE="This link is unavailable in the offline documentation.",
    # Resource actions
    START="Start",
    START_ERROR="Start Error",
    START_FAILED="Unable to start instance",
    STOP="Stop",
    SSM="SSM",
    COPY_AWS_COMMAND="Copy AWS connect command",
    COPY_SSH_COMMAND="Copy SSH connect command",
    COPY_SFTP_COMMAND="Copy SFTP connect command",
    CONNECT_SSH_TOOLTIP="Open SSH over Session Manager in a terminal.\nCtrl-click to copy the SSH connect command.",
    CONNECT_SHELL_TOOLTIP="Open an SSM session in a terminal.\nCtrl-click to copy the AWS connect command.",
    CONNECT_SFTP_TOOLTIP="Open SFTP over Session Manager in a terminal.\nCtrl-click to copy the SFTP connect command.",
    SSH="SSH",
    SSH_ENABLE="Enable SSH over Session Manager",
    SSH_PRIMARY="Use SSH as the primary EC2 connection",
    SSH_CLIENT_PATH="OpenSSH client path",
    SSH_CHOOSE_CLIENT="Select OpenSSH Client",
    SSH_USER="SSH user",
    SSH_PORT="Remote port",
    SSH_IDENTITY_FILE="Identity file",
    SSH_CHOOSE_IDENTITY="Select SSH Identity File",
    SSH_USE_DEFAULT="Use OpenSSH defaults when empty",
    SSH_EXTRA_OPTIONS="Additional SSH options",
    SSH_EXTRA_OPTIONS_HINT="e.g. -v -o ServerAliveInterval=30",
    SSH_CLIENT_NOT_FOUND="OpenSSH client not found. Install it or select its executable in Settings > SSH.",
    SSH_AWS_NOT_FOUND="AWS CLI not found. Install it or select its executable in Settings > AWS.",
    SSH_AWS_NATIVE_REQUIRED="Select the AWS CLI aws.exe executable in Settings > AWS.",
    SSH_IDENTITY_NOT_FOUND="SSH identity file not found. Check the path in Settings > SSH.",
    SSH_SETUP_FAILED="Unable to prepare SSH connection: {error}",
    SSH_OPTIONS_ONLY="Enter SSH options only, without a destination or remote command.",
    SSH_OPTION_NOT_ALLOWED="SSH option {option} is not available here.",
    SSH_OPTION_NEEDS_VALUE="SSH option {option} requires an argument.",
    SSH_OPTION_SYNTAX="Check the quotes in Additional SSH options.",
    SSH_CONFIG_OPTION_SYNTAX="Use -o Name=Value for SSH configuration options.",
    SSH_SINGLE_LINE="SSH connection arguments must be single-line text.",
    SSH_INVALID_PORT="Enter an SSH port between 1 and 65535.",
    SSH_INVALID_TARGET="SSH over Session Manager requires an EC2 instance ID.",
    SFTP="SFTP",
    SFTP_CLIENT_PATH="SFTP client path",
    SFTP_CHOOSE_CLIENT="Select OpenSSH SFTP Client",
    SFTP_CLIENT_PATH_HELP="Leave blank to use the SFTP client next to SSH or on PATH.",
    SFTP_DETECTION_DISABLED="Enable SSH to detect the SFTP client",
    SFTP_CLIENT_INVALID="Select a valid OpenSSH SFTP executable or leave the path blank for automatic detection.",
    SFTP_DOWNLOAD="Download via SFTP",
    SFTP_UPLOAD="Upload via SFTP",
    SFTP_TARGET="Instance",
    SFTP_LOCAL_SOURCES="Local sources",
    SFTP_DROP_SOURCES_HINT="Drag files and folders here",
    SFTP_LOCAL_DESTINATION="Local destination folder",
    SFTP_REMOTE_SOURCE="Remote file or folder",
    SFTP_REMOTE_DESTINATION="Remote destination folder",
    SFTP_FOLDER_HINT="Use . for the remote starting folder",
    SFTP_ADD_SOURCES="Add Files and Folders…",
    SFTP_CHOOSE_SOURCES="Select files and folders to upload",
    SFTP_LOCAL_FOLDER_PATH="Local folder path",
    SFTP_FOLDER_PATH_HINT="Enter an absolute folder path and press Enter.",
    SFTP_FOLDER_PATH_INVALID="Enter the absolute path to an existing local folder.",
    SHOW_HIDDEN_FILES="Show hidden files",
    SFTP_CHOOSE_DESTINATION="Select a download destination",
    SFTP_OVERWRITE_WARNING="Existing files may be replaced and folders may be merged. Continue?",
    SFTP_DOWNLOAD_RECURSION="Folders are downloaded recursively.",
    SFTP_SKIP_TRANSFER_WARNING="Don't show SFTP transfer warnings",
    SFTP_SKIP_TRANSFER_WARNING_HELP="Skip the overwrite confirmation. Path checks, SSH prompts, and errors still apply.",
    SFTP_TRANSFER_DETAILS="Source: {source}\nDestination: {destination}\n\n{warning}",
    SFTP_SELECTED_ITEMS="{count} selected items",
    SFTP_NO_UPLOAD_SOURCES="Choose at least one file or folder to upload.",
    SFTP_UPLOAD_NAME_CONFLICT="Two selected sources have the same name: {name}. Remove one and try again.",
    SFTP_INVALID_PATH="Enter a non-empty path without line breaks or control characters.",
    SFTP_NAMED_SOURCE="Choose a source with a name; the root folder, . and .. are not supported.",
    SFTP_INVALID_LOCAL_NAME="The name is not valid on this computer: {name}",
    SFTP_INVALID_LOCAL_PATH="Choose an existing local file or folder, not a link.",
    SFTP_INVALID_LOCAL_DESTINATION="Choose an existing local destination folder, not a link.",
    SFTP_UNSAFE_DESTINATION="The local download destination is not safe to overwrite: {path}",
    SFTP_LONG_PATH="The path is too long for the OpenSSH SFTP client.",
    SFTP_TERMINAL_LIMIT="The transfer exceeds the terminal command length limit. Try fewer items or an interactive SFTP session.",
    SFTP_SETUP_FAILED="Unable to prepare SFTP connection: {error}",
    SFTP_TRANSFER_FAILED="Unable to prepare SFTP transfer",
    PORT_FORWARD="Port Forward",
    INFO="Info",
    # Port forward manager
    RESTART="Restart",
    REMOVE="Remove",
    SWEEP="Remove Stale",
    PORT_FORWARD_STARTING="Starting port forward...",
    PORT_FORWARD_STARTED="Port forward started on localhost:{port}.",
    PORT_FORWARD_FAILED="Port forward failed: {error}",
    PORT_FORWARD_CLEANUP_UNCONFIRMED="Port-forward cleanup could not be confirmed.",
    STOPPING_PORT_FORWARDS="Stopping port forwards...",
    # Clipboard / info dialogs
    COPY_INFO="Copy info",
    COPY_JSON="Copy JSON",
    COPY_COMMAND="Copy AWS command",
    COPY_DESCRIBE_COMMAND="Copy describe command",
    COPY_DESCRIBE_COMMANDS="Copy describe commands",
    COPY_KUBECTL="Copy kubectl exec command",
    # Tab labels
    EC2="EC2",
    RDS="RDS",
    ECS="ECS",
    EKS="EKS",
    S3="S3",
    # S3 explorer actions
    BUCKET="bucket",
    PREFIX="prefix",
    OBJECT="object",
    DOWNLOAD="Download",
    UPLOAD="Upload",
    UPLOAD_FILES="Upload files…",
    UPLOAD_FOLDER="Upload folder…",
    SYNC="Sync",
    NEW_FOLDER="New Folder",
    DELETE="Delete",
)
