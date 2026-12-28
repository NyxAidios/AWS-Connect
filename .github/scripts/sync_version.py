#!/usr/bin/env python3
"""
Sync version from aws_connect/__version__.py to aws-connect.spec.
This ensures a single source of truth for version information.
Also updates the changelog with current date and version.
"""

import ast
import os
import re
import sys
from datetime import datetime


def get_version_from_python():
    """Extract version from aws_connect/__version__.py"""
    version_file = os.path.join(os.path.dirname(__file__), "..", "..", "aws_connect", "__version__.py")
    with open(version_file, encoding="utf-8") as f:
        content = f.read()
    for node in ast.parse(content).body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "__version__" for t in node.targets
        ):
            return ast.literal_eval(node.value)
    raise RuntimeError(f"Could not find __version__ in {version_file}")


def update_spec_version_and_changelog(spec_path, new_version):
    """Update the Version field and changelog in the spec file"""
    build_number = os.environ.get("BUILD_NUMBER")

    with open(spec_path, "r") as f:
        content = f.read()

    # Replace the Version line
    updated_content = re.sub(r"^Version:\s+\S+", f"Version:   {new_version}", content, flags=re.MULTILINE)

    # Update Release field if BUILD_NUMBER is set
    if build_number:
        updated_content = re.sub(r"^Release:\s+\d+", f"Release:   {build_number}", updated_content, flags=re.MULTILINE)

    # Update the changelog entry with current date and version
    # Format: * Day Mon DD YYYY Name <email> - version-release
    current_date = datetime.now().strftime("%a %b %d %Y")

    # Match the first changelog entry and update it
    changelog_pattern = (
        r"(%changelog\n\*\s+)([A-Za-z]{3}\s+[A-Za-z]{3}\s+\d{1,2}\s+\d{4})(\s+.*?\s+-\s+)(\d+\.\d+(?:\.\d+)?)-(\d+)"
    )

    def replace_changelog(match):
        prefix = match.group(1)  # %changelog\n*
        middle = match.group(3)  # Name <email> -
        release = build_number if build_number else match.group(5)  # Release number

        return f"{prefix}{current_date}{middle}{new_version}-{release}"

    updated_content = re.sub(changelog_pattern, replace_changelog, updated_content, count=1)

    if updated_content == content:
        print("Version and changelog already up to date in spec file")
        return False

    with open(spec_path, "w") as f:
        f.write(updated_content)

    print(f"Updated spec file version to {new_version}")
    print(f"Updated changelog date to {current_date}")
    return True


def update_setup_py_version(setup_path, new_version):
    """Update the version in setup.py"""
    with open(setup_path, "r") as f:
        content = f.read()

    updated_content = re.sub(r'(version\s*=\s*")[^"]+(")', rf"\g<1>{new_version}\2", content)

    if updated_content == content:
        print("Version already up to date in setup.py")
        return False

    with open(setup_path, "w") as f:
        f.write(updated_content)

    print(f"Updated setup.py version to {new_version}")
    return True


def main():
    # Get version from Python file (single source of truth)
    python_version = get_version_from_python()
    print(f"Version from __version__.py: {python_version}")

    # Update spec file
    spec_path = os.path.join(os.path.dirname(__file__), "..", "..", "aws-connect.spec")
    updated = update_spec_version_and_changelog(spec_path, python_version)

    if updated:
        print("Spec file updated successfully")
    else:
        print("Spec file already in sync")

    # Update setup.py
    setup_path = os.path.join(os.path.dirname(__file__), "..", "..", "setup.py")
    updated = update_setup_py_version(setup_path, python_version)

    if updated:
        print("setup.py updated successfully")
    else:
        print("setup.py already in sync")

    # Output version for GitHub Actions
    if "GITHUB_OUTPUT" in os.environ:
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"version={python_version}\n")

    return 0


if __name__ == "__main__":
    sys.exit(main())
