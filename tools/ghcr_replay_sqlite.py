"""Isolated, offline SQLite implementation of the GHCR atomic replay contract.

This is a single-host reference implementation, not a deployment or an
integration with the GHCR publish workflow. The database MUST live on a
trusted, local, durable filesystem with working SQLite file locks and fsync;
never use NFS, ephemeral GitHub runners, or a shared network filesystem as a
claim of cross-runner replay protection. No cleanup/deletion is implemented:
consumed challenges and nonces remain rejected permanently.

Inputs are *already domain-separated hashed keys* produced by the existing
handoff adapter, not raw challenges, tokens or inventory records. Only the
caller can establish that its clock and those inputs are trustworthy.
"""
from __future__ import annotations

import os
import re
import sqlite3
import stat
from contextlib import closing
from pathlib import Path

_KEY = re.compile(r"[0-9a-f]{64}\Z")
_MAX_TIME = (1 << 63) - 1
_SCHEMA = """CREATE TABLE IF NOT EXISTS ghcr_replay_v1 (
    key_hash TEXT PRIMARY KEY NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('challenge', 'nonce')),
    retain_until INTEGER NOT NULL CHECK(retain_until > 0)
) WITHOUT ROWID"""
_DB_VERSION = 1


class ReplayStoreUnavailable(RuntimeError):
    """Safe fixed-code rejection; no database paths or SQL errors exposed."""


