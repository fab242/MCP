"""Fail-closed private GHCR inventory check; no publishing or mutations.

Only a complete authenticated package listing with two known private control
packages can provisionally establish target absence. No HTTP 404 fallback.
Package inventory visibility is limited by the token; verify independently.
"""
from __future__ import annotations
import argparse
import json
import os
import re
import socket
import ssl
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener, ProxyHandler, HTTPRedirectHandler

NAME = "unraid-readonly-mcp"
SHA = re.compile(r"[0-9a-f]{40}\Z")


class GateDenied(RuntimeError):
    pass


def approval(source_sha: str, workflow_sha: str, mode: str, confirmation: str,
             package: str = NAME) -> None:
    """Exact, package-bound publication confirmation (prefix from the reviewed table)."""
    from tools import ghcr_packages
    if not SHA.fullmatch(source_sha) or source_sha != workflow_sha:
        raise GateDenied("Only an exact checked-out main SHA may be published")
    if mode not in {"bootstrap", "publish"}:
        raise GateDenied("Unknown publication mode")
    try:
        entry = ghcr_packages.get(package)
    except ghcr_packages.PackageDenied:
        raise GateDenied("Unknown package") from None
    prefix = entry.confirm_first if mode == "bootstrap" else entry.confirm_publish
    if confirmation != prefix + source_sha:
        raise GateDenied("Missing exact independent publication confirmation")


# GitHub REST: "List packages for a user"; private visibility is supported.
# A scoped installation token may see only some packages. A known private
# package MUST be visible before a missing target is called "absent".
URL = "https://api.github.com/users/fab242/packages"
KNOWN_PRIVATE = frozenset({"unraid-docker-only-mcp", "unraid-docker-authority"})
PAGE_SIZE = 100
MAX_PAGES = 100
MAX_RESPONSE = 1024 * 1024


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def safe_network_error(reason: object) -> str:
    """Allowlist exception *types* only; never stringify external details."""
    if isinstance(reason, socket.gaierror):
        return "DNS_ERROR"
    if isinstance(reason, ssl.SSLError):
        return "TLS_ERROR"
    if isinstance(reason, TimeoutError):
        return "TIMEOUT"
    return "NETWORK_ERROR"


def safe_http_error(code: object) -> str:
    """Expose only exact built-in integer HTTP codes 100..599, never metadata."""
    if type(code) is int and 100 <= code <= 599:
        return "HTTP_" + str(code)
    return "HTTP_OTHER"


def status(token: str, opener=None) -> str:
    """Read only; absence is conditional on known private package visibility.

    Even a complete accessible listing cannot prove visibility of all private
    packages in the namespace. This is a fail-closed *access check*, not an
    atomic private-publication guarantee.
    """
    if not isinstance(token, str) or not token:
        raise GateDenied("Missing authenticated packages token")
    # Never accept redirects, ambient proxy settings, or alternate origins.
    opener = opener or build_opener(ProxyHandler({}), NoRedirect()).open
    seen = {}
    for page in range(1, MAX_PAGES + 1):
        request = Request(
            URL + "?package_type=container&per_page=100&page=" + str(page),
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": "Bearer " + token,
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "mcp-readonly-ghcr-private-inventory",
            },
            method="GET",
        )
        try:
            with opener(request, timeout=10) as response:
                if response.status != 200:
                    raise GateDenied("Package inventory not readable")
                raw = response.read(MAX_RESPONSE + 1)
        except HTTPError as exc:
            # Fail closed, including 404; never print response text or headers.
            raise GateDenied("GHCR_PREFLIGHT_ERROR=" + safe_http_error(exc.code)) from None
        except URLError as exc:
            raise GateDenied("GHCR_PREFLIGHT_ERROR=" + safe_network_error(exc.reason)) from None
        except (OSError, TimeoutError) as exc:
            raise GateDenied("GHCR_PREFLIGHT_ERROR=" + safe_network_error(exc)) from None
        if len(raw) > MAX_RESPONSE:
            raise GateDenied("Oversized package inventory page")
        try:
            records = json.loads(raw)
        except (UnicodeError, ValueError) as exc:
            raise GateDenied("Malformed package inventory") from None
        if not isinstance(records, list) or len(records) > PAGE_SIZE:
            raise GateDenied("Invalid package inventory page")
        for item in records:
            if not isinstance(item, dict):
                raise GateDenied("Invalid package inventory entry")
            name = item.get("name")
            if (not isinstance(name, str) or not name
                    or item.get("package_type") != "container"
                    or item.get("visibility") not in {"public", "private", "internal"}
                    or not isinstance(item.get("owner"), dict)
                    or item["owner"].get("login") != "fab242"
                    or name in seen):
                raise GateDenied("Untrustworthy package inventory entry")
            seen[name] = item["visibility"]
        if len(records) < PAGE_SIZE:
            break
    else:
        raise GateDenied("Package listing pagination bound exceeded")

    if not KNOWN_PRIVATE <= {name for name, visibility in seen.items()
                            if visibility == "private"}:
        raise GateDenied("Private control packages not visible to this token")
    if NAME not in seen:
        return "absent"
    if seen[NAME] != "private":
        raise GateDenied("Target package is not confirmed private")
    return "private"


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
