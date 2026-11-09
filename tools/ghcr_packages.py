"""Reviewed registry of the GHCR packages the manual private-publish gate may handle.

Standard-library-only (the challenge run uses the runner's system Python).
Exactly three buildable packages exist. Package names, image names, Dockerfiles,
locks and confirmation prefixes come ONLY from this table in the reviewed main
commit; a workflow input merely selects one entry and is never used as text.

``established`` packages are already published and private: the gate requires
them to stay PRIVATE whenever another package is the target. Adding or changing
an entry needs its own reviewed change.
"""
from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping

OWNER = "fab242"
LEGACY = "unraid-readonly-mcp"
CONTROL_PACKAGES = ("unraid-docker-authority", "unraid-docker-only-mcp")

_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,62}\Z")
_PATH = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,127}\Z")
_PREFIX = re.compile(r"AUTHORIZE_[A-Z_]{10,80}_GHCR_\Z")
_MODULE = re.compile(r"tools\.[a-z0-9_]{1,64}\Z")


class PackageDenied(RuntimeError):
    """Fixed-code denial; never contains caller-controlled text."""


@dataclass(frozen=True)
class Package:
    name: str
    dockerfile: str
    lock: str
    confirm_first: str
    confirm_publish: str
    established: bool
    static_check: str = ""  # optional offline contract check module

    @property
    def image(self) -> str:
        return "ghcr.io/" + OWNER + "/" + self.name


_TABLE = {
    LEGACY: Package(
        name=LEGACY,
        dockerfile="deploy/unraid-mcp/Dockerfile.ci-readonly",
        lock="deploy/unraid-mcp/requirements.docker-only.lock",
        confirm_first="AUTHORIZE_FIRST_PRIVATE_READONLY_GHCR_",
        confirm_publish="AUTHORIZE_PRIVATE_READONLY_GHCR_",
        established=True),
    "mcp-update-planner": Package(
        name="mcp-update-planner",
        dockerfile="deploy/update-planner/Dockerfile",
        lock="deploy/unraid-mcp/requirements.docker-only.lock",
        confirm_first="AUTHORIZE_FIRST_PRIVATE_UPDATE_PLANNER_GHCR_",
        confirm_publish="AUTHORIZE_PRIVATE_UPDATE_PLANNER_GHCR_",
        established=False,
        static_check="tools.check_planner_bridge_dockerfiles"),
    "mcp-release-bridge": Package(
        name="mcp-release-bridge",
        dockerfile="deploy/release-bridge/Dockerfile",
        lock="requirements-bridge.lock",
        confirm_first="AUTHORIZE_FIRST_PRIVATE_RELEASE_BRIDGE_GHCR_",
        confirm_publish="AUTHORIZE_PRIVATE_RELEASE_BRIDGE_GHCR_",
        established=False,
        static_check="tools.check_planner_bridge_dockerfiles"),
}
PACKAGES: Mapping[str, Package] = MappingProxyType(_TABLE)
NAMES = tuple(sorted(PACKAGES))
ALL_OBSERVED = tuple(sorted(set(CONTROL_PACKAGES) | set(PACKAGES)))


def _validate_table() -> None:
    prefixes = []
    for key, entry in _TABLE.items():
        if (key != entry.name or not _NAME.fullmatch(key)
                or not _PATH.fullmatch(entry.dockerfile) or ".." in entry.dockerfile
                or not _PATH.fullmatch(entry.lock) or ".." in entry.lock
                or not _PREFIX.fullmatch(entry.confirm_first)
                or not _PREFIX.fullmatch(entry.confirm_publish)
                or entry.confirm_first == entry.confirm_publish
                or (entry.static_check and not _MODULE.fullmatch(entry.static_check))
                or key in CONTROL_PACKAGES):
            raise PackageDenied("INVALID_PACKAGE_TABLE")
        prefixes += [entry.confirm_first, entry.confirm_publish]
    if len(set(prefixes)) != len(prefixes):
        raise PackageDenied("INVALID_PACKAGE_TABLE")


_validate_table()


def get(name: object) -> Package:
    """Return the reviewed entry; any unknown or non-string value is denied."""
    if not isinstance(name, str) or name not in PACKAGES:
        raise PackageDenied("UNKNOWN_PACKAGE")
    return PACKAGES[name]


def resolve_lines(name: str) -> list[str]:
    """Fixed ``KEY=value`` lines for GITHUB_ENV; values come from the table only."""
    entry = get(name)
    return [
        "IMAGE=" + entry.image,
        "RECIPE_DOCKERFILE=" + entry.dockerfile,
        "RECIPE_LOCK=" + entry.lock,
        "RECIPE_TITLE=" + entry.name,
        "RECIPE_STATIC_CHECK=" + entry.static_check,
    ]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.ghcr_packages")
    commands = parser.add_subparsers(dest="command", required=True)
    resolve = commands.add_parser("resolve", help="print reviewed recipe lines")
    resolve.add_argument("--package", choices=NAMES, required=True)
    args = parser.parse_args(argv)
    try:
        lines = resolve_lines(args.package)
    except PackageDenied as exc:
        print("GHCR package denied: " + str(exc), file=sys.stderr)
        return 1
    for line in lines:
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
