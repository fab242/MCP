"""Repository-scoped GHCR single-package view (offline-tested, NOT a publish gate).

A GitHub Actions ``GITHUB_TOKEN`` is a GitHub App installation token. The
package *list* endpoints (``/users/{u}/packages``, ``/user/packages``) are not
enabled for GitHub Apps in GitHub's REST OpenAPI description; the CI preflight
using them failed with HTTP 400 (runs 42486543083/42491535981, 08.11.2026).

This module therefore only reads *single* package metadata via
``GET /users/fab242/packages/container/{name}``. Run 42353171300 (07.11.2026)
showed that endpoint answering a ``GITHUB_TOKEN`` (404 before the first push,
200/private afterwards with ``packages: write``). That is OBSERVED behaviour,
not a documented contract: the OpenAPI also marks this endpoint as not
enabled for GitHub Apps. Every deviation must and does fail closed.

Semantics, deliberately asymmetric:

* ``PRIVATE``      exactly HTTP 200 with matching name, type ``container``,
                   owner ``fab242`` and visibility ``private``.
* ``NOT_VISIBLE``  exactly HTTP 404. This means "absent OR not accessible to
                   this repository". It is NEVER evidence of absence and must
                   only ever be combined with independent signed user-level
                   evidence (see ``tools/ghcr_handoff_v2.py``).
* anything else    ``RepoViewDenied`` with a fixed, data-free code.

No credentials, response bodies, headers or inventory data are ever included
in exceptions. No workflow uses this module yet; integration requires its own
separately approved change.
"""
from __future__ import annotations

import json
import socket
import ssl
from typing import Mapping
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

from tools import ghcr_packages
from tools.check_readonly_ghcr_package import (
    NoRedirect, safe_http_error, safe_network_error,
)

OWNER = "fab242"
REPOSITORY = "fab242/MCP"
TARGET = ghcr_packages.LEGACY  # default package of the first publication
CONTROLS = ghcr_packages.CONTROL_PACKAGES
PACKAGES = frozenset(ghcr_packages.ALL_OBSERVED)
API_PREFIX = "https://api.github.com/users/fab242/packages/container/"
MAX_RESPONSE = 64 * 1024
TIMEOUT_SECONDS = 10

PRIVATE = "PRIVATE"
NOT_VISIBLE = "NOT_VISIBLE"
BOOTSTRAP_PRECONDITION = "TARGET_NOT_VISIBLE_PRECONDITION"
TARGET_PRIVATE = "TARGET_PRIVATE_REPO_VIEW"
_VISIBILITIES = frozenset({"private", "public", "internal"})


class RepoViewDenied(RuntimeError):
    """Fixed-code denial; never contains tokens, bodies or inventory data."""


def _no_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for name, value in pairs:
        if name in result:
            raise RepoViewDenied("MALFORMED_RESPONSE")
        result[name] = value
    return result


def _reject_constant(_value: str) -> None:
    raise RepoViewDenied("MALFORMED_RESPONSE")


def _default_opener():
    # No ambient proxies, no redirects, no alternate origins.
    return build_opener(ProxyHandler({}), NoRedirect()).open


def _validate_private(package: str, raw: bytes) -> str:
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_no_duplicates,
                          parse_constant=_reject_constant)
    except RepoViewDenied:
        raise
    except (UnicodeError, ValueError, TypeError, RecursionError):
        raise RepoViewDenied("MALFORMED_RESPONSE") from None
    if not isinstance(data, dict):
        raise RepoViewDenied("MALFORMED_RESPONSE")
    owner = data.get("owner")
    if (data.get("name") != package
            or data.get("package_type") != "container"
            or not isinstance(owner, dict)
            or owner.get("login") != OWNER
            or data.get("visibility") not in _VISIBILITIES):
        raise RepoViewDenied("UNTRUSTWORTHY_PACKAGE")
    # Optional in the API response; if present it MUST be this repository.
    if "repository" in data:
        linked = data["repository"]
        if not isinstance(linked, dict) or linked.get("full_name") != REPOSITORY:
            raise RepoViewDenied("UNTRUSTWORTHY_PACKAGE")
    if data["visibility"] != "private":
        raise RepoViewDenied("NOT_PRIVATE")
    return PRIVATE


