#!/usr/bin/env python3
"""Render WinGet manifests for a published stable Windows download."""

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

from release_versions import PACKAGE_SUFFIXES, read_json

REPOSITORY = "NyxAidios/AWS-Connect"
UPSTREAM = "microsoft/winget-pkgs"
PACKAGE_ID = "NyxAidios.AWSConnect"
TEMPLATE_DIR = Path(__file__).resolve().parents[1] / "winget"
MANIFEST_ROOT = Path("manifests", PACKAGE_ID[0].lower(), *PACKAGE_ID.split("."))
PLACEHOLDER = re.compile(r"@([A-Za-z_][A-Za-z0-9_]*)@")


def github_api(endpoint, *options):
    response = subprocess.run(
        ["gh", "api", "--method", "GET", endpoint, *options], check=True, stdout=subprocess.PIPE, encoding="utf-8"
    )
    return read_json(response.stdout, endpoint)


def notice(message: str) -> None:
    if summary_path := os.environ.get("GITHUB_STEP_SUMMARY"):
        print(f"::notice::{message}")
        with Path(summary_path).open("a", encoding="utf-8") as summary:
            print(message, file=summary)
    else:
        print(message)


def stable_installer(version: str) -> dict[str, str] | None:
    tag = f"v{version}"
    release = github_api(f"repos/{REPOSITORY}/releases/tags/{tag}")
    if (
        not isinstance(release, dict)
        or release.get("tag_name") != tag
        or release.get("draft") is not False
        or release.get("prerelease") is not False
        or not release.get("published_at")
    ):
        raise ValueError(f"{tag} is not a published stable release.")
    assets = release.get("assets")
    if not isinstance(assets, list) or not all(isinstance(asset, dict) for asset in assets):
        raise ValueError(f"GitHub did not return valid asset metadata for {tag}.")

    pattern = re.compile(rf"aws-connect-{re.escape(version)}-([1-9][0-9]*)-{re.escape(PACKAGE_SUFFIXES['windows'])}")
    matches = [
        (int(match[1]), asset)
        for asset in assets
        if isinstance(name := asset.get("name"), str) and (match := pattern.fullmatch(name))
    ]
    if not matches:
        return None

    _, asset = max(matches, key=lambda match: match[0])
    url = f"https://github.com/{REPOSITORY}/releases/download/{tag}/{asset['name']}"
    size = asset.get("size")
    digest = asset.get("digest")
    if (
        asset.get("browser_download_url") != url
        or not isinstance(size, int)
        or size <= 0
        or not isinstance(digest, str)
        or not re.fullmatch(r"sha256:[0-9a-fA-F]{64}", digest)
    ):
        raise ValueError(f"{asset['name']} has no verified public URL, size, or SHA-256.")
    return {
        "version": version,
        "installer_url": url,
        "installer_sha256": digest.removeprefix("sha256:").upper(),
    }


def open_submission(version):
    result = github_api(
        "search/issues",
        "-f",
        f'q=repo:{UPSTREAM} is:pr is:open in:title "{PACKAGE_ID}"',
        "-F",
        "per_page=100",
    )
    items = result.get("items") if isinstance(result, dict) else None
    if (
        not isinstance(items, list)
        or result.get("incomplete_results") is not False
        or result.get("total_count") != len(items)
    ):
        raise ValueError("GitHub did not return a complete search for existing WinGet submissions.")
    package_in_title = re.compile(rf"(?<![\w.-]){re.escape(PACKAGE_ID)}(?![\w.-])", re.IGNORECASE)
    version_in_title = re.compile(rf"(?<![\w.+-])v?{re.escape(version)}(?![\w.+-])", re.IGNORECASE)
    for item in items:
        title = item.get("title") if isinstance(item, dict) else None
        number = item.get("number") if isinstance(item, dict) else None
        if not isinstance(title, str) or not isinstance(number, int) or number <= 0:
            raise ValueError("GitHub returned an invalid WinGet pull request.")
        if package_in_title.search(title) and version_in_title.search(title):
            return f"https://github.com/{UPSTREAM}/pull/{number}"
    return None


def prepare(version: str, *, preview_only: bool) -> dict[str, str] | None:
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError(f"Expected a stable app version in X.Y.Z format, not {version!r}.")
    installer = stable_installer(version)
    if installer is None:
        notice(f"v{version} has no published Windows download yet. Re-run after Windows promotion.")
        return None
    if preview_only:
        return installer
    if pending := open_submission(version):
        notice(f"{PACKAGE_ID} {version} already has an open WinGet submission: {pending}")
        return None

    try:
        entries = github_api(f"repos/{UPSTREAM}/contents/{MANIFEST_ROOT.as_posix()}?ref=master")
    except subprocess.CalledProcessError as error:
        raise ValueError(
            f"Could not read the upstream {PACKAGE_ID} manifest. "
            "The initial submission must be merged before automatic updates. Use preview-only for manual submission."
        ) from error
    if not isinstance(entries, list) or not all(isinstance(item, dict) for item in entries):
        raise ValueError("GitHub did not return the existing WinGet package versions.")
    if any(entry.get("type") == "dir" and entry.get("name") == version for entry in entries):
        notice(f"{PACKAGE_ID} {version} is already in the WinGet catalog source.")
        return None
    return installer


def render_manifests(installer: dict[str, str], output: Path) -> Path:
    fields = {name.upper(): value for name, value in installer.items()}
    manifests = {}
    for suffix, placeholders in (
        (".installer.yaml", {"VERSION", "INSTALLER_URL", "INSTALLER_SHA256"}),
        (".locale.en-US.yaml", {"VERSION"}),
        (".yaml", {"VERSION"}),
    ):
        name = f"{PACKAGE_ID}{suffix}"
        template = TEMPLATE_DIR / f"{name}.in"
        text = template.read_text(encoding="utf-8")
        if set(PLACEHOLDER.findall(text)) != placeholders:
            raise ValueError(f"Invalid placeholders in {template.name}; expected {', '.join(sorted(placeholders))}.")
        manifests[name] = PLACEHOLDER.sub(lambda match: fields[match[1]], text)

    manifest_dir = MANIFEST_ROOT / installer["version"]
    destination = output / manifest_dir
    destination.mkdir(parents=True)
    for name, text in manifests.items():
        (destination / name).write_text(text, encoding="utf-8", newline="\n")
    return manifest_dir


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--output", required=True, type=Path, help="Root for the generated manifests/ tree")
    parser.add_argument("--preview-only", action="store_true", help="Render without checking upstream for submission")
    arguments = parser.parse_args()
    try:
        installer = prepare(arguments.version, preview_only=arguments.preview_only)
        if installer is None:
            return 0
        manifest_dir = render_manifests(installer, arguments.output)
        if output_path := os.environ.get("GITHUB_OUTPUT"):
            with Path(output_path).open("a", encoding="utf-8") as output:
                for name, value in installer.items():
                    print(f"{name}={value}", file=output)
                print(f"manifest_dir={manifest_dir.as_posix()}", file=output)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"::error::Could not prepare WinGet manifests: {error}", file=sys.stderr)
        return 1
    print(f"Prepared {PACKAGE_ID} {arguments.version} in {arguments.output / manifest_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
