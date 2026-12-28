#!/usr/bin/env python3
"""Capture installed frozen-build components and render release manifests."""

import argparse
import importlib.metadata
import json
import logging
import platform
import re
from pathlib import Path

COMPONENTS = ("PyQt6", "PyQt6-Qt6", "boto3", "botocore", "awscrt", "Python")
PLATFORMS = ("windows", "macos")


def read_json(text, source):
    try:
        return json.loads(text)
    except (json.JSONDecodeError, UnicodeDecodeError, ValueError) as error:
        logging.warning("Failed to parse %s: %s", source, error)
        return {}


def read_json_file(path):
    try:
        return read_json(Path(path).read_text(encoding="utf-8"), path)
    except (OSError, UnicodeDecodeError) as error:
        logging.warning("Failed to read %s: %s", path, error)
        return {}


def write_json(path, data):
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def valid_versions(versions):
    return isinstance(versions, dict) and all(
        isinstance(versions.get(name), str) and re.fullmatch(r"[0-9][A-Za-z0-9.+!-]*", versions[name])
        for name in COMPONENTS
    )


def valid_platforms(platforms):
    return isinstance(platforms, dict) and all(valid_versions(platforms.get(name)) for name in PLATFORMS)


def valid_tag(tag):
    return isinstance(tag, str) and re.fullmatch(r"v[0-9]+(?:\.[0-9]+){1,2}(?:-test\.[0-9]+)?", tag)


def validate_manifest(manifest, expected_tag=None):
    if not isinstance(manifest, dict):
        raise ValueError("Release manifest must be an object")
    baseline = manifest.get("baseline", {})
    if (
        manifest.get("schema_version") != 1
        or not valid_tag(manifest.get("build_tag"))
        or not valid_platforms(manifest.get("platforms"))
        or not isinstance(baseline, dict)
        or "tag" not in baseline
        or (baseline["tag"] is not None and not valid_tag(baseline["tag"]))
        or "platforms" not in baseline
        or (baseline["platforms"] != {} and not valid_platforms(baseline["platforms"]))
        or (baseline["tag"] is None and baseline["platforms"] != {})
    ):
        raise ValueError("Release manifest is incomplete or has an unsupported schema")
    if expected_tag is not None and manifest["build_tag"] != expected_tag:
        raise ValueError(f"Release manifest does not belong to {expected_tag}")
    return manifest


def capture_versions(output):
    versions = {name: importlib.metadata.version(name) for name in COMPONENTS if name != "Python"}
    versions["Python"] = platform.python_version()
    if not valid_versions(versions):
        raise ValueError("Installed component versions are invalid")
    write_json(output, versions)


def build_manifest(windows, macos, baseline, tag):
    manifest = {
        "schema_version": 1,
        "build_tag": tag,
        "platforms": {"windows": read_json_file(windows), "macos": read_json_file(macos)},
        "baseline": read_json_file(baseline),
    }
    return validate_manifest(manifest, tag)


def render_report(manifest, expected_tag=None):
    validate_manifest(manifest, expected_tag)
    baseline = manifest["baseline"]
    lines = [
        "",
        "## Component Versions",
        "",
        "Applies to Windows and macOS packages only; Linux packages use distribution-provided libraries.",
        "",
        f"Build: `{manifest['build_tag']}`.",
        "",
        f"Previous release: `{baseline['tag']}`." if baseline["tag"] else "No previous published release.",
    ]
    if not baseline["platforms"]:
        lines.append("Build-captured versions for the previous release are unavailable; previous values are N/A.")
    lines.extend(
        [
            "",
            "| Component | Windows Previous | Windows Current | macOS Previous | macOS Current |",
            "|-----------|------------------|-----------------|----------------|---------------|",
        ]
    )
    for component in COMPONENTS:
        values = []
        for target in PLATFORMS:
            values.extend(
                [
                    baseline["platforms"].get(target, {}).get(component, "N/A"),
                    manifest["platforms"][target][component],
                ]
            )
        lines.append(f"| {component} | " + " | ".join(values) + " |")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    capture = commands.add_parser("capture")
    capture.add_argument("--output", required=True)
    assemble = commands.add_parser("assemble")
    for name in ("windows", "macos", "baseline", "tag", "output"):
        assemble.add_argument(f"--{name}", required=True)
    render = commands.add_parser("render")
    for name in ("manifest", "notes", "tag"):
        render.add_argument(f"--{name}", required=True)
    arguments = parser.parse_args()
    if arguments.command == "capture":
        capture_versions(arguments.output)
    elif arguments.command == "assemble":
        write_json(
            arguments.output,
            build_manifest(
                arguments.windows,
                arguments.macos,
                arguments.baseline,
                arguments.tag,
            ),
        )
    else:
        report = render_report(read_json_file(arguments.manifest), arguments.tag)
        with Path(arguments.notes).open("a", encoding="utf-8") as notes:
            notes.write(report)


if __name__ == "__main__":
    main()
