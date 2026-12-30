#!/usr/bin/env python3
"""Commit a staged stable source bundle to the project's OBS package."""

import argparse
import os
import re
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

API_URL = "https://api.opensuse.org"
PROJECT = "home:NyxAidios"
PACKAGE = "aws-connect"
BUILD_URL = f"https://build.opensuse.org/package/show/{PROJECT}/{PACKAGE}"
RECIPES = {"aws-connect.spec", "PKGBUILD"}
ARCHIVE = re.compile(r"aws-connect-([0-9]+)\.([0-9]+)\.([0-9]+)\.tar\.gz")


def sources(directory: Path, *, checkout: bool = False) -> tuple[dict[str, Path], tuple[int, ...]]:
    files = {path.name: path for path in directory.iterdir() if not (checkout and path.name == ".osc")}
    if checkout and not files:
        return files, ()
    archives = files.keys() - RECIPES
    version = ARCHIVE.fullmatch(next(iter(archives))) if len(archives) == 1 else None
    if (
        not version
        or not RECIPES <= files.keys()
        or any(not path.is_file() or path.is_symlink() or path.stat().st_size == 0 for path in files.values())
    ):
        location = "OBS package" if checkout else "staged bundle"
        raise ValueError(f"The {location} must contain only aws-connect.spec, PKGBUILD, and one versioned archive.")
    return files, tuple(map(int, version.groups()))


def publish(bundle: Path, username: str, ssh_key: str) -> str:
    incoming, version = sources(bundle)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", username) or not ssh_key.strip():
        raise ValueError("Configure OBS_USER and the dedicated OBS_SSH_KEY in the obs-stable environment.")

    label = ".".join(map(str, version))
    with TemporaryDirectory() as temporary:
        work = Path(temporary)
        checkout = work / "package"
        key = work / "obs-key"
        key.write_text(ssh_key.rstrip() + "\n", encoding="utf-8")
        key.chmod(0o600)
        public_key = key.with_suffix(".pub")
        with public_key.open("wb") as stream:
            subprocess.run(
                ["ssh-keygen", "-y", "-P", "", "-f", str(key)], check=True, stdin=subprocess.DEVNULL, stdout=stream
            )
        config = work / "oscrc"
        config.write_text(
            f"[general]\napiurl = {API_URL}\ncookiejar = {work / 'cookies'}\n\n"
            f"[{API_URL}]\nuser = {username}\npass = \nsshkey = {public_key}\n",
            encoding="utf-8",
        )

        def osc(*args: str, cwd: Path = work, capture: bool = False) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                ["osc", "--no-keyring", "--config", str(config), "-A", API_URL, *args],
                cwd=cwd,
                check=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE if capture else None,
                encoding="utf-8",
            )

        meta = ET.fromstring(osc("api", f"/source/{PROJECT}/{PACKAGE}/_meta", capture=True).stdout)
        if meta.tag != "package" or meta.get("name") != PACKAGE:
            raise ValueError("OBS did not return the expected package metadata.")
        if meta.find("scmsync") is not None:
            raise ValueError("Disconnect SCM Sync from the OBS package before enabling source uploads.")
        osc("checkout", "--unexpand-link", "--output-dir", str(checkout), PROJECT, PACKAGE)
        current, current_version = sources(checkout, checkout=True)
        if version < current_version:
            return f"Skipped {label}: OBS already has a newer release."
        if version == current_version:
            if incoming.keys() == current.keys() and all(
                path.read_bytes() == current[name].read_bytes() for name, path in incoming.items()
            ):
                return f"Skipped {label}: the same sources are already in OBS."
            raise ValueError(f"Refusing to replace OBS sources for the existing version {label}.")

        for name in sorted(current.keys() - incoming.keys()):
            osc("rm", name, cwd=checkout)
        for name, path in incoming.items():
            copyfile(path, checkout / name)
        new_files = sorted(incoming.keys() - current.keys())
        osc("add", *new_files, cwd=checkout)
        osc("commit", "--skip-local-service-run", "-m", f"Update AWS Connect to {label}", cwd=checkout)
    return f"Submitted AWS Connect {label} to OBS. Check the target repositories for build and publication status."


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path, help="Directory produced by prepare_obs_source.py")
    args = parser.parse_args()
    try:
        result = publish(args.bundle, os.environ.get("OBS_USER", ""), os.environ.pop("OBS_SSH_KEY", ""))
    except (OSError, ValueError, ET.ParseError, subprocess.CalledProcessError) as error:
        raise SystemExit(f"Could not publish OBS sources: {error}") from error
    print(result)
    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with Path(summary).open("a", encoding="utf-8") as output:
            print(f"{result} [OBS package]({BUILD_URL})", file=output)


if __name__ == "__main__":
    main()
