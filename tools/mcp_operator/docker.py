"""Tiny Docker Engine API client over the Unix socket (U8a, building block D).

Only the calls the operator needs. Every call that changes something checks the
container name against the fixed allowlist first; the operator never touches any
other container on the host.
"""
from __future__ import annotations

import base64
import http.client
import json
import socket
from urllib.parse import quote

ALLOWED = frozenset({"mcp-release-bridge", "mcp-update-planner", "mcp-bridge-forwarder"})
SELF = "mcp-operator"
HELPER = "mcp-operator-update"
# The running operator may additionally inspect itself and start the one-shot helper
# that replaces it (it never stops or recreates itself directly).
OPERATOR_ALLOWED = ALLOWED | {SELF, HELPER}
MAX_RESPONSE = 4 * 1024 * 1024


class DockerError(RuntimeError):
    pass


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path, timeout):
        super().__init__("localhost", timeout=timeout)
        self._path = path

    def connect(self):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._path)
        self.sock = sock


def check_name(name: str, allowed=ALLOWED) -> str:
    base = name[:-len("-prev")] if name.endswith("-prev") else name
    if base not in allowed:
        raise DockerError("container not allowed")
    return name


class DockerClient:
    def __init__(self, socket_path="/var/run/docker.sock", timeout=60, allowed=ALLOWED):
        self.socket_path, self.timeout, self.allowed = socket_path, timeout, frozenset(allowed)

    def _call(self, method, path, body=None, ok=(200, 201, 204, 304), extra_headers=None):
        connection = _UnixConnection(self.socket_path, self.timeout)
        try:
            payload = None if body is None else json.dumps(body).encode()
            headers = {"Content-Type": "application/json"} if payload is not None else {}
            headers.update(extra_headers or {})
            connection.request(method, "/v1.43" + path, body=payload, headers=headers)
            response = connection.getresponse()
            data = response.read(MAX_RESPONSE + 1)
        except OSError as exc:
            raise DockerError("docker unavailable") from exc
        finally:
            connection.close()
        if response.status == 404:
            return None
        if response.status not in ok or len(data) > MAX_RESPONSE:
            raise DockerError("docker refused %s" % method)
        if path.startswith("/images/create"):
            return {}  # progress stream, not one JSON document
        return json.loads(data) if data else {}

    def inspect(self, name):
        return self._call("GET", "/containers/%s/json" % quote(check_name(name, self.allowed), safe=""))

    def create(self, name, config):
        result = self._call("POST", "/containers/create?name=%s" % quote(check_name(name, self.allowed), safe=""), config)
        if not result or "Id" not in result:
            raise DockerError("create failed")
        return result["Id"]

    def start(self, ident):
        self._call("POST", "/containers/%s/start" % quote(ident, safe=""))

    def stop(self, ident, seconds=20):
        self._call("POST", "/containers/%s/stop?t=%d" % (quote(ident, safe=""), seconds))

    def restart(self, ident, seconds=20):
        self._call("POST", "/containers/%s/restart?t=%d" % (quote(ident, safe=""), seconds))

    def rename(self, ident, new_name):
        self._call("POST", "/containers/%s/rename?name=%s" % (quote(ident, safe=""),
                                                              quote(check_name(new_name, self.allowed), safe="")))

    def remove(self, ident):
        self._call("DELETE", "/containers/%s?force=true" % quote(ident, safe=""))

    def image_exists(self, image):
        return self._call("GET", "/images/%s/json" % quote(image, safe="")) is not None

    def pull(self, image, registry_auth=None):
        """Pull an exact digest; registry_auth is the base64 'user:token' from a docker config."""
        repository, digest = image.split("@", 1)
        headers = {}
        if registry_auth:
            try:
                user, token = base64.b64decode(registry_auth).decode().split(":", 1)
            except (ValueError, UnicodeError) as exc:
                raise DockerError("invalid registry auth") from exc
            headers["X-Registry-Auth"] = base64.urlsafe_b64encode(json.dumps(
                {"username": user, "password": token, "serveraddress": "ghcr.io"}).encode()).decode()
        self._call("POST", "/images/create?fromImage=%s&tag=%s" % (quote(repository, safe=""),
                                                                    quote(digest, safe="")), extra_headers=headers)
