"""Resumable, journaled exchange of the fixed local app source folder.

Only three names inside the target's app directory are ever touched, all of
them derived from the operation identifier: the live folder (``sdui_ha`` or
``spotify_flex``, see targets.py), a staging folder and a displaced folder. Every rename is journaled first; after a
crash the filesystem plus journal decide the next step or the result is
``swap_state_unknown`` (never a guess, never a delete of the live folder).

Supervisor finds local apps by searching the whole local app tree for config
files, hidden folders included. A staging or displaced folder therefore must not
survive until the next store reload: the displaced folder is deleted right after
the swap ("RETIRED"). Its content is preserved elsewhere (the verified source
archive for install, the signed release for a rollback).
"""
from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path
import re
import shutil
import stat
import tarfile

from tools.ha_executor.core import ExecutorError
from .state import StateStore

# Active target (targets.use() switches these). ADDONS_LOCAL is the folder that holds the
# live folder; SCAN_ROOT is the whole mounted local app tree (None = parent of ADDONS_LOCAL).
ADDONS_LOCAL = "/addons/local"
LIVE_NAME = "sdui_ha"
APP_SLUG = "sdui_ha"
SCAN_ROOT = None
OPERATION = re.compile(r"[0-9a-f]{32}\Z")
MAX_TREE_FILES = 2000
MAX_TREE_BYTES = 64 * 1024 * 1024
_SLUG_LINE = re.compile(r"""^slug:\s*["']?([A-Za-z0-9_-]+)["']?\s*(?:#.*)?$""", re.MULTILINE)


def _base():
    base = Path(ADDONS_LOCAL)
    for path in reversed((base, *base.parents)):
        try:
            info = path.lstat()
        except OSError:
            raise ExecutorError("addons_path_invalid") from None
        if not stat.S_ISDIR(info.st_mode):
            raise ExecutorError("addons_path_invalid")
    return base


