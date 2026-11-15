"""Compose-managed targets: swap the one digest `image:` line, let Compose recreate, roll back.

Why a separate flow: for a Compose service the Compose file is the source of truth (project
network, compose labels and config hash, relative bind paths, secret files). Cloning the
container through the API like the plain-container flow would put Compose out of step. Here
the executor edits exactly one line and lets the pinned Compose binary do the recreate.

Security model (in addition to core.py)
* Everything is fixed per target in core.TARGETS: Compose folder, allowed file names, service,
  database container and database. The folder is mounted at the identical path, so Compose
  resolves relative paths exactly like the host does.
* The file must contain exactly one `image:` line, a digest reference of the target repository
  that equals the running image, and no `build:`. Anything else stops before any change.
* Docker exec runs only fixed (container, argv) pairs from exec_table(); outputs are capped and
  never printed. Only status, version, storage and the schema number are read from them.
* No registry access: the owner pulls the pinned digest beforehand (private package).
* Database rollback is never automatic. If the schema rose, the image is not rolled back.

Standard library only.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import stat
import subprocess
import tarfile

from . import core
from .errors import ExecutorError

MAX_COMPOSE_BYTES = 64 * 1024
MAX_DUMP_BYTES = 1024 * 1024 * 1024
MAX_HEALTH_BYTES = 64 * 1024
COMPOSE_TIMEOUT = 900
_IMAGE_LINE = re.compile(r"^([ \t]*)image:[ \t]*([\"']?)([^\"'\s#]+)\2[ \t]*$")
_ANY_IMAGE = re.compile(r"^[ \t]*image:")
_BUILD = re.compile(r"^[ \t]*build:")
_SCHEMA = re.compile(r"[0-9]{1,6}\Z")
_FILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z")
_PATTERNS = (r"db-%s\.dump", r"db-%s\.dump\.sha256", r"files-%s\.tar", r"files-%s\.tar\.sha256",
             r"compose-%s\.yml")


def exec_table(target) -> dict:
    """The only commands the executor may run inside containers. Values never leave the process."""
    db = target.db_name
    return {
        target.container: {
            "health": ("wget", "-qO-", "http://127.0.0.1:%d/api/health" % target.health_port),
        },
        target.db_container: {
            "dump": ("sh", "-c", 'exec pg_dump -U "$POSTGRES_USER" -Fc %s' % db),
            "schema": ("sh", "-c", 'exec psql -U "$POSTGRES_USER" -d %s -tAc '
                       '"SELECT schema_version FROM haushaltsplan_state WHERE id = 1"' % db),
        },
    }


def subprocess_runner(compose_bin: str, socket_path: str):
    """Real Compose: fixed binary, clean environment, no shell, output discarded."""
    if (type(compose_bin) is not str or not os.path.isabs(compose_bin)
            or type(socket_path) is not str or not os.path.isabs(socket_path)):
        raise ExecutorError("compose_config_invalid")
    env = {"DOCKER_HOST": "unix://" + socket_path, "PATH": "/usr/bin:/bin", "HOME": "/tmp"}

    def run(args) -> int:
        try:
            done = subprocess.run([compose_bin] + list(args), env=env, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  timeout=COMPOSE_TIMEOUT, check=False)
        except subprocess.TimeoutExpired:
            raise ExecutorError("compose_timeout") from None
        except OSError:
            raise ExecutorError("compose_unavailable") from None
        return done.returncode
    return run


# ---- the Compose file ---------------------------------------------------------------

def _main_file(target) -> str:
    return os.path.join(target.compose_dir, target.compose_files[0])


def read_file(path: str) -> bytes:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise ExecutorError("compose_unexpected")
            data = handle.read(MAX_COMPOSE_BYTES + 1)
    except OSError:
        raise ExecutorError("compose_unreadable") from None
    if not data or len(data) > MAX_COMPOSE_BYTES:
        raise ExecutorError("compose_unexpected")
    return data


def image_reference(content: bytes, target) -> str:
    """The one `image:` value, which must be a digest reference of the target repository."""
    try:
        lines = content.decode("utf-8").split("\n")
    except UnicodeError:
        raise ExecutorError("compose_unexpected") from None
    if any(_BUILD.match(line) for line in lines):
        raise ExecutorError("compose_unexpected")
    found = [line for line in lines if _ANY_IMAGE.match(line)]
    if len(found) != 1:
        raise ExecutorError("compose_unexpected")
    match = _IMAGE_LINE.match(found[0])
    prefix = target.image + "@"
    if (match is None or not match.group(3).startswith(prefix)
            or not core._DIGEST.fullmatch(match.group(3)[len(prefix):])):
        raise ExecutorError("compose_unexpected")
    return match.group(3)


def swap_image(content: bytes, target, new_ref: str) -> bytes:
    """Replace only the value on the one `image:` line; every other byte stays."""
    old_ref = image_reference(content, target)
    lines = content.decode("utf-8").split("\n")
    out = []
    for line in lines:
        if _ANY_IMAGE.match(line):
            match = _IMAGE_LINE.match(line)
            line = "%simage: %s%s%s" % (match.group(1), match.group(2), new_ref, match.group(2))
        out.append(line)
    updated = "\n".join(out).encode("utf-8")
    if image_reference(updated, target) != new_ref or len(updated) - len(content) != len(new_ref) - len(old_ref):
        raise ExecutorError("compose_unexpected")
    return updated


def _write_atomic(path: str, data: bytes) -> None:
    """Replace the Compose file in its own folder, keeping owner and mode; then read it back."""
    folder = os.path.dirname(path)
    temp = os.path.join(folder, ".%s.mcp-tmp" % os.path.basename(path))
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode):
            raise ExecutorError("compose_unexpected")
        with contextlib.suppress(FileNotFoundError):
            os.unlink(temp)
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fchmod(handle.fileno(), stat.S_IMODE(info.st_mode))
            with contextlib.suppress(OSError):
                os.fchown(handle.fileno(), info.st_uid, info.st_gid)
            os.fsync(handle.fileno())
        os.replace(temp, path)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise ExecutorError("compose_unwritable") from None
    core._sync_dir(folder)
    if read_file(path) != data:
        raise ExecutorError("compose_unwritable")


def compose_files(container: dict, target) -> list:
    """The files Compose last used for this service, from its own labels, within the allowlist."""
    labels = core._dict(core._dict(container.get("Config")).get("Labels"))
    if (labels.get("com.docker.compose.project") != target.project_id
            or labels.get("com.docker.compose.service") != target.service
            or labels.get("com.docker.compose.project.working_dir") != target.compose_dir):
        raise ExecutorError("compose_labels_unexpected")
    raw = labels.get("com.docker.compose.project.config_files")
    if type(raw) is not str or not raw:
        raise ExecutorError("compose_labels_unexpected")
    files = raw.split(",")
    allowed = {os.path.join(target.compose_dir, name) for name in target.compose_files}
    if (len(files) != len(set(files)) or any(f not in allowed for f in files)
            or files[0] != _main_file(target)):
        raise ExecutorError("compose_labels_unexpected")
    for name in files[1:]:
        read_file(name)  # must exist as a regular file
    return files


def _base_args(target, files) -> list:
    args = ["-p", target.project_id, "--project-directory", target.compose_dir]
    for name in files:
        args += ["-f", name]
    return args


def _up(ctx, target, files) -> None:
    if ctx.compose(_base_args(target, files) + ["up", "-d", "--no-build", "--pull", "never",
                                                "--no-deps", target.service]) != 0:
        raise ExecutorError("compose_up_failed")


# ---- reading the service ------------------------------------------------------------

def read_health(ctx, target) -> dict:
    raw = ctx.docker.exec_output(target.container, "health", MAX_HEALTH_BYTES)
    try:
        value = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeError, RecursionError):
        raise ExecutorError("health_invalid") from None
    if type(value) is not dict:
        raise ExecutorError("health_invalid")
    version = value.get("version")
    return {"status": value.get("status") if value.get("status") in ("ok", "degraded", "error") else "invalid",
            "version": version if type(version) is str and core._VERSION.fullmatch(version) else None,
            "storage": value.get("storage") if value.get("storage") in ("postgresql", "sqlite", "json") else None}


def read_schema(ctx, target) -> int:
    raw = ctx.docker.exec_output(target.db_container, "schema", 64)
    text = raw.decode("ascii", "replace").strip()
    if not _SCHEMA.fullmatch(text):
        raise ExecutorError("schema_unreadable")
    return int(text)


def _running_reference_ok(ctx, target, ref: str) -> bool:
    current = ctx.docker.inspect_container(target.container)
    image_id = current.get("Image") if current else None
    return type(image_id) is str and core._has_digest(ctx.docker.inspect_image(image_id), ref)


def _wait_ready(ctx, target, *, ref: str, version, schema_floor) -> dict:
    """Docker health, the pinned image, then the service's own view: ok, version, storage, schema."""
    core._wait_healthy(ctx, target.container)
    if not _running_reference_ok(ctx, target, ref):
        raise ExecutorError("running_image_mismatch")
    deadline = ctx.monotonic() + ctx.health_timeout
    while True:
        try:
            health = read_health(ctx, target)
        except ExecutorError:
            health = {"status": "invalid"}
        if health["status"] == "ok":
            break
        if ctx.monotonic() >= deadline:
            raise ExecutorError("health_not_ok")
        ctx.sleep(ctx.health_poll)
    if version is not None and health["version"] != version:
        raise ExecutorError("version_mismatch")
    if health["storage"] != "postgresql":
        raise ExecutorError("storage_unexpected")
    schema = read_schema(ctx, target)
    if schema_floor is not None and schema < schema_floor:
        raise ExecutorError("schema_decreased")
    return {"version": health["version"], "schema": schema}


