"""Check that a release is consistent before it is uploaded.

Usage:
    python scripts/check_release.py              # version checks only
    python scripts/check_release.py --dist dist  # also check the built files
"""

import argparse
import re
import sys
import zipfile
from pathlib import Path

import tomllib

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = "rointesdk"
DIST_NAME = "rointe_sdk"


def find_version(path: Path, pattern: str) -> str:
    """Return the first group of pattern found in path."""
    match = re.search(pattern, path.read_text(encoding="utf-8"), re.MULTILINE)
    if not match:
        sys.exit(f"ERROR: no version found in {path.relative_to(ROOT)}")
    return match.group(1)


def check_versions() -> str:
    """Fail unless all files that hold the version agree. Return the version."""
    version = find_version(
        ROOT / PACKAGE / "__init__.py", r"^__version__\s*=\s*[\"']([^\"']+)[\"']"
    )
    others = {
        "setup.py": find_version(
            ROOT / "setup.py", r"^\s*version\s*=\s*[\"']([^\"']+)[\"']"
        ),
    }
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    for section in (pyproject.get("project", {}), pyproject.get("tool", {}).get("poetry", {})):
        if "version" in section:
            others["pyproject.toml"] = section["version"]

    errors = [
        f"{name} has {value}, {PACKAGE}/__init__.py has {version}"
        for name, value in others.items()
        if value != version
    ]

    changelog = (ROOT / "CHANGELOG.MD").read_text(encoding="utf-8")
    if not re.search(rf"^\s*-\s*v{re.escape(version)}\s*$", changelog, re.MULTILINE | re.IGNORECASE):
        errors.append(f"CHANGELOG.MD has no entry for V{version}")

    if errors:
        sys.exit("ERROR:\n  " + "\n  ".join(errors))
    print(f"Version {version} is consistent")
    return version


def check_dist(dist: Path, version: str) -> None:
    """Fail unless dist holds exactly this version's sdist and wheel."""
    expected = {f"{DIST_NAME}-{version}.tar.gz", f"{DIST_NAME}-{version}-py3-none-any.whl"}
    found = {p.name for p in dist.iterdir()} if dist.is_dir() else set()
    if found != expected:
        sys.exit(
            f"ERROR: {dist} should contain exactly {sorted(expected)}, found {sorted(found)}"
        )

    wheel = dist / f"{DIST_NAME}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(wheel) as zf:
        unexpected = sorted(
            {
                name.split("/")[0]
                for name in zf.namelist()
                if not name.startswith((f"{PACKAGE}/", f"{DIST_NAME}-{version}.dist-info/"))
            }
        )
    if unexpected:
        sys.exit(f"ERROR: wheel contains unexpected top-level entries: {unexpected}")
    print(f"{dist}/ contains only the {version} sdist and wheel")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist", type=Path, help="also check the built files in this folder")
    args = parser.parse_args()

    version = check_versions()
    if args.dist:
        check_dist(args.dist, version)


if __name__ == "__main__":
    main()
