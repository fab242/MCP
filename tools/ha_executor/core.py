"""Verify one pinned release archive and swap it into a fixed integration folder.

Security model
* The owner's pin (project, version, source commit, SHA-256) is the approval.
  It is typed into the app options in the Home Assistant UI, never taken from
  the network. The archive bytes must hash to exactly that digest.
* Targets are a fixed table in this file. Nothing outside
  ``<config>/custom_components/<domain>`` and ``<config>/.mcp-update`` is
  ever written, and no path component may be a symlink.
* The archive is fully validated in memory before anything touches the disk.
* The swap is two renames on one filesystem; the previous folder is kept and
  can be restored with ``rollback``.

Standard library only. No network code lives here.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import shutil
import stat
import time
import zipfile
from dataclasses import dataclass

MAX_ARCHIVE_BYTES = 8 * 1024 * 1024
MAX_FILES = 400
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_TOTAL_BYTES = 16 * 1024 * 1024
MAX_INSTALLED_FILES = 5000
MAX_INSTALLED_BYTES = 64 * 1024 * 1024
STATE_DIR = ".mcp-update"
KEEP_BACKUPS = 3

_VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\Z")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
_COMMIT = re.compile(r"[0-9a-f]{40}\Z")
_SEGMENT = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}\Z")
_HOST_VERSION = re.compile(r"([0-9]{1,5})\.([0-9]{1,3})(?:\.([0-9]{1,3}))?")
_FORBIDDEN = re.compile(r"(\.pyc|\.pyo|\.pem|\.key|\.env|\.so|\.sh|\.exe|\.dll)\Z", re.IGNORECASE)


class ExecutorError(Exception):
    """Carries one fixed, non-sensitive reason code."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Target:
    project_id: str
    repository: str
    kind: str
    domain: str

    @property
    def relative(self) -> str:
        return "custom_components/" + self.domain


