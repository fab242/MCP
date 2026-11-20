"""Automatic mode for the HA executors (U8a, building block B). Standard library only.

* ``validate_job`` mirrors the bridge's strict job schema (the executor image does
  not contain the bridge package) and additionally restricts the action set per
  executor. A job always comes from the bridge forwarder; the merge of
  ``ops/jobs/<project>.json`` in ``fab242/MCP`` is the owner's approval.
* ``JobLedger`` makes every job with side effects run at most once: the same
  ``job_id`` is never executed twice, so a job file that stays on ``main`` is
  harmless. ``check`` and ``status`` are read-only and may run again.
* ``self_token`` replaces the copied bridge token: the executor creates its own
  high-entropy token in its private ``/data`` folder, keeps it there (0600) and
  only ever prints its SHA-256. That fingerprint is what the bridge's client list
  stores anyway, so no secret ever leaves Home Assistant or passes a person.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import stat

from .core import ExecutorError

JOB_KEYS = frozenset(("job_schema", "job_id", "project_id", "action", "version",
                      "source_commit", "digest", "target", "artifact_name", "operation_id"))
READ_ONLY_ACTIONS = ("check", "status")
OPERATION_ACTIONS = ("rollback", "resolve", "abandon")
_JOB_ID = re.compile(r"[a-z0-9][a-z0-9-]{7,63}\Z")
_VERSION = re.compile(r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\Z")
_COMMIT = re.compile(r"[0-9a-f]{40}\Z")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
_OPERATION = re.compile(r"[0-9a-f]{32}\Z")
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43,512}\Z")
LEDGER_LIMIT = 200
TOKEN_FILE = "bridge_token"
LEDGER_FILE = "jobs_done.json"


def validate_job(doc, project: str, actions) -> dict:
    if type(doc) is not dict or set(doc) != JOB_KEYS:
        raise ExecutorError("job_invalid")
    if type(doc["job_schema"]) is not int or doc["job_schema"] != 1:
        raise ExecutorError("job_invalid")
    if any(type(doc[key]) is not str for key in JOB_KEYS - {"job_schema"}):
        raise ExecutorError("job_invalid")
    if not _JOB_ID.fullmatch(doc["job_id"]) or doc["project_id"] != project:
        raise ExecutorError("job_invalid")
    if doc["action"] not in actions:
        raise ExecutorError("job_action_unsupported")
    if (not _VERSION.fullmatch(doc["version"]) or not _COMMIT.fullmatch(doc["source_commit"])
            or not _DIGEST.fullmatch(doc["digest"])):
        raise ExecutorError("job_invalid")
    # Operation actions may name a transaction (required by the app executor, which
    # checks it itself); every other action must leave operation_id empty.
    if doc["operation_id"] != "" and (doc["action"] not in OPERATION_ACTIONS
                                      or not _OPERATION.fullmatch(doc["operation_id"])):
        raise ExecutorError("job_invalid")
    return dict(doc)


def _private_dir(path: str) -> str:
    if type(path) is not str or not os.path.isabs(path) or os.path.islink(path) or not os.path.isdir(path):
        raise ExecutorError("data_dir_invalid")
    return path


def _read_private(path: str, limit: int):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    except OSError:
        raise ExecutorError("data_file_unsafe") from None
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if (info.st_mode & 0o077) or not stat.S_ISREG(info.st_mode):
            raise ExecutorError("data_file_unsafe")
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise ExecutorError("data_file_unsafe")
    return data


def _write_private(path: str, data: bytes) -> None:
    temporary = path + ".new"
    try:
        os.unlink(temporary)
    except FileNotFoundError:
        pass
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)


def self_token(data_dir: str) -> tuple[str, str]:
    """Return (token, sha256 hex); create the token once if it does not exist yet."""
    path = os.path.join(_private_dir(data_dir), TOKEN_FILE)
    data = _read_private(path, 1024)
    if data is None:
        token = secrets.token_urlsafe(48)
        _write_private(path, token.encode("ascii"))
    else:
        try:
            token = data.decode("ascii").strip()
        except UnicodeError:
            raise ExecutorError("data_file_unsafe") from None
        if not _TOKEN.fullmatch(token):
            raise ExecutorError("data_file_unsafe")
    return token, hashlib.sha256(token.encode("ascii")).hexdigest()


class JobLedger:
    """Job ids with side effects that already ran here, newest last, bounded."""

    def __init__(self, data_dir: str):
        self.path = os.path.join(_private_dir(data_dir), LEDGER_FILE)

    def _load(self) -> list:
        data = _read_private(self.path, 64 * 1024)
        if data is None:
            return []
        try:
            entries = json.loads(data.decode("utf-8"))
        except (UnicodeError, ValueError):
            raise ExecutorError("data_file_unsafe") from None
        if type(entries) is not list or any(type(e) is not str or not _JOB_ID.fullmatch(e) for e in entries):
            raise ExecutorError("data_file_unsafe")
        return entries

    def done(self, job_id: str) -> bool:
        return job_id in self._load()

    def record(self, job_id: str) -> None:
        entries = [e for e in self._load() if e != job_id] + [job_id]
        _write_private(self.path, json.dumps(entries[-LEDGER_LIMIT:]).encode("utf-8"))
