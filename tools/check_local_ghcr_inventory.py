"""Standalone local, GET-only GHCR owner inventory observation.

This module is deliberately NOT a GitHub Actions publishing gate: no signed
assertion, approval, push, mutation, or proof of atomic private creation.
Use a user-owned classic PAT with read:packages only; never log its value.
"""
from __future__ import annotations

import getpass
import json
import re
import socket
import ssl
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from tools import ghcr_packages

OWNER = "fab242"
IDENTITY_URL = "https://api.github.com/user"
PACKAGES_URL = "https://api.github.com/user/packages"
TARGET = ghcr_packages.LEGACY  # default package
PRIVATE_CONTROLS = frozenset(ghcr_packages.CONTROL_PACKAGES)
PER_PAGE = 100
MAX_PAGES = 100  # 100 * 100 = GitHub's 10,000-result upper bound
MAX_RESPONSE = 1024 * 1024
MAX_LINK_LENGTH = 4096


class InventoryDenied(RuntimeError):
    """Safe, fixed-code denial; never contains untrusted API response data."""


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _safe_http_code(value: object) -> str:
    return "HTTP_" + str(value) if type(value) is int and 100 <= value <= 599 else "HTTP_OTHER"


def _network_code(reason: object) -> str:
    if isinstance(reason, socket.gaierror):
        return "DNS_ERROR"
    if isinstance(reason, ssl.SSLError):
        return "TLS_ERROR"
    if isinstance(reason, TimeoutError):
        return "TIMEOUT"
    return "NETWORK_ERROR"


def _fetch(url: str, token: str, opener) -> tuple[object, str]:
    req = Request(url, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": "Bearer " + token,
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "mcp-local-ghcr-owner-inventory",
    }, method="GET")
    try:
        with opener(req, timeout=10) as response:
            if response.status != 200:
                raise InventoryDenied("UNEXPECTED_HTTP_STATUS")
            raw = response.read(MAX_RESPONSE + 1)
            link = response.headers.get("Link", "")
    except InventoryDenied:
        raise
    except HTTPError as exc:
        raise InventoryDenied(_safe_http_code(exc.code)) from None
    except URLError as exc:
        raise InventoryDenied(_network_code(exc.reason)) from None
    except Exception:
        raise InventoryDenied("NETWORK_ERROR") from None
    if len(raw) > MAX_RESPONSE:
        raise InventoryDenied("OVERSIZED_RESPONSE")
    if not isinstance(link, str) or len(link) > MAX_LINK_LENGTH:
        raise InventoryDenied("INVALID_PAGINATION")
    try:
        payload = json.loads(raw)
    except (ValueError, UnicodeError, TypeError):
        raise InventoryDenied("INVALID_JSON") from None
    return payload, link


def _has_next(link: str, page: int) -> bool:
    """Validate Link URLs without ever following server-supplied destinations."""
    if not link:
        return False
    seen_relations: set[str] = set()
    next_exists = False
    last_page = None
    for part in link.split(","):
        match = re.fullmatch(r'\s*<([^<>]+)>;\s*rel="(next|prev|first|last)"\s*', part)
        if not match:
            raise InventoryDenied("INVALID_PAGINATION")
        url, relation = match.groups()
        if relation in seen_relations:
            raise InventoryDenied("INVALID_PAGINATION")
        seen_relations.add(relation)
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or parsed.netloc != "api.github.com"
                or parsed.path != "/user/packages" or parsed.fragment):
            raise InventoryDenied("INVALID_PAGINATION")
        query = parse_qs(parsed.query, keep_blank_values=True)
        if (set(query) != {"package_type", "per_page", "page"}
                or query["package_type"] != ["container"]
                or query["per_page"] != [str(PER_PAGE)]
                or len(query["page"]) != 1
                or not re.fullmatch(r"[1-9][0-9]*", query["page"][0])):
            raise InventoryDenied("INVALID_PAGINATION")
        linked_page = int(query["page"][0])
        if not 1 <= linked_page <= MAX_PAGES:
            raise InventoryDenied("INVALID_PAGINATION")
        if (relation == "next" and linked_page != page + 1
                or relation == "prev" and linked_page != page - 1
                or relation == "first" and linked_page != 1
                or relation == "last" and linked_page < page):
            raise InventoryDenied("INVALID_PAGINATION")
        if relation == "next":
            next_exists = True
        if relation == "last":
            last_page = linked_page
    if last_page is not None and (last_page > page) != next_exists:
        raise InventoryDenied("INVALID_PAGINATION")
    return next_exists


