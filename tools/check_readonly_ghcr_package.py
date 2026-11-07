"""Fail-closed, read-only GHCR visibility gate for ONE separate inventory image.

404 is accepted only in explicitly approved bootstrap/before; private visibility
is mandatory for publish/before and for every post-push verification.
A 404 can mask access-denied; verify GitHub App permissions independently.
"""
from __future__ import annotations
import argparse
import json
import os
import re
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

NAME = "unraid-readonly-mcp"
URL = "https://api.github.com/users/fab242/packages/container/" + NAME
SHA = re.compile(r"[0-9a-f]{40}\Z")


class GateDenied(RuntimeError):
    pass


def approval(source_sha: str, workflow_sha: str, mode: str, confirmation: str) -> None:
    if not SHA.fullmatch(source_sha) or source_sha != workflow_sha:
        raise GateDenied("Only an exact checked-out main SHA may be published")
    if mode not in {"bootstrap", "publish"}:
        raise GateDenied("Unknown publication mode")
    prefix = "AUTHORIZE_FIRST_PRIVATE_READONLY_GHCR_" if mode == "bootstrap" else "AUTHORIZE_PRIVATE_READONLY_GHCR_"
    if confirmation != prefix + source_sha:
        raise GateDenied("Missing exact independent publication confirmation")


def status(token: str, opener=None) -> str:
    if not token:
        raise GateDenied("No authenticated packages token")
    request = Request(URL, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": "Bearer " + token,
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "mcp-readonly-ghcr-gate",
    })
    opener = opener or urlopen
    try:
        with opener(request, timeout=10) as response:
            if response.status != 200:
                raise GateDenied("Unexpected package status")
            raw = response.read(16385)
            if len(raw) > 16384:
                raise GateDenied("Package status response too large")
            info = json.loads(raw)
            if not isinstance(info, dict) or info.get("name") != NAME:
                raise GateDenied("Wrong package identity")
            if info.get("package_type") != "container" or info.get("visibility") != "private":
                raise GateDenied("Package not confirmed private")
            return "private"
    except HTTPError as exc:
        if exc.code == 404:
            return "absent"
        raise GateDenied("Package API denied") from None
    except (URLError, ValueError, TimeoutError, OSError):
        raise GateDenied("Cannot verify GHCR package status") from None


def check(mode: str, stage: str, current_status: str) -> None:
    if stage not in {"before", "after"}:
        raise GateDenied("Unknown stage")
    expected = "absent" if mode == "bootstrap" and stage == "before" else "private"
    if current_status != expected:
        raise GateDenied("Required package state was not confirmed")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("bootstrap", "publish"), required=True)
    parser.add_argument("--stage", choices=("before", "after"), required=True)
    args = parser.parse_args()
    approval(os.environ.get("SOURCE_SHA", ""), os.environ.get("WORKFLOW_SHA", ""),
             args.mode, os.environ.get("CONFIRMATION", ""))
    check(args.mode, args.stage, status(os.environ.get("GH_TOKEN", "")))
    print("VERIFIED_READONLY_PACKAGE_GATE=" + args.mode + "/" + args.stage)
    print("VERIFIED_READONLY_PACKAGE=" + ("absent" if args.mode == "bootstrap" and args.stage == "before" else "private"))


if __name__ == "__main__":
    try:
        main()
    except GateDenied as exc:
        raise SystemExit("Read-only GHCR publish gate denied: " + str(exc))
