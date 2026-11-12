"""Swap one Unraid container to one owner-pinned, digest-referenced image, with rollback.

Security model
* The owner's pin (project, version, source commit, image digest) is the approval. It is typed
  on the owner's own terminal when this one-shot container is started; it is never taken from
  the network. The bridge's signature-verified candidate must agree with it in every field.
* Targets are a fixed table in this file: exactly one container name and one GHCR repository
  per project. Only digest references of that repository are ever pulled or created.
* The new container is created under a temporary name from the old container's own
  configuration (only the image changes) and compared with it *before* anything is stopped.
* The old container is never deleted by an install: it is stopped, renamed and kept for rollback.
  Any failure after the stop puts it back automatically.
* Paths: data is read-only here; the only writes are the state folder and the one template file.
* Output is fixed reason codes. Environment values and tokens are never read into output.

Standard library only. The Docker socket is root-equivalent; see dockerapi.py.
"""
from __future__ import annotations

import contextlib
import copy
import fcntl
import hashlib
import json
import os
import re
import stat
import tarfile
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass

from .errors import ExecutorError

HEALTH_TIMEOUT = 300
HEALTH_POLL = 5
STOP_GRACE = 30
MAX_BACKUP_BYTES = 1024 * 1024 * 1024
MAX_BACKUP_FILES = 200_000
MAX_TEMPLATE_BYTES = 256 * 1024
KEEP_BACKUPS = 3

_VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\Z")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
_COMMIT = re.compile(r"[0-9a-f]{40}\Z")
_UNRAID_VERSION = re.compile(r'version="?([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})')
_SAFE_REF = re.compile(r"[a-z0-9./:@_-]{1,200}\Z")
_STAMP = r"[0-9]{8}T[0-9]{6}Z"
_REPOSITORY_TAG = re.compile(r"<Repository>([^<]*)</Repository>")


@dataclass(frozen=True)
class Target:
    project_id: str
    repository: str
    kind: str
    image: str          # GHCR repository without tag or digest
    container: str      # live container name
    template: str       # file name below the template folder (informational; path is mounted)

    @property
    def previous(self) -> str:
        return self.container + "-prev"

    @property
    def staged(self) -> str:
        return self.container + "-mcpnew"

    @property
    def replaced(self) -> str:
        return self.container + "-replaced"

    @property
    def names(self) -> frozenset:
        return frozenset((self.container, self.previous, self.staged, self.replaced))


# Fixed allowlist. Adding a project is a reviewed code change, never an option.
TARGETS = {
    "flex-lyrics-aligner": Target(
        "flex-lyrics-aligner", "fab242/flex-lyrics-aligner", "unraid_container",
        "ghcr.io/fab242/flex-lyrics-aligner", "flex-lyrics-aligner", "my-flex-lyrics-aligner.xml"),
}


@dataclass(frozen=True)
class Pin:
    project_id: str
    version: str
    source_commit: str
    digest: str

    def __post_init__(self):
        if (type(self.project_id) is not str or self.project_id not in TARGETS
                or type(self.version) is not str or not _VERSION.fullmatch(self.version)
                or type(self.source_commit) is not str or not _COMMIT.fullmatch(self.source_commit)
                or type(self.digest) is not str or not _DIGEST.fullmatch(self.digest)):
            raise ExecutorError("invalid_pin")

    @property
    def target(self) -> Target:
        return TARGETS[self.project_id]

    @property
    def reference(self) -> str:
        return "%s@%s" % (self.target.image, self.digest)


@dataclass
class Context:
    """Everything the executor touches, injected so tests need no Docker and no root."""
    docker: object
    state_root: str
    data_dir: str
    template_file: str
    unraid_version_file: str
    clock: object = time.time
    sleep: object = time.sleep
    monotonic: object = time.monotonic
    health_timeout: float = HEALTH_TIMEOUT
    health_poll: float = HEALTH_POLL


# ---- candidate -----------------------------------------------------------------

def parse_unraid_version(text) -> tuple:
    if type(text) is not str or len(text) > 256:
        raise ExecutorError("host_version_invalid")
    match = _UNRAID_VERSION.search(text)
    if match is None:
        raise ExecutorError("host_version_invalid")
    return tuple(int(x) for x in match.groups())


def read_unraid_version(path: str) -> tuple:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, encoding="utf-8") as handle:
            return parse_unraid_version(handle.read(256))
    except (OSError, ValueError):
        raise ExecutorError("host_version_invalid") from None