# ---- backups ------------------------------------------------------------------------

def _sidecar(path: str, digest: str) -> None:
    with os.fdopen(os.open(path + ".sha256", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600),
                   "w", encoding="utf-8") as handle:
        handle.write("%s  %s\n" % (digest, os.path.basename(path)))
        handle.flush()
        os.fsync(handle.fileno())


def backup_database(ctx, target, dest_dir: str, stamp: str) -> dict:
    """pg_dump (custom format) of the one database, streamed to a 0600 file and checked."""
    name = "db-%s.dump" % stamp
    final, temp = os.path.join(dest_dir, name), os.path.join(dest_dir, name + ".tmp")
    if os.path.lexists(final):
        raise ExecutorError("backup_exists")
    try:
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as handle:
            size = ctx.docker.exec_to_file(target.db_container, "dump", handle, MAX_DUMP_BYTES)
            handle.flush()
            os.fsync(handle.fileno())
        with open(temp, "rb") as handle:
            magic = handle.read(5)
        if size < 1024 or magic != b"PGDMP":
            raise ExecutorError("db_backup_invalid")
        digest = core._sha256_file(temp)
        os.replace(temp, final)
        _sidecar(final, digest)
    except ExecutorError as exc:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise ExecutorError(exc.code if exc.code.startswith(("db_", "exec_", "docker_")) else "db_backup_failed") from None
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise ExecutorError("db_backup_failed") from None
    return {"name": name, "sha256": digest, "bytes": size}


