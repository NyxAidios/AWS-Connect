#!/usr/bin/env python3
"""Build unsigned Launchpad source uploads from a single Git snapshot."""

import argparse
import re
import runpy
import shutil
import subprocess
import tarfile
from datetime import datetime, timezone
from email.utils import format_datetime
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
UBUNTU_SERIES = {"noble": "24.04", "resolute": "26.04", "stonking": "26.10"}


def build_sources(build, email, output):
    if not re.fullmatch(r"[1-9][0-9]*\.[1-9][0-9]*", build):
        raise ValueError("PPA build must contain a positive run number and attempt, such as 12.1.")
    if not re.fullmatch(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", email):
        raise ValueError("Set the public PPA upload email to a valid address.")
    if output.exists():
        raise FileExistsError(f"PPA output already exists: {output}")

    commit, timestamp = subprocess.check_output(
        ["git", "show", "-s", "--format=%H %ct", "HEAD"], cwd=ROOT, encoding="utf-8"
    ).split()
    date = format_datetime(datetime.fromtimestamp(int(timestamp), tz=timezone.utc))
    with TemporaryDirectory(prefix="aws-connect-ppa-") as directory:
        work = Path(directory)
        archive = work / "checkout.tar"
        with archive.open("wb") as stream:
            subprocess.run(["git", "archive", "--format=tar", commit], cwd=ROOT, stdout=stream, check=True)
        snapshot = work / "snapshot"
        snapshot.mkdir()
        with tarfile.open(archive) as source:
            source.extractall(snapshot, filter="data")
        upstream = runpy.run_path(str(snapshot / "aws_connect" / "__version__.py")).get("__version__")
        if not isinstance(upstream, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", upstream):
            raise ValueError("The Git snapshot must have a three-component AWS Connect version.")

        uploads = work / "uploads"
        for series, ubuntu_version in UBUNTU_SERIES.items():
            version = f"{upstream}+ppa{build}~{ubuntu_version}"
            checkout = work / series / f"aws-connect-{version}"
            shutil.copytree(snapshot, checkout)
            (checkout / "debian" / "changelog").write_text(
                f"aws-connect ({version}) {series}; urgency=medium\n\n"
                f"  * Build AWS Connect {upstream} from commit {commit}.\n\n"
                f" -- AWS Connect <{email}>  {date}\n",
                encoding="utf-8",
            )
            subprocess.run(["dpkg-buildpackage", "-S", "-d", "-nc", "-us", "-uc"], cwd=checkout, check=True)
            destination = uploads / series
            destination.mkdir(parents=True)
            for suffix in (".dsc", ".tar.xz", "_source.buildinfo", "_source.changes"):
                package_file = checkout.parent / f"aws-connect_{version}{suffix}"
                if not package_file.is_file() or not package_file.stat().st_size:
                    raise ValueError(f"Missing or empty source package file: {package_file.name}")
                shutil.move(package_file, destination)
        shutil.copytree(uploads, output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--build", required=True, help="Positive run number and attempt, for example 12.1")
    parser.add_argument("--email", required=True, help="Public upload email for the generated changelogs")
    parser.add_argument("--output", required=True, type=Path, help="New directory for all three source uploads")
    args = parser.parse_args()
    try:
        build_sources(args.build, args.email, args.output)
    except (OSError, ValueError, subprocess.CalledProcessError, tarfile.TarError) as error:
        parser.exit(1, f"Could not prepare Launchpad uploads: {error}\n")


if __name__ == "__main__":
    main()