def check_candidate(candidate, pin: Pin, host_version: tuple) -> None:
    """The bridge's signed-release view must agree with the owner's pin in every field."""
    target = pin.target
    if type(candidate) is not dict or candidate.get("candidate_schema") != 1:
        raise ExecutorError("candidate_invalid")
    expected = {"project_id": pin.project_id, "source_repository": target.repository,
                "source_commit": pin.source_commit, "version": pin.version, "target": target.kind}
    if any(type(candidate.get(k)) is not str or candidate[k] != v for k, v in expected.items()):
        raise ExecutorError("candidate_pin_mismatch")
    if candidate.get("deployment_authorized") is not False:
        raise ExecutorError("candidate_invalid")
    artifact = candidate.get("artifact")
    if (type(artifact) is not dict or artifact.get("type") != "oci_image"
            or artifact.get("image") != target.image or artifact.get("digest") != pin.digest):
        raise ExecutorError("candidate_pin_mismatch")
    compat = candidate.get("compatibility")
    minimum = compat.get("min_unraid_version") if type(compat) is dict else None
    if type(minimum) is not str or not _VERSION.fullmatch(minimum):
        raise ExecutorError("candidate_invalid")
    if type(host_version) is not tuple or host_version < tuple(int(x) for x in minimum.split(".")):
        raise ExecutorError("host_incompatible")


# ---- clone of the owner's container configuration -----------------------------

_CLONE_CONFIG_KEYS = ("Tty", "OpenStdin", "StdinOnce", "StopSignal", "StopTimeout", "Domainname")
_IMAGE_BOUND_KEYS = ("Cmd", "Entrypoint", "User", "WorkingDir", "Healthcheck")


def _dict(value) -> dict:
    return value if type(value) is dict else {}


def _mounts(inspected: dict) -> set:
    return {(m.get("Source"), m.get("Destination"), bool(m.get("RW")))
            for m in inspected.get("Mounts") or [] if type(m) is dict}


def clone_body(old: dict, old_image: dict, new_ref: str) -> dict:
    """Create-body for the new container: the old container's own settings, only the image changed.

    Values that merely come from the old image (its Env, Cmd, labels, healthcheck, ...) are left
    out so that the new image supplies its own. Anything the owner set explicitly is kept.
    """
    cfg, host, image_cfg = _dict(old.get("Config")), _dict(old.get("HostConfig")), _dict(old_image.get("Config"))
    if not cfg or not host:
        raise ExecutorError("clone_source_invalid")
    if host.get("NetworkMode") not in ("bridge", "default"):
        raise ExecutorError("network_mode_unsupported")
    if any(type(m) is not dict or m.get("Type") != "bind" for m in old.get("Mounts") or []):
        raise ExecutorError("volume_unsupported")  # an anonymous volume would be lost
    body = {"Image": new_ref}
    image_env = set(image_cfg.get("Env") or [])
    env = [e for e in cfg.get("Env") or [] if e not in image_env]
    if env:
        body["Env"] = env
    labels = {k: v for k, v in _dict(cfg.get("Labels")).items()
              if _dict(image_cfg.get("Labels")).get(k) != v}
    if labels:
        body["Labels"] = labels
    for key in _IMAGE_BOUND_KEYS:
        if cfg.get(key) != image_cfg.get(key) and cfg.get(key) is not None:
            body[key] = copy.deepcopy(cfg[key])
    for key in _CLONE_CONFIG_KEYS:
        if cfg.get(key) is not None:
            body[key] = cfg[key]
    hostname = cfg.get("Hostname")
    if type(hostname) is str and hostname and not str(old.get("Id", "")).startswith(hostname):
        body["Hostname"] = hostname
    if cfg.get("ExposedPorts"):
        body["ExposedPorts"] = copy.deepcopy(cfg["ExposedPorts"])
    body["HostConfig"] = copy.deepcopy(host)
    return body