def backup_folders(target, dest_dir: str, stamp: str) -> dict:
    """tar of the service's folders (links stored, never followed; no special files), verified."""
    total = count = 0
    for sub in target.backup_dirs:
        root = os.path.join(target.compose_dir, sub)
        core._real_dir(root)
        for folder, dirs, names in os.walk(root, followlinks=False):
            for item in list(dirs) + names:
                info = os.lstat(os.path.join(folder, item))
                if not (stat.S_ISREG(info.st_mode) or stat.S_ISDIR(info.st_mode) or stat.S_ISLNK(info.st_mode)):
                    raise ExecutorError("backup_unsafe")
                count += 1
                total += info.st_size if stat.S_ISREG(info.st_mode) else 0
            if count > core.MAX_BACKUP_FILES or total > core.MAX_BACKUP_BYTES:
                raise ExecutorError("backup_too_large")
    name = "files-%s.tar" % stamp
    final, temp = os.path.join(dest_dir, name), os.path.join(dest_dir, name + ".tmp")
    if os.path.lexists(final):
        raise ExecutorError("backup_exists")
    try:
        with tarfile.open(temp, "w") as archive:
            for sub in target.backup_dirs:
                archive.add(os.path.join(target.compose_dir, sub), arcname=sub, recursive=True)
        os.chmod(temp, 0o600)
        with tarfile.open(temp, "r") as archive:
            members = sum(1 for _ in archive)
        if members < len(target.backup_dirs):
            raise ExecutorError("backup_failed")
        digest = core._sha256_file(temp)
        os.replace(temp, final)
        _sidecar(final, digest)
    except (OSError, tarfile.TarError, ExecutorError):
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise ExecutorError("backup_failed") from None
    return {"name": name, "sha256": digest, "entries": members}


