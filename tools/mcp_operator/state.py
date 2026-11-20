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
3. Projects (optional ``projects_add``, U8e): a new project is appended to the bridge
   policy (the file named by the bridge's ``BRIDGE_POLICY_FILE``, which lives in the same
   protected folder as the client list) and to the forwarder's ``FORWARDER_PROJECTS``.
   Additive only: an existing project with other settings is refused, never rewritten.
   The new policy is validated with the bridge's own loader before it replaces the old one.
4. Restart: the bridge reads its client list and policy at start; after a change the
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
OPTIONAL_KEYS = frozenset(("projects_add",))
PROJECT_KEYS = frozenset(("project", "repository", "workflow", "event", "max_asset_bytes"))
BRIDGE = "mcp-release-bridge"
FORWARDER = "mcp-bridge-forwarder"
_APPLY_ID = re.compile(r"[a-z0-9][a-z0-9-]{7,63}\Z")
_HEX = re.compile(r"[0-9a-f]{64}\Z")
_PROJECT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_IMAGE = re.compile(r"ghcr\.io/fab242/[a-z0-9][a-z0-9-]{0,63}@sha256:[0-9a-f]{64}\Z")
_SELF_IMAGE = re.compile(r"ghcr\.io/fab242/mcp-release-bridge@sha256:[0-9a-f]{64}\Z")
_REPO = re.compile(r"fab242/[A-Za-z0-9][A-Za-z0-9._-]{0,99}\Z")
_WORKFLOW = re.compile(r"\.github/workflows/[A-Za-z0-9_-]{1,64}\.ya?ml\Z")
_FILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}\Z")


class StateError(ValueError):
    pass


def validate_state(doc) -> dict:
    if type(doc) is not dict or not STATE_KEYS <= set(doc) or set(doc) - STATE_KEYS - OPTIONAL_KEYS:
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
    projects = doc.get("projects_add", [])
    if type(projects) is not list or len(projects) > 10:
        raise StateError("projects_add")
    names = set()
    for entry in projects:
        if (type(entry) is not dict or set(entry) != PROJECT_KEYS
                or type(entry["project"]) is not str or not _PROJECT.fullmatch(entry["project"])
                or entry["project"] in names
                or type(entry["repository"]) is not str or not _REPO.fullmatch(entry["repository"])
                or type(entry["workflow"]) is not str or not _WORKFLOW.fullmatch(entry["workflow"])
                or entry["event"] not in ("push", "release", "workflow_dispatch")
                or type(entry["max_asset_bytes"]) is not int
                or not 1 <= entry["max_asset_bytes"] <= 64 * 1024 * 1024):
            raise StateError("projects_add entry")
        names.add(entry["project"])
    return doc


def _env(info: dict) -> dict:
    result = {}
    for item in info["Config"].get("Env") or []:
        key, _sep, value = item.partition("=")
        result[key] = value
    return result


def policy_block(entry: dict, apply_id: str) -> str:
    """TOML table for one project; all values are validated identifiers (no quoting issues)."""
    return ("\n# U8e: added by mcp-operator, apply_id %s\n[projects.%s]\nrepository = \"%s\"\n"
            "workflow = \"%s\"\nevent = \"%s\"\nmax_asset_bytes = %d\n") % (
        apply_id, entry["project"], entry["repository"], entry["workflow"], entry["event"],
        entry["max_asset_bytes"])


def add_projects(before: bytes, entries: list, apply_id: str) -> bytes:
    """Additive policy change; an existing project must already have exactly these settings."""
    import tomllib
    try:
        current = tomllib.loads(before.decode("utf-8")).get("projects", {})
    except (UnicodeError, tomllib.TOMLDecodeError) as exc:
        raise StateError("policy unreadable") from exc
    text = before.decode("utf-8")
    for entry in entries:
        wanted = {key: entry[key] for key in PROJECT_KEYS - {"project"}}
        existing = current.get(entry["project"])
        if existing is None:
            if not text.endswith("\n"):
                text += "\n"
            text += policy_block(entry, apply_id)
        elif existing != wanted:
            raise StateError("project exists with other settings: " + entry["project"])
    return text.encode("utf-8")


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
    """Atomic rewrite keeping owner and mode; backup before change (also used for the policy)."""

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

    def backup(self, apply_id: str, data: bytes, kind: str = "clients", suffix: str = ".json"):
        self.backup_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        target = self.backup_dir / ("%s-%s%s" % (kind, apply_id, suffix))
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
                elif step[0] == "policy":
                    step[1].write(step[2])
            except (DockerError, OSError, StateError):
                pass  # best effort; status reports the failure
        for _order, ident in sorted(starts):
            try:
                self.docker.start(ident)
            except (DockerError, OSError):
                pass

    def _sibling(self, container_path) -> ClientsFile:
        """A file the bridge reads, located in the protected folder that also holds clients.json."""
        name = os.path.basename(container_path or "")
        if not _FILE_NAME.fullmatch(name):
            raise StateError("bridge file name")
        return ClientsFile(self.clients.path.parent / name, self.clients.backup_dir)

    def _add_projects(self, doc, undo, changed) -> bool:
        bridge = self.docker.inspect(BRIDGE)
        if bridge is None:
            raise StateError("container missing: " + BRIDGE)
        env = _env(bridge)
        policy = self._sibling(env.get("BRIDGE_POLICY_FILE"))
        before = policy.read()
        after = add_projects(before, doc["projects_add"], doc["apply_id"])
        policy_changed = after != before
        if policy_changed:
            self._validate_policy(policy, after, self._sibling(env.get("BRIDGE_GITHUB_APP_PRIVATE_KEY_FILE")))
            policy.backup(doc["apply_id"], before, "policy", ".toml")
            policy.write(after)
            undo.append(("policy", policy, before))
            changed.append("policy")
        forwarder = self.docker.inspect(FORWARDER)
        if forwarder is not None:
            listed = [p for p in _env(forwarder).get("FORWARDER_PROJECTS", "").split(",") if p]
            missing = [e["project"] for e in doc["projects_add"] if e["project"] not in listed]
            if missing:
                value = "FORWARDER_PROJECTS=" + ",".join(listed + missing)

                def adjust(config, _old):
                    config["Env"] = [item for item in config.get("Env") or []
                                     if not item.startswith("FORWARDER_PROJECTS=")] + [value]
                self._replace(FORWARDER, forwarder["Config"]["Image"], undo,
                              forwarder["HostConfig"].get("NetworkMode"), adjust)
                changed.append(FORWARDER)
        return policy_changed

    def _validate_policy(self, policy: ClientsFile, data: bytes, key: ClientsFile) -> None:
        """Run the bridge's own loader on the candidate text before it replaces the policy."""
        from bridge.settings import ConfigurationError, load_settings
        temporary = policy.path.with_name("." + policy.path.name + ".check")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        try:
            load_settings(temporary, environ={"BRIDGE_GITHUB_APP_PRIVATE_KEY_FILE": str(key.path),
                                              "BRIDGE_CLIENTS_FILE": str(self.clients.path)})
        except (ConfigurationError, ValueError, OSError) as exc:
            raise StateError("new policy rejected by the bridge loader") from exc
        finally:
            temporary.unlink(missing_ok=True)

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
            if doc.get("projects_add"):
                if self._add_projects(doc, undo, changed):
                    clients_changed = True  # the bridge must re-read its policy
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
            if any(step[0] in ("clients", "policy") for step in undo):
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
