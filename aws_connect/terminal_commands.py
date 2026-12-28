"""Command argument construction for terminal emulators."""

import base64
import logging
import os
import re
import shlex
import shutil
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from html import escape
from pathlib import Path

from .constants import KNOWN_TERMINAL_EXEC_FLAGS, KNOWN_WINDOWS_TERMINALS

COMMAND_TERMINALS = (
    "wezterm",
    "alacritty",
    "foot",
    "tilix",
    "tabby",
    "monstar",
    "ptyxis",
    "contour",
    "qterminal",
)


@dataclass(frozen=True)
class TerminalBatch:
    """A terminal command with batch input and a filename argument for Windows."""

    argv: Sequence[str]
    text: str
    batch_arg: int


@dataclass(frozen=True)
class TerminalConnection:
    argv: Sequence[str]
    failure_hint: str
    identity_check: tuple[Sequence[str], str] | None = None
    identity_error: str = ""
    disable_flow_control: bool = False


def resolve_windows_gui_terminal(terminal_key, resolved):
    """Find a GUI executable without treating a console CLI or batch shim as one."""
    executable_name, locations = KNOWN_WINDOWS_TERMINALS[terminal_key]
    if terminal_key == "wezterm":
        gui = shutil.which(executable_name)
        if gui:
            return gui
    elif resolved and Path(resolved).suffix.lower() == ".exe":
        return resolved
    if resolved:
        sibling = Path(resolved).with_name(executable_name)
        if sibling.is_file():
            return str(sibling)
    for variable, *parts in locations:
        base = os.environ.get(variable)
        if base:
            candidate = Path(base).joinpath(*parts, executable_name)
            if candidate.is_file():
                return str(candidate)
    return None


def _ps_encoded_args(executable, ps_script, no_exit=False):
    """Encode a PowerShell command without shell quoting or console-codepage loss."""
    encoded = base64.b64encode(ps_script.encode("utf-16-le")).decode("ascii")
    args = [executable]
    if no_exit:
        args.append("-NoExit")
    return [*args, "-EncodedCommand", encoded]


def _ps_command(command, *, capture=False):
    """Serialize a native process invocation or keep an internal shell script intact."""
    if isinstance(command, str):
        return f"& {command}" if command.startswith('"') else command
    if isinstance(command, TerminalConnection):
        return _ps_connection(command)
    if isinstance(command, TerminalBatch):
        argv = command.argv
        before = _ps_literal(subprocess.list2cmdline(argv[1 : command.batch_arg]) + ' "')
        after = _ps_literal('" ' + subprocess.list2cmdline(argv[command.batch_arg + 1 :]))
        arguments = f"({before} + $awsConnectBatchFile + {after})"
        # Windows PowerShell's redirected stdin can prepend a console encoding BOM.
        prepare = (
            "$awsConnectBatchFile = [System.IO.Path]::GetTempFileName(); try { "
            f"[System.IO.File]::WriteAllText($awsConnectBatchFile, {_ps_literal(command.text)}, "
            "[System.Text.UTF8Encoding]::new($false)); "
        )
        cleanup = "} finally { Remove-Item -LiteralPath $awsConnectBatchFile -ErrorAction Stop }; "
    else:
        argv = command
        arguments = _ps_literal(subprocess.list2cmdline([str(argument) for argument in argv[1:]]))
        prepare = cleanup = ""
    if capture:
        prepare = '$awsConnectStartInfo.RedirectStandardOutput = $true; $awsConnectOutput = ""; '
    read_output = "$awsConnectOutput = $awsConnectProcess.StandardOutput.ReadToEnd().TrimEnd(); " if capture else ""
    return (
        "$awsConnectStartInfo = New-Object System.Diagnostics.ProcessStartInfo; "
        f"$awsConnectStartInfo.FileName = {_ps_literal(argv[0])}; "
        "$awsConnectStartInfo.UseShellExecute = $false; "
        f"try {{ {prepare}$awsConnectStartInfo.Arguments = {arguments}; "
        "$awsConnectProcess = [System.Diagnostics.Process]::Start($awsConnectStartInfo); "
        f"{read_output}$awsConnectProcess.WaitForExit(); $global:LASTEXITCODE = $awsConnectProcess.ExitCode; {cleanup}}} "
        "catch { $global:LASTEXITCODE = 1; Write-Error -ErrorAction Continue $_ }"
    )


def _ps_literal(value):
    literal = str(value).replace("`", "``").replace("$", "`$")
    for quote in ('"', "\u201c", "\u201d", "\u201e", "\u201f"):
        literal = literal.replace(quote, "`" + quote)
    literal = literal.replace("\r", "`r").replace("\n", "`n")
    return f'"{literal}"'


