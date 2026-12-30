#!/usr/bin/env python3
"""Stage one tagged source archive and its openSUSE and Arch build recipes."""

import argparse
import hashlib
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def git(*args: str) -> bytes:
    return subprocess.check_output(["git", "-C", str(ROOT), *args])


def prepare_source(tag: str, destination: Path, *, expected_commit: str | None = None) -> None:
    if not re.fullmatch(r"v[0-9]+\.[0-9]+\.[0-9]+", tag):
        raise ValueError(f"Expected a stable tag in vX.Y.Z format, not {tag!r}.")
    version = tag[1:]
    name = f"aws-connect-{version}"
    commit = git("rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}").decode("ascii").strip()
    if expected_commit is not None and commit != expected_commit:
        raise ValueError(f"{tag} does not point to the verified release commit {expected_commit}.")
    spec = git("show", f"{commit}:aws-connect.spec")
    source_version = git("show", f"{commit}:aws_connect/__version__.py").decode("utf-8")
    if re.findall(r"^Version:[ \t]+(\S+)", spec.decode("utf-8"), re.MULTILINE) != [version] or not re.search(
        rf'^__version__\s*=\s*"{re.escape(version)}"[ \t]*$', source_version, re.MULTILINE
    ):
        raise ValueError(f"{tag} does not match the app and RPM versions in {commit}.")

    template = git("show", f"{commit}:packaging/obs/PKGBUILD.in").decode("utf-8")
    if template.count("@VERSION@") != 1 or template.count("@SHA256@") != 1:
        raise ValueError(f"Invalid Arch package template in {commit}.")
    archive = git("archive", "--format=tar.gz", f"--prefix={name}/", commit)
    pkgbuild = template.replace("@VERSION@", version).replace("@SHA256@", hashlib.sha256(archive).hexdigest())

    destination.mkdir(parents=True)
    (destination / f"{name}.tar.gz").write_bytes(archive)
    (destination / "aws-connect.spec").write_bytes(spec)
    (destination / "PKGBUILD").write_text(pkgbuild, encoding="utf-8", newline="\n")
    print(f"Prepared {tag} ({commit}) for OBS in {destination}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag", help="Stable source tag, e.g. v1.2.3")
    parser.add_argument("--output", required=True, type=Path, help="New directory for the three OBS source files")
    parser.add_argument("--expected-commit", help="Require the tag to point to this verified release commit")
    args = parser.parse_args()
    try:
        prepare_source(args.tag, args.output, expected_commit=args.expected_commit)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        raise SystemExit(f"Could not prepare OBS sources: {error}") from error


if __name__ == "__main__":
    main()