def _save_copy(dest_dir: str, name: str, data: bytes) -> None:
    try:
        with open(os.path.join(dest_dir, name), "xb") as handle:
            os.fchmod(handle.fileno(), 0o600)
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except OSError:
        raise ExecutorError("backup_failed") from None


def _prune(backup_dir: str) -> None:
    try:
        names = os.listdir(backup_dir)
    except OSError:
        return
    for pattern in _PATTERNS:
        regex = re.compile(pattern % core._STAMP + r"\Z")
        mine = sorted(n for n in names if regex.fullmatch(n) and core._is_regular(os.path.join(backup_dir, n)))
        for name in mine[:-core.KEEP_BACKUPS]:
            with contextlib.suppress(OSError):
                os.unlink(os.path.join(backup_dir, name))


def _probe(ctx, target, files, paths, stamp: str, content: bytes) -> None:
    """`compose config -q` with the changed file in place of the main file, before any downtime."""
    probe = os.path.join(paths["backup"], "probe-%s.yml" % stamp)
    try:
        _save_copy(paths["backup"], os.path.basename(probe), content)
        if ctx.compose(_base_args(target, [probe] + files[1:]) + ["config", "-q"]) != 0:
            raise ExecutorError("compose_config_invalid")
    finally:
        with contextlib.suppress(OSError):
            os.unlink(probe)


# ---- actions ------------------------------------------------------------------------

def _preflight(ctx, target):
    docker = ctx.docker
    old = docker.inspect_container(target.container)
    if old is None:
        raise ExecutorError("container_missing")
    if not core._running(old):
        raise ExecutorError("container_not_running")
    if core._dict(core._dict(old.get("State")).get("Health")).get("Status") != "healthy":
        raise ExecutorError("container_not_healthy")
    files = compose_files(old, target)
    content = read_file(files[0])
    current_ref = image_reference(content, target)
    if (core._dict(old.get("Config")).get("Image") != current_ref
            or not core._has_digest(docker.inspect_image(old.get("Image")) if type(old.get("Image")) is str
                                    else None, current_ref)):
        raise ExecutorError("compose_drift")  # the file no longer describes what runs
    return old, files, content, current_ref


def check(ctx, pin) -> dict:
    """Read-only: compare, and exercise the read paths (health exec, schema query). Writes nothing."""
    target = pin.target
    try:
        state = core._read_state(core._paths(ctx, target, create=False)["state_file"])
    except ExecutorError as exc:
        if exc.code != "path_missing":
            raise
        state = {}
    old, files, _content, current_ref = _preflight(ctx, target)
    health = read_health(ctx, target)
    image = ctx.docker.inspect_image(pin.reference)
    return {"result": "IDENTICAL" if current_ref == pin.reference else "DIFFERENT",
            "running": True, "current_image": core._safe_ref(current_ref),
            "current_version": health["version"], "health": health["status"],
            "schema": read_schema(ctx, target), "compose_files": len(files),
            "image_local": core._has_digest(image, pin.reference),
            "interrupted_run": bool(state.get("pending"))}