# Fixed allowlist. Adding a project is a reviewed code change, never an option.
TARGETS = {
    "Delivery": Target("Delivery", "fab242/Delivery", "ha_integration", "delivery"),
    "spotify-flex": Target("spotify-flex", "fab242/spotify-flex", "ha_integration", "spotify_flex"),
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


def parse_host_version(text) -> tuple:
    if type(text) is not str or len(text) > 64:
        raise ExecutorError("host_version_invalid")
    match = _HOST_VERSION.match(text.strip())
    if match is None:
        raise ExecutorError("host_version_invalid")
    return int(match.group(1)), int(match.group(2)), int(match.group(3) or 0)


def check_candidate(candidate, pin: Pin, host_version: str) -> dict:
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
    if (type(artifact) is not dict or artifact.get("type") != "release_asset"
            or artifact.get("digest") != pin.digest):
        raise ExecutorError("candidate_pin_mismatch")
    compat = candidate.get("compatibility")
    minimum = compat.get("min_ha_version") if type(compat) is dict else None
    if type(minimum) is not str or not _VERSION.fullmatch(minimum):
        raise ExecutorError("candidate_invalid")
    if parse_host_version(host_version) < tuple(int(x) for x in minimum.split(".")):
        raise ExecutorError("host_incompatible")
    activation = candidate.get("activation")
    if type(activation) is not dict or type(activation.get("restart_required")) is not bool:
        raise ExecutorError("candidate_invalid")
    return {"restart_required": activation["restart_required"]}


def _safe_name(name) -> bool:
    if type(name) is not str or not name or len(name) > 200 or name != name.strip():
        return False
    parts = name.split("/")
    return (len(parts) <= 6 and all(_SEGMENT.fullmatch(p) and p not in (".", "..") for p in parts)
            and "__pycache__" not in parts and not _FORBIDDEN.search(name))


def verify_archive(data: bytes, pin: Pin) -> dict:
    """Return {relative name: bytes}; raises unless digest and every entry are acceptable."""
    if type(data) is not bytes or not 1 <= len(data) <= MAX_ARCHIVE_BYTES:
        raise ExecutorError("archive_size_invalid")
    if "sha256:" + hashlib.sha256(data).hexdigest() != pin.digest:
        raise ExecutorError("archive_digest_mismatch")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
        infos = archive.infolist()
    except (zipfile.BadZipFile, ValueError, OSError):
        raise ExecutorError("archive_unreadable") from None
    if not 1 <= len(infos) <= MAX_FILES:
        raise ExecutorError("archive_entry_count")
    files, seen, total = {}, set(), 0
    for info in infos:
        mode = (info.external_attr >> 16) & 0o177777
        if (not _safe_name(info.filename) or info.is_dir()
                or info.flag_bits & 0x1 or stat.S_IFMT(mode) not in (0, stat.S_IFREG)
                or info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
            raise ExecutorError("archive_entry_unsafe")
        folded = info.filename.casefold()
        if folded in seen:
            raise ExecutorError("archive_entry_duplicate")
        seen.add(folded)
        if info.file_size > MAX_FILE_BYTES:
            raise ExecutorError("archive_entry_too_large")
        total += info.file_size
        if total > MAX_TOTAL_BYTES:
            raise ExecutorError("archive_too_large")
        try:
            with archive.open(info) as handle:
                content = handle.read(MAX_FILE_BYTES + 1)
        except (zipfile.BadZipFile, ValueError, OSError, RuntimeError, NotImplementedError):
            raise ExecutorError("archive_unreadable") from None
        if len(content) != info.file_size:
            raise ExecutorError("archive_entry_size_mismatch")
        files[info.filename] = content
    folded_names = {n.casefold() for n in files}
    for name in folded_names:
        parts = name.split("/")
        if any("/".join(parts[:i]) in folded_names for i in range(1, len(parts))):
            raise ExecutorError("archive_entry_duplicate")  # a file used as a folder
    try:
        manifest = json.loads(files["manifest.json"].decode("utf-8"))
    except (KeyError, ValueError, UnicodeError, RecursionError):
        raise ExecutorError("archive_manifest_invalid") from None
    if (type(manifest) is not dict or manifest.get("domain") != pin.target.domain
            or manifest.get("version") != pin.version):
        raise ExecutorError("archive_manifest_mismatch")
    return files


# ---- filesystem -------------------------------------------------------------

def _real_dir(path: str, *, create: bool = False, mode: int = 0o755) -> None:
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        if not create:
            raise ExecutorError("path_missing") from None
        os.mkdir(path, mode)
        info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode):
        raise ExecutorError("path_unsafe")


def _is_real_dir(path: str) -> bool:
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        return False


def _live_path(config_root: str, target: Target) -> str:
    """The integration folder; refuses symlinks on the way. Creates nothing."""
    if type(config_root) is not str or not os.path.isabs(config_root):
        raise ExecutorError("path_unsafe")
    _real_dir(config_root)
    components = os.path.join(config_root, "custom_components")
    _real_dir(components)
    live = os.path.join(components, target.domain)
    if os.path.lexists(live):
        _real_dir(live)
    return live


def _paths(config_root: str, target: Target, *, create: bool) -> dict:
    """Resolve every path once and refuse symlinks anywhere below the config root."""
    live = _live_path(config_root, target)
    state = os.path.join(config_root, STATE_DIR)
    _real_dir(state, create=create, mode=0o700)
    for sub in ("staging", "backup", "state"):
        _real_dir(os.path.join(state, sub), create=create, mode=0o700)
    if os.stat(state).st_dev != os.stat(os.path.dirname(live)).st_dev:
        raise ExecutorError("path_unsafe")  # renames must be atomic
    return {"live": live, "staging": os.path.join(state, "staging", target.domain),
            "backup_root": os.path.join(state, "backup"),
            "state_file": os.path.join(state, "state", target.project_id + ".json")}


def read_tree(root: str) -> dict:
    """{relative name: bytes} of regular files; bytecode caches are ignored."""
    result, total = {}, 0
    if not os.path.lexists(root):
        return result
    _real_dir(root)
    for folder, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for entry in list(dirs) + names:
            if stat.S_ISLNK(os.lstat(os.path.join(folder, entry)).st_mode):
                raise ExecutorError("installed_tree_unsafe")
        for name in sorted(names):
            if name.endswith((".pyc", ".pyo")):
                continue
            full = os.path.join(folder, name)
            try:
                fd = os.open(full, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            except OSError:
                raise ExecutorError("installed_tree_unsafe") from None
            with os.fdopen(fd, "rb") as handle:
                info = os.fstat(handle.fileno())
                if not stat.S_ISREG(info.st_mode):
                    raise ExecutorError("installed_tree_unsafe")
                total += info.st_size
                if len(result) >= MAX_INSTALLED_FILES or total > MAX_INSTALLED_BYTES:
                    raise ExecutorError("installed_tree_too_large")
                data = handle.read(info.st_size + 1)
            if len(data) != info.st_size:
                raise ExecutorError("installed_tree_unsafe")  # changed while reading
            result[os.path.relpath(full, root).replace(os.sep, "/")] = data
    return result


def compare(installed: dict, release: dict) -> dict:
    changed = sorted(n for n in release if n in installed and installed[n] != release[n])
    added = sorted(n for n in release if n not in installed)
    removed = sorted(n for n in installed if n not in release)
    return {"identical": not (changed or added or removed), "changed": changed,
            "added": added, "removed": removed}


def _remove_tree(path: str) -> None:
    """Delete a real directory tree. A symlink or file in its place is refused, never followed."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return
    if not stat.S_ISDIR(info.st_mode) or not shutil.rmtree.avoids_symlink_attacks:
        raise ExecutorError("path_unsafe")
    try:
        shutil.rmtree(path)
    except OSError:
        raise ExecutorError("path_unsafe") from None


def _sync_dir(path: str) -> None:
    """Best effort: make a rename in this directory durable."""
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


def _write_tree(root: str, files: dict) -> None:
    _remove_tree(root)
    os.mkdir(root, 0o755)
    for name in sorted(files):
        folder = root
        for part in name.split("/")[:-1]:
            folder = os.path.join(folder, part)
            if not os.path.lexists(folder):
                os.mkdir(folder, 0o755)
        fd = os.open(os.path.join(root, *name.split("/")),
                     os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
        with os.fdopen(fd, "wb") as handle:
            handle.write(files[name])
            handle.flush()
            os.fsync(handle.fileno())
    if read_tree(root) != files:
        raise ExecutorError("staging_verification_failed")


def _write_state(path: str, value: dict) -> None:
    temp = path + ".tmp"
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(value, handle, sort_keys=True)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp, path)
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


def _backup_pattern(domain: str, kind: str = "") -> "re.Pattern":
    return re.compile(re.escape(domain) + kind + r"-[0-9]{8}T[0-9]{6}Z\Z")


def _prune(backup_root: str, domain: str, keep: str) -> None:
    """Best effort. Only strictly named real directories; each class keeps its newest ones."""
    try:
        names = os.listdir(backup_root)
    except OSError:
        return
    for kind in ("", "-replaced"):
        pattern = _backup_pattern(domain, kind)
        mine = sorted(n for n in names if pattern.fullmatch(n)
                      and _is_real_dir(os.path.join(backup_root, n)))
        for name in mine[:-KEEP_BACKUPS]:
            if name == keep:
                continue
            try:
                _remove_tree(os.path.join(backup_root, name))
            except ExecutorError:
                pass


def _known_backup(paths: dict, domain: str, name) -> bool:
    return (type(name) is str and _backup_pattern(domain).fullmatch(name) is not None
            and _is_real_dir(os.path.join(paths["backup_root"], name)))


def inspect(config_root: str, pin: Pin, files: dict) -> dict:
    """Read-only comparison of the installed folder with the verified release. Writes nothing."""
    return compare(read_tree(_live_path(config_root, pin.target)), files)


def install(config_root: str, pin: Pin, files: dict, *, clock=time.time) -> dict:
    """Swap the verified files in. Returns a fixed-shape result; never partial."""
    domain = pin.target.domain
    paths = _paths(config_root, pin.target, create=True)
    try:
        previous = _read_state(paths["state_file"])
    except ExecutorError:
        previous = {}
    pending = previous.pop("pending", None)
    had_previous = os.path.lexists(paths["live"])
    if not had_previous and _known_backup(paths, domain, pending):
        # An earlier run stopped between the two renames; the old folder is in the backup.
        raise ExecutorError("interrupted_install_run_rollback")
    if compare(read_tree(paths["live"]), files)["identical"]:
        return {"result": "ALREADY_INSTALLED", "backup": None}
    _write_tree(paths["staging"], files)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(clock()))
    backup_name = "%s-%s" % (domain, stamp)
    backup = os.path.join(paths["backup_root"], backup_name)
    if os.path.lexists(backup):
        raise ExecutorError("backup_exists")
    components = os.path.dirname(paths["live"])
    if had_previous:
        # Recorded first: if we die between the renames, rollback still finds the old folder.
        _write_state(paths["state_file"], dict(previous, pending=backup_name))
        try:
            os.rename(paths["live"], backup)
        except OSError:
            _write_state(paths["state_file"], previous)
            raise ExecutorError("swap_failed") from None
    try:
        os.rename(paths["staging"], paths["live"])
    except OSError:
        if had_previous:
            try:
                os.rename(backup, paths["live"])  # put the old folder back
            except OSError:
                raise ExecutorError("restore_failed_run_rollback") from None
            _write_state(paths["state_file"], previous)
        raise ExecutorError("swap_failed") from None
    _sync_dir(components)
    _sync_dir(paths["backup_root"])
    _write_state(paths["state_file"], {
        "project_id": pin.project_id, "version": pin.version, "digest": pin.digest,
        "source_commit": pin.source_commit, "installed_at": stamp,
        "backup": backup_name if had_previous else None})
    if had_previous:
        _prune(paths["backup_root"], domain, backup_name)
    return {"result": "INSTALLED", "backup": backup_name if had_previous else None}


def rollback(config_root: str, project_id: str, *, clock=time.time) -> dict:
    """Put back the folder saved by the last (or an interrupted) install of this project."""
    if type(project_id) is not str or project_id not in TARGETS:
        raise ExecutorError("invalid_pin")
    target = TARGETS[project_id]
    try:
        paths = _paths(config_root, target, create=False)
    except ExecutorError as exc:
        raise ExecutorError("no_backup" if exc.code == "path_missing" else exc.code) from None
    state = _read_state(paths["state_file"])
    name = next((n for n in (state.get("pending"), state.get("backup"))
                 if _known_backup(paths, target.domain, n)), None)
    if name is None:
        raise ExecutorError("no_backup")
    backup = os.path.join(paths["backup_root"], name)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(clock()))
    replaced = os.path.join(paths["backup_root"], "%s-replaced-%s" % (target.domain, stamp))
    if os.path.lexists(replaced):
        raise ExecutorError("backup_exists")
    had_live = os.path.lexists(paths["live"])
    try:
        if had_live:
            os.rename(paths["live"], replaced)
    except OSError:
        raise ExecutorError("swap_failed") from None
    try:
        os.rename(backup, paths["live"])
    except OSError:
        if had_live:
            try:
                os.rename(replaced, paths["live"])
            except OSError:
                raise ExecutorError("restore_failed") from None
        raise ExecutorError("swap_failed") from None
    _sync_dir(os.path.dirname(paths["live"]))
    _sync_dir(paths["backup_root"])
    _write_state(paths["state_file"], {
        "project_id": project_id, "rolled_back_at": stamp, "restored": name, "backup": None})
    _prune(paths["backup_root"], target.domain, "")
    return {"result": "ROLLED_BACK", "restored": name}
