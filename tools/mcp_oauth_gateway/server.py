"""Stdlib HTTP front-end for the OAuth gateway and the upstream MCP forwarder."""
from __future__ import annotations

import html
import json
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

from .core import (MCP_PATH, PLANNER_PATH, PLANNER_UPSTREAM_HOST, PLANNER_UPSTREAM_URL,
                   UPSTREAM_HOST, UPSTREAM_URL, AuthorizeError, Gateway, OAuthError)

MAX_FORM_BODY = 8 * 1024
MAX_MCP_BODY = 64 * 1024
MAX_UPSTREAM_RESPONSE = 1024 * 1024
MAX_CONCURRENT = 16
SOCKET_TIMEOUT = 15
UPSTREAM_TIMEOUT = 30
_FORWARD_REQUEST_HEADERS = ("content-type", "accept", "mcp-protocol-version", "mcp-session-id",
                            "last-event-id")
_FORWARD_RESPONSE_HEADERS = ("content-type", "mcp-session-id")
_BASE_HEADERS = (("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
                 ("Referrer-Policy", "no-referrer"))
_HTML_CSP = ("default-src 'none'; style-src 'unsafe-inline'; form-action 'self' https://claude.ai; "
             "frame-ancestors 'none'; base-uri 'none'")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def upstream_opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


class BadRequest(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _single(pairs) -> dict:
    out = {}
    for key, value in pairs:
        if key in out:
            raise BadRequest(400, "duplicate parameter")
        out[key] = value
    return out


def make_handler(gateway: Gateway, *, upstream_url: str = UPSTREAM_URL,
                 upstream_host: str = UPSTREAM_HOST,
                 planner_url: str = PLANNER_UPSTREAM_URL,
                 planner_host: str = PLANNER_UPSTREAM_HOST, opener=None):
    opener = opener or upstream_opener()
    public_host = gateway.config.public_host

    class Handler(BaseHTTPRequestHandler):
        server_version = "mcp-oauth-gateway"
        sys_version = ""
        timeout = SOCKET_TIMEOUT

        # logging: method, path without query, status only ----------------
        def log_request(self, code="-", size="-"):
            path = urlsplit(self.path).path if isinstance(self.path, str) else "-"
            sys.stderr.write("%s %s %s\n" % (self.command, path[:64], code))

        def log_message(self, fmt, *args):
            pass

        def log_error(self, fmt, *args):
            sys.stderr.write("request error\n")

        # responses ------------------------------------------------------
        def _send(self, status, body: bytes, content_type: str, extra=()):
            self.send_response(status)
            for name, value in _BASE_HEADERS:
                self.send_header(name, value)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            for name, value in extra:
                self.send_header(name, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, status, payload, extra=()):
            self._send(status, json.dumps(payload).encode(), "application/json", extra)

        def _html(self, status, text):
            self._send(status, text.encode("utf-8"), "text/html; charset=utf-8",
                       (("Content-Security-Policy", _HTML_CSP), ("X-Frame-Options", "DENY")))

        def _text(self, status, text):
            self._send(status, text.encode(), "text/plain; charset=utf-8")

        def _redirect(self, location):
            self._send(303, b"", "text/plain; charset=utf-8", (("Location", location),))

        def _error_page(self, status, message):
            self._html(status, "<!DOCTYPE html><html lang=\"de\"><head><meta charset=\"utf-8\">"
                       "<title>Fehler</title></head><body><h1>Anfrage abgelehnt</h1><p>%s</p>"
                       "</body></html>" % html.escape(message))

        # request parsing ------------------------------------------------
        def _check_host(self) -> bool:
            host = (self.headers.get("Host") or "").strip().lower()
            if host not in (public_host, public_host + ":443"):
                self._text(421, "Misdirected Request")
                return False
            return True

        def _body(self, limit: int) -> bytes:
            if self.headers.get("Transfer-Encoding"):
                raise BadRequest(411, "chunked bodies are not accepted")
            raw = self.headers.get("Content-Length")
            if raw is None or not raw.isdigit():
                raise BadRequest(411, "Content-Length required")
            length = int(raw)
            if length > limit:
                raise BadRequest(413, "body too large")
            return self.rfile.read(length)

        def _form(self) -> dict:
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype != "application/x-www-form-urlencoded":
                raise BadRequest(415, "form encoding required")
            body = self._body(MAX_FORM_BODY)
            try:
                text = body.decode("utf-8")
            except UnicodeDecodeError:
                raise BadRequest(400, "invalid encoding") from None
            return _single(parse_qsl(text, keep_blank_values=True, strict_parsing=bool(text)))

        def _dispatch(self):
            if not self._check_host():
                return
            parts = urlsplit(self.path)
            path, method = parts.path, self.command
            try:
                if path == MCP_PATH:
                    if method not in ("POST", "GET", "DELETE"):
                        return self._text(405, "Method Not Allowed")
                    return self._mcp(gateway.config.resource, upstream_url, upstream_host)
                if path == PLANNER_PATH and gateway.config.planner_enabled:
                    if method not in ("POST", "GET", "DELETE"):
                        return self._text(405, "Method Not Allowed")
                    return self._mcp(gateway.config.planner_resource, planner_url, planner_host)
                if parts.query and path != "/authorize":
                    raise BadRequest(400, "unexpected query")
                if method == "GET" and path in ("/.well-known/oauth-protected-resource",
                                                "/.well-known/oauth-protected-resource/mcp"):
                    return self._json(200, gateway.protected_resource_metadata())
                if (method == "GET" and gateway.config.planner_enabled
                        and path == "/.well-known/oauth-protected-resource" + PLANNER_PATH):
                    return self._json(200, gateway.protected_resource_metadata(
                        gateway.config.planner_resource))
                if method == "GET" and path == "/.well-known/oauth-authorization-server":
                    return self._json(200, gateway.authorization_server_metadata())
                if method == "POST" and path == "/register":
                    ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
                    if ctype != "application/json":
                        raise BadRequest(415, "JSON required")
                    return self._json(201, gateway.register(self._body(MAX_FORM_BODY)))
                if path == "/authorize" and method == "GET":
                    return self._authorize_get(parts.query)
                if path == "/authorize" and method == "POST":
                    return self._authorize_post()
                if method == "POST" and path == "/token":
                    return self._json(200, gateway.token(self._form()))
                return self._text(404, "Not Found")
            except OAuthError as exc:
                extra = (("WWW-Authenticate", 'Basic realm="token"'),) if exc.status == 401 else ()
                return self._json(exc.status, exc.body(), extra)
            except BadRequest as exc:
                return self._text(exc.status, exc.message)

        def _authorize_get(self, query: str):
            if len(query) > 4096:
                raise BadRequest(414, "query too long")
            params = _single(parse_qsl(query, keep_blank_values=True))
            try:
                request = gateway.validate_authorize(params)
            except AuthorizeError as exc:
                if exc.redirect:
                    return self._redirect(exc.redirect)
                return self._error_page(400, exc.description)
            return self._html(200, gateway.consent_page(request, params))

        def _authorize_post(self):
            params = self._form()
            passphrase = params.pop("passphrase", "")
            try:
                return self._redirect(gateway.approve(params, passphrase))
            except AuthorizeError as exc:
                if exc.redirect:
                    return self._redirect(exc.redirect)
                try:
                    request = gateway.validate_authorize(params)
                except AuthorizeError as inner:
                    return self._error_page(400, inner.description)
                status = 429 if exc.error == "temporarily_unavailable" else 401
                return self._html(status, gateway.consent_page(request, params, exc.description))

        def _mcp(self, resource: str, target_url: str, target_host: str):
            problem = gateway.check_access(self.headers.get("Authorization"), resource)
            if problem is not None:
                return self._json(401, {"error": problem or "invalid_request"},
                                  (("WWW-Authenticate",
                                    gateway.www_authenticate(problem or None, resource)),))
            body = self._body(MAX_MCP_BODY) if self.command == "POST" else None
            request = urllib.request.Request(target_url, data=body, method=self.command)
            for name in _FORWARD_REQUEST_HEADERS:
                value = self.headers.get(name)
                if value is not None:
                    request.add_header(name.title(), value)
            request.add_header("Host", target_host)
            request.add_header("Authorization", "Bearer " + gateway.upstream_token_for(resource))
            try:
                response = opener.open(request, timeout=UPSTREAM_TIMEOUT)
            except urllib.error.HTTPError as exc:
                response = exc
            except (OSError, ValueError):
                return self._text(502, "Upstream unavailable")
            with response:
                data = response.read(MAX_UPSTREAM_RESPONSE + 1)
                status = response.status if hasattr(response, "status") else response.code
                headers = response.headers
            if len(data) > MAX_UPSTREAM_RESPONSE:
                return self._text(502, "Upstream response too large")
            extra = tuple((name.title(), headers[name]) for name in _FORWARD_RESPONSE_HEADERS[1:]
                          if headers.get(name))
            ctype = headers.get("Content-Type") or "application/octet-stream"
            return self._send(status, data, ctype, extra)

        do_GET = do_POST = do_DELETE = do_PUT = do_PATCH = _dispatch

        def do_HEAD(self):
            self._text(405, "Method Not Allowed")

        def do_OPTIONS(self):
            self._text(405, "Method Not Allowed")

    return Handler


class BoundedServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 16

    def __init__(self, *args, **kwargs):
        self._slots = threading.BoundedSemaphore(MAX_CONCURRENT)
        super().__init__(*args, **kwargs)

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()


def build_server(gateway: Gateway, host: str, port: int, **kwargs) -> BoundedServer:
    return BoundedServer((host, port), make_handler(gateway, **kwargs))
