"""Terminal emulator resolution and command launching."""

import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path, PureWindowsPath

from PyQt6.QtWidgets import QMessageBox

from .constants import (
    DEFAULT_TERMINAL_PRIORITY,
    KITTY_LINUX_RELATIVE_PATH,
    KNOWN_MACOS_TERMINAL_BUNDLES,
    KNOWN_TERMINAL_TITLE_ARGS,
    KNOWN_WINDOWS_TERMINALS,
    priority_to_terminal_configs,
    strings,
)
from .terminal_commands import (
    COMMAND_TERMINALS,
    TerminalBatch,
    _ps_command,
    _ps_encoded_args,
    build_cmd_command,
    build_terminal_argv,
    build_windows_child_argv,
    format_shell_command,
    resolve_windows_gui_terminal,
)


def _win_windows_apps_env():
    r"""Return an os.environ copy with the WindowsApps directory prepended to PATH.

    App execution aliases (wt.exe, pwsh from the Store, etc.) live in
    %LOCALAPPDATA%\Microsoft\WindowsApps.  That directory is added to PATH
    only for interactive shells, not for GUI-launched processes.  Prepending
    it explicitly lets both probes and subprocess.Popen calls find aliases
    regardless of how the application was started.
    """
    env = os.environ.copy()
    local_app_data = env.get("LOCALAPPDATA", "")
    if local_app_data:
        windows_apps = os.path.join(local_app_data, "Microsoft", "WindowsApps")
        env["PATH"] = windows_apps + os.pathsep + env.get("PATH", "")
    return env


