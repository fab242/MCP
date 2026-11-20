"""Read-only LAN server for the mirror and a secret-free status (U8a/U8c, building block D).

Git: the smart HTTP protocol (``git-upload-pack``, version 0, stateless) – needed
because Home Assistant's Supervisor clones with ``--depth=1``, which the dumb
protocol cannot serve. Only fetching exists: there is no ``git-receive-pack``.
Every answer is the complete snapshot of the one branch ``main`` (no deltas, no
negotiation of common history), marked shallow when the client asks for a depth.
The dumb paths stay available.

Plus ``/status`` (JSON written by the operator, contains no secrets).
"""
from __future__ import annotations

import gzip
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .gitmirror import BareRepo, MirrorError, pack, snapshot_objects

MIRROR = "/ha-apps.git/"
_PATH = re.compile(r"/ha-apps\.git/(HEAD|info/refs|objects/info/packs|refs/heads/main|"
                   r"objects/[0-9a-f]{2}/[0-9a-f]{38})\Z")
_LINE = re.compile(rb"(want|have|shallow) ([0-9a-f]{40})(?: .*)?\Z|deepen ([0-9]{1,9})\Z|done\Z|deepen-relative\Z")
MAX_FILE = 8 * 1024 * 1024
MAX_REQUEST = 64 * 1024
CAPABILITIES = "shallow no-progress symref=HEAD:refs/heads/main agent=mcp-operator"


def pkt(text) -> bytes:
    data = text.encode() if isinstance(text, str) else text
    return b"%04x" % (len(data) + 4) + data


FLUSH = b"0000"


def advertisement(head: str) -> bytes:
    return (pkt("# service=git-upload-pack\n") + FLUSH
            + pkt("%s HEAD\0%s\n" % (head, CAPABILITIES)) + pkt("%s refs/heads/main\n" % head) + FLUSH)


def parse_request(body: bytes) -> dict:
    """wants, haves and depth of a stateless upload-pack request (pkt-lines)."""
    request = {"want": [], "have": [], "shallow": [], "depth": None, "done": False}
    position = 0
    while position < len(body):
        length = int(body[position:position + 4], 16)
        if length == 0:
            position += 4
            continue
        if length < 4:
            raise MirrorError("bad pkt-line")
        line = body[position + 4:position + length].rstrip(b"\n")
        position += length
        if line.startswith(b"want ") and b" " in line[5:]:
            line = line[:45]  # capabilities after the first want
        match = _LINE.fullmatch(line)
        if match is None:
            raise MirrorError("unsupported request line")
        if match.group(1):
            request[match.group(1).decode()].append(match.group(2).decode())
        elif match.group(3):
            request["depth"] = int(match.group(3))
        elif line == b"done":
            request["done"] = True
    return request


def upload_pack(repo_dir, body: bytes) -> bytes:
    head = BareRepo(repo_dir).head()
    request = parse_request(body)
    if not request["want"] or any(want != head for want in request["want"]):
        raise MirrorError("only the current main can be fetched")
    out = b""
    if request["depth"] is not None:
        # depth 1 is all this mirror serves: the snapshot of main, its commit marked shallow
        out += pkt("shallow %s\n" % head) + FLUSH
    if not request["done"]:
        if request["depth"] is not None and not request["have"]:
            return out  # first stateless round: only the shallow list, as git-upload-pack does
        return out + pkt("NAK\n")  # nothing in common is ever claimed; the client will send done
    return out + pkt("NAK\n") + pack(snapshot_objects(repo_dir, head))


def build_server(repo_dir, status_file, host: str, port: int):
    repo_dir, status_file = Path(repo_dir), Path(status_file)

    class Handler(BaseHTTPRequestHandler):
        server_version = "mcp-operator"
        sys_version = ""
        timeout = 30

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
                try:
                    head = BareRepo(repo_dir).head()
                except (MirrorError, OSError):
                    head = None
                if head is None:
                    return self._reply(404, b"not found\n")
                return self._reply(200, advertisement(head), "application/x-git-upload-pack-advertisement")
            match = _PATH.fullmatch(path)
            if match is None:
                return self._reply(404, b"not found\n")
            relative = match.group(1)
            kind = "application/x-git-loose-object" if relative.startswith("objects/") and len(relative) == 49 \
                else "text/plain; charset=utf-8"
            return self._file(repo_dir / relative, kind)

        do_HEAD = do_GET

        def do_POST(self):
            if self.path != MIRROR + "git-upload-pack":
                return self._reply(404, b"not found\n")
            try:
                length = int(self.headers.get("Content-Length", "-1"))
            except ValueError:
                length = -1
            if not 0 < length <= MAX_REQUEST:
                return self._reply(400, b"bad request\n")
            body = self.rfile.read(length)
            try:
                if self.headers.get("Content-Encoding", "") == "gzip":
                    body = gzip.decompress(body)
                    if len(body) > MAX_REQUEST:
                        raise MirrorError("request too large")
                answer = upload_pack(repo_dir, body)
            except (MirrorError, OSError, ValueError, EOFError):
                return self._reply(400, b"bad request\n")
            return self._reply(200, answer, "application/x-git-upload-pack-result")

        def _refuse(self):
            return self._reply(405, b"method not allowed\n")

        do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_TRACE = do_CONNECT = _refuse

        def send_error(self, code, message=None, explain=None):
            try:
                self._reply(400, b"bad request\n")
            except OSError:
                pass

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    return server