def _ps_connection(command: TerminalConnection) -> str:
    invocation = _ps_command(command.argv)
    if command.identity_check is not None:
        probe, expected = command.identity_check
        invocation = (
            f"{_ps_command(probe, capture=True)}; if ($LASTEXITCODE -eq 0) {{ "
            f"if ($awsConnectOutput -ceq {_ps_literal(expected)}) {{ {invocation} }} "
            f"else {{ Write-Host {_ps_literal(command.identity_error)}; $global:LASTEXITCODE = 1 }} }}"
        )
    return f"{invocation}; if ($LASTEXITCODE -ne 0) {{ Write-Host {_ps_literal(command.failure_hint)} }}"


def _posix_connection(command: TerminalConnection) -> str:
    invocation = format_shell_command(command.argv)
    if command.identity_check is not None:
        probe, expected = command.identity_check
        invocation = (
            f"if awsConnectIdentity=$({format_shell_command(probe)}); then "
            f'if [ "$awsConnectIdentity" = {shlex.quote(expected)} ]; then {invocation}; '
            f"else printf '%s\\n' {shlex.quote(command.identity_error)} >&2; (exit 1); fi; else (exit $?); fi"
        )
    return (
        f'{{ {invocation}; awsConnectStatus=$?; if [ "$awsConnectStatus" -ne 0 ]; then '
        f"printf '%s\\n' {shlex.quote(command.failure_hint)} >&2; fi; (exit \"$awsConnectStatus\"); }}"
    )


def disable_terminal_flow_control(command: str) -> str:
    return f"stty -ixon; (sleep 1; stty -ixon) >/dev/null 2>&1 & {command}"


def format_shell_command(command, powershell=False, *, native_windows_args=False):
    """Render shell commands, or pipe a terminal batch to the client on POSIX."""
    if isinstance(command, TerminalConnection):
        if powershell:
            return _ps_connection(command)
        script = _posix_connection(command)
        return disable_terminal_flow_control(script) if command.disable_flow_control else script
    if isinstance(command, TerminalBatch):
        if powershell:
            return _ps_command(command)
        return f"printf %s {shlex.quote(command.text)} | {format_shell_command(command.argv)}"
    if powershell:
        if isinstance(command, str):
            return _ps_command(command)
        if native_windows_args:
            # Pass nested ProxyCommand quotes intact even in legacy Windows PowerShell.
            executable = _ps_literal(command[0])
            arguments = _ps_literal(subprocess.list2cmdline(command[1:]))
            return f"Start-Process -NoNewWindow -Wait -FilePath {executable} -ArgumentList {arguments}"
        arguments = [
            str(argument) if re.fullmatch(r"[A-Za-z0-9_./:\\-]+", str(argument)) else _ps_literal(argument)
            for argument in command
        ]
        prefix = "& " if arguments[0].startswith('"') else ""
        return prefix + " ".join(arguments)
    return command if isinstance(command, str) else shlex.join(str(argument) for argument in command)


def build_cmd_command(command):
    """Keep structured command data out of cmd.exe's expansion and parsing."""
    if isinstance(command, str):
        return command
    return subprocess.list2cmdline(build_windows_child_argv(command, False, False))


def build_windows_child_argv(command, keep_open, keep_open_on_error):
    """Run a command inside a GUI terminal without an intermediate console."""
    root = Path(os.environ.get("SystemRoot", "C:\\Windows"))
    executable = root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    script = "$OutputEncoding = [Console]::OutputEncoding = " "[System.Text.UTF8Encoding]::new(); "
    invocation = _ps_command(command)
    if keep_open:
        script += invocation
    else:
        script += f"& {{ {invocation}; $exit = $LASTEXITCODE; "
        if keep_open_on_error:
            script += 'if ($exit -ne 0) { Write-Host "Command failed."; Read-Host "Press Enter to close" }; '
        script += "exit $exit }"
    args = _ps_encoded_args(str(executable), script, no_exit=keep_open)
    args[1:1] = ["-NoLogo", "-NoProfile"]
    return args


def build_terminal_argv(terminal_key, executable, config, child_args, title_args):
    """Keep child arguments intact except for Tilix's command-string interface."""
    config = config or {}
    exec_flag = config.get("exec_flag") or KNOWN_TERMINAL_EXEC_FLAGS[terminal_key]
    try:
        exec_args = shlex.split(exec_flag)
    except (ValueError, TypeError, AttributeError) as error:
        logging.getLogger(__name__).warning("Invalid terminal exec flags for %s: %s", terminal_key, error)
        return None
    if terminal_key == "tabby" and exec_args == ["run", "--"]:
        exec_args = ["run"]
    if terminal_key == "contour" and exec_args[-1:] != ["execute"]:
        exec_args.append("execute")
    if terminal_key in ("wezterm", "tabby", "contour", "qterminal"):
        title_args = []
    if terminal_key == "tilix":
        title_args = [escape(argument, quote=False) for argument in title_args]
        child_args = [shlex.join(child_args)]
    elif terminal_key == "tabby":
        child_args = [f"--command={argument}" for argument in child_args]
    return [executable, *title_args, *exec_args, *child_args]
