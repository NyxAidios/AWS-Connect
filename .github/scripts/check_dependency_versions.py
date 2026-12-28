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
    read_json,
    read_json_file,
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
    if tag == "latest":
        response = subprocess.run(
            ["gh", "api", "--paginate", "--slurp", f"repos/{repository}/releases?per_page=100"],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        pages = read_json(response.stdout, "GitHub release list")
        if not isinstance(pages, list) or not all(isinstance(page, list) for page in pages):
            raise ValueError("Invalid GitHub release list")
        releases = [item for page in pages for item in page if not item.get("draft") and item.get("published_at")]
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
    if any(asset.get("name") == "dep-versions.json" for asset in release.get("assets", [])):
        response = subprocess.run(
            ["gh", "release", "download", tag, "--pattern", "dep-versions.json", "--output", "-"],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        try:
            manifest = validate_manifest(read_json(response.stdout, f"{tag}/dep-versions.json"))
            baseline["platforms"] = manifest["platforms"]
        except ValueError as error:
            logging.warning("No usable build-captured metadata for %s: %s", tag, error)
    elif tag != "none":
        logging.warning("Release %s has no dep-versions.json; previous versions are unavailable", tag)
    write_json(CACHE_FILE, baseline)
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
        output.write(f"baseline_tag={tag}\n")
    print(f"Baseline release: {tag}")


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

    changed = not previous or any(
        previous[target][key] != current_versions[key] for target in PLATFORMS for key in COMPONENTS
    )
    baseline_tag = baseline.get("tag") if isinstance(baseline, dict) else None
    report_lines = [
        f"Baseline release: `{baseline_tag}`." if baseline_tag else "No previous published release.",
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
