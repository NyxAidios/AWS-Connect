"""OpenSSH SFTP commands and literal file transfer batches."""

import os
import re
import stat
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from urllib.parse import quote

from .constants import strings
from .ssh_over_ssm import openssh_prefix, sftp_ssh_options, ssm_ssh_options

_WINDOWS_DEVICE_NAME = re.compile(r"(CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[0-9¹²³])", re.IGNORECASE)


def build_sftp_command(
    instance_id: str,
    profile: str,
    region: str,
    *,
    sftp_bin: str,
    ssh_bin: str,
    aws_bin: str,
    port: int,
    ssh_args: Sequence[str],
    windows: bool,
    batch: bool = False,
) -> list[str]:
    route = ssm_ssh_options(instance_id, profile, region, aws_bin=aws_bin, port=port, windows=windows)
    user, options = sftp_ssh_options(ssh_args)
    destination = f"sftp://{quote(user, safe='')}@{instance_id}" if user else instance_id
    # The first BatchMode value wins over sftp's implicit BatchMode=yes.
    batch_args = ["-o", "BatchMode=no", "-b", "-"] if batch else []
    return [
        *openssh_prefix(windows),
        sftp_bin,
        "-S",
        ssh_bin,
        "-P",
        str(port),
        *route,
        "-o",
        "ControlPath=none",
        *batch_args,
        *options,
        "--",
        destination,
    ]


def _batch_path(path: str) -> str:
    if not path or re.search(r"[\x00-\x08\x0a-\x1f\x7f]", path):
        raise ValueError(strings.SFTP_INVALID_PATH)
    # OpenSSH's batch parser preserves glob escapes outside quotes for get/put.
    return "".join(f"\\{char}" if char in "\\ \t\"'?#*[" else char for char in path)


def _validate_name(name: str, windows: bool) -> None:
    if name in ("", ".", ".."):
        raise ValueError(strings.SFTP_NAMED_SOURCE)
    if windows and (
        any(char in '\\:<>"|?*' or ord(char) < 32 for char in name)
        or name.endswith((" ", "."))
        or _WINDOWS_DEVICE_NAME.fullmatch(name.split(".", 1)[0].rstrip())
    ):
        raise ValueError(strings.SFTP_INVALID_LOCAL_NAME.format(name=name))


def _is_link(info) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def _validate_local_download(target: Path) -> bool:
    """Reject unsafe download targets and report whether the target is a file."""
    try:
        info = target.lstat()
    except FileNotFoundError:
        return False
    is_file = stat.S_ISREG(info.st_mode)
    pending = [(target, info)]
    while pending:
        path, info = pending.pop()
        if _is_link(info):
            raise ValueError(strings.SFTP_UNSAFE_DESTINATION.format(path=path))
        if stat.S_ISDIR(info.st_mode):
            pending.extend((child, child.lstat()) for child in path.iterdir())
        elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError(strings.SFTP_UNSAFE_DESTINATION.format(path=path))
    return is_file


@dataclass(frozen=True)
class SFTPTransfer:
    sources: tuple[str, ...]
    destination: str
    checked_batch: Callable[[], str]


def _resolve_local_path(local: Path) -> tuple[Path, bool]:
    local = local.expanduser().absolute()
    info = local.lstat()
    is_folder = stat.S_ISDIR(info.st_mode)
    if _is_link(info) or not (is_folder or stat.S_ISREG(info.st_mode)):
        raise ValueError(strings.SFTP_INVALID_LOCAL_PATH)
    return local.resolve(strict=True), is_folder


def _encode_batch(lines: list[str]) -> str:
    # fgets uses a 2048-byte buffer including the newline and terminator.
    if any(len(line.encode("utf-8")) > 2046 for line in lines):
        raise ValueError(strings.SFTP_LONG_PATH)
    return "\n".join(["progress", *lines, ""])


def _download_batch(local: Path, remote: str, *, recursive: bool) -> str:
    flags = "-R " if recursive else ""
    return _encode_batch([f"lcd -- {_batch_path(local.as_posix())}", f"get {flags}-- {_batch_path(remote)}"])


def make_sftp_download(local: Path, remote: str) -> SFTPTransfer:
    directory, is_folder = _resolve_local_path(local)
    if not is_folder:
        raise ValueError(strings.SFTP_INVALID_LOCAL_DESTINATION)
    name = remote.rstrip("/").rsplit("/", 1)[-1]
    _validate_name(name, windows=os.name == "nt")
    batch = _download_batch(directory, remote, recursive=True)

    def checked_batch():
        # A recursive get can report success for an empty directory over an existing file.
        if _validate_local_download(directory / name):
            return _download_batch(directory, remote, recursive=False)
        return batch

    return SFTPTransfer((remote,), str(directory), checked_batch)


def make_sftp_upload(local_paths: Sequence[Path], remote: str) -> SFTPTransfer:
    if not local_paths:
        raise ValueError(strings.SFTP_NO_UPLOAD_SOURCES)
    paths = tuple(local_paths)
    remote_arg = _batch_path(remote)
    return SFTPTransfer(tuple(map(str, paths)), remote, partial(_upload_batch, paths, remote_arg))


def _upload_batch(paths: tuple[Path, ...], remote_arg: str) -> str:
    lines = [f"cd -- {remote_arg}"]
    names = set()
    current_directory = None
    for path in paths:
        source, is_folder = _resolve_local_path(path)
        _validate_name(source.name, windows=False)
        if source.name in names:
            raise ValueError(strings.SFTP_UPLOAD_NAME_CONFLICT.format(name=source.name))
        names.add(source.name)
        if source.parent != current_directory:
            current_directory = source.parent
            lines.append(f"lcd -- {_batch_path(current_directory.as_posix())}")
        flags = "-R " if is_folder else ""
        lines.append(f"put {flags}-- {_batch_path(source.name)}")
    return _encode_batch(lines)
