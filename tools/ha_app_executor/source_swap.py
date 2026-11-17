"""Resumable, journaled exchange of the fixed local app source folder.

Only three names inside the fixed local app directory are ever touched, all of
them derived from the operation identifier: the live folder ``sdui_ha``, a
staging folder and a displaced folder. Every rename is journaled first; after a
crash the filesystem plus journal decide the next step or the result is
``swap_state_unknown`` (never a guess, never a delete of the live folder).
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

ADDONS_LOCAL = "/addons/local"
LIVE_NAME = "sdui_ha"
APP_SLUG = "sdui_ha"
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


def slug_folders() -> list:
    """Visible folders whose config declares slug sdui_ha (YAML line or JSON)."""
    import json
    found = []
    for entry in sorted(_base().iterdir()):
        if entry.name.startswith(".") or entry.is_symlink() or not entry.is_dir():
            continue
        for name in ("config.yaml", "config.yml", "config.json"):
            config = entry / name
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
                found.append(entry.name)
                break
    return found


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


def tar_digest(path) -> str:
    """Re-read a written source archive and compute the same digest as tree_digest."""
    pairs = []
    with tarfile.open(path, mode="r:") as archive:
        for member in archive.getmembers():
            if not member.isreg():
                raise ExecutorError("source_archive_invalid")
            handle = archive.extractfile(member)
            pairs.append((member.name, hashlib.sha256(handle.read()).hexdigest()))
    return files_digest_from_pairs(pairs)


class SwapJournal(StateStore):
    @staticmethod
    def validate(value):
        keys = {"schema", "operation_id", "direction", "phase", "staged", "displaced", "expected"}
        try:
            if (type(value) is not dict or set(value) != keys or value["schema"] != 1
                    or value["direction"] not in {"install", "restore"}
                    or value["phase"] not in {"INTENT", "STAGED", "DISPLACED", "DONE"}
                    or not OPERATION.fullmatch(value["operation_id"])):
                raise ValueError()
            suffix = value["operation_id"]
            names = {"install": (".sdui_ha.new-" + suffix, ".sdui_ha.old-" + suffix),
                     "restore": (".sdui_ha.old-" + suffix, ".sdui_ha.rej-" + suffix)}[value["direction"]]
            if (value["staged"], value["displaced"]) != names:
                raise ValueError()
            if type(value["expected"]) is not str or not re.fullmatch(r"sha256:[0-9a-f]{64}", value["expected"]):
                raise ValueError()
        except (TypeError, ValueError, KeyError):
            raise ExecutorError("state_invalid") from None


class SourceSwap:
    """install: stage package as .new, live → .old, .new → live.
    restore: live → .rej, .old → live (the .old folder must still match)."""

    def __init__(self, journal: SwapJournal):
        self.journal = journal

    def run(self, direction, operation_id, expected, files=None):
        if direction == "install" and type(files) is not dict:
            raise ExecutorError("swap_input_invalid")
        with self.journal.lock():
            state = self.journal.read()
            base = _base()
            if not state:
                suffix = operation_id
                staged, displaced = ((".sdui_ha.new-" + suffix, ".sdui_ha.old-" + suffix)
                                     if direction == "install" else
                                     (".sdui_ha.old-" + suffix, ".sdui_ha.rej-" + suffix))
                if _plain_directory(base / displaced) or not _plain_directory(base / LIVE_NAME):
                    raise ExecutorError("swap_precondition")
                if direction == "install" and _plain_directory(base / staged):
                    raise ExecutorError("swap_precondition")
                state = {"schema": 1, "operation_id": operation_id, "direction": direction,
                         "phase": "INTENT", "staged": staged, "displaced": displaced,
                         "expected": expected}
                self.journal.write(state)
            elif (state["direction"], state["operation_id"], state["expected"]) != (direction, operation_id, expected):
                raise ExecutorError("operation_conflict")
            live, staged, displaced = base / LIVE_NAME, base / state["staged"], base / state["displaced"]

            if state["phase"] == "INTENT":
                if direction == "install":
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
            return {"result": "DONE", "displaced": state["displaced"]}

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