def _win_probe_command(name):
    """Return True if *name* can be launched on Windows.

    shutil.which() fails for app execution aliases because the WindowsApps
    directory is absent from GUI process PATH.  We run 'where' with the
    directory explicitly injected so it is found regardless of launch context.
    """
    try:
        result = subprocess.run(
            ["where", name],
            capture_output=True,
            timeout=3,
            env=_win_windows_apps_env(),
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return result.returncode == 0
    except Exception:
        return False


def _win_is_pwsh_alias(executable):
    local_app_data = os.environ.get("LOCALAPPDATA")
    return executable == "pwsh" or bool(
        local_app_data
        and PureWindowsPath(executable) == PureWindowsPath(local_app_data, "Microsoft", "WindowsApps", "pwsh.exe")
    )


def _win_alias_launch(cmd_string):
    """Launch an app execution alias command without a visible console flash.

    App execution aliases (wt, pwsh from the Store) are zero-byte reparse
    points in WindowsApps.  Direct CreateProcess and plain cmd.exe /c both
    fail to invoke the alias dispatch mechanism.  The cmd.exe built-in
    'start' command is the only reliable way to fire the OS alias resolver
    from a non-interactive subprocess.

    'start "" <alias> ...' launches the alias in a new window (wt / pwsh each
    create their own window), and CREATE_NO_WINDOW suppresses the intermediate
    cmd.exe console so no flash appears.
    """
    CREATE_NO_WINDOW = 0x08000000
    # 'start ""' — empty string is the window title (required when first arg
    # looks like a quoted program name so cmd.exe doesn't misparse it).
    return subprocess.Popen(
        f'start "" {cmd_string}',
        shell=True,
        creationflags=CREATE_NO_WINDOW,
        env=_win_windows_apps_env(),
    )


def _normalize_terminal_configs(terminal_priority):
    """Normalize terminal priority to a list of config dicts.

    Accepts either:
      - A list of strings (legacy format): ["konsole", "gnome-terminal", ...]
      - A list of dicts (new format): [{"name": "konsole", "exec_flag": "-e", "path": ""}, ...]
    """
    if not terminal_priority:
        return []
    if isinstance(terminal_priority[0], dict):
        return [
            {**cfg, "title_args": cfg.get("title_args", KNOWN_TERMINAL_TITLE_ARGS.get(cfg.get("name"), ""))}
            for cfg in terminal_priority
        ]
    return priority_to_terminal_configs(terminal_priority)


def _resolve_terminal_emulator(terminal_priority):
    """Return (terminal_key, terminal_path, config) for the first available terminal.

    Accepts either a list of name strings or a list of config dicts.
    """
    configs = _normalize_terminal_configs(terminal_priority)
    for cfg in configs:
        terminal = cfg["name"]
        custom_path = cfg.get("path", "")

        if terminal in ("foot", "tilix", "monstar", "ptyxis", "qterminal") and not sys.platform.startswith("linux"):
            continue
        if terminal in ("foot", "monstar") and not (
            os.environ.get("WAYLAND_DISPLAY")
            or os.environ.get("WAYLAND_SOCKET")
            or os.environ.get("XDG_SESSION_TYPE", "").lower() == "wayland"
        ):
            continue

        # If a custom path is specified, use it directly.
        if custom_path:
            if os.path.isfile(custom_path):
                return terminal, custom_path, cfg
            continue

        if os.path.isabs(terminal) and os.path.exists(terminal):
            return terminal, terminal, cfg

        resolved = shutil.which(terminal)

        if sys.platform.startswith("win"):
            if terminal in KNOWN_WINDOWS_TERMINALS:
                gui = resolve_windows_gui_terminal(terminal, resolved)
                if gui:
                    return terminal, gui, cfg
                continue
            system_root = os.environ.get("SystemRoot", "C:\\Windows")
            if terminal == "wt":
                if resolved or _win_probe_command(terminal):
                    return terminal, terminal, cfg
                continue
            if terminal == "pwsh":
                if resolved:
                    return terminal, resolved, cfg
                if _win_probe_command(terminal):
                    return terminal, terminal, cfg
                continue
            if terminal == "cmd":
                cmd_path = os.path.join(system_root, "System32", "cmd.exe")
                if os.path.exists(cmd_path):
                    return terminal, cmd_path, cfg
                continue
            if terminal == "powershell":
                ps_path = os.path.join(system_root, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
                if os.path.exists(ps_path):
                    return terminal, ps_path, cfg
                continue

        if resolved:
            return terminal, resolved, cfg

        if sys.platform.startswith("linux") and terminal == "kitty":
            kitty_path = Path.home() / KITTY_LINUX_RELATIVE_PATH
            if kitty_path.is_file():
                return terminal, str(kitty_path), cfg

        if sys.platform == "darwin" and terminal in KNOWN_MACOS_TERMINAL_BUNDLES:
            bundle_name, executable_name = KNOWN_MACOS_TERMINAL_BUNDLES[terminal]
            for applications in (Path("/Applications"), Path.home() / "Applications"):
                bundle_path = applications / bundle_name / "Contents" / "MacOS" / executable_name
                if bundle_path.is_file():
                    return terminal, str(bundle_path), cfg

    return None, None, None


def _escape_osascript(command):
    """Escape a command string for osascript."""
    return command.replace("\\", "\\\\").replace('"', '\\"')


def _osascript_terminal_command(app_name, command):
    """Return an osascript snippet to run a command in a macOS terminal app."""
    escaped = _escape_osascript(command)
    if app_name in ["iTerm", "iTerm2"]:
        return (
            f'tell application "{app_name}" to create window with default profile\n'
            f'tell application "{app_name}" to tell current session of current window '
            f'to write text "{escaped}"'
        )
    return f'tell app "{app_name}" to do script "{escaped}"'


def _wrap_windows_command_for_utf8(command, terminal_key):
    """Ensure UTF-8 output in Windows terminals that default to legacy code pages."""
    if terminal_key in ["cmd", "wt"]:
        return f"chcp 65001 > nul & {command}"
    if terminal_key in ["pwsh", "powershell"]:
        preamble = "$OutputEncoding = [Console]::OutputEncoding = " "[System.Text.UTF8Encoding]::new(); "
        return f"{preamble}{command}"
    return command


def _linux_terminal_title_args(terminal_cfg, terminal_title):
    """Expand the configured title argument template into separate arguments."""
    title = str(terminal_title or "").strip()
    template = (terminal_cfg or {}).get("title_args", "")
    if not title or not isinstance(template, str) or not template.strip():
        return []
    try:
        args = shlex.split(template)
    except ValueError:
        return []
    if "{title}" not in template:
        return [*args, title]
    return [arg.replace("{title}", title) for arg in args]


def open_command_in_terminal(
    command,
    terminal_priority,
    parent=None,
    keep_open=True,
    keep_open_on_error=True,
    terminal_title=None,
    *,
    notify_error=None,
):
    """Launch literal argv or a trusted shell script in the first available terminal."""

    def report_error(title, message):
        if notify_error is None:
            QMessageBox.critical(parent, title, message)
        else:
            notify_error(title, message)

    terminal_priority = terminal_priority or DEFAULT_TERMINAL_PRIORITY
    terminal_key, terminal_emulator, terminal_cfg = _resolve_terminal_emulator(terminal_priority)
    if not terminal_emulator:
        report_error("Terminal Not Found", "No compatible terminal emulator found.")
        return None

    def report_launch_error(error):
        if isinstance(error, FileNotFoundError):
            report_error("Terminal Error", f"Terminal {terminal_emulator} not found.")
        else:
            report_error("Terminal Error", f"Unable to launch {terminal_emulator}: {error}")

    exec_flag = (terminal_cfg or {}).get("exec_flag", "")

    if sys.platform.startswith("win"):
        is_batch = isinstance(command, TerminalBatch)

        def fits_cmd(command_line):
            # cmd.exe can reject an oversized command after Popen has succeeded.
            if is_batch and len(command_line.encode("utf-16-le")) > 8191 * 2:
                report_error("Terminal Error", strings.SFTP_TERMINAL_LIMIT)
                return False
            return True

        def launch_alias(command_line):
            return _win_alias_launch(command_line) if fits_cmd(f'start "" {command_line}') else None

        def launch_native(arguments):
            return subprocess.Popen(
                arguments,
                executable=arguments[0],
                creationflags=0x00000010,  # CREATE_NEW_CONSOLE
                env=_win_windows_apps_env(),
            )

        try:
            if terminal_key in KNOWN_WINDOWS_TERMINALS:
                child_args = build_windows_child_argv(command, keep_open, keep_open_on_error)
                title_args = _linux_terminal_title_args(terminal_cfg, terminal_title)
                args = build_terminal_argv(terminal_key, terminal_emulator, terminal_cfg, child_args, title_args)
                if args is None:
                    return None
                return subprocess.Popen(
                    args,
                    creationflags=0x08000000,
                    env=_win_windows_apps_env(),
                )
            if terminal_key == "wt":
                # Use the first available Windows shell in the priority list as
                # the inner shell so the WT tab matches the user's preference.
                configs = _normalize_terminal_configs(terminal_priority)
                inner_priority = [c for c in configs if c["name"] in ("pwsh", "powershell", "cmd")]
                inner_key, inner_emulator, _ = _resolve_terminal_emulator(inner_priority)
                if not inner_key:
                    inner_key, inner_emulator = "cmd", "cmd"

                if inner_key in ("pwsh", "powershell"):
                    # Use -EncodedCommand (base64 UTF-16LE) so that:
                    # - semicolons in PS scripts don't trigger wt's tab separator
                    # - quoted paths survive without list2cmdline mangling them
                    # WT renders UTF-8 natively; the PS UTF-8 preamble is included
                    # inside the encoded script itself.
                    utf8_preamble = (
                        "$OutputEncoding = [Console]::OutputEncoding = " "[System.Text.UTF8Encoding]::new(); "
                    )
                    cmd_ps = _ps_command(command)
                    if keep_open:
                        ps_script = f"{utf8_preamble}{cmd_ps}"
                        ps_args = _ps_encoded_args(inner_emulator, ps_script, no_exit=True)
                    elif keep_open_on_error:
                        ps_script = (
                            f"{utf8_preamble}"
                            f"& {{ {cmd_ps}; $exit = $LASTEXITCODE; "
                            f"if ($exit -ne 0) {{ Write-Host 'Command failed.'; "
                            f"Read-Host 'Press Enter to close' }}; exit $exit }}"
                        )
                        ps_args = _ps_encoded_args(inner_emulator, ps_script)
                    else:
                        ps_args = _ps_encoded_args(inner_emulator, f"{utf8_preamble}{cmd_ps}")
                    inner_cmd = subprocess.list2cmdline(ps_args)
                else:
                    command = build_cmd_command(command)
                    # cmd inside wt.  Windows Terminal renders UTF-8 natively so
                    # we skip the chcp preamble — that eliminates the "> nul &"
                    # metacharacters that the outer cmd.exe in _win_alias_launch
                    # would misinterpret.  Build as a raw string (no list2cmdline)
                    # so quoted paths like "C:\Program Files\...\aws.EXE" survive.
                    if keep_open:
                        inner_cmd = f"cmd /k {command}"
                    elif keep_open_on_error:
                        inner_cmd = f"cmd /k {command} & if errorlevel 1 (echo Command failed.)"
                    else:
                        inner_cmd = f"cmd /c {command}"

                return launch_alias(f"wt {inner_cmd}")
            if terminal_key in ("pwsh", "powershell"):
                utf8_preamble = "$OutputEncoding = [Console]::OutputEncoding = " "[System.Text.UTF8Encoding]::new(); "
                cmd_ps = _ps_command(command)
                if keep_open:
                    ps_script = f"{utf8_preamble}{cmd_ps}"
                    args = _ps_encoded_args(terminal_emulator, ps_script, no_exit=True)
                elif keep_open_on_error:
                    ps_script = (
                        f"{utf8_preamble}"
                        f"& {{ {cmd_ps}; $exit = $LASTEXITCODE; "
                        f"if ($exit -ne 0) {{ Write-Host 'Command failed.'; "
                        f"Read-Host 'Press Enter to close' }}; exit $exit }}"
                    )
                    args = _ps_encoded_args(terminal_emulator, ps_script)
                else:
                    args = _ps_encoded_args(terminal_emulator, f"{utf8_preamble}{cmd_ps}")
                if terminal_key == "pwsh" and _win_is_pwsh_alias(terminal_emulator):
                    return launch_alias(subprocess.list2cmdline(["pwsh", *args[1:]]))
                return launch_native(args)
            if terminal_key == "cmd":
                command = _wrap_windows_command_for_utf8(build_cmd_command(command), terminal_key)
                if keep_open:
                    cmd_arg = "/k"
                    cmd_text = command
                elif keep_open_on_error:
                    cmd_arg = "/k"
                    cmd_text = f"{command} & if errorlevel 1 (echo Command failed.) else exit"
                else:
                    cmd_arg = "/c"
                    cmd_text = command
                # Pass the command line as a raw string (not a list) so Python
                # bypasses list2cmdline.  list2cmdline escapes inner quotes as \"
                # which cmd.exe does not understand, causing it to mangle quoted
                # paths like "C:\Program Files\...\aws.EXE".
                # CREATE_NEW_CONSOLE ensures a visible window is opened even
                # when this process has no console of its own (GUI launch).
                CREATE_NEW_CONSOLE = 0x00000010
                te = f'"{terminal_emulator}"' if " " in terminal_emulator else terminal_emulator
                command_line = f"{te} {cmd_arg} {cmd_text}"
                return (
                    subprocess.Popen(command_line, creationflags=CREATE_NEW_CONSOLE) if fits_cmd(command_line) else None
                )
            return launch_native([terminal_emulator, build_cmd_command(command)])
        except OSError as error:
            report_launch_error(error)
            return None

    command = format_shell_command(command)
    if sys.platform == "darwin" and terminal_key not in ("ghostty", "kitty", *COMMAND_TERMINALS):
        try:
            if terminal_key in ["iTerm", "iTerm2"]:
                script = _osascript_terminal_command(terminal_key, command)
                return subprocess.Popen(["osascript", "-e", script])
            if terminal_key in ["osascript", "/usr/bin/osascript"]:
                script = _osascript_terminal_command("Terminal", command)
                return subprocess.Popen([terminal_emulator, "-e", script])
            # Generic macOS fallback: use exec_flag.
            flag = exec_flag or "-e"
            return subprocess.Popen([terminal_emulator, flag, command])
        except OSError as error:
            report_launch_error(error)
            return None

    bash_command = command
    if keep_open:
        bash_command = f"{command}; exec bash"
    elif keep_open_on_error:
        bash_command = f"{command}; status=$?; if [ $status -eq 0 ]; then exit $status; else exec bash; fi"

    title_args = _linux_terminal_title_args(terminal_cfg, terminal_title)

    try:
        if terminal_key in COMMAND_TERMINALS:
            args = build_terminal_argv(
                terminal_key, terminal_emulator, terminal_cfg, ["bash", "-c", bash_command], title_args
            )
            return subprocess.Popen(args) if args is not None else None
        if terminal_key == "kitty":
            exec_args = [exec_flag] if exec_flag else []
            return subprocess.Popen([terminal_emulator, *title_args, *exec_args, "bash", "-c", bash_command])
        if terminal_key in ["gnome-terminal", "x-terminal-emulator"]:
            flag = exec_flag or "--"
            return subprocess.Popen([terminal_emulator, *title_args, flag, "bash", "-c", bash_command])
        if terminal_key == "terminator":
            flag = exec_flag or "-e"
            return subprocess.Popen([terminal_emulator, *title_args, flag, shlex.join(["bash", "-c", bash_command])])
        if terminal_key == "xfce4-terminal":
            flag = exec_flag or "-e"
            return subprocess.Popen([terminal_emulator, *title_args, flag, shlex.join(["bash", "-c", bash_command])])
        if terminal_key == "konsole":
            flag = exec_flag or "-e"
            return subprocess.Popen([terminal_emulator, *title_args, flag, "bash", "-c", bash_command])
        # Generic fallback: use the configured exec_flag (default to -e).
        flag = exec_flag or "-e"
        return subprocess.Popen([terminal_emulator, *title_args, flag, "bash", "-c", bash_command])
    except OSError as error:
        report_launch_error(error)
        return None
