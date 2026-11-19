"""Read-only LAN server for the mirror and a secret-free status (U8a, building block D).

Only GET/HEAD, only these paths below ``/ha-apps.git/``: ``HEAD``, ``info/refs``
(optionally with ``?service=git-upload-pack``; answered as plain text so Git uses
the dumb protocol), ``objects/info/packs``, ``refs/heads/main`` and loose objects.
Plus ``/status`` (JSON written by the operator, contains no secrets).
"""
from __future__ import annotations

import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

MIRROR = "/ha-apps.git/"
_PATH = re.compile(r"/ha-apps\.git/(HEAD|info/refs|objects/info/packs|refs/heads/main|"
                   r"objects/[0-9a-f]{2}/[0-9a-f]{38})\Z")
MAX_FILE = 8 * 1024 * 1024


def build_server(repo_dir, status_file, host: str, port: int):
    repo_dir, status_file = Path(repo_dir), Path(status_file)

    class Handler(BaseHTTPRequestHandler):
        server_version = "mcp-operator"
        sys_version = ""
        timeout = 15

        def log_message(self, *args):
            return

        def _reply(self, status, body=b"", kind="text/plain; charset=utf-8"):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _file(self, path: Path, kind):
            try:
                if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_FILE:
                    return self._reply(404, b"not found\n")
                return self._reply(200, path.read_bytes(), kind)
            except OSError:
                return self._reply(404, b"not found\n")

        def do_GET(self):
            path = self.path
            if len(path) > 200:
                return self._reply(400, b"bad request\n")
            if path == "/status":
                return self._file(status_file, "application/json")
            if path == MIRROR + "info/refs?service=git-upload-pack":
                path = MIRROR + "info/refs"
            match = _PATH.fullmatch(path)
            if match is None:
                return self._reply(404, b"not found\n")
            relative = match.group(1)
            kind = "application/x-git-loose-object" if relative.startswith("objects/") and len(relative) == 49 \
                else "text/plain; charset=utf-8"
            return self._file(repo_dir / relative, kind)

        do_HEAD = do_GET

        def _refuse(self):
            return self._reply(405, b"method not allowed\n")

        do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_TRACE = do_CONNECT = _refuse

        def send_error(self, code, message=None, explain=None):
            try:
                self._reply(400, b"bad request\n")
            except OSError:
                pass

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    return server
