"""Docker Engine API over the unix socket: a fixed set of calls for one container and one image.

The socket is root-equivalent, so this class exposes no generic request method. Every call
checks its target against allowlists given at construction (exact container names, one image
repository) and only digest references of that repository can be pulled. Bodies and queries
are built here from validated parts; nothing from the network or the owner reaches a path.
Standard library only.
"""
from __future__ import annotations

import http.client
import json
import re
import socket
from urllib.parse import quote

from .errors import ExecutorError

MAX_JSON = 4 * 1024 * 1024
MAX_PULL_STREAM = 64 * 1024 * 1024
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
_REPO = re.compile(r"ghcr\.io/[a-z0-9]+(?:[._-][a-z0-9]+)*(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)+\Z")


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str, timeout: float):
        super().__init__("localhost", timeout=timeout)
        self._socket_path = path

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        try:
            sock.connect(self._socket_path)
        except OSError:
            sock.close()
            raise
        self.sock = sock


class DockerApi:
    def __init__(self, socket_path: str, *, containers, image_repo: str,
                 connection_factory=None, timeout: float = 60.0, pull_timeout: float = 300.0,
                 create_timeout: float = 600.0, execs=None, exec_timeout: float = 1800.0):
        if (type(socket_path) is not str or not socket_path.startswith("/")
                or not isinstance(containers, (set, frozenset, tuple, list))
                or not containers or any(type(c) is not str or not _NAME.fullmatch(c) for c in containers)
                or type(image_repo) is not str or not _REPO.fullmatch(image_repo)):
            raise ExecutorError("docker_config_invalid")
        self._socket = socket_path
        self._containers = frozenset(containers)
        self._repo = image_repo
        self._timeout = timeout
        self._pull_timeout = pull_timeout
        self._create_timeout = create_timeout  # the first create from a freshly pulled image can be slow
        self._factory = connection_factory or (lambda timeout: _UnixConnection(self._socket, timeout))
        # Fixed exec table {container: {key: argv}}; nothing else can ever be executed.
        execs = execs or {}
        if (type(execs) is not dict
                or any(c not in self._containers or type(cmds) is not dict for c, cmds in execs.items())
                or any(type(k) is not str or type(argv) is not tuple or not argv
                       or any(type(a) is not str for a in argv)
                       for cmds in execs.values() for k, argv in cmds.items())):
            raise ExecutorError("docker_config_invalid")
        self._execs = {c: dict(cmds) for c, cmds in execs.items()}
        self._exec_timeout = exec_timeout

    # ---- helpers -------------------------------------------------------------
    def _name(self, name) -> str:
        if type(name) is not str or name not in self._containers:
            raise ExecutorError("docker_target_not_allowed")
        return name

    def _digest_ref(self, digest) -> str:
        if type(digest) is not str or not _DIGEST.fullmatch(digest):
            raise ExecutorError("docker_target_not_allowed")
        return "%s@%s" % (self._repo, digest)

    def _request(self, method: str, path: str, body=None, *, timeout=None, limit=MAX_JSON):
        data = None if body is None else json.dumps(body).encode("utf-8")
        headers = {"Host": "docker", "Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        conn = self._factory(timeout or self._timeout)
        try:
            conn.request(method, path, body=data, headers=headers)
            response = conn.getresponse()
            payload = response.read(limit + 1)
            status = response.status
        except (OSError, http.client.HTTPException, ValueError):
            raise ExecutorError("docker_unavailable") from None
        finally:
            conn.close()
        if len(payload) > limit:
            raise ExecutorError("docker_response_too_large")
        return status, payload

    def _json(self, status: int, payload: bytes, ok=(200,)):
        if status not in ok:
            raise ExecutorError("docker_error")
        try:
            value = json.loads(payload.decode("utf-8"))
        except (ValueError, UnicodeError, RecursionError):
            raise ExecutorError("docker_error") from None
        if type(value) is not dict:
            raise ExecutorError("docker_error")
        return value

    # ---- reads ---------------------------------------------------------------
    def version(self) -> dict:
        status, payload = self._request("GET", "/version")
        return self._json(status, payload)

    def inspect_container(self, name):
        status, payload = self._request("GET", "/containers/%s/json" % self._name(name))
        if status == 404:
            return None
        return self._json(status, payload)

    def inspect_image(self, ref: str):
        """Inspect an image by id (sha256:<hex>) or by this repository's digest reference."""
        if type(ref) is not str:
            raise ExecutorError("docker_target_not_allowed")
        if ref.startswith("sha256:"):
            if not _DIGEST.fullmatch(ref):
                raise ExecutorError("docker_target_not_allowed")
        else:
            prefix = self._repo + "@"
            if not ref.startswith(prefix):
                raise ExecutorError("docker_target_not_allowed")
            self._digest_ref(ref[len(prefix):])
        status, payload = self._request("GET", "/images/%s/json" % quote(ref, safe=""))
        if status == 404:
            return None
        return self._json(status, payload)

    # ---- writes (fixed) ------------------------------------------------------
    def pull_digest(self, digest: str) -> None:
        self._digest_ref(digest)
        path = "/images/create?fromImage=%s&tag=%s" % (quote(self._repo, safe=""), quote(digest, safe=""))
        data = b""
        conn = self._factory(self._pull_timeout)
        try:
            conn.request("POST", path, headers={"Host": "docker"})
            response = conn.getresponse()
            if response.status != 200:
                raise ExecutorError("image_pull_failed")
            total = 0
            while True:
                chunk = response.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_PULL_STREAM:
                    raise ExecutorError("docker_response_too_large")
                data = (data + chunk)[-65536:]
                if b'"error' in data:
                    raise ExecutorError("image_pull_failed")
        except ExecutorError:
            raise
        except (OSError, http.client.HTTPException, ValueError):
            raise ExecutorError("docker_unavailable") from None
        finally:
            conn.close()

    def create_container(self, name: str, body: dict) -> None:
        if type(body) is not dict:
            raise ExecutorError("docker_config_invalid")
        status, _ = self._request(
            "POST", "/containers/create?name=%s" % self._name(name), body, timeout=self._create_timeout)
        if status != 201:
            raise ExecutorError("container_create_failed")

    def rename_container(self, name: str, new_name: str) -> None:
        status, _ = self._request(
            "POST", "/containers/%s/rename?name=%s" % (self._name(name), self._name(new_name)))
        if status != 204:
            raise ExecutorError("container_rename_failed")

    def start_container(self, name: str) -> None:
        status, _ = self._request("POST", "/containers/%s/start" % self._name(name))
        if status not in (204, 304):
            raise ExecutorError("container_start_failed")

    def stop_container(self, name: str, grace_seconds: int = 30) -> None:
        if type(grace_seconds) is not int or not 1 <= grace_seconds <= 120:
            raise ExecutorError("docker_config_invalid")
        status, _ = self._request(
            "POST", "/containers/%s/stop?t=%d" % (self._name(name), grace_seconds),
            timeout=grace_seconds + 60)
        if status not in (204, 304):
            raise ExecutorError("container_stop_failed")

    def remove_container(self, name: str) -> None:
        """Never forced, never with anonymous volumes."""
        status, _ = self._request(
            "DELETE", "/containers/%s?force=false&v=false" % self._name(name))
        if status not in (204, 404):
            raise ExecutorError("container_remove_failed")

    # ---- exec (fixed table only) ---------------------------------------------
    def _exec_run(self, name, key, sink, limit: int) -> int:
        """Run one fixed command, write stdout to sink (capped), drop stderr, require exit code 0."""
        argv = self._execs.get(self._name(name), {}).get(key)
        if argv is None:
            raise ExecutorError("docker_target_not_allowed")
        status, payload = self._request("POST", "/containers/%s/exec" % name, {
            "AttachStdin": False, "AttachStdout": True, "AttachStderr": True, "Tty": False,
            "Cmd": list(argv)})
        exec_id = self._json(status, payload, ok=(201,)).get("Id")
        if type(exec_id) is not str or not re.fullmatch(r"[0-9a-f]{64}", exec_id):
            raise ExecutorError("docker_error")
        conn = self._factory(self._exec_timeout)
        written = errors = 0
        try:
            conn.request("POST", "/exec/%s/start" % exec_id, body=json.dumps({"Detach": False, "Tty": False}),
                         headers={"Host": "docker", "Content-Type": "application/json"})
            response = conn.getresponse()
            if response.status != 200:
                raise ExecutorError("exec_failed")
            buffer = b""
            while True:
                chunk = response.read(65536)
                if not chunk:
                    break
                buffer += chunk
                while len(buffer) >= 8:
                    stream, size = buffer[0], int.from_bytes(buffer[4:8], "big")
                    if stream not in (1, 2) or buffer[1:4] != b"\0\0\0":
                        raise ExecutorError("exec_stream_invalid")
                    if len(buffer) < 8 + size:
                        break
                    frame, buffer = buffer[8:8 + size], buffer[8 + size:]
                    if stream == 1:
                        written += len(frame)
                        if written > limit:
                            raise ExecutorError("exec_output_too_large")
                        sink(frame)
                    else:
                        errors += len(frame)
                        if errors > MAX_JSON:
                            raise ExecutorError("exec_output_too_large")
            if buffer:
                raise ExecutorError("exec_stream_invalid")
        except ExecutorError:
            raise
        except (OSError, http.client.HTTPException, ValueError):
            raise ExecutorError("docker_unavailable") from None
        finally:
            conn.close()
        status, payload = self._request("GET", "/exec/%s/json" % exec_id)
        info = self._json(status, payload)
        if info.get("Running") is not False or info.get("ExitCode") != 0:
            raise ExecutorError("exec_failed")
        return written

    def exec_output(self, name: str, key: str, limit: int) -> bytes:
        parts = []
        self._exec_run(name, key, parts.append, limit)
        return b"".join(parts)

    def exec_to_file(self, name: str, key: str, handle, limit: int) -> int:
        return self._exec_run(name, key, handle.write, limit)
