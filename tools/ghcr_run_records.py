"""Strict, GET-only fetch of GitHub workflow-run records for the GHCR handoff v2.

Used by the consumer run Q (publish workflow) with its own ``GITHUB_TOKEN``
(``actions: read``) to obtain the *trusted* run records that
``ghcr_handoff_v2.verify_handoff_v2`` requires:

* ``GET /repos/fab242/MCP/actions/runs/{id}`` for Q itself and for the
  challenge run P (OpenAPI ``actions/get-workflow-run``, enabled for GitHub
  Apps),
* ``GET /repos/fab242/MCP/actions/workflows/ghcr-readonly-private-publish.yml/
  runs?created=>=<P.created_at>`` for the single-consumer listing
  (``actions/list-workflow-runs``, enabled for GitHub Apps).

Fixed origin and paths only; no redirects, no ambient proxies, response size
limits, exact HTTP 200, strict JSON. Every failure raises ``RunRecordsDenied``
with a fixed, data-free code. Not wired into any workflow yet.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

from tools.check_readonly_ghcr_package import NoRedirect, safe_http_error, safe_network_error
from tools.ghcr_handoff_v2 import (
    CONSUMER_WORKFLOW_PATH, HandoffV2Denied, RunRecord, parse_consumer_listing,
    parse_run_record,
)

API_PREFIX = "https://api.github.com/repos/fab242/MCP/actions/"
CONSUMER_WORKFLOW_FILE = CONSUMER_WORKFLOW_PATH.rsplit("/", 1)[1]
MAX_RUN_RESPONSE = 256 * 1024
MAX_LISTING_RESPONSE = 4 * 1024 * 1024
MAX_RUN_ID = 10 ** 20 - 1
TIMEOUT_SECONDS = 10


class RunRecordsDenied(RuntimeError):
    """Fixed-code denial; never includes tokens, URLs with data or responses."""


def _no_duplicates(pairs):
    result = {}
    for name, value in pairs:
        if name in result:
            raise RunRecordsDenied("MALFORMED_RESPONSE")
        result[name] = value
    return result


def _reject_constant(_value):
    raise RunRecordsDenied("MALFORMED_RESPONSE")


def _get_json(url: str, token: str, limit: int, opener) -> object:
    if not isinstance(token, str) or not token:
        raise RunRecordsDenied("MISSING_TOKEN")
    request = Request(url, headers={
        "Accept": "application/vnd.github+json",
        "Authorization": "Bearer " + token,
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "mcp-ghcr-run-records",
    }, method="GET")
    open_url = opener or build_opener(ProxyHandler({}), NoRedirect()).open
    try:
        with open_url(request, timeout=TIMEOUT_SECONDS) as response:
            if getattr(response, "status", None) != 200:
                raise RunRecordsDenied("UNEXPECTED_STATUS")
            raw = response.read(limit + 1)
    except RunRecordsDenied:
        raise
    except HTTPError as exc:
        raise RunRecordsDenied("RUN_RECORDS_ERROR=" + safe_http_error(exc.code)) from None
    except URLError as exc:
        raise RunRecordsDenied("RUN_RECORDS_ERROR=" + safe_network_error(exc.reason)) from None
    except (OSError, TimeoutError) as exc:
        raise RunRecordsDenied("RUN_RECORDS_ERROR=" + safe_network_error(exc)) from None
    if not isinstance(raw, bytes) or len(raw) > limit:
        raise RunRecordsDenied("OVERSIZED_RESPONSE")
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_no_duplicates,
                          parse_constant=_reject_constant)
    except RunRecordsDenied:
        raise
    except (UnicodeError, ValueError, TypeError, RecursionError):
        raise RunRecordsDenied("MALFORMED_RESPONSE") from None


def _check_run_id(run_id: object) -> int:
    if type(run_id) is not int or not 0 < run_id <= MAX_RUN_ID:
        raise RunRecordsDenied("INVALID_RUN_ID")
    return run_id


def fetch_run(run_id: int, token: str, opener=None) -> RunRecord:
    """Fetch and strictly parse one run of fab242/MCP; the id must round-trip."""
    run_id = _check_run_id(run_id)
    payload = _get_json(API_PREFIX + "runs/" + str(run_id) + "?exclude_pull_requests=true",
                        token, MAX_RUN_RESPONSE, opener)
    try:
        record = parse_run_record(payload)
    except HandoffV2Denied:
        raise RunRecordsDenied("INVALID_RUN_RECORD") from None
    if record.run_id != run_id:
        raise RunRecordsDenied("RUN_ID_MISMATCH")
    return record


def _iso(epoch: object) -> str:
    if type(epoch) is not int or epoch <= 0:
        raise RunRecordsDenied("INVALID_TIME")
    try:
        return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OverflowError, OSError, ValueError):
        raise RunRecordsDenied("INVALID_TIME") from None


def fetch_consumer_listing(created_since: int, token: str, opener=None) -> tuple[RunRecord, ...]:
    """Fetch the complete single-page listing of publish runs created since P."""
    url = (API_PREFIX + "workflows/" + CONSUMER_WORKFLOW_FILE
           + "/runs?per_page=100&exclude_pull_requests=true&created=%3E%3D"
           + _iso(created_since))
    payload = _get_json(url, token, MAX_LISTING_RESPONSE, opener)
    try:
        return parse_consumer_listing(payload)
    except HandoffV2Denied as exc:
        code = "INCOMPLETE_LISTING" if str(exc) == "INCOMPLETE_LISTING" else "INVALID_RUN_RECORD"
        raise RunRecordsDenied(code) from None
