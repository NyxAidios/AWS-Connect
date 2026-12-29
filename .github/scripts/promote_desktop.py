#!/usr/bin/env python3
"""Promote verified desktop packages without replacing published downloads."""

import argparse
import hashlib
import os
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from release_versions import (
    PACKAGE_SUFFIXES,
    PLATFORMS,
    TEST_TAG,
    VERSION_TAG,
    published_releases,
    read_json_file,
    render_report,
)

DEPENDENCY_ONLY = "<!-- aws-connect: dependency-only -->"


def gh(repository, *arguments):
    subprocess.run(["gh", "release", *arguments, "--repo", repository], check=True)


def eligible_releases(releases, stable_tag, main_sha):
    candidates = {}
    checked_sources = {}
    for release in sorted(releases, key=lambda item: item["published_at"], reverse=True):
        test = TEST_TAG.fullmatch(release["tag_name"])
        if not release.get("prerelease") or not test or test[1] != stable_tag:
            continue
        targets = {test[3]} if test[3] else set(PLATFORMS)
        if targets <= candidates.keys():
            continue
        source = release.get("target_commitish", "")
        if not isinstance(source, str) or not re.fullmatch(r"[a-f0-9]{40}(?:[a-f0-9]{24})?", source):
            raise ValueError(f"{test[0]} does not identify its source commit")
        if source not in checked_sources:
            result = subprocess.run(["git", "merge-base", "--is-ancestor", source, main_sha], check=False)
            if result.returncode not in (0, 1):
                result.check_returncode()
            checked_sources[source] = result.returncode == 0
        if not checked_sources[source]:
            print(f"Skipping {test[0]}: {source} has not been merged to main.")
            continue
        for target in targets:
            candidates.setdefault(target, (release, test[2]))
    return candidates


def stage_package(repository, work, stable_tag, target, release, build):
    test_tag = release["tag_name"]
    binary_name = f"aws-connect-{stable_tag[1:]}-{build}-{PACKAGE_SUFFIXES[target]}"
    expected_names = (binary_name, "dep-versions.json")
    asset_names = [asset["name"] for asset in release.get("assets", [])]
    if any(asset_names.count(name) != 1 for name in expected_names):
        raise ValueError(f"{test_tag} must contain exactly one {binary_name} and dep-versions.json")
    destination = work / target
    destination.mkdir()
    gh(
        repository,
        "download",
        test_tag,
        "--dir",
        str(destination),
        "--pattern",
        binary_name,
        "--pattern",
        "dep-versions.json",
    )
    binary, manifest = (destination / name for name in expected_names)
    if not binary.is_file() or binary.stat().st_size == 0:
        raise ValueError(f"{test_tag} has an empty or missing {binary_name}")
    report = render_report(read_json_file(manifest), test_tag)
    snapshot = manifest.rename(destination / f"dep-versions-{target}.{build}.json")
    return (binary, snapshot), report


def new_assets(stable, packages):
    existing = {asset["name"]: asset for asset in stable.get("assets", [])}
    for package in packages:
        previous = existing.get(package.name)
        if previous is None:
            yield str(package)
            continue
        with package.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if previous.get("digest") != f"sha256:{digest}":
            raise ValueError(f"Refusing to replace published asset {package.name}")


def promote(repository, version, main_sha, notes_template):
    stable_tag = f"v{version}"
    if not re.fullmatch(VERSION_TAG, stable_tag):
        raise ValueError(f"Invalid release version: {version}")
    releases = published_releases(repository)
    stable = next((release for release in releases if release["tag_name"] == stable_tag), {})
    if stable.get("prerelease"):
        raise ValueError(f"{stable_tag} exists as a pre-release, not a stable release")
    candidates = eligible_releases(releases, stable_tag, main_sha)
    if not candidates:
        print(f"No eligible desktop test packages for {stable_tag}.")
        if not stable:
            raise ValueError(f"Cannot create {stable_tag} without a verified desktop package")
        return "", ""

    with TemporaryDirectory() as temporary:
        work = Path(temporary)
        notes = stable.get("body") or notes_template
        packages = []
        copr_source = ""
        for target in PLATFORMS:
            if target not in candidates:
                continue
            release, build = candidates[target]
            files, report = stage_package(repository, work, stable_tag, target, release, build)
            packages.extend(files)
            marker = f"<!-- aws-connect: promoted {release['tag_name']} {target} -->"
            if marker not in notes:
                notes += f"\n\n{marker}\n## {target} build {build}\n{report}"
            if not copr_source and DEPENDENCY_ONLY not in (release.get("body") or "").splitlines():
                copr_source = release["target_commitish"]

        uploads = list(new_assets(stable, packages))
        notes_file = work / "release-notes.md"
        notes_file.write_text(notes, encoding="utf-8")
        if not stable:
            gh(
                repository,
                "create",
                stable_tag,
                "--target",
                main_sha,
                "--title",
                f"Release {version}",
                "--latest",
                "--notes-file",
                str(notes_file),
                *uploads,
            )
        else:
            if uploads:
                gh(repository, "upload", stable_tag, *uploads)
            if stable.get("body") != notes:
                gh(repository, "edit", stable_tag, "--notes-file", str(notes_file))
        for test_tag in sorted({release["tag_name"] for release, _ in candidates.values()}):
            gh(repository, "delete", test_tag, "--yes", "--cleanup-tag")
    return f"https://github.com/{repository}/releases/tag/{stable_tag}", copr_source


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    arguments = parser.parse_args()
    repository = os.environ["GITHUB_REPOSITORY"]
    template = Path(".github/release-notes/production.md").read_text(encoding="utf-8")
    notes = template.replace("{{VERSION}}", arguments.version).replace("{{REPO}}", repository)
    url, copr_source = promote(repository, arguments.version, os.environ["GITHUB_SHA"], notes)
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        print(f"url={url}", file=output)
        print(f"copr_source_sha={copr_source}", file=output)


if __name__ == "__main__":
    main()
