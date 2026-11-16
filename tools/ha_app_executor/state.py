"""Bounded, atomic journal and process lock in a caller-owned private directory."""
from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import re
import stat
import tempfile
from contextlib import contextmanager

from tools.ha_executor.core import ExecutorError

LIMIT = 16384


class StateStore:
    def __init__(self, directory):
        self.directory = Path(directory)
        if not self.directory.is_absolute():
            raise ExecutorError("state_path_invalid")
        # The caller creates its private directory. Reject symlinks in every component.
        for path in reversed((self.directory, *self.directory.parents)):
            try:
                info = path.lstat()
            except OSError:
                raise ExecutorError("state_path_invalid") from None
            if not stat.S_ISDIR(info.st_mode):
                raise ExecutorError("state_path_invalid")
        info = self.directory.stat()
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o077:
            raise ExecutorError("state_directory_not_private")
        self._locked = False

    @contextmanager
    def lock(self):
        descriptor = None
        try:
            descriptor = os.open(self.directory / "lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ExecutorError("state_path_invalid")
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ExecutorError("operation_busy") from None
            self._locked = True
            yield
        finally:
            self._locked = False
            if descriptor is not None:
                os.close(descriptor)

    def read(self):
        from .core import strict_json
        try:
            descriptor = os.open(self.directory / "state.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return {}
        except OSError:
            raise ExecutorError("state_invalid") from None
        with os.fdopen(descriptor, "rb") as handle:
            info = os.fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > LIMIT:
                raise ExecutorError("state_invalid")
            data = handle.read(LIMIT + 1)
        if len(data) > LIMIT:
            raise ExecutorError("state_invalid")
        value = strict_json(data)
        self.validate(value)
        return value

    @staticmethod
    def validate(value):
        from .core import Pin, Policy, VERSION, DIGEST
        keys = {"schema", "operation_id", "simulator_id", "pin", "policy", "previous", "phase", "step", "backup_id"}
        try:
            if type(value) is not dict or set(value) != keys or type(value["schema"]) is not int or value["schema"] != 1:
                raise ValueError()
            if type(value["operation_id"]) is not str or not re.fullmatch(r"[0-9a-f]{32}", value["operation_id"]):
                raise ValueError()
            if type(value["simulator_id"]) is not str or not re.fullmatch(r"[0-9a-f]{32}", value["simulator_id"]):
                raise ValueError()
            if type(value["pin"]) is not dict or type(value["policy"]) is not dict:
                raise ValueError()
            Pin(**value["pin"])
            Policy(**value["policy"])
            if value["phase"] not in {"PREPARED", "INTENT", "CONFIRMED", "FAILED", "INSTALLED", "ROLLED_BACK"}:
                raise ValueError()
            if value["step"] not in {"backup", "stage", "update", "verify", "restore"}:
                raise ValueError()
            previous = value["previous"]
            if type(previous) is not dict or set(previous) != {"version", "digest", "healthy"}:
                raise ValueError()
            if (type(previous["version"]) is not str or not VERSION.fullmatch(previous["version"])
                    or type(previous["digest"]) is not str or not DIGEST.fullmatch(previous["digest"])
                    or type(previous["healthy"]) is not bool):
                raise ValueError()
            backup_id = value["backup_id"]
            if backup_id is not None and (type(backup_id) is not str or not re.fullmatch(r"[0-9a-f]{32}", backup_id)):
                raise ValueError()
            if value["step"] != "backup" and backup_id is None:
                raise ValueError()
            if value["phase"] == "INSTALLED" and value["step"] != "verify":
                raise ValueError()
            if value["phase"] == "ROLLED_BACK" and value["step"] != "restore":
                raise ValueError()
        except (ValueError, TypeError, KeyError, ExecutorError):
            raise ExecutorError("state_invalid") from None

    def write(self, value):
        if not self._locked:
            raise ExecutorError("state_lock_required")
        self.validate(value)
        payload = json.dumps(value, sort_keys=True).encode()
        if len(payload) > LIMIT:
            raise ExecutorError("state_invalid")
        descriptor, temporary = tempfile.mkstemp(prefix=".state-", dir=self.directory)
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.directory / "state.json")
            directory_fd = os.open(self.directory, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
