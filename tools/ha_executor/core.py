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
import stat
import time
import zipfile
from dataclasses import dataclass

MAX_ARCHIVE_BYTES = 8 * 1024 * 1024
MAX_FILES = 400
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_TOTAL_BYTES = 16 * 1024 * 1024
MAX_INSTALLED_FILES = 5000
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
    except (KeyError, ValueError, UnicodeError):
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


def _paths(config_root: str, target: Target) -> dict:
    """Resolve every path once and refuse symlinks anywhere below the config root."""
    if type(config_root) is not str or not os.path.isabs(config_root):
        raise ExecutorError("path_unsafe")
    _real_dir(config_root)
    components = os.path.join(config_root, "custom_components")
    _real_dir(components)
    state = os.path.join(config_root, STATE_DIR)
    _real_dir(state, create=True, mode=0o700)
    for sub in ("staging", "backup", "state"):
        _real_dir(os.path.join(state, sub), create=True, mode=0o700)
    live = os.path.join(components, target.domain)
    if os.path.lexists(live):
        _real_dir(live)
    if os.stat(state).st_dev != os.stat(components).st_dev:
        raise ExecutorError("path_unsafe")  # renames must be atomic
    return {"live": live, "staging": os.path.join(state, "staging", target.domain),
            "backup_root": os.path.join(state, "backup"),
            "state_file": os.path.join(state, "state", target.project_id + ".json")}


def read_tree(root: str) -> dict:
    """{relative name: bytes} of regular files; bytecode caches are ignored."""
    result = {}
    if not os.path.lexists(root):
        return result
    for folder, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for entry in list(dirs) + names:
            if stat.S_ISLNK(os.lstat(os.path.join(folder, entry)).st_mode):
                raise ExecutorError("installed_tree_unsafe")
        for name in sorted(names):
            if name.endswith((".pyc", ".pyo")):
                continue
            full = os.path.join(folder, name)
            if not stat.S_ISREG(os.lstat(full).st_mode):
                raise ExecutorError("installed_tree_unsafe")
            if len(result) >= MAX_INSTALLED_FILES or os.path.getsize(full) > MAX_TOTAL_BYTES:
                raise ExecutorError("installed_tree_too_large")
            with open(full, "rb") as handle:
                result[os.path.relpath(full, root).replace(os.sep, "/")] = handle.read()
    return result


def compare(installed: dict, release: dict) -> dict:
    changed = sorted(n for n in release if n in installed and installed[n] != release[n])
    added = sorted(n for n in release if n not in installed)
    removed = sorted(n for n in installed if n not in release)
    return {"identical": not (changed or added or removed), "changed": changed,
            "added": added, "removed": removed}


def _remove_tree(path: str) -> None:
    if not os.path.lexists(path):
        return
    for folder, dirs, names in os.walk(path, topdown=False, followlinks=False):
        for name in names:
            os.unlink(os.path.join(folder, name))
        for name in dirs:
            full = os.path.join(folder, name)
            os.unlink(full) if os.path.islink(full) else os.rmdir(full)
    os.rmdir(path)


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


def _read_state(path: str) -> dict:
    try:
        if stat.S_ISLNK(os.lstat(path).st_mode):
            raise ExecutorError("state_invalid")
        with open(path, encoding="utf-8") as handle:
            value = json.loads(handle.read(65536))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        raise ExecutorError("state_invalid") from None
    if type(value) is not dict:
        raise ExecutorError("state_invalid")
    return value


def _prune(backup_root: str, domain: str, keep: str) -> None:
    mine = sorted(n for n in os.listdir(backup_root) if n.startswith(domain + "-"))
    for name in mine[:-KEEP_BACKUPS]:
        if name != keep:
            _remove_tree(os.path.join(backup_root, name))


def inspect(config_root: str, pin: Pin, files: dict) -> dict:
    """Read-only comparison of the installed folder with the verified release."""
    paths = _paths(config_root, pin.target)
    return compare(read_tree(paths["live"]), files)


def install(config_root: str, pin: Pin, files: dict, *, clock=time.time) -> dict:
    """Swap the verified files in. Returns a fixed-shape result; never partial."""
    paths = _paths(config_root, pin.target)
    difference = compare(read_tree(paths["live"]), files)
    if difference["identical"]:
        return {"result": "ALREADY_INSTALLED", "backup": None}
    _write_tree(paths["staging"], files)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(clock()))
    backup_name = "%s-%s" % (pin.target.domain, stamp)
    backup = os.path.join(paths["backup_root"], backup_name)
    if os.path.lexists(backup):
        raise ExecutorError("backup_exists")
    had_previous = os.path.lexists(paths["live"])
    # Recorded before the swap, so a rollback is possible even if we die right after it.
    _write_state(paths["state_file"], {
        "project_id": pin.project_id, "version": pin.version, "digest": pin.digest,
        "source_commit": pin.source_commit, "installed_at": stamp,
        "backup": backup_name if had_previous else None})
    try:
        if had_previous:
            os.rename(paths["live"], backup)
    except OSError:
        raise ExecutorError("swap_failed") from None
    try:
        os.rename(paths["staging"], paths["live"])
    except OSError:
        if had_previous:
            os.rename(backup, paths["live"])  # put the old folder back
        raise ExecutorError("swap_failed") from None
    if had_previous:
        _prune(paths["backup_root"], pin.target.domain, backup_name)
    return {"result": "INSTALLED", "backup": backup_name if had_previous else None}


def rollback(config_root: str, project_id: str, *, clock=time.time) -> dict:
    """Put back the folder saved by the last install of this project."""
    if type(project_id) is not str or project_id not in TARGETS:
        raise ExecutorError("invalid_pin")
    target = TARGETS[project_id]
    paths = _paths(config_root, target)
    state = _read_state(paths["state_file"])
    name = state.get("backup")
    if (type(name) is not str or not re.fullmatch(re.escape(target.domain) + r"-[0-9]{8}T[0-9]{6}Z", name)):
        raise ExecutorError("no_backup")
    backup = os.path.join(paths["backup_root"], name)
    try:
        _real_dir(backup)
    except ExecutorError:
        raise ExecutorError("no_backup") from None
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(clock()))
    replaced = os.path.join(paths["backup_root"], "%s-replaced-%s" % (target.domain, stamp))
    if os.path.lexists(replaced):
        raise ExecutorError("backup_exists")
    had_live = os.path.lexists(paths["live"])
    if had_live:
        os.rename(paths["live"], replaced)
    try:
        os.rename(backup, paths["live"])
    except OSError:
        if had_live:
            os.rename(replaced, paths["live"])
        raise ExecutorError("swap_failed") from None
    _write_state(paths["state_file"], {
        "project_id": project_id, "rolled_back_at": stamp, "restored": name, "backup": None})
    return {"result": "ROLLED_BACK", "restored": name}
