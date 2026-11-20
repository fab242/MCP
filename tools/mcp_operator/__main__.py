"""mcp-operator: Git is the control plane for the mcp-* services on Unraid (U8a, D).

Every cycle (default 5 minutes):
1. Read the head commit of ``fab242/MCP`` ``main`` through the GitHub App
   (``contents: read`` for that one repository) and, if it changed, fetch the needed
   files from its tarball.
2. Build the private HA app repository (tools.ha_apps_store) and publish it into a
   local bare Git repository, served read-only in the LAN (tools.mcp_operator.server).
3. If ``ops/unraid/state.json`` carries a new ``apply_id``, apply it
   (tools.mcp_operator.state) once, with backup and rollback.
4. Write ``status.json`` (no secrets), served at ``/status``.

One-time switch-over on Unraid: ``python -m tools.mcp_operator bootstrap --image …``
(see tools/mcp_operator/bootstrap.py).

Environment:
  OPERATOR_APP_ID, OPERATOR_INSTALLATION_ID, OPERATOR_APP_KEY_FILE   GitHub App (read only)
  OPERATOR_REPOSITORY        default fab242/MCP
  OPERATOR_DATA_DIR          default /data
  OPERATOR_LISTEN_HOST/PORT  LAN address of the mirror (default 0.0.0.0:8767)
  OPERATOR_MIRROR_URL        URL Home Assistant uses, e.g. http://<unraid>:8767/ha-apps.git
  OPERATOR_BRIDGE_URL        optional default bridge_url for the executors
  OPERATOR_CLIENTS_FILE      bridge clients.json (read-write mount)
  OPERATOR_DOCKER_CONFIG     optional docker config.json with ghcr.io login (read-only)
  OPERATOR_INTERVAL          seconds, default 300
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from tools import ha_apps_store
from .gitmirror import BareRepo
from .server import build_server
from .snapshot import download_tarball, extract, head_commit
from .state import Applier, ClientsFile, StateError

STATE_FILE = "ops/unraid/state.json"


@dataclass(frozen=True)
class AppSettings:
    app_id: int
    installation_id: int
    private_key_file: Path


def _log(code: str) -> None:
    print(time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()) + " " + code, file=sys.stderr, flush=True)


def _write_json(path: Path, value) -> None:
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")
    os.replace(temporary, path)


def _read_json(path: Path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def registry_auth(path):
    if not path:
        return None
    try:
        config = json.loads(Path(path).read_text())
        return config["auths"]["ghcr.io"]["auth"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def strict_state(data: bytes) -> dict:
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise StateError("duplicate key")
            result[key] = value
        return result
    if len(data) > 64 * 1024:
        raise StateError("state too large")
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=pairs)
    except (UnicodeError, ValueError) as exc:
        raise StateError("state unreadable") from exc


class Operator:
    def __init__(self, *, github, session, repository, data_dir, mirror_url, bridge_url, applier):
        self.github, self.session, self.repository = github, session, repository
        self.data = Path(data_dir)
        self.mirror_url, self.bridge_url, self.applier = mirror_url, bridge_url, applier
        self.repo = BareRepo(self.data / "ha-apps.git")
        self.status_path = self.data / "status.json"
        self.applied_path = self.data / "applied.json"

    def cycle(self) -> dict:
        status = _read_json(self.status_path, {})
        status.update(operator_schema=1, checked_at=int(time.time()))
        try:
            sha = head_commit(self.github, self.repository)
            if sha != status.get("mcp_commit") or not (self.data / "ha-apps.git/refs/heads/main").exists():
                files = extract(download_tarball(self.github, self.session, self.repository, sha))
                with tempfile.TemporaryDirectory(prefix="mcp-operator-") as directory:
                    for name, content in files.items():
                        target = Path(directory) / name
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_bytes(content)
                    tree = ha_apps_store.tree(directory, self.mirror_url, self.bridge_url)
                commit, changed = self.repo.publish(tree, "MCP main " + sha)
                status.update(mcp_commit=sha, mirror_commit=commit, mirror_digest=ha_apps_store.digest(tree))
                if changed:
                    _log("MIRROR_UPDATED " + commit)
                state = files.get(STATE_FILE)
                if state is not None:
                    status["last_apply"] = self.apply_once(state)
            status["result"] = "OK"
            status.pop("reason", None)
        except Exception as exc:  # noqa: BLE001 - status carries a short reason, never secrets
            status.update(result="ERROR", reason=type(exc).__name__)
            _log("CYCLE_ERROR " + type(exc).__name__)
        _write_json(self.status_path, status)
        return status

    def apply_once(self, data: bytes) -> dict:
        applied = _read_json(self.applied_path, {})
        try:
            doc = strict_state(data)
            apply_id = doc.get("apply_id") if isinstance(doc, dict) else None
            if isinstance(apply_id, str) and apply_id in applied:
                return applied[apply_id]
            result = self.applier.apply(doc)
        except StateError as exc:
            return {"result": "INVALID", "reason": str(exc)}
        applied[result["apply_id"]] = dict(result, at=int(time.time()))
        _write_json(self.applied_path, applied)
        _log("APPLY " + result["result"] + " " + result["apply_id"])
        return applied[result["apply_id"]]


def main() -> int:
    from bridge.github_app import GitHubAppClient
    import requests
    from .docker import OPERATOR_ALLOWED, DockerClient

    env = os.environ
    try:
        settings = AppSettings(int(env["OPERATOR_APP_ID"]), int(env["OPERATOR_INSTALLATION_ID"]),
                               Path(env["OPERATOR_APP_KEY_FILE"]))
        data = Path(env.get("OPERATOR_DATA_DIR", "/data"))
        data.mkdir(parents=True, exist_ok=True)
        mirror_url = env["OPERATOR_MIRROR_URL"]
        port = int(env.get("OPERATOR_LISTEN_PORT", "8767"))
        interval = max(60, int(env.get("OPERATOR_INTERVAL", "300")))
        clients = ClientsFile(env["OPERATOR_CLIENTS_FILE"], data / "backups")
    except (KeyError, ValueError, OSError):
        print("CONFIG_ERROR", file=sys.stderr)
        return 2
    session = requests.Session()
    github = GitHubAppClient(settings, session=session)
    applier = Applier(DockerClient(allowed=OPERATOR_ALLOWED), clients, registry_auth=registry_auth(env.get("OPERATOR_DOCKER_CONFIG")))
    operator = Operator(github=github, session=session, repository=env.get("OPERATOR_REPOSITORY", "fab242/MCP"),
                        data_dir=data, mirror_url=mirror_url, bridge_url=env.get("OPERATOR_BRIDGE_URL", ""),
                        applier=applier)
    server = build_server(data / "ha-apps.git", data / "status.json", env.get("OPERATOR_LISTEN_HOST", "0.0.0.0"), port)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    _log("STARTED")
    while True:
        operator.cycle()
        time.sleep(interval)


if __name__ == "__main__":
    if sys.argv[1:2] == ["replace-self"]:
        from .selfupdate import main as replace_main
        sys.exit(replace_main(sys.argv[2:]))
    if sys.argv[1:2] == ["bootstrap"]:
        from .bootstrap import main as bootstrap_main
        sys.exit(bootstrap_main(sys.argv[2:]))
    sys.exit(main())