def observe(package: str, token: str, opener=None) -> str:
    """Return PRIVATE or NOT_VISIBLE for one fixed package; deny everything else."""
    if not isinstance(package, str) or package not in PACKAGES:
        raise RepoViewDenied("UNEXPECTED_PACKAGE")
    if not isinstance(token, str) or not token:
        raise RepoViewDenied("MISSING_TOKEN")
    request = Request(
        API_PREFIX + package,
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": "Bearer " + token,
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "mcp-ghcr-repo-view",
        },
        method="GET",
    )
    open_url = opener or _default_opener()
    try:
        with open_url(request, timeout=TIMEOUT_SECONDS) as response:
            if getattr(response, "status", None) != 200:
                raise RepoViewDenied("UNEXPECTED_STATUS")
            raw = response.read(MAX_RESPONSE + 1)
    except RepoViewDenied:
        raise
    except HTTPError as exc:
        if type(exc.code) is int and exc.code == 404:
            return NOT_VISIBLE
        raise RepoViewDenied("REPO_VIEW_ERROR=" + safe_http_error(exc.code)) from None
    except URLError as exc:
        raise RepoViewDenied("REPO_VIEW_ERROR=" + safe_network_error(exc.reason)) from None
    except (OSError, TimeoutError, socket.timeout, ssl.SSLError) as exc:
        raise RepoViewDenied("REPO_VIEW_ERROR=" + safe_network_error(exc)) from None
    if not isinstance(raw, bytes) or len(raw) > MAX_RESPONSE:
        raise RepoViewDenied("OVERSIZED_RESPONSE")
    return _validate_private(package, raw)


def observe_all(token: str, opener=None) -> dict[str, str]:
    """Observe both controls and the target, in a fixed order."""
    return {name: observe(name, token, opener) for name in sorted(PACKAGES)}


def evaluate(mode: str, stage: str, observations: Mapping[str, str],
             package: str = TARGET) -> str:
    """Pure decision over repo-view observations; never authorizes a push alone.

    Both private controls must be PRIVATE (proves the token and endpoint work),
    and so must every already published (established) package other than the
    target. Not yet published packages may be PRIVATE or NOT_VISIBLE (a public
    one never reaches this point: ``observe`` denies it).
    bootstrap/before needs the target NOT_VISIBLE, returned only as a
    *precondition*; every other mode/stage needs the target PRIVATE.
    """
    if mode not in ("bootstrap", "publish") or stage not in ("before", "after"):
        raise RepoViewDenied("INVALID_MODE")
    if not isinstance(package, str) or package not in ghcr_packages.PACKAGES:
        raise RepoViewDenied("UNEXPECTED_PACKAGE")
    target = package
    if (not isinstance(observations, Mapping)
            or set(observations) != PACKAGES
            or any(value not in (PRIVATE, NOT_VISIBLE)
                   for value in observations.values())):
        raise RepoViewDenied("INVALID_OBSERVATIONS")
    if any(observations[name] != PRIVATE for name in CONTROLS):
        raise RepoViewDenied("CONTROLS_NOT_VISIBLE")
    if any(entry.established and entry.name != target
           and observations[entry.name] != PRIVATE
           for entry in ghcr_packages.PACKAGES.values()):
        raise RepoViewDenied("ESTABLISHED_NOT_VISIBLE")
    if mode == "bootstrap" and stage == "before":
        if observations[target] != NOT_VISIBLE:
            raise RepoViewDenied("TARGET_ALREADY_VISIBLE")
        return BOOTSTRAP_PRECONDITION
    if observations[target] != PRIVATE:
        raise RepoViewDenied("TARGET_NOT_PRIVATE")
    return TARGET_PRIVATE
