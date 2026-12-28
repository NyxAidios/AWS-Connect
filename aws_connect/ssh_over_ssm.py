"""OpenSSH option validation and Session Manager proxy commands."""

import logging
import os
import re
import shlex
import subprocess
from collections.abc import Sequence

from .constants import DEFAULT_SETTINGS, strings

logger = logging.getLogger(__name__)

_SSH_SWITCHES = frozenset("46AaCgKkNnqTtvXxYy")
_SSH_OPTIONS_WITH_VALUES = frozenset("BbcDEeLmoRw")
_MANAGED_SSH_OPTIONS = frozenset(
    {
        "canonicalizehostname",
        "controlmaster",
        "controlpath",
        "controlpersist",
        "forkafterauthentication",
        "host",
        "hostname",
        "identityfile",
        "include",
        "knownhostscommand",
        "localcommand",
        "match",
        "port",
        "proxycommand",
        "proxyjump",
        "proxyusefdpass",
        "remotecommand",
        "user",
    }
)


def normalize_ssh_settings(raw):
    defaults = DEFAULT_SETTINGS["ssh"]
    if not isinstance(raw, dict):
        logger.warning("Invalid ssh settings; expected an object")
        return defaults.copy()
    normalized = {}
    for key, default in defaults.items():
        value = raw.get(key, default)
        if type(value) is not type(default) or (key == "port" and not 1 <= value <= 65535):
            logger.warning("Invalid ssh.%s setting; using the default", key)
            value = default
        normalized[key] = value
    return normalized


def _check_single_line(*values: str) -> None:
    if any(re.search(r"[\r\n\0]", value) for value in values):
        raise ValueError(strings.SSH_SINGLE_LINE)


def _parse_extra_options(text: str) -> list[str]:
    _check_single_line(text)
    lexer = shlex.shlex(text, posix=True)
    lexer.whitespace_split = True
    # Keep Windows paths literal while still allowing spaces inside quotes.
    lexer.commenters = lexer.escape = ""
    try:
        arguments = iter(list(lexer))
    except ValueError as error:
        raise ValueError(strings.SSH_OPTION_SYNTAX) from error

    parsed = []
    for argument in arguments:
        if len(argument) < 2 or not argument.startswith("-") or argument.startswith("--"):
            raise ValueError(strings.SSH_OPTIONS_ONLY)
        flags = argument[1:]
        for index, flag in enumerate(flags):
            option = f"-{flag}"
            parsed.append(option)
            if flag in _SSH_SWITCHES:
                continue
            if flag not in _SSH_OPTIONS_WITH_VALUES:
                raise ValueError(strings.SSH_OPTION_NOT_ALLOWED.format(option=option))
            value = flags[index + 1 :] or next(arguments, "")
            if not value or value.startswith("-"):
                raise ValueError(strings.SSH_OPTION_NEEDS_VALUE.format(option=option))
            if flag == "o":
                match = re.fullmatch(r"\s*([a-zA-Z][a-zA-Z0-9]*)\s*(?:=|\s)\s*(\S.*)", value)
                if not match:
                    raise ValueError(strings.SSH_CONFIG_OPTION_SYNTAX)
                if match[1].lower() in _MANAGED_SSH_OPTIONS:
                    raise ValueError(strings.SSH_OPTION_NOT_ALLOWED.format(option=match[1]))
            parsed.append(value)
            break
    return parsed


def ssh_login_arguments(user: str, identity_file: str, extra_options: str) -> list[str]:
    """Validate user-supplied settings before mixing them with the EC2 route."""
    _check_single_line(user, identity_file)
    arguments = []
    if user:
        arguments.extend(("-l", user))
    if identity_file:
        identity = os.path.abspath(os.path.expanduser(identity_file))
        if not os.path.isfile(identity):
            raise ValueError(strings.SSH_IDENTITY_NOT_FOUND)
        arguments.extend(("-i", identity))
    return [*arguments, *_parse_extra_options(extra_options)]


def build_ssh_command(
    instance_id: str,
    profile: str,
    region: str,
    *,
    ssh_bin: str,
    aws_bin: str,
    port: int,
    ssh_args: Sequence[str],
    windows: bool,
) -> list[str]:
    """Return literal OpenSSH argv with an AWS CLI proxy for this specific target."""
    _check_single_line(ssh_bin)
    route = ssm_ssh_options(instance_id, profile, region, aws_bin=aws_bin, port=port, windows=windows)
    return [*openssh_prefix(windows), ssh_bin, *route, "-S", "none", "-p", str(port), *ssh_args, "--", instance_id]


def openssh_prefix(windows: bool) -> list[str]:
    return [] if windows else ["env", "SHELL=/bin/sh"]


def ssm_ssh_options(
    instance_id: str, profile: str, region: str, *, aws_bin: str, port: int, windows: bool
) -> list[str]:
    """Route OpenSSH's transport to this captured AWS Session Manager target."""
    if not re.fullmatch(r"i-[0-9a-f]+", instance_id):
        raise ValueError(strings.SSH_INVALID_TARGET)
    if not 1 <= port <= 65535:
        raise ValueError(strings.SSH_INVALID_PORT)
    _check_single_line(aws_bin, profile, region)
    if windows and not aws_bin.lower().endswith(".exe"):
        raise ValueError(strings.SSH_AWS_NATIVE_REQUIRED)
    aws_args = [
        aws_bin,
        "ssm",
        "start-session",
        f"--profile={profile}",
        f"--region={region}",
        "--target",
        instance_id,
        "--document-name",
        "AWS-StartSSHSession",
        "--parameters",
        f"portNumber={port}",
        "--no-cli-auto-prompt",
        "--no-cli-pager",
    ]
    if windows:
        # An initial quote tells Win32 OpenSSH not to infer the executable boundary.
        proxy = f'"{aws_bin}" {subprocess.list2cmdline(aws_args[1:])}'
    else:
        proxy = shlex.join(aws_args)
    # OpenSSH expands percent tokens even when ProxyCommand arguments are quoted.
    proxy = proxy.replace("%", "%%")
    return [
        "-o",
        f"ProxyCommand={proxy}",
        "-o",
        f"HostName={instance_id}",
        "-o",
        "CanonicalizeHostname=no",
        "-o",
        "ProxyUseFdpass=no",
    ]


def sftp_ssh_options(ssh_args: Sequence[str]) -> tuple[str, list[str]]:
    """Extract the user and flags that are compatible with the SFTP subsystem."""
    user = ""
    options = []
    arguments = iter(ssh_args)
    for option in arguments:
        flag = option[1:]
        if flag in _SSH_OPTIONS_WITH_VALUES or flag in ("i", "l"):
            value = next(arguments)
            if flag == "l":
                user = value
            elif flag in ("c", "i"):
                options.extend((option, value))
            elif flag == "o":
                key = re.split(r"[=\s]+", value.strip(), maxsplit=1)[0].lower()
                if key not in ("sessiontype", "stdinnull", "requesttty"):
                    options.extend((option, value))
        elif flag in "46ACqv":
            options.append(option)
    return user, options