class SQLiteAtomicReplay:
    """Durable single-host implementation of claim_pair_once.

    The two claims are committed or rolled back as one SQLite transaction.
    Individual method calls use independent connections and BEGIN IMMEDIATE,
    making concurrent threads/processes using this *same database file*
    serialize. A duplicate pair returns False; any uncertainty raises.

    The caller must supply a trusted absolute database path inside an existing
    private (0700) directory it owns. File created by this class is 0600; an
    existing database must also be a regular, private, single-link file.
    Neither this class nor its tests install any service or change permissions
    of pre-existing files. SQLite's journal_mode=DELETE and synchronous=EXTRA
    require durable local filesystem semantics. No cloud/multi-host guarantee.
    """

    def __init__(self, path: str | os.PathLike[str]):
        if not isinstance(path, (str, os.PathLike)):
            raise ReplayStoreUnavailable("INVALID_PATH")
        try:
            file = Path(path)
            if not file.is_absolute() or file.name in ("", ".", ".."):
                raise ReplayStoreUnavailable("INVALID_PATH")
            self._path = file
            self._ensure_private_path(create=True)
            with closing(self._connect()) as conn:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    conn.execute(_SCHEMA)
                    self._verify_schema(conn, require_version=False)
                    version = conn.execute("PRAGMA user_version").fetchone()
                    if version not in ((0,), (_DB_VERSION,)):
                        raise ReplayStoreUnavailable("INVALID_SCHEMA")
                    if version == (0,):
                        # Existing unknown databases cannot be silently upgraded.
                        conn.execute(f"PRAGMA user_version={_DB_VERSION}")
                    conn.execute("COMMIT")
                except BaseException:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
        except ReplayStoreUnavailable:
            raise
        except (OSError, ValueError, sqlite3.Error, OverflowError, TypeError):
            raise ReplayStoreUnavailable("STORE_UNAVAILABLE") from None

    def _ensure_private_path(self, *, create: bool) -> None:
        try:
            parent = self._path.parent
            parent_stat = parent.lstat()
            if (not stat.S_ISDIR(parent_stat.st_mode)
                    or parent_stat.st_uid != os.geteuid()
                    or stat.S_IMODE(parent_stat.st_mode) & 0o077):
                raise ReplayStoreUnavailable("UNSAFE_STORAGE_PATH")
            try:
                file_stat = self._path.lstat()
            except FileNotFoundError:
                if not create:
                    raise ReplayStoreUnavailable("STORE_UNAVAILABLE") from None
                flags = os.O_CREAT | os.O_EXCL | os.O_RDWR
                flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
                fd = os.open(self._path, flags, 0o600)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
                # Persist the new directory entry before reporting success.
                dir_fd = os.open(parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
                file_stat = self._path.lstat()
            if (not stat.S_ISREG(file_stat.st_mode)
                    or file_stat.st_uid != os.geteuid()
                    or file_stat.st_nlink != 1
                    or stat.S_IMODE(file_stat.st_mode) != 0o600):
                raise ReplayStoreUnavailable("UNSAFE_STORAGE_PATH")
        except ReplayStoreUnavailable:
            raise
        except (OSError, ValueError, TypeError):
            raise ReplayStoreUnavailable("STORE_UNAVAILABLE") from None

    @staticmethod
    def _verify_schema(conn: sqlite3.Connection, *, require_version: bool) -> None:
        # A modified table, trigger, view or index could bypass the uniqueness
        # constraint. Re-check within every write transaction, not just at init.
        schema = conn.execute(
            "SELECT name,type,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"
        ).fetchall()
        expected = ("ghcr_replay_v1", "table", _SCHEMA.replace("IF NOT EXISTS ", ""))
        if schema != [expected]:
            raise ReplayStoreUnavailable("INVALID_SCHEMA")
        if require_version and conn.execute("PRAGMA user_version").fetchone() != (_DB_VERSION,):
            raise ReplayStoreUnavailable("INVALID_SCHEMA")

    def _connect(self) -> sqlite3.Connection:
        self._ensure_private_path(create=False)
        conn = sqlite3.connect(str(self._path), isolation_level=None, timeout=10.0)
        try:
            # No WAL sidecars or asynchronous durability shortcut.
            if conn.execute("PRAGMA journal_mode=DELETE").fetchone() != ("delete",):
                raise ReplayStoreUnavailable("STORE_UNAVAILABLE")
            conn.execute("PRAGMA synchronous=EXTRA")
            if conn.execute("PRAGMA synchronous").fetchone() != (3,):
                raise ReplayStoreUnavailable("STORE_UNAVAILABLE")
            return conn
        except BaseException:
            conn.close()
            raise

    def claim_pair_once(
        self, challenge_key: str, nonce_key: str, *, retain_until: int
    ) -> bool:
        """Atomically reserve both keys or deny; never accept on backend error.

        retain_until is recorded, not used to purge keys. False means a
        previously consumed key; only exact built-in True indicates success.
        """
        if (not isinstance(challenge_key, str) or not _KEY.fullmatch(challenge_key)
                or not isinstance(nonce_key, str) or not _KEY.fullmatch(nonce_key)
                or challenge_key == nonce_key
                or type(retain_until) is not int
                or not 0 < retain_until <= _MAX_TIME):
            raise ReplayStoreUnavailable("INVALID_INPUT")
        try:
            with closing(self._connect()) as conn:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    self._verify_schema(conn, require_version=True)
                    if conn.execute(
                        "SELECT 1 FROM ghcr_replay_v1 WHERE key_hash IN (?, ?) LIMIT 1",
                        (challenge_key, nonce_key),
                    ).fetchone() is not None:
                        conn.execute("ROLLBACK")
                        return False
                    conn.execute(
                        "INSERT INTO ghcr_replay_v1 (key_hash, kind, retain_until) "
                        "VALUES (?, 'challenge', ?)", (challenge_key, retain_until),
                    )
                    conn.execute(
                        "INSERT INTO ghcr_replay_v1 (key_hash, kind, retain_until) "
                        "VALUES (?, 'nonce', ?)", (nonce_key, retain_until),
                    )
                    conn.execute("COMMIT")
                    return True
                except BaseException:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
        except ReplayStoreUnavailable:
            raise
        except (sqlite3.Error, OSError, ValueError, OverflowError, TypeError):
            raise ReplayStoreUnavailable("STORE_UNAVAILABLE") from None
