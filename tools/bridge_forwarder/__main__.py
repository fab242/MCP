"""Forward exactly three read-only bridge routes for an allowlisted project set.

The release bridge binds to 127.0.0.1 only. This process runs in the bridge's
network namespace and offers ``GET .../candidate``, ``GET .../job`` (owner-approved
job from Git, U8a) and ``GET .../artifact`` on a LAN port so that the Home
Assistant executor can pull a verified asset.

* Upstream is the fixed constant ``http://127.0.0.1:<port>``; nothing a client
  sends can change it. No proxies, no redirects.
* Only GET, only the three routes, only projects in FORWARDER_PROJECTS.
* A syntactically valid bearer is required before anything is forwarded; the
  bridge itself decides whether that bearer is allowed.
* Bounded sizes, bounded concurrency, no query strings, ``no-store`` replies.
* Logs: method, route kind and status only. Never tokens.

Environment: FORWARDER_PROJECTS (comma separated, required),
FORWARDER_LISTEN_PORT (default 8766), FORWARDER_BRIDGE_PORT (default 8765).
Standard library only.
"""
from __future__ import annotations

import os
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

MAX_BODY = 8 * 1024 * 1024  # the executor accepts no larger archive
MAX_CONCURRENT = 4
MAX_CONNECTIONS = 16
ROUTE = re.compile(r"/v1/projects/([A-Za-z0-9][A-Za-z0-9_-]{0,63})/"
                   r"(candidate|job|releases/[0-9]+\.[0-9]+\.[0-9]+/artifact)\Z")
BEARER = re.compile(r"Bearer [A-Za-z0-9._~+/=-]{20,512}\Z")
_PROJECT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")


class ConfigError(ValueError):
    pass


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def load_config(environ=None) -> dict:
    env = os.environ if environ is None else environ
    projects = frozenset(p for p in env.get("FORWARDER_PROJECTS", "").split(",") if p)
    if not projects or any(not _PROJECT.fullmatch(p) for p in projects):
        raise ConfigError("FORWARDER_PROJECTS must list at least one valid project")
    ports = {}
    for name, default in (("FORWARDER_LISTEN_PORT", "8766"), ("FORWARDER_BRIDGE_PORT", "8765")):
        text = env.get(name, default)
        if not text.isascii() or not text.isdigit() or not 1024 <= int(text) <= 65535:
            raise ConfigError(name + " must be a port between 1024 and 65535")
        ports[name] = int(text)
    if ports["FORWARDER_LISTEN_PORT"] == ports["FORWARDER_BRIDGE_PORT"]:
        raise ConfigError("Listen port must differ from the bridge port")
    return {"projects": projects, "listen_port": ports["FORWARDER_LISTEN_PORT"],
            "bridge_port": ports["FORWARDER_BRIDGE_PORT"]}


def _log(line: str) -> None:
    print(line, file=sys.stderr, flush=True)


def build_server(config: dict, *, host: str = "0.0.0.0", opener=None, log=_log):
    upstream = "http://127.0.0.1:%d" % config["bridge_port"]
    opener = opener or build_opener(ProxyHandler({}), _NoRedirect())
    slots = threading.BoundedSemaphore(MAX_CONCURRENT)

    connections = threading.BoundedSemaphore(MAX_CONNECTIONS)

    class Server(ThreadingHTTPServer):
        daemon_threads = True

        def process_request(self, request, client_address):
            if not connections.acquire(blocking=False):
                return self.shutdown_request(request)  # too many open connections
            try:
                super().process_request(request, client_address)
            except BaseException:
                connections.release()
                raise

        def process_request_thread(self, request, client_address):
            try:
                super().process_request_thread(request, client_address)
            finally:
                connections.release()

    class Handler(BaseHTTPRequestHandler):
        server_version = "bridge-forwarder"
        sys_version = ""
        timeout = 10

        def log_message(self, *args):
            return

        def _reply(self, status, body=b"", content_type="application/json"):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
            log("%s %s %d" % (self.command, getattr(self, "_kind", "-"), status))

        def do_GET(self):
            match = ROUTE.fullmatch(self.path) if len(self.path) <= 200 else None
            if match is None or match.group(1) not in config["projects"]:
                return self._reply(404, b'{"error":"not_found"}')
            self._kind = match.group(2) if match.group(2) in ("candidate", "job") else "artifact"
            authorization = self.headers.get("Authorization", "")
            if not BEARER.fullmatch(authorization):
                return self._reply(401, b'{"error":"unauthorized"}')
            if not slots.acquire(blocking=False):
                return self._reply(503, b'{"error":"busy"}')
            try:
                request = Request(upstream + self.path, method="GET",
                                  headers={"Authorization": authorization})
                try:
                    with opener.open(request, timeout=120) as response:
                        status = response.status
                        kind = response.headers.get_content_type()
                        body = response.read(MAX_BODY + 1)
                except HTTPError as exc:
                    code = exc.code if exc.code in (403, 404, 409) else 502
                    return self._reply(code, b'{"error":"upstream_refused"}')
                except (URLError, OSError, ValueError):
                    return self._reply(502, b'{"error":"upstream_unavailable"}')
                if status != 200 or len(body) > MAX_BODY:
                    return self._reply(502, b'{"error":"upstream_unavailable"}')
                expected = "application/octet-stream" if self._kind == "artifact" else "application/json"
                if kind != expected:
                    return self._reply(502, b'{"error":"upstream_unavailable"}')
                return self._reply(200, body, expected)
            finally:
                slots.release()

        def _refuse(self):
            return self._reply(405, b'{"error":"method_not_allowed"}')

        do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = _refuse
        do_TRACE = do_CONNECT = _refuse

        def send_error(self, code, message=None, explain=None):
            # Malformed or unknown requests: fixed reply instead of the stdlib HTML page.
            try:
                self._reply(400, b'{"error":"bad_request"}')
            except OSError:
                pass

    return Server((host, config["listen_port"]), Handler)


def main() -> int:
    try:
        config = load_config()
    except ConfigError as exc:
        print("CONFIG_ERROR: %s" % exc, file=sys.stderr)
        return 2
    server = build_server(config)
    print("bridge-forwarder listening on port %d for %d project(s)" % (
        config["listen_port"], len(config["projects"])), file=sys.stderr, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
