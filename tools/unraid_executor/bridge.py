"""Read-only bridge client: one fixed GET path, no proxy, no redirects, bounded read."""
from __future__ import annotations

import http.client
import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .errors import ExecutorError

MAX_JSON = 64 * 1024
_PROJECT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_TOKEN = re.compile(r"[A-Za-z0-9._~+/=-]{32,512}\Z")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def validate_base_url(url) -> str:
    """Plain http to one host:port without path, query or credentials."""
    if type(url) is not str or len(url) > 200:
        raise ExecutorError("bridge_url_invalid")
    parts = urlsplit(url)
    try:
        port = parts.port
    except ValueError:
        raise ExecutorError("bridge_url_invalid") from None
    if (parts.scheme != "http" or not parts.hostname or not port or parts.username is not None
            or not re.fullmatch(r"[A-Za-z0-9.-]{1,100}", parts.hostname)
            or parts.password is not None or parts.query or parts.fragment
            or parts.path not in ("", "/")):
        raise ExecutorError("bridge_url_invalid")
    return "http://%s" % parts.netloc


def read_token(path: str) -> str:
    """The bearer lives in a file mounted read-only; it is never an argument or a printed value."""
    import os
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, encoding="utf-8") as handle:
            token = handle.read(1024).strip()
    except (OSError, ValueError):
        raise ExecutorError("bridge_token_invalid") from None
    if not _TOKEN.fullmatch(token):
        raise ExecutorError("bridge_token_invalid")
    return token


class BridgeClient:
    def __init__(self, base_url: str, token: str, *, opener=None, timeout: int = 60):
        if type(token) is not str or not _TOKEN.fullmatch(token):
            raise ExecutorError("bridge_token_invalid")
        self._base = validate_base_url(base_url)
        self._token = token
        self._timeout = timeout
        self._opener = opener or build_opener(ProxyHandler({}), _NoRedirect())

    def candidate(self, project: str) -> dict:
        if type(project) is not str or not _PROJECT.fullmatch(project):
            raise ExecutorError("invalid_pin")
        request = Request(self._base + "/v1/projects/%s/candidate" % project, method="GET",
                          headers={"Authorization": "Bearer " + self._token})
        try:
            with self._opener.open(request, timeout=self._timeout) as response:
                if response.status != 200:
                    raise ExecutorError("bridge_unavailable")
                data = response.read(MAX_JSON + 1)
        except ExecutorError:
            raise
        except HTTPError as exc:
            raise ExecutorError("bridge_forbidden" if exc.code == 403 else "bridge_unavailable") from None
        except (URLError, OSError, ValueError, http.client.HTTPException):
            raise ExecutorError("bridge_unavailable") from None
        if len(data) > MAX_JSON:
            raise ExecutorError("bridge_response_too_large")
        try:
            doc = json.loads(data)
        except (ValueError, RecursionError):
            raise ExecutorError("bridge_unavailable") from None
        if type(doc) is not dict or type(doc.get("candidate")) is not dict:
            raise ExecutorError("bridge_unavailable")
        return doc["candidate"]