def observe(token: str, opener=None, package: str = TARGET) -> str:
    """Return 'absent' or 'private'; neither is a publishing authorization."""
    if not isinstance(package, str) or package not in ghcr_packages.PACKAGES:
        raise InventoryDenied("UNEXPECTED_PACKAGE")
    if (not isinstance(token, str) or not token or "\r" in token
            or "\n" in token or "\x00" in token or not token.strip()):
        raise InventoryDenied("INVALID_TOKEN")
    transport = opener if opener is not None else build_opener(ProxyHandler({}), NoRedirect()).open
    identity, _ = _fetch(IDENTITY_URL, token, transport)
    if (not isinstance(identity, dict) or identity.get("login") != OWNER
            or identity.get("type") != "User"
            or type(identity.get("id")) is not int or identity["id"] <= 0):
        raise InventoryDenied("WRONG_IDENTITY")
    owner_id = identity["id"]

    seen: dict[str, str] = {}
    complete = False
    for page in range(1, MAX_PAGES + 1):
        url = f"{PACKAGES_URL}?package_type=container&per_page={PER_PAGE}&page={page}"
        records, link = _fetch(url, token, transport)
        if not isinstance(records, list) or len(records) > PER_PAGE:
            raise InventoryDenied("INVALID_INVENTORY")
        has_next = _has_next(link, page)
        for record in records:
            if not isinstance(record, dict):
                raise InventoryDenied("INVALID_INVENTORY")
            owner = record.get("owner")
            name = record.get("name")
            if (not isinstance(name, str) or not name or name in seen
                    or record.get("package_type") != "container"
                    or record.get("visibility") not in {"public", "private", "internal"}
                    or not isinstance(owner, dict) or owner.get("login") != OWNER
                    or type(owner.get("id")) is not int or owner["id"] != owner_id
                    or owner.get("type") != "User"):
                raise InventoryDenied("INVALID_INVENTORY")
            seen[name] = record["visibility"]
        if len(records) < PER_PAGE:
            if has_next:
                raise InventoryDenied("INVALID_PAGINATION")
            complete = True
            break
        if page == MAX_PAGES:
            raise InventoryDenied("PAGINATION_BOUND")
        # Even without a Link header, query the next page to prove completion.
    if not complete:
        raise InventoryDenied("INCOMPLETE_INVENTORY")
    if not all(seen.get(control) == "private" for control in PRIVATE_CONTROLS):
        raise InventoryDenied("PRIVATE_CONTROLS_MISSING")
    # Every other reviewed package that exists must be private as well.
    if any(name != package and name in seen and seen[name] != "private"
           for name in ghcr_packages.PACKAGES):
        raise InventoryDenied("REGISTERED_PACKAGE_NOT_PRIVATE")
    # Established (published) packages must be present, otherwise the view is suspect.
    if any(entry.established and entry.name != package and entry.name not in seen
           for entry in ghcr_packages.PACKAGES.values()):
        raise InventoryDenied("ESTABLISHED_PACKAGE_MISSING")
    if package not in seen:
        return "absent"
    if seen[package] != "private":
        raise InventoryDenied("TARGET_NOT_PRIVATE")
    return "private"


def main(argv=None) -> int:
    """Interactive local observation only; never persists credentials or inventory."""
    import argparse
    parser = argparse.ArgumentParser(prog="python -m tools.check_local_ghcr_inventory")
    parser.add_argument("--package", choices=ghcr_packages.NAMES, default=TARGET)
    args = parser.parse_args(argv)
    try:
        token = getpass.getpass("GitHub classic PAT (read:packages; not displayed): ")
        outcome = observe(token, package=args.package)
    except (EOFError, KeyboardInterrupt):
        print("LOCAL_GHCR_OBSERVATION=DENIED:INPUT_UNAVAILABLE", file=sys.stderr)
        return 1
    except InventoryDenied as exc:
        # InventoryDenied messages are fixed, allowlisted codes only.
        print("LOCAL_GHCR_OBSERVATION=DENIED:" + str(exc), file=sys.stderr)
        return 1
    finally:
        if "token" in locals():
            token = ""
    print("LOCAL_GHCR_OBSERVATION=" + ("ABSENT_PROVISIONAL" if outcome == "absent" else "TARGET_PRIVATE"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
