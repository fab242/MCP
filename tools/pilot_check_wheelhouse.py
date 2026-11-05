"""Stdlib-only, fail-closed validator for the exact reviewed Python wheelhouse.

Designed to run as the FIRST Python command in an OIDC-capable job, BEFORE
installing any third-party package. Does not download, install, sign or publish.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import platform
import re
import stat
import sys
from pathlib import Path

TARGET_PYTHON = (3, 12)
TARGET_SYSTEM = "Linux"
TARGET_MACHINE = "x86_64"
MAX_WHEELS = 100
MAX_WHEEL_SIZE = 100 * 1024 * 1024
# One verified wheel file per pinned normalized project, with an exact
# case-sensitive wheel filename and its real SHA-256 as a pip hash.
REQUIREMENT = re.compile(
    r"^([a-z0-9][a-z0-9-]*)==([0-9][0-9A-Za-z.+_-]*) "
    r"--hash=sha256:([0-9a-f]{64}) # ([A-Za-z0-9_.+-]+[.]whl)$"
)
SAFE_WHEEL = re.compile(r"^[A-Za-z0-9_.+-]+[.]whl$")


class WheelhouseError(ValueError):
    """Refuse wheelhouse mismatches rather than silently re-resolving."""


def normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def parse_lock(raw: str) -> dict[str, tuple[str, str]]:
    if not isinstance(raw, str) or len(raw) > 60000:
        raise WheelhouseError("Invalid hash lock size")
    entries = {}
    wheel_names = set()
    for line in raw.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        match = REQUIREMENT.fullmatch(line)
        if match is None:
            raise WheelhouseError("Unpinned, unhashed, extra-index, source or invalid requirement")
        project, version, digest, filename = match.groups()
        if normalize(project) != project:
            raise WheelhouseError("Noncanonical project name")
        if filename in wheel_names or project in entries:
            raise WheelhouseError("Duplicate package or wheel")
        # A wheel filename starts with distribution-version-..., and may
        # contain an optional build tag. An exact filename is required.
        parts = filename[:-4].split("-")
        if len(parts) not in (5, 6) or normalize(parts[0]) != project or parts[1] != version:
            raise WheelhouseError("Lock package/version does not match wheel filename")
        if not SAFE_WHEEL.fullmatch(filename):
            raise WheelhouseError("Unsafe wheel filename")
        wheel_names.add(filename)
        entries[project] = (filename, digest)
    if not 1 <= len(entries) <= MAX_WHEELS:
        raise WheelhouseError("Empty or excessive lock")
    return entries


def assert_runner() -> None:
    if (sys.version_info[:2] != TARGET_PYTHON
            or platform.system() != TARGET_SYSTEM
            or platform.machine() != TARGET_MACHINE):
        raise WheelhouseError("Unsupported runner; wheel hashes target Python 3.12 Linux x86_64 only")


def check_wheelhouse(lock: str, directory: Path, *, require_runner: bool = True) -> dict:
    if require_runner:
        assert_runner()
    expected = parse_lock(lock)
    if directory.is_symlink() or not directory.is_dir():
        raise WheelhouseError("Missing or symlinked wheelhouse")
    actual = {}
    for path in directory.iterdir():
        if path.is_symlink():
            raise WheelhouseError("Symlink is forbidden in wheelhouse")
        if not SAFE_WHEEL.fullmatch(path.name):
            raise WheelhouseError("Unexpected file or directory in wheelhouse")
        mode = path.stat(follow_symlinks=False).st_mode
        if not stat.S_ISREG(mode) or path.stat().st_size > MAX_WHEEL_SIZE:
            raise WheelhouseError("Nonregular or oversized wheel")
        if path.name in actual:
            raise WheelhouseError("Duplicate wheel")
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(block)
        actual[path.name] = digest.hexdigest()
    expected_files = {filename: sha for filename, sha in expected.values()}
    if set(expected_files) != set(actual):
        raise WheelhouseError("Missing, additional or wrong wheel")
    for filename, wanted in expected_files.items():
        if actual[filename] != wanted:
            raise WheelhouseError("Wheel SHA-256 does not match the approved lock")
    return {"wheel_count": len(expected), "names": tuple(sorted(expected))}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Verify exact signed-off wheelhouse; no network")
    parser.add_argument("--lock", type=Path, required=True)
    parser.add_argument("--wheelhouse", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.lock.is_symlink() or not args.lock.is_file() or args.lock.stat().st_size > 60000:
            raise WheelhouseError("Invalid lock path")
        data = args.lock.read_text(encoding="ascii")
        result = check_wheelhouse(data, args.wheelhouse)
    except (WheelhouseError, OSError, UnicodeError) as exc:
        print("Wheelhouse denied: " + str(exc), file=sys.stderr)
        return 1
    print(f"Wheelhouse verified: {result['wheel_count']} exact SHA-256 pinned wheels; no network")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