def install(ctx, pin) -> dict:
    target = pin.target
    docker = ctx.docker
    paths = core._paths(ctx, target, create=True)
    main = _main_file(target)
    with core._locked(paths["lock"]):
        state = core._read_state(paths["state_file"])
        if state.get("pending"):
            raise ExecutorError("interrupted_install_run_rollback")
        old, files, content, current_ref = _preflight(ctx, target)
        if current_ref == pin.reference:
            return {"result": "ALREADY_INSTALLED", "backup": None}
        image = docker.inspect_image(pin.reference)
        if not core._has_digest(image, pin.reference):
            raise ExecutorError("image_not_local")  # private package: the owner pulls first
        if image.get("Os") != "linux" or image.get("Architecture") != "amd64":
            raise ExecutorError("image_platform_invalid")
        updated = swap_image(content, target, pin.reference)
        before = read_health(ctx, target)
        if before["status"] != "ok" or before["storage"] != "postgresql":
            raise ExecutorError("container_not_healthy")
        schema_before = read_schema(ctx, target)
        # -- no downtime yet: backups and a dry run of the changed file --
        stamp = core._stamp(ctx)
        db = backup_database(ctx, target, paths["backup"], stamp)
        folders = backup_folders(target, paths["backup"], stamp)
        compose_backup = "compose-%s.yml" % stamp
        _save_copy(paths["backup"], compose_backup, content)
        _probe(ctx, target, files, paths, stamp, updated)
        if read_file(main) != content:
            raise ExecutorError("compose_changed_externally")
        record = {"started_at": stamp, "version": pin.version, "compose_backup": compose_backup,
                  "compose_backup_sha256": hashlib.sha256(content).hexdigest(),
                  "compose_written_sha256": hashlib.sha256(updated).hexdigest(),
                  "previous_reference": current_ref, "previous_version": before["version"],
                  "schema_before": schema_before}
        # -- downtime starts --
        core._write_state(paths["state_file"], dict(state, pending=record))
        try:
            _write_atomic(main, updated)
            _up(ctx, target, files)
            after = _wait_ready(ctx, target, ref=pin.reference, version=pin.version, schema_floor=schema_before)
        except ExecutorError as exc:
            return _after_failure(ctx, target, files, paths, state, record, content, updated, exc.code)
        final = {"project_id": pin.project_id, "version": pin.version, "digest": pin.digest,
                 "source_commit": pin.source_commit, "installed_at": stamp,
                 "previous_reference": current_ref, "previous_version": before["version"],
                 "schema_before": schema_before, "schema_after": after["schema"],
                 "compose_backup": compose_backup, "compose_backup_sha256": record["compose_backup_sha256"],
                 "compose_written_sha256": record["compose_written_sha256"],
                 "db_backup": db["name"], "db_backup_sha256": db["sha256"],
                 "files_backup": folders["name"], "files_backup_sha256": folders["sha256"]}
        try:
            core._write_state(paths["state_file"], final)
        except ExecutorError:
            raise ExecutorError("installed_state_unwritable") from None
        _prune(paths["backup"])
        return {"result": "INSTALLED", "backup": db["name"], "backup_sha256": db["sha256"],
                "backup_bytes": db["bytes"], "files_backup": folders["name"],
                "files_backup_sha256": folders["sha256"], "files_backup_entries": folders["entries"],
                "schema_before": schema_before, "schema_after": after["schema"],
                "previous_version": before["version"], "template": "NOT_USED"}


