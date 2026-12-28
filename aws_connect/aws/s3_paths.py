"""Confine remote S3 keys to a local download directory."""

from pathlib import Path, PureWindowsPath


def download_path(directory, key, prefix=""):
    if not key.startswith(prefix):
        raise ValueError(f"S3 key is outside the selected prefix: {key}")
    relative = key[len(prefix) :]
    parts = relative.split("/")
    if (
        not relative
        or relative.startswith("/")
        or PureWindowsPath(relative).drive
        or "\\" in relative
        or any(part in ("", ".", "..") or ":" in part for part in parts)
    ):
        raise ValueError(f"Unsafe S3 download key: {key}")
    root = Path(directory).resolve()
    target = root.joinpath(*parts).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        raise ValueError(f"S3 download path escapes destination: {key}") from None
    return str(target)