def verify_clone(old: dict, old_image: dict, new: dict, new_ref: str) -> None:
    """Fail closed unless the created container carries every setting of the old one."""
    old_cfg, new_cfg = _dict(old.get("Config")), _dict(new.get("Config"))
    old_host, new_host = _dict(old.get("HostConfig")), _dict(new.get("HostConfig"))
    image_cfg = _dict(old_image.get("Config"))
    if new_cfg.get("Image") != new_ref or not new_cfg or not new_host:
        raise ExecutorError("clone_mismatch")
    if any(new_host.get(k) != v for k, v in old_host.items()):
        raise ExecutorError("clone_mismatch")
    if _mounts(old) != _mounts(new):
        raise ExecutorError("clone_mismatch")
    image_env = set(image_cfg.get("Env") or [])
    if any(e not in set(new_cfg.get("Env") or []) for e in old_cfg.get("Env") or [] if e not in image_env):
        raise ExecutorError("clone_mismatch")
    new_labels = _dict(new_cfg.get("Labels"))
    for key, value in _dict(old_cfg.get("Labels")).items():
        if _dict(image_cfg.get("Labels")).get(key) != value and new_labels.get(key) != value:
            raise ExecutorError("clone_mismatch")
    for key in _IMAGE_BOUND_KEYS:
        if (old_cfg.get(key) != image_cfg.get(key) and old_cfg.get(key) is not None
                and new_cfg.get(key) != old_cfg.get(key)):
            raise ExecutorError("clone_mismatch")
    if not _dict(new_cfg.get("Healthcheck")).get("Test") or new_cfg["Healthcheck"]["Test"] == ["NONE"]:
        raise ExecutorError("healthcheck_missing")


# ---- small helpers --------------------------------------------------------------

def _stamp(ctx: Context) -> str:
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(ctx.clock()))


def _safe_ref(value) -> str:
    return value if type(value) is str and _SAFE_REF.fullmatch(value) else "unknown"


def _running(inspected) -> bool:
    return bool(inspected) and _dict(inspected.get("State")).get("Running") is True


def _has_digest(image, ref: str) -> bool:
    return type(image) is dict and ref in (image.get("RepoDigests") or [])


def _real_dir(path: str, *, create: bool = False, mode: int = 0o700) -> None:
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        if not create:
            raise ExecutorError("path_missing") from None
        os.mkdir(path, mode)
        info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode):
        raise ExecutorError("path_unsafe")


def _paths(ctx: Context, target: Target, *, create: bool) -> dict:
    if type(ctx.state_root) is not str or not os.path.isabs(ctx.state_root):
        raise ExecutorError("path_unsafe")
    _real_dir(ctx.state_root)
    for sub in ("state", "backup"):
        _real_dir(os.path.join(ctx.state_root, sub), create=create)
    backup = os.path.join(ctx.state_root, "backup", target.project_id)
    _real_dir(backup, create=create)
    return {"lock": os.path.join(ctx.state_root, "lock"), "backup": backup,
            "state_file": os.path.join(ctx.state_root, "state", target.project_id + ".json")}


@contextlib.contextmanager
def _locked(path: str):
    try:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    except OSError:
        raise ExecutorError("state_unwritable") from None
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ExecutorError("another_run_active") from None
        yield
    finally:
        os.close(fd)


def _sync_dir(path: str) -> None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _write_state(path: str, value: dict) -> None:
    temp = path + ".tmp"
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    except OSError:
        raise ExecutorError("state_unwritable") from None
    _sync_dir(os.path.dirname(path))


def _read_state(path: str) -> dict:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return {}
    except OSError:
        raise ExecutorError("state_invalid") from None
    try:
        with os.fdopen(fd, encoding="utf-8") as handle:
            value = json.loads(handle.read(65536))
    except (OSError, ValueError, RecursionError):
        raise ExecutorError("state_invalid") from None
    if type(value) is not dict:
        raise ExecutorError("state_invalid")
    return value


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ---- backups -----------------------------------------------------------------------

def backup_data(data_dir: str, dest_dir: str, stamp: str) -> dict:
    """tar of the data folder (symlinks stored as links, never followed) plus its SHA-256, verified."""
    if type(data_dir) is not str or not os.path.isabs(data_dir):
        raise ExecutorError("backup_failed")
    _real_dir(data_dir)
    total = count = 0
    for folder, dirs, names in os.walk(data_dir, followlinks=False):
        for name in list(dirs) + names:
            info = os.lstat(os.path.join(folder, name))
            if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)):
                raise ExecutorError("backup_unsafe")
            count += 1
            total += info.st_size if stat.S_ISREG(info.st_mode) else 0
        if count > MAX_BACKUP_FILES or total > MAX_BACKUP_BYTES:
            raise ExecutorError("backup_too_large")
    name = "data-%s.tar" % stamp
    final, temp = os.path.join(dest_dir, name), os.path.join(dest_dir, name + ".tmp")
    if os.path.lexists(final):
        raise ExecutorError("backup_exists")
    try:
        with tarfile.open(temp, "w") as archive:
            archive.add(data_dir, arcname="data", recursive=True)
        with tarfile.open(temp, "r") as archive:
            members = sum(1 for _ in archive)
        if members < 1:
            raise ExecutorError("backup_failed")
        digest = _sha256_file(temp)
        with open(temp, "rb") as handle:
            os.fsync(handle.fileno())
        os.replace(temp, final)
        with open(final + ".sha256", "w", encoding="utf-8") as handle:
            handle.write("%s  %s\n" % (digest, name))
            handle.flush()
            os.fsync(handle.fileno())
    except (OSError, tarfile.TarError, ExecutorError):
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise ExecutorError("backup_failed") from None
    return {"name": name, "sha256": digest, "entries": members}


