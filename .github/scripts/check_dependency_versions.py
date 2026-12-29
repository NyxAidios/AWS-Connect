#!/usr/bin/env python3
"""Restore a named release baseline and check for dependency updates without modifying it."""

import argparse
import logging
import os
import platform
import subprocess
import sys
import urllib.request

from release_versions import (
    COMPONENTS,
    PLATFORMS,
    SNAPSHOT,
    TEST_TAG,
    published_releases,
    read_json,
    read_json_file,
    release_platforms,
    release_snapshot,
    valid_platforms,
    valid_tag,
    validate_manifest,
    write_json,
)

PYPI_BASE_URL = "https://pypi.org/pypi"  # hardcoded scheme to prevent file:// access
DEPS = list(COMPONENTS[:-1])
PYTHON_KEY = "Python"
CACHE_FILE = "release-baseline.json"


def get_pypi_version(package):
    """Return the latest release version string from PyPI."""
    # Only allow known package names from the hardcoded DEPS list.
    if package not in DEPS:
        raise ValueError(f"Unknown package: {package}")
    url = f"{PYPI_BASE_URL}/{package}/json"
    if not url.startswith("https://"):
        raise ValueError(f"Refusing non-HTTPS URL: {url}")
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 — URL is validated above
        data = read_json(resp.read(), url)
    return data["info"]["version"]


def restore_baseline(tag="latest"):
    repository = os.environ["GITHUB_REPOSITORY"]
    release = {}
    releases = None
    if tag == "latest":
        releases = published_releases(repository)
        release = max(releases, key=lambda item: item["published_at"], default={})
        tag = release.get("tag_name", "none")
    elif tag != "none":
        if not valid_tag(tag):
            raise ValueError(f"Invalid baseline release tag: {tag}")
        response = subprocess.run(
            ["gh", "api", f"repos/{repository}/releases/tags/{tag}"],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        release = read_json(response.stdout, f"GitHub release {tag}")
        if not isinstance(release, dict) or release.get("tag_name") != tag:
            raise ValueError(f"Invalid GitHub release metadata for {tag}")
    if tag != "none" and not valid_tag(tag):
        raise ValueError(f"Invalid baseline release tag: {tag}")
    baseline = {"tag": None if tag == "none" else tag, "platforms": {}}
    if release:
        restore_platform_baselines(baseline, release, releases, repository)
    write_json(CACHE_FILE, baseline)
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        output.write(f"baseline_tag={tag}\n")
    print(f"Baseline release: {tag}")


def restore_platform_baselines(baseline, release, releases, repository):
    targets = release_platforms(release)
    manifests = {}
    for target in PLATFORMS:
        selected = release
        if target not in targets:
            if not release.get("published_at"):
                continue
            if releases is None:
                releases = published_releases(repository)
            selected = max(
                (
                    candidate
                    for candidate in releases
                    if candidate["published_at"] <= release["published_at"] and target in release_platforms(candidate)
                ),
                key=lambda candidate: candidate["published_at"],
                default=None,
            )
            if selected is None:
                continue
        tag = selected["tag_name"]
        if not valid_tag(tag):
            raise ValueError(f"Invalid baseline release tag: {tag}")
        name = release_snapshot(selected, target)
        if name is None:
            logging.warning("Release %s has no dependency metadata for %s", tag, target)
            continue
        key = (tag, name)
        if key not in manifests:
            response = subprocess.run(
                ["gh", "release", "download", tag, "--pattern", name, "--output", "-"],
                check=True,
                stdout=subprocess.PIPE,
                text=True,
                encoding="utf-8",
            )
            manifests[key] = read_json(response.stdout, f"{tag}/{name}")
        try:
            manifest = validate_manifest(manifests[key], tag if TEST_TAG.fullmatch(tag) else None)
            if snapshot := SNAPSHOT.fullmatch(name):
                build_tag = f"{tag}-test.{snapshot[2]}"
                if manifest["build_tag"] not in (build_tag, f"{build_tag}-{target}"):
                    raise ValueError("Snapshot does not belong to this platform build")
            baseline["platforms"][target] = manifest["platforms"][target]
            if tag != baseline["tag"]:
                baseline.setdefault("platform_tags", {})[target] = tag
        except (KeyError, ValueError) as error:
            logging.warning("No usable build-captured metadata for %s/%s: %s", tag, name, error)


def main():
    baseline = read_json_file(CACHE_FILE) if os.path.exists(CACHE_FILE) else {}
    previous = baseline.get("platforms", {}) if isinstance(baseline, dict) else {}
    if not valid_platforms(previous):
        previous = {}
    print("Fetching latest versions from PyPI...")
    current_versions = {}
    for dep in DEPS:
        try:
            current_versions[dep] = get_pypi_version(dep)
            print(f"  {dep}: {current_versions[dep]}")
        except Exception as e:
            print(f"  ERROR fetching {dep}: {e}", file=sys.stderr)
            sys.exit(1)

    current_versions[PYTHON_KEY] = platform.python_version()
    print(f"  {PYTHON_KEY}: {current_versions[PYTHON_KEY]}")

    changed = any(
        previous.get(target, {}).get(key) != current_versions[key] for target in PLATFORMS for key in COMPONENTS
    )
    baseline_tag = baseline.get("tag") if isinstance(baseline, dict) else None
    platform_tags = baseline.get("platform_tags", {}) if isinstance(baseline, dict) else {}
    if (
        not isinstance(platform_tags, dict)
        or not platform_tags.keys() <= set(PLATFORMS)
        or not all(valid_tag(tag) for tag in platform_tags.values())
    ):
        logging.warning("Invalid platform tags in dependency baseline")
        platform_tags = {}
    report_lines = [
        f"Baseline release: `{baseline_tag}`." if baseline_tag else "No previous published release.",
        *(f"Previous {target} release: `{tag}`." for target, tag in platform_tags.items()),
        "",
        "| Package | Windows Previous | macOS Previous | Available | Changed |",
        "|---------|------------------|----------------|-----------|---------|",
    ]
    for key in COMPONENTS:
        versions = [previous.get(target, {}).get(key, "N/A") for target in PLATFORMS]
        current = current_versions[key]
        marker = "Yes" if any(version != current for version in versions) else ""
        report_lines.append(f"| {key} | {versions[0]} | {versions[1]} | {current} | {marker} |")
    report = "\n".join(report_lines)

    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        output.write(f"deps_changed={'true' if changed else 'false'}\n")
        output.write(f"version_report<<REPORT_EOF\n{report}\nREPORT_EOF\n")
    print(report)
    print("Dependency changes detected." if changed else "No dependency changes detected.")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--restore-only", action="store_true")
    parser.add_argument("--baseline-tag", default="latest")
    arguments = parser.parse_args()
    if arguments.restore_only:
        restore_baseline(arguments.baseline_tag)
    else:
        sys.exit(main())