def _fsync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _plain_directory(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISDIR(info.st_mode):
        raise ExecutorError("swap_path_unsafe")
    return True


def tree_digest(path) -> str:
    """Content digest of regular files; symlinks, devices and FIFOs are rejected."""
    root = Path(path)
    if not _plain_directory(root):
        raise ExecutorError("source_missing")
    entries, count, total = [], 0, 0
    for directory, subdirs, files in os.walk(root, followlinks=False):
        subdirs.sort()
        for name in subdirs:
            if not stat.S_ISDIR((Path(directory) / name).lstat().st_mode):
                raise ExecutorError("source_entry_unsafe")
        for name in sorted(files):
            file = Path(directory) / name
            info = file.lstat()
            if not stat.S_ISREG(info.st_mode):
                raise ExecutorError("source_entry_unsafe")
            count += 1
            total += info.st_size
            if count > MAX_TREE_FILES or total > MAX_TREE_BYTES:
                raise ExecutorError("source_too_large")
            entries.append((file.relative_to(root).as_posix(), hashlib.sha256(file.read_bytes()).hexdigest()))
    return files_digest_from_pairs(entries)


def files_digest_from_pairs(pairs) -> str:
    hasher = hashlib.sha256()
    for name, value in sorted(pairs):
        hasher.update(name.encode() + b"\0" + value.encode() + b"\n")
    return "sha256:" + hasher.hexdigest()


def files_digest(files: dict) -> str:
    return files_digest_from_pairs((name, hashlib.sha256(data).hexdigest()) for name, data in files.items())


def _scan_root():
    base = _base()
    root = base.parent if SCAN_ROOT is None else Path(SCAN_ROOT)
    if root != base and root not in base.parents:
        raise ExecutorError("addons_path_invalid")
    return root


def slug_folders() -> list:
    """Every folder in the whole mounted local app tree (hidden ones included, like
    Supervisor's own search) whose config declares the target's slug; paths relative to it."""
    import json
    root = _scan_root()
    found, seen = [], 0
    for directory, subdirs, files in os.walk(root, followlinks=False):
        for name in subdirs:
            if (Path(directory) / name).is_symlink():
                # Supervisor's search may follow it; refuse instead of guessing.
                raise ExecutorError("addons_tree_unsafe")
        subdirs[:] = sorted(d for d in subdirs if d != ".git")
        seen += len(files) + len(subdirs)
        if seen > 200000:
            raise ExecutorError("addons_tree_too_large")
        for name in sorted(files):
            if not name.startswith("config.") or name.rsplit(".", 1)[-1] not in ("yaml", "yml", "json"):
                continue
            config = Path(directory) / name
            if config.is_symlink() or not config.is_file():
                continue
            text = config.read_text(encoding="utf-8", errors="replace")[:65536]
            slugs = set(_SLUG_LINE.findall(text))
            try:
                document = json.loads(text)
                if isinstance(document, dict) and isinstance(document.get("slug"), str):
                    slugs.add(document["slug"])
            except ValueError:
                pass
            if APP_SLUG in slugs:
                found.append(Path(directory).relative_to(root).as_posix())
                break
    return sorted(found)


def live_relative() -> str:
    return (_base() / LIVE_NAME).relative_to(_scan_root()).as_posix()


def archive_tree(source, destination) -> None:
    """Tar of the previous source (regular files only), written privately and fsynced."""
    root = Path(source)
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as archive:
        for directory, subdirs, files in os.walk(root, followlinks=False):
            subdirs.sort()
            for name in sorted(files):
                file = Path(directory) / name
                if not stat.S_ISREG(file.lstat().st_mode):
                    raise ExecutorError("source_entry_unsafe")
                data = file.read_bytes()
                info = tarfile.TarInfo(file.relative_to(root).as_posix())
                info.size, info.mode, info.mtime = len(data), 0o644, 0
                archive.addfile(info, io.BytesIO(data))
    descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(buffer.getvalue())
        handle.flush()
        os.fsync(handle.fileno())


_SAFE_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.+-]{0,99}\Z")


def tar_files(path) -> dict:
    """Contents of a source archive written by archive_tree; strict names, regular files."""
    files, total = {}, 0
    try:
        with tarfile.open(path, mode="r:") as archive:
            for member in archive.getmembers():
                parts = member.name.split("/")
                if (not member.isreg() or len(parts) > 8 or member.name in files
                        or any(not _SAFE_NAME.fullmatch(part) for part in parts)):
                    raise ExecutorError("source_archive_invalid")
                total += member.size
                if len(files) >= MAX_TREE_FILES or total > MAX_TREE_BYTES:
                    raise ExecutorError("source_archive_invalid")
                files[member.name] = archive.extractfile(member).read()
    except (OSError, tarfile.TarError):
        raise ExecutorError("source_archive_invalid") from None
    for name in files:
        prefix = name.split("/")
        if any("/".join(prefix[:i]) in files for i in range(1, len(prefix))):
            raise ExecutorError("source_archive_invalid")
    return files


def tar_digest(path) -> str:
    """Re-read a written source archive and compute the same digest as tree_digest."""
    return files_digest(tar_files(path))


class SwapJournal(StateStore):
    @staticmethod
    def validate(value):
        keys = {"schema", "operation_id", "direction", "phase", "staged", "displaced", "expected"}
        try:
            if (type(value) is not dict or set(value) != keys or value["schema"] != 1
                    or value["direction"] not in {"install", "restore"}
                    or value["phase"] not in {"INTENT", "STAGED", "DISPLACED", "DONE", "RETIRED"}
                    or not OPERATION.fullmatch(value["operation_id"])):
                raise ValueError()
            suffix = value["operation_id"]
            if (value["staged"], value["displaced"]) != _names(value["direction"], suffix):
                raise ValueError()
            if type(value["expected"]) is not str or not re.fullmatch(r"sha256:[0-9a-f]{64}", value["expected"]):
                raise ValueError()
        except (TypeError, ValueError, KeyError):
            raise ExecutorError("state_invalid") from None