def _read_template(path: str) -> bytes:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as handle:
            data = handle.read(MAX_TEMPLATE_BYTES + 1)
    except OSError:
        raise ExecutorError("template_unreadable") from None
    if not data or len(data) > MAX_TEMPLATE_BYTES:
        raise ExecutorError("template_invalid")
    return data


def _write_in_place(path: str, data: bytes) -> None:
    """The template is a single-file bind mount: it can be rewritten but never replaced."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_TRUNC | os.O_NOFOLLOW)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except OSError:
        raise ExecutorError("template_unwritable") from None


def set_template_repository(content: bytes, target: Target, new_value: str) -> bytes:
    """Replace the one <Repository> value; every other byte stays. The result must still parse."""
    try:
        text = content.decode("utf-8")
    except UnicodeError:
        raise ExecutorError("template_invalid") from None
    matches = _REPOSITORY_TAG.findall(text)
    if len(matches) != 1 or not matches[0].strip().startswith(target.image):
        raise ExecutorError("template_invalid")
    updated = _REPOSITORY_TAG.sub(lambda _m: "<Repository>%s</Repository>" % new_value, text, count=1)
    try:
        root = ET.fromstring(updated.encode("utf-8"))
    except ET.ParseError:
        raise ExecutorError("template_invalid") from None
    node = root.find("Repository")
    if root.tag != "Container" or node is None or node.text != new_value:
        raise ExecutorError("template_invalid")
    return updated.encode("utf-8")


def _prune(backup_dir: str, keep: str) -> None:
    patterns = (re.compile(r"data-" + _STAMP + r"\.tar\Z"), re.compile(r"data-" + _STAMP + r"\.tar\.sha256\Z"),
                re.compile(r"template-" + _STAMP + r"\.xml\Z"))
    try:
        names = os.listdir(backup_dir)
    except OSError:
        return
    for pattern in patterns:
        mine = sorted(n for n in names if pattern.fullmatch(n)
                      and stat.S_ISREG(os.lstat(os.path.join(backup_dir, n)).st_mode))
        for name in mine[:-KEEP_BACKUPS]:
            if keep and keep in name:
                continue
            with contextlib.suppress(OSError):
                os.unlink(os.path.join(backup_dir, name))


# ---- docker steps -----------------------------------------------------------------------

def _wait_healthy(ctx: Context, name: str) -> None:
    deadline = ctx.monotonic() + ctx.health_timeout
    while True:
        inspected = ctx.docker.inspect_container(name)
        if inspected is None:
            raise ExecutorError("container_missing")
        state = _dict(inspected.get("State"))
        if state.get("Running") is not True:
            raise ExecutorError("container_exited")
        status = _dict(state.get("Health")).get("Status")
        if status == "healthy":
            return
        if status == "unhealthy":
            raise ExecutorError("container_unhealthy")
        if ctx.monotonic() >= deadline:
            raise ExecutorError("health_timeout")
        ctx.sleep(ctx.health_poll)


def _remove_if_present(ctx: Context, name: str) -> None:
    inspected = ctx.docker.inspect_container(name)
    if inspected is None:
        return
    if _running(inspected):
        ctx.docker.stop_container(name, STOP_GRACE)
    ctx.docker.remove_container(name)


def _pull_and_verify(ctx: Context, pin: Pin) -> dict:
    ctx.docker.pull_digest(pin.digest)
    image = ctx.docker.inspect_image(pin.reference)
    if image is None or not _has_digest(image, pin.reference):
        raise ExecutorError("image_digest_mismatch")
    if image.get("Os") != "linux" or image.get("Architecture") != "amd64":
        raise ExecutorError("image_platform_invalid")
    return image


def _old_image(ctx: Context, old: dict) -> dict:
    image_id = old.get("Image")
    image = ctx.docker.inspect_image(image_id) if type(image_id) is str else None
    if image is None:
        raise ExecutorError("clone_source_invalid")
    return image


# ---- actions ----------------------------------------------------------------------------

def check(ctx: Context, pin: Pin) -> dict:
    """Read-only: compare the live container with the pinned image. Writes nothing."""
    target = pin.target
    try:
        state = _read_state(_paths(ctx, target, create=False)["state_file"])
    except ExecutorError as exc:
        if exc.code != "path_missing":
            raise
        state = {}
    old = ctx.docker.inspect_container(target.container)
    if old is None:
        raise ExecutorError("container_missing")
    config = _dict(old.get("Config"))
    identical = (config.get("Image") == pin.reference
                 or _has_digest(ctx.docker.inspect_image(old.get("Image")) if type(old.get("Image")) is str
                                else None, pin.reference))
    return {"result": "IDENTICAL" if identical else "DIFFERENT", "running": _running(old),
            "current_image": _safe_ref(config.get("Image")),
            "previous_container_present": ctx.docker.inspect_container(target.previous) is not None,
            "interrupted_run": bool(state.get("pending"))}


def install(ctx: Context, pin: Pin) -> dict:
    target = pin.target
    docker = ctx.docker
    paths = _paths(ctx, target, create=True)
    with _locked(paths["lock"]):
        state = _read_state(paths["state_file"])
        if state.get("pending"):
            raise ExecutorError("interrupted_install_run_rollback")
        old = docker.inspect_container(target.container)
        if old is None:
            raise ExecutorError("container_missing")
        if not _running(old):
            raise ExecutorError("container_not_running")
        old_image = _old_image(ctx, old)
        if (_dict(old.get("Config")).get("Image") == pin.reference
                or _has_digest(old_image, pin.reference)):
            return {"result": "ALREADY_INSTALLED", "backup": None}
        template_before = _read_template(ctx.template_file)
        template_after = set_template_repository(template_before, target, pin.reference)
        # -- no downtime yet: pull, create under a temporary name, compare --
        _pull_and_verify(ctx, pin)
        _remove_if_present(ctx, target.staged)
        body = clone_body(old, old_image, pin.reference)
        docker.create_container(target.staged, body)
        try:
            created = docker.inspect_container(target.staged)
            if created is None:
                raise ExecutorError("clone_mismatch")
            verify_clone(old, old_image, created, pin.reference)
        except ExecutorError:
            _remove_if_present(ctx, target.staged)
            raise
        # -- downtime starts --
        stamp = _stamp(ctx)
        pending = dict(state, pending={"started_at": stamp, "version": pin.version})
        _write_state(paths["state_file"], pending)
        stopped = False
        try:
            docker.stop_container(target.container, STOP_GRACE)
            stopped = True
            stopped_state = _dict((docker.inspect_container(target.container) or {}).get("State"))
            if stopped_state.get("Running") is not False:
                raise ExecutorError("container_stop_failed")
            data_backup = backup_data(ctx.data_dir, paths["backup"], stamp)
            template_backup = "template-%s.xml" % stamp
            with open(os.path.join(paths["backup"], template_backup), "xb") as handle:
                handle.write(template_before)
                handle.flush()
                os.fsync(handle.fileno())
        except ExecutorError:
            _restart_old(ctx, target, stopped)
            _write_state(paths["state_file"], state)
            _remove_if_present(ctx, target.staged)
            raise
        except OSError:
            _restart_old(ctx, target, stopped)
            _write_state(paths["state_file"], state)
            _remove_if_present(ctx, target.staged)
            raise ExecutorError("backup_failed") from None
        previous_removed = docker.inspect_container(target.previous) is not None
        try:
            if previous_removed:
                _remove_if_present(ctx, target.previous)
            docker.rename_container(target.container, target.previous)
            docker.rename_container(target.staged, target.container)
            docker.start_container(target.container)
            _wait_healthy(ctx, target.container)
        except ExecutorError as exc:
            _auto_rollback(ctx, target, exc.code)
            _write_state(paths["state_file"], dict(state, last_failed={
                "version": pin.version, "reason": exc.code, "at": stamp}))
            raise ExecutorError("install_failed_rolled_back") from None
        template_result = "UPDATED"
        try:
            _write_in_place(ctx.template_file, template_after)
        except ExecutorError:
            template_result = "FAILED"
        final = {"project_id": pin.project_id, "version": pin.version, "digest": pin.digest,
                 "source_commit": pin.source_commit, "installed_at": stamp,
                 "data_backup": data_backup["name"], "data_backup_sha256": data_backup["sha256"],
                 "template_backup": template_backup,
                 "template_written_sha256": (hashlib.sha256(template_after).hexdigest()
                                             if template_result == "UPDATED" else None)}
        _write_state(paths["state_file"], final)
        _prune(paths["backup"], stamp)
        return {"result": "INSTALLED", "backup": data_backup["name"],
                "backup_sha256": data_backup["sha256"], "backup_entries": data_backup["entries"],
                "template": template_result, "previous_container": target.previous,
                "older_previous_removed": previous_removed}


def _restart_old(ctx: Context, target: Target, stopped: bool) -> None:
    """The old container is still under its own name: start it again."""
    if stopped:
        ctx.docker.start_container(target.container)
        _wait_healthy(ctx, target.container)


def _auto_rollback(ctx: Context, target: Target, reason: str) -> None:
    """After a failure past the stop: remove the new container, put the old one back, wait healthy."""
    docker = ctx.docker
    try:
        if docker.inspect_container(target.previous) is not None:
            _remove_if_present(ctx, target.container)
            docker.rename_container(target.previous, target.container)
        _remove_if_present(ctx, target.staged)
        docker.start_container(target.container)
        _wait_healthy(ctx, target.container)
    except ExecutorError:
        raise ExecutorError("install_failed_rollback_failed") from None


def rollback(ctx: Context, project_id: str) -> dict:
    """Put the previous container back (or restart the original after an interrupted install)."""
    if type(project_id) is not str or project_id not in TARGETS:
        raise ExecutorError("invalid_pin")
    target = TARGETS[project_id]
    docker = ctx.docker
    try:
        paths = _paths(ctx, target, create=False)
    except ExecutorError as exc:
        raise ExecutorError("no_backup" if exc.code == "path_missing" else exc.code) from None
    with _locked(paths["lock"]):
        state = _read_state(paths["state_file"])
        previous = docker.inspect_container(target.previous)
        current = docker.inspect_container(target.container)
        if previous is None:
            if state.get("pending") and current is not None:
                # Died before the renames: the original still carries its own name, stopped.
                _remove_if_present(ctx, target.staged)
                docker.start_container(target.container)
                _wait_healthy(ctx, target.container)
                _write_state(paths["state_file"], {k: v for k, v in state.items() if k != "pending"})
                return {"result": "ROLLED_BACK", "restored": "original", "template": "UNCHANGED"}
            raise ExecutorError("no_backup")
        _remove_if_present(ctx, target.replaced)
        if current is not None:
            if _running(current):
                docker.stop_container(target.container, STOP_GRACE)
            docker.rename_container(target.container, target.replaced)
        docker.rename_container(target.previous, target.container)
        docker.start_container(target.container)
        try:
            _wait_healthy(ctx, target.container)
        except ExecutorError:
            raise ExecutorError("rollback_unhealthy") from None
        _remove_if_present(ctx, target.replaced)
        _remove_if_present(ctx, target.staged)
        template_result = _restore_template(ctx, state, paths)
        stamp = _stamp(ctx)
        _write_state(paths["state_file"], {"project_id": project_id, "rolled_back_at": stamp,
                                           "restored": target.previous})
        return {"result": "ROLLED_BACK", "restored": target.previous, "template": template_result}


def _restore_template(ctx: Context, state: dict, paths: dict) -> str:
    name, written = state.get("template_backup"), state.get("template_written_sha256")
    if (type(name) is not str or not re.fullmatch(r"template-" + _STAMP + r"\.xml", name)
            or type(written) is not str):
        return "UNCHANGED"
    try:
        current = _read_template(ctx.template_file)
        if hashlib.sha256(current).hexdigest() != written:
            return "CHANGED_EXTERNALLY"
        with open(os.path.join(paths["backup"], name), "rb") as handle:
            original = handle.read(MAX_TEMPLATE_BYTES + 1)
        if not original or len(original) > MAX_TEMPLATE_BYTES:
            return "FAILED"
        _write_in_place(ctx.template_file, original)
    except (ExecutorError, OSError):
        return "FAILED"
    return "RESTORED"
