"""Minimal read-only HTTP clients (stdlib). No proxies, no redirects, bounded reads."""
from __future__ import annotations

import json
import re
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .config import PROJECT

MAX_RESPONSE = 262144
_STATE = re.compile(r"[A-Za-z_ ]{1,32}\Z")


class Unavailable(RuntimeError):
    """A source cannot answer; ``code`` is a fixed reason, never raw upstream text."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def default_opener():
    # Explicitly no environment proxies: bearer tokens must only go to the fixed host.
    return build_opener(ProxyHandler({}), _NoRedirect())


def _read(stream, limit):
    data = stream.read(limit + 1)
    if len(data) > limit:
        raise Unavailable("response_too_large")
    return data


def _send(opener, method, url, headers, body=None, timeout=10):
    request = Request(url, data=body, method=method, headers=headers)
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, _read(response, MAX_RESPONSE)
    except HTTPError as exc:
        try:
            return exc.code, _read(exc, MAX_RESPONSE)
        except Unavailable:
            raise
        except Exception:
            return exc.code, b""
    except Unavailable:
        raise
    except (URLError, OSError, ValueError):
        raise Unavailable("network_error") from None


class BridgeClient:
    def __init__(self, base_url: str, token: str, *, opener=None):
        self._base = base_url.rstrip("/")
        self._token = token
        self._opener = opener or default_opener()

    def _get(self, project: str, tail: str):
        if type(project) is not str or not PROJECT.fullmatch(project):
            raise Unavailable("invalid_project")
        status, raw = _send(self._opener, "GET", f"{self._base}/v1/projects/{project}/{tail}",
                            {"Authorization": "Bearer " + self._token, "Accept": "application/json"})
        try:
            doc = json.loads(raw) if raw else None
        except ValueError:
            doc = None
        return status, doc

    def releases(self, project: str) -> list:
        status, doc = self._get(project, "releases")
        if status == 403:
            raise Unavailable("bridge_forbidden")
        if status != 200 or type(doc) is not dict or type(doc.get("releases")) is not list:
            raise Unavailable("bridge_unavailable")
        return doc["releases"]

    def candidate(self, project: str):
        """The pinned candidate, or None when the owner has pinned nothing."""
        status, doc = self._get(project, "candidate")
        if status == 404 and doc == {"error": "no_pinned_candidate"}:
            return None
        if status == 403:
            raise Unavailable("bridge_forbidden")
        if status != 200 or type(doc) is not dict or type(doc.get("candidate")) is not dict:
            raise Unavailable("bridge_unavailable")
        return doc["candidate"]


class UnraidReadonlyClient:
    """Talks to the existing read-only MCP over its stateless JSON endpoint."""

    def __init__(self, url: str, token: str, *, opener=None):
        self._url = url
        self._token = token
        self._opener = opener or default_opener()

    def _rpc(self, ident, method, params):
        body = json.dumps({"jsonrpc": "2.0", "id": ident, "method": method,
                           "params": params}).encode("utf-8")
        status, raw = _send(self._opener, "POST", self._url, {
            "Authorization": "Bearer " + self._token, "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream"}, body)
        if status != 200:
            raise Unavailable("unraid_mcp_unavailable")
        try:
            doc = json.loads(raw)
        except ValueError:
            raise Unavailable("unraid_mcp_bad_response") from None
        if type(doc) is not dict or type(doc.get("result")) is not dict:
            raise Unavailable("unraid_mcp_bad_response")
        return doc["result"]

    def containers(self) -> list:
        self._rpc(1, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                    "clientInfo": {"name": "update-planner", "version": "1"}})
        result = self._rpc(2, "tools/call", {"name": "unraid_list_containers", "arguments": {}})
        if result.get("isError"):
            raise Unavailable("unraid_mcp_unavailable")
        try:
            payload = result.get("structuredContent")
            if payload is None:
                payload = json.loads(result["content"][0]["text"])
            if type(payload) is dict and "status" not in payload and type(payload.get("result")) is dict:
                payload = payload["result"]
        except (KeyError, IndexError, TypeError, ValueError):
            raise Unavailable("unraid_mcp_bad_response") from None
        if (type(payload) is not dict or payload.get("status") != "ok"
                or type(payload.get("data")) is not list or len(payload["data"]) > 512):
            raise Unavailable("unraid_mcp_bad_response")
        out = []
        for item in payload["data"]:
            if type(item) is not dict or type(item.get("names")) is not list:
                continue
            names = [n for n in item["names"] if type(n) is str and 0 < len(n) <= 128][:8]
            state = item.get("state")
            image = item.get("image")
            out.append({
                "names": names,
                "state": state if type(state) is str and _STATE.fullmatch(state) else None,
                "image": image if type(image) is str and 0 < len(image) <= 300 else None,
            })
        return out