def _names(direction, suffix):
    prefix = "." + LIVE_NAME
    return ((prefix + ".new-" + suffix, prefix + ".old-" + suffix) if direction == "install"
            else (prefix + ".back-" + suffix, prefix + ".rej-" + suffix))


class SourceSwap:
    """Stage ``files`` (package for install, verified archive for restore), move the
    live folder aside, move the staged folder live, then delete the displaced folder."""

    def __init__(self, journal: SwapJournal):
        self.journal = journal

    def run(self, direction, operation_id, expected, files=None, *, retire_expected=None):
        if (direction not in ("install", "restore") or type(files) is not dict
                or type(retire_expected) is not str or not re.fullmatch(r"sha256:[0-9a-f]{64}", retire_expected)):
            raise ExecutorError("swap_input_invalid")
        with self.journal.lock():
            state = self.journal.read()
            base = _base()
            if not state:
                staged, displaced = _names(direction, operation_id)
                if (_plain_directory(base / displaced) or _plain_directory(base / staged)
                        or not _plain_directory(base / LIVE_NAME)):
                    raise ExecutorError("swap_precondition")
                state = {"schema": 1, "operation_id": operation_id, "direction": direction,
                         "phase": "INTENT", "staged": staged, "displaced": displaced,
                         "expected": expected}
                self.journal.write(state)
            elif (state["direction"], state["operation_id"], state["expected"]) != (direction, operation_id, expected):
                raise ExecutorError("operation_conflict")
            live, staged, displaced = base / LIVE_NAME, base / state["staged"], base / state["displaced"]

            if state["phase"] == "INTENT":
                if _plain_directory(staged):
                    shutil.rmtree(staged)  # our own incomplete staging, named by operation id
                self._stage(staged, files)
                if not _plain_directory(staged) or tree_digest(staged) != expected:
                    raise ExecutorError("swap_stage_mismatch")
                state["phase"] = "STAGED"
                self.journal.write(state)

            if state["phase"] == "STAGED":
                live_there, displaced_there = _plain_directory(live), _plain_directory(displaced)
                if live_there and not displaced_there:
                    os.rename(live, displaced)
                    _fsync_directory(base)
                elif live_there or not displaced_there:
                    raise ExecutorError("swap_state_unknown")
                state["phase"] = "DISPLACED"
                self.journal.write(state)

            if state["phase"] == "DISPLACED":
                live_there, staged_there = _plain_directory(live), _plain_directory(staged)
                if staged_there and not live_there:
                    os.rename(staged, live)
                    _fsync_directory(base)
                elif staged_there or not live_there:
                    raise ExecutorError("swap_state_unknown")
                state["phase"] = "DONE"
                self.journal.write(state)

            if tree_digest(live) != expected:
                raise ExecutorError("swap_result_mismatch")
            if state["phase"] == "DONE":
                # Supervisor would read a second config with the target's slug from it.
                if _plain_directory(displaced):
                    # Only delete exactly the content that is preserved elsewhere.
                    if tree_digest(displaced) != retire_expected:
                        raise ExecutorError("displaced_unexpected")
                    shutil.rmtree(displaced)
                    _fsync_directory(base)
                state["phase"] = "RETIRED"
                self.journal.write(state)
            return {"result": "DONE"}

    @staticmethod
    def _stage(staged, files):
        staged.mkdir(mode=0o755)
        for name in sorted(files):
            target = staged / name
            for parent in reversed(target.relative_to(staged).parents):
                if str(parent) != ".":
                    (staged / parent).mkdir(mode=0o755, exist_ok=True)
            descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(files[name])
                handle.flush()
                os.fsync(handle.fileno())
        for directory, subdirs, _ in os.walk(staged):
            _fsync_directory(directory)
