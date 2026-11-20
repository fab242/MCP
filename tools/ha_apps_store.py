"""Assemble the private Home Assistant app repository for the MCP executors (U8a, C).

Home Assistant's Supervisor installs and updates apps from a Git repository whose
top level holds ``repository.yaml`` and one folder per app; each folder is its own
Docker build context. The executors' sources live in ``tools/`` and their package
files in ``deploy/``. This module copies exactly those files into such a tree.

It never reaches the network. The Unraid operator service (building block D) runs
it on a checkout of ``fab242/MCP`` ``main`` and serves the result read-only in the
LAN, so the code stays private (no public repository) and Home Assistant needs no
credentials. Output is deterministic: same sources, same tree.

    python -m tools.ha_apps_store --source . --out /tmp/ha-apps --repo-url URL [--bridge-url URL]
"""
from __future__ import annotations

import argparse
import hashlib
import re
import shutil
import sys
from pathlib import Path

APPS = {
    # folder: (package directory, source packages copied into the build context)
    "mcp_update_executor": ("deploy/ha-executor", ("tools/ha_executor",)),
    "mcp_app_executor": ("deploy/ha-app-executor", ("tools/ha_executor", "tools/ha_app_executor")),
}
PACKAGE_FILES = ("config.yaml", "Dockerfile")
_URL = re.compile(r"http://[A-Za-z0-9.-]{1,100}:[0-9]{2,5}\Z")
_REPO_URL = re.compile(r"https?://[A-Za-z0-9.-]{1,100}(?::[0-9]{2,5})?/[A-Za-z0-9._/-]{1,100}\Z")
_COPY = re.compile(r"^COPY (\S+) \S+$", re.M)


class StoreError(ValueError):
    pass


def _python_files(source: Path, package: str):
    folder = source / package
    if not folder.is_dir() or folder.is_symlink():
        raise StoreError("missing source package " + package)
    for path in sorted(folder.iterdir()):
        if path.is_symlink():
            raise StoreError("symlink in " + package)
        if path.is_file() and path.suffix == ".py":
            yield package + "/" + path.name, path.read_bytes()


def app_files(source: Path, folder: str, bridge_url: str = "") -> dict:
    package, packages = APPS[folder]
    files = {}
    for name in PACKAGE_FILES:
        path = source / package / name
        if not path.is_file() or path.is_symlink():
            raise StoreError("missing package file " + package + "/" + name)
        files[name] = path.read_bytes()
    for package_name in packages:
        files.update(_python_files(source, package_name))
    copied = set(_COPY.findall(files["Dockerfile"].decode("utf-8")))
    if copied != set(packages):
        raise StoreError("Dockerfile COPY set differs from the assembled sources")
    if bridge_url:
        if not _URL.fullmatch(bridge_url):
            raise StoreError("invalid bridge URL")
        text = files["config.yaml"].decode("utf-8")
        default = '\n  bridge_url: ""\n'
        if text.count(default) != 1:
            raise StoreError("bridge_url default not found exactly once")
        files["config.yaml"] = text.replace(default, '\n  bridge_url: "%s"\n' % bridge_url).encode("utf-8")
    return files


def repository_yaml(repo_url: str) -> bytes:
    if not _REPO_URL.fullmatch(repo_url):
        raise StoreError("invalid repository URL")
    return ('name: "MCP Ausführer (privat, LAN)"\nurl: "%s"\nmaintainer: "fab242"\n' % repo_url).encode("utf-8")


def tree(source, repo_url: str, bridge_url: str = "") -> dict:
    """Relative path -> bytes for the complete app repository."""
    source = Path(source)
    result = {"repository.yaml": repository_yaml(repo_url)}
    for folder in sorted(APPS):
        for name, data in app_files(source, folder, bridge_url).items():
            result[folder + "/" + name] = data
    return result


def digest(files: dict) -> str:
    hasher = hashlib.sha256()
    for name in sorted(files):
        hasher.update(name.encode() + b"\0" + hashlib.sha256(files[name]).hexdigest().encode() + b"\n")
    return "sha256:" + hasher.hexdigest()


def write(files: dict, out) -> None:
    out = Path(out)
    if out.exists():
        if out.is_symlink() or not out.is_dir():
            raise StoreError("output must be a directory")
        shutil.rmtree(out)
    for name, data in sorted(files.items()):
        path = out / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", default=".")
    parser.add_argument("--out", required=True)
    parser.add_argument("--repo-url", required=True)
    parser.add_argument("--bridge-url", default="")
    args = parser.parse_args(argv)
    try:
        files = tree(args.source, args.repo_url, args.bridge_url)
        write(files, args.out)
    except (StoreError, OSError, UnicodeError) as exc:
        print("STORE_ERROR: %s" % exc, file=sys.stderr)
        return 2
    print(digest(files))
    return 0


if __name__ == "__main__":
    sys.exit(main())
