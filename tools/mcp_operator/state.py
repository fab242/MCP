"""Desired state for the ``mcp-*`` services on Unraid (U8a, building block D).

Source: ``ops/unraid/state.json`` on ``fab242/MCP`` ``main``; merging it is the
owner's approval. Applied once per ``apply_id``:

1. Bridge clients (``clients.json``): additive. ``clients_add`` adds or replaces an
   entry by SHA-256 fingerprint, ``clients_remove`` drops fingerprints. Entries not
   mentioned stay untouched, so existing tokens keep working without anyone having
   to know or copy their fingerprints. Previous file is backed up first.
2. Containers: only ``mcp-release-bridge``, ``mcp-update-planner``,
   ``mcp-bridge-forwarder``; only images ``ghcr.io/fab242/<name>@sha256:<digest>``.
   A changed image recreates the container with its own previous configuration
   (only the image differs); containers sharing the bridge's network namespace are
   recreated against the new bridge.
3. Restart: the bridge reads its client list at start; after a client change the
   bridge and its namespace dependents are restarted.

Any failure rolls back what was changed in this run (clients file, containers) and
records the reason. A failed ``apply_id`` is not retried; a new one is needed.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

from .docker import ALLOWED, HELPER, SELF, DockerError

STATE_KEYS = frozenset(("state_schema", "apply_id", "clients_add", "clients_remove", "containers", "restart"))
BRIDGE = "mcp-release-bridge"
_APPLY_ID = re.compile(r"[a-z0-9][a-z0-9-]{7,63}\Z")
_HEX = re.compile(r"[0-9a-f]{64}\Z")
_PROJECT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_IMAGE = re.compile(r"ghcr\.io/fab242/[a-z0-9][a-z0-9-]{0,63}@sha256:[0-9a-f]{64}\Z")
_SELF_IMAGE = re.compile(r"ghcr\.io/fab242/mcp-release-bridge@sha256:[0-9a-f]{64}\Z")


class StateError(ValueError):
    pass


def validate_state(doc) -> dict:
    if type(doc) is not dict or set(doc) != STATE_KEYS:
        raise StateError("state fields")
    if type(doc["state_schema"]) is not int or doc["state_schema"] != 1:
        raise StateError("state schema")
    if type(doc["apply_id"]) is not str or not _APPLY_ID.fullmatch(doc["apply_id"]):
        raise StateError("apply_id")
    adds = doc["clients_add"]
    if type(adds) is not list or len(adds) > 50:
        raise StateError("clients_add")
    seen = set()
    for entry in adds:
        if (type(entry) is not dict or set(entry) != {"sha256", "projects"}
                or type(entry["sha256"]) is not str or not _HEX.fullmatch(entry["sha256"])
                or entry["sha256"] in seen or type(entry["projects"]) is not list or not entry["projects"]
                or any(type(p) is not str or not _PROJECT.fullmatch(p) for p in entry["projects"])):
            raise StateError("clients_add entry")
        seen.add(entry["sha256"])
    removes = doc["clients_remove"]
    if (type(removes) is not list or any(type(h) is not str or not _HEX.fullmatch(h) for h in removes)
            or seen & set(removes)):
        raise StateError("clients_remove")
    containers = doc["containers"]
    if (type(containers) is not dict or set(containers) - (ALLOWED | {SELF})
            or any(type(v) is not str or not _IMAGE.fullmatch(v) for v in containers.values())
            or (SELF in containers and not _SELF_IMAGE.fullmatch(containers[SELF]))):
        raise StateError("containers")
    restart = doc["restart"]
    if type(restart) is not list or set(restart) - ALLOWED or len(set(restart)) != len(restart):
        raise StateError("restart")
    return doc


def merge_clients(current: list, doc: dict) -> list:
    if type(current) is not list:
        raise StateError("clients file")
    for entry in current:
        if type(entry) is not dict or set(entry) != {"sha256", "projects"} or not _HEX.fullmatch(str(entry["sha256"])):
            raise StateError("clients file")
    removed = set(doc["clients_remove"])
    replaced = {entry["sha256"] for entry in doc["clients_add"]}
    merged = [e for e in current if e["sha256"] not in removed and e["sha256"] not in replaced]
    merged += [{"sha256": e["sha256"], "projects": list(e["projects"])} for e in doc["clients_add"]]
    if not merged:
        raise StateError("client list would be empty")
    return merged


class ClientsFile:
    """Atomic rewrite keeping owner and mode; backup before change."""

    def __init__(self, path, backup_dir):
        self.path, self.backup_dir = Path(path), Path(backup_dir)

    def read(self):
        if self.path.is_symlink() or not self.path.is_file():
            raise StateError("clients file")
        return self.path.read_bytes()

    def write(self, data: bytes):
        info = self.path.stat()
        temporary = self.path.with_name("." + self.path.name + ".new")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chown(temporary, info.st_uid, info.st_gid)
        except PermissionError:
            pass  # tests run unprivileged; production runs as root
        os.chmod(temporary, info.st_mode & 0o777)
        os.replace(temporary, self.path)

    def backup(self, apply_id: str, data: bytes):
        self.backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        target = self.backup_dir / ("clients-%s.json" % apply_id)
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)


def _clone_config(info: dict, image: str, network_mode: str = None) -> dict:
    config = dict(info["Config"])
    config["Image"] = image
    host = dict(info["HostConfig"])
    if network_mode is not None:
        host["NetworkMode"] = network_mode
    config["HostConfig"] = host
    mode = host.get("NetworkMode", "")
    if not mode.startswith("container:"):
        networks = (info.get("NetworkSettings") or {}).get("Networks") or {}
        config["NetworkingConfig"] = {"EndpointsConfig": {
            name: {key: value[key] for key in ("Aliases", "IPAMConfig") if value.get(key)}
            for name, value in networks.items()}}
    else:
        for key in ("Hostname", "Domainname", "ExposedPorts", "MacAddress"):
            config.pop(key, None)
    return config


class Applier:
    def __init__(self, docker, clients: ClientsFile, *, registry_auth=None, wait=time.sleep, settle_seconds=5):
        self.docker, self.clients = docker, clients
        self.registry_auth, self.wait, self.settle = registry_auth, wait, settle_seconds

    def _running(self, name):
        info = self.docker.inspect(name)
        return bool(info and info["State"]["Running"])

    def _dependents(self, bridge_id):
        found = []
        for name in sorted(ALLOWED - {BRIDGE}):
            info = self.docker.inspect(name)
            if info and info["HostConfig"].get("NetworkMode") == "container:" + bridge_id:
                found.append(name)
        return found

    def _replace(self, name, image, undo, network_mode=None, adjust=None):
        """Recreate one allowlisted container with a new image and/or network namespace.

        ``adjust`` may change the cloned create-configuration (used once by bootstrap
        to move the forwarder onto the bridge image)."""
        old = self.docker.inspect(name)
        if old is None:
            raise StateError("container missing: " + name)
        prev = self.docker.inspect(name + "-prev")
        if prev is not None:
            if prev["State"]["Running"]:
                raise StateError("previous container still running: " + name)
            self.docker.remove(prev["Id"])
        if not self.docker.image_exists(image):
            self.docker.pull(image, self.registry_auth)
        self.docker.rename(old["Id"], name + "-prev")
        undo.append(("rename", old["Id"], name, old["State"]["Running"]))
        config = _clone_config(old, image, network_mode)
        if adjust is not None:
            adjust(config, old)
        new_id = self.docker.create(name, config)
        undo.append(("remove", new_id))
        self.docker.stop(old["Id"])
        self.docker.start(new_id)
        self.wait(self.settle)
        if not self._running(name):
            raise StateError("new container not running: " + name)
        return old["Id"], new_id

    def _undo(self, undo):
        """Remove new containers, give the old ones their names back, restore the client
        list, then start the old containers – the bridge first, because the others
        share its network namespace."""
        starts = []
        for step in reversed(undo):
            try:
                if step[0] == "remove":
                    self.docker.remove(step[1])
                elif step[0] == "rename":
                    _kind, ident, name, was_running = step
                    self.docker.rename(ident, name)
                    if was_running:
                        starts.append((name != BRIDGE, ident))
                elif step[0] == "clients":
                    self.clients.write(step[1])
            except (DockerError, OSError, StateError):
                pass  # best effort; status reports the failure
        for _order, ident in sorted(starts):
            try:
                self.docker.start(ident)
            except (DockerError, OSError):
                pass

    def apply(self, doc: dict) -> dict:
        doc = validate_state(doc)
        undo, changed = [], []
        try:
            clients_changed = False
            if doc["clients_add"] or doc["clients_remove"]:
                before = self.clients.read()
                merged = merge_clients(json.loads(before), doc)
                after = json.dumps(merged, indent=2, sort_keys=True).encode() + b"\n"
                if json.loads(after) != json.loads(before):
                    self.clients.backup(doc["apply_id"], before)
                    self.clients.write(after)
                    undo.append(("clients", before))
                    clients_changed, changed = True, ["clients"]
            bridge_new = None
            for name in [BRIDGE] + sorted(set(doc["containers"]) - {BRIDGE, SELF}):
                image = doc["containers"].get(name)
                if image is None:
                    continue
                info = self.docker.inspect(name)
                if info is None:
                    raise StateError("container missing: " + name)
                if info["Config"]["Image"] == image:
                    continue
                if name == BRIDGE:
                    dependents = self._dependents(info["Id"])
                    old_id, bridge_new = self._replace(name, image, undo)
                    changed.append(name)
                    for dependent in dependents:
                        if dependent in doc["containers"]:
                            continue  # recreated below with its new image and the new namespace
                        dep = self.docker.inspect(dependent)
                        self._replace(dependent, dep["Config"]["Image"], undo, "container:" + bridge_new)
                        changed.append(dependent)
                else:
                    mode = info["HostConfig"].get("NetworkMode", "")
                    if mode.startswith("container:") and bridge_new:
                        mode = "container:" + bridge_new
                    else:
                        mode = None
                    self._replace(name, image, undo, mode)
                    changed.append(name)
            restart = list(doc["restart"])
            if clients_changed and BRIDGE not in changed and BRIDGE not in restart:
                restart.insert(0, BRIDGE)
            if BRIDGE in restart:
                bridge = self.docker.inspect(BRIDGE)
                dependents = self._dependents(bridge["Id"])
                self.docker.restart(bridge["Id"])
                for dependent in dependents:
                    if dependent not in restart:
                        restart.append(dependent)
            for name in restart:
                if name == BRIDGE:
                    continue
                info = self.docker.inspect(name)
                if info is not None:
                    self.docker.restart(info["Id"])
            self.wait(self.settle)
            for name in sorted(ALLOWED):
                info = self.docker.inspect(name)
                if info is not None and not info["State"]["Running"] and name in set(changed) | set(restart):
                    raise StateError("not running after apply: " + name)
        except (StateError, DockerError, OSError, ValueError, KeyError, TypeError) as exc:
            self._undo(undo)
            if any(step[0] == "clients" for step in undo):
                # The bridge may already run with the new list: restart it with the restored one.
                try:
                    bridge = self.docker.inspect(BRIDGE)
                    if bridge is not None:
                        dependents = self._dependents(bridge["Id"])
                        self.docker.restart(bridge["Id"])
                        for name in dependents:
                            self.docker.restart(self.docker.inspect(name)["Id"])
                except (DockerError, OSError, KeyError, TypeError):
                    pass
            return {"result": "FAILED", "apply_id": doc["apply_id"], "reason": str(exc)[:200],
                    "rolled_back": [step[0] for step in undo]}
        result = {"result": "APPLIED", "apply_id": doc["apply_id"], "changed": changed, "restarted": doc["restart"]}
        image = doc["containers"].get(SELF)
        if image is not None:
            result["self_update"] = self._hand_over(image)
        return result

    def _hand_over(self, image: str) -> str:
        """Start the one-shot helper that replaces this operator (it cannot stop itself safely).

        The helper runs from the NEW image, waits until this apply has been recorded,
        recreates ``mcp-operator`` with its own configuration and only the image changed,
        and rolls back if the new operator does not run. Everything else is already done."""
        try:
            current = self.docker.inspect(SELF)
            if current is None:
                return "NO_OPERATOR_CONTAINER"
            if current["Config"]["Image"] == image:
                return "UNCHANGED"
            old = self.docker.inspect(HELPER)
            if old is not None:
                if old["State"]["Running"]:
                    return "HELPER_ALREADY_RUNNING"
                self.docker.remove(old["Id"])
            if not self.docker.image_exists(image):
                self.docker.pull(image, self.registry_auth)
            helper = self.docker.create(HELPER, {
                "Image": image, "User": "0:0",
                "Cmd": ["python", "-m", "tools.mcp_operator", "replace-self", "--image", image],
                "Labels": {"net.fab242.mcp": "operator-update"},
                "HostConfig": {"Binds": ["/var/run/docker.sock:/var/run/docker.sock"], "AutoRemove": True,
                               "NetworkMode": "none", "ReadonlyRootfs": True, "CapDrop": ["ALL"],
                               "SecurityOpt": ["no-new-privileges"], "PidsLimit": 32,
                               "Memory": 128 * 1024 * 1024, "Tmpfs": {"/tmp": "rw,noexec,nosuid,size=16m"}}})
            self.docker.start(helper)
            return "HANDED_OVER"
        except (DockerError, OSError, KeyError, TypeError) as exc:
            return "HAND_OVER_FAILED: " + str(exc)[:120]