def _after_failure(ctx, target, files, paths, state, record, content, updated, reason):
    """Schema unchanged: put the old file back and recreate. Schema rose: stop, the owner decides."""
    main = _main_file(target)
    try:
        schema_now = read_schema(ctx, target)
    except ExecutorError:
        schema_now = None
    if schema_now is None or schema_now > record["schema_before"]:
        # the old image may not fit the database any more (or we cannot tell): no automatic way back
        core._write_state(paths["state_file"], dict(state, pending=record, last_failed={
            "version": record["version"], "reason": reason, "at": record["started_at"],
            "schema_now": schema_now}))
        raise ExecutorError("install_failed_schema_migrated" if schema_now is not None
                            else "install_failed_schema_unknown")
    try:
        current = read_file(main)
        if current == updated:
            _write_atomic(main, content)
        elif current != content:
            raise ExecutorError("compose_changed_externally")
        _up(ctx, target, files)
        _wait_ready(ctx, target, ref=record["previous_reference"], version=record["previous_version"],
                    schema_floor=None)
    except ExecutorError:
        raise ExecutorError("install_failed_rollback_failed") from None
    core._write_state(paths["state_file"], dict(state, last_failed={
        "version": record["version"], "reason": reason, "at": record["started_at"]}))
    raise ExecutorError("install_failed_rolled_back")


def rollback(ctx, target) -> dict:
    """Back to the Compose file before the last install, only if nobody changed it and the schema allows."""
    try:
        paths = core._paths(ctx, target, create=False)
    except ExecutorError as exc:
        raise ExecutorError("no_backup" if exc.code == "path_missing" else exc.code) from None
    main = _main_file(target)
    with core._locked(paths["lock"]):
        state = core._read_state(paths["state_file"])
        record = state.get("pending") if type(state.get("pending")) is dict else state
        name = record.get("compose_backup")
        if (type(name) is not str or not re.fullmatch(r"compose-%s\.yml" % core._STAMP, name)
                or type(record.get("previous_reference")) is not str
                or type(record.get("schema_before")) is not int):
            raise ExecutorError("no_backup")
        try:
            with open(os.path.join(paths["backup"], name), "rb") as handle:
                original = handle.read(MAX_COMPOSE_BYTES + 1)
        except OSError:
            raise ExecutorError("no_backup") from None
        if hashlib.sha256(original).hexdigest() != record.get("compose_backup_sha256"):
            raise ExecutorError("backup_invalid")
        if image_reference(original, target) != record["previous_reference"]:
            raise ExecutorError("backup_invalid")
        current = read_file(main)
        digest = hashlib.sha256(current).hexdigest()
        if digest not in (record.get("compose_written_sha256"), record.get("compose_backup_sha256")):
            raise ExecutorError("compose_changed_externally")
        if not core._has_digest(ctx.docker.inspect_image(record["previous_reference"]),
                                record["previous_reference"]):
            raise ExecutorError("image_not_local")
        if read_schema(ctx, target) > record["schema_before"]:
            raise ExecutorError("rollback_requires_db_restore")  # restore the dump first, by hand
        old = ctx.docker.inspect_container(target.container)
        files = compose_files(old, target) if old is not None else list(
            os.path.join(target.compose_dir, n) for n in target.compose_files[:1])
        if current != original:
            _write_atomic(main, original)
        _up(ctx, target, files)
        try:
            ready = _wait_ready(ctx, target, ref=record["previous_reference"],
                                version=record.get("previous_version"), schema_floor=None)
        except ExecutorError as exc:
            raise ExecutorError("rollback_unhealthy" if exc.code != "compose_up_failed" else exc.code) from None
        stamp = core._stamp(ctx)
        core._write_state(paths["state_file"], {
            "project_id": target.project_id, "rolled_back_at": stamp,
            "restored_reference": record["previous_reference"], "restored_version": ready["version"]})
        return {"result": "ROLLED_BACK", "restored": "previous", "restored_version": ready["version"],
                "schema": ready["schema"], "template": "NOT_USED"}
