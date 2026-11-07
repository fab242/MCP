"""Fail-closed GHCR package visibility checks, without creating packages.

A GitHub Actions token can check user-owned container packages using the REST
Packages API. 404 is acceptable ONLY in explicitly approved bootstrap mode,
when BOTH packages are absent. 401/403/timeout/invalid JSON always fail.
"""
from __future__ import annotations

import argparse
import json
import os
import urllib.error
import urllib.request

API = "https://api.github.com"
PACKAGES = ("unraid-docker-only-mcp", "unraid-docker-authority")
OWNER = "fab242"


class PackageCheckError(RuntimeError):
    pass


def read_status(package: str, token: str, opener=None) -> str:
    if package not in PACKAGES or not token:
        raise PackageCheckError("Missing token or unexpected package")
    url = f"{API}/users/{OWNER}/packages/container/{package}"
    request = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "mcp-private-package-check",
    })
    opener = opener or urllib.request.urlopen
    try:
        with opener(request, timeout=10) as response:
            if getattr(response, "status", 200) != 200:
                raise PackageCheckError("Unexpected package API response")
            payload = response.read(16 * 1024 + 1)
            if len(payload) > 16 * 1024:
                raise PackageCheckError("Oversized package response")
            data = json.loads(payload)
            if not isinstance(data, dict) or data.get("name") != package:
                raise PackageCheckError("Wrong GHCR package identity")
            if data.get("package_type") != "container":
                raise PackageCheckError("Not a GHCR container package")
            if data.get("visibility") != "private":
                raise PackageCheckError("GHCR package not confirmed PRIVATE")
            return "private"
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return "absent"
        raise PackageCheckError(f"GHCR package API denied (HTTP {exc.code})") from None
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
        raise PackageCheckError("GHCR package visibility cannot be verified") from None


def validate_statuses(statuses: dict[str, str], mode: str, stage: str) -> None:
    if mode not in ("bootstrap", "publish") or stage not in ("before", "after"):
        raise PackageCheckError("Invalid mode or stage")
    if set(statuses) != set(PACKAGES):
        raise PackageCheckError("Incomplete package status result")
    expected = "absent" if mode == "bootstrap" and stage == "before" else "private"
    if any(state != expected for state in statuses.values()):
        raise PackageCheckError(
            f"Package states must all be {expected} for {mode}/{stage}; "
            "mixed or unknown states deny publication"
        )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("bootstrap", "publish"), required=True)
    parser.add_argument("--stage", choices=("before", "after"), required=True)
    args = parser.parse_args()
    token = os.environ.get("GH_TOKEN", "")
    statuses = {name: read_status(name, token) for name in PACKAGES}
    validate_statuses(statuses, args.mode, args.stage)
    print("VERIFIED_GHCR_PACKAGE_GATE=" + args.mode + "/" + args.stage)
    for package, status in statuses.items():
        print(f"VERIFIED_GHCR_PACKAGE_{package}={status}")


if __name__ == "__main__":
    try:
        main()
    except PackageCheckError as exc:
        raise SystemExit("GHCR package gate denied: " + str(exc))
