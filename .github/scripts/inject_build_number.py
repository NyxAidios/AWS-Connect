#!/usr/bin/env python3
"""
Inject the build number into aws_connect/__version__.py at build time.

Used only for the Windows and macOS builds so the app displays its version as
e.g. ``0.3.38-16`` instead of ``0.3.38``. Linux packages carry the build number
in their package metadata (Release), so this is not applied there.

This mutates the working copy only; the change is never committed.
"""

import os
import re
import sys
from pathlib import Path


def main() -> int:
    build_number = os.environ.get("BUILD_NUMBER", "").strip()
    if not build_number:
        print("BUILD_NUMBER not set; leaving __version__ unchanged")
        return 0

    version_file = Path(__file__).resolve().parents[2] / "aws_connect" / "__version__.py"
    content = version_file.read_text(encoding="utf-8")

    match = re.search(r'__version__\s*=\s*"([^"]+)"', content)
    if not match:
        raise SystemExit(f"Could not find __version__ in {version_file}")

    base_version = match.group(1)
    new_version = f"{base_version}-{build_number}"
    updated = re.sub(
        r'(__version__\s*=\s*")[^"]+(")',
        rf"\g<1>{new_version}\2",
        content,
    )

    version_file.write_text(updated, encoding="utf-8")
    print(f"Injected build number: __version__ = {new_version}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
