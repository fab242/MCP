"""Offline SQLite replay tests. All files are temporary; no GHCR or secrets."""
from __future__ import annotations

import os
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from tools import ghcr_replay_sqlite as replay

CH = "a" * 64
NO = "b" * 64
CH2 = "c" * 64
NO2 = "d" * 64
RETAIN_UNTIL = 1_800_000_000
ROOT = str(Path(__file__).resolve().parent.parent)


class SQLiteReplayTests(unittest.TestCase):
    def setUp(self):
        guard = patch.object(socket, "socket", side_effect=AssertionError("network forbidden"))
        guard.start()
        self.addCleanup(guard.stop)
        temporary = tempfile.TemporaryDirectory(prefix="mcp-ghcr-replay-offline-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.database = self.root / "replay.sqlite3"
        self.store = replay.SQLiteAtomicReplay(self.database)

    def denied(self, code, callback):
        with self.assertRaises(replay.ReplayStoreUnavailable) as caught:
            callback()
        self.assertEqual(str(caught.exception), code)

    def count(self):
        with closing(sqlite3.connect(self.database)) as conn:
            return conn.execute("SELECT COUNT(*) FROM ghcr_replay_v1").fetchone()[0]

    def test_success_records_exactly_two_keys_atomically(self):
        self.assertIs(self.store.claim_pair_once(CH, NO, retain_until=RETAIN_UNTIL), True)
        self.assertEqual(self.count(), 2)
        with closing(sqlite3.connect(self.database)) as conn:
            records = conn.execute(
                "SELECT key_hash,kind,retain_until FROM ghcr_replay_v1 ORDER BY key_hash"
            ).fetchall()
        self.assertEqual(records, [
            (CH, "challenge", RETAIN_UNTIL), (NO, "nonce", RETAIN_UNTIL),
        ])

    def test_duplicate_pair_and_challenge_are_rejected_without_partial_write(self):
        self.assertTrue(self.store.claim_pair_once(CH, NO, retain_until=RETAIN_UNTIL))
        self.assertIs(self.store.claim_pair_once(CH, NO, retain_until=RETAIN_UNTIL), False)
        self.assertIs(self.store.claim_pair_once(CH, NO2, retain_until=RETAIN_UNTIL), False)
        self.assertEqual(self.count(), 2)
        self.assertTrue(self.store.claim_pair_once(CH2, NO2, retain_until=RETAIN_UNTIL))
        self.assertEqual(self.count(), 4)

    def test_duplicate_nonce_across_different_challenges_is_rejected(self):
        self.assertTrue(self.store.claim_pair_once(CH, NO, retain_until=RETAIN_UNTIL))
        self.assertIs(self.store.claim_pair_once(CH2, NO, retain_until=RETAIN_UNTIL), False)
        self.assertEqual(self.count(), 2)
        self.assertTrue(self.store.claim_pair_once(CH2, NO2, retain_until=RETAIN_UNTIL))

    def test_retention_is_permanent_not_prematurely_expired(self):
        self.assertTrue(self.store.claim_pair_once(CH, NO, retain_until=1))
        # No GC, time source, or opportunistic delete that could reopen replay.
        self.assertIs(self.store.claim_pair_once(CH, NO2, retain_until=RETAIN_UNTIL), False)

    def test_restart_new_instance_preserves_uniqueness(self):
        self.assertTrue(self.store.claim_pair_once(CH, NO, retain_until=RETAIN_UNTIL))
        second = replay.SQLiteAtomicReplay(self.database)
        self.assertIs(second.claim_pair_once(CH, NO2, retain_until=RETAIN_UNTIL), False)
        self.assertIs(second.claim_pair_once(CH2, NO, retain_until=RETAIN_UNTIL), False)
        self.assertEqual(self.count(), 2)

    def test_new_python_process_detects_persisted_keys(self):
        self.store.claim_pair_once(CH, NO, retain_until=RETAIN_UNTIL)
        code = (
            "from tools.ghcr_replay_sqlite import SQLiteAtomicReplay; import sys; "
            "print(SQLiteAtomicReplay(sys.argv[1]).claim_pair_once('a'*64,'d'*64,retain_until=1800000000))"
        )
        out = subprocess.run(
            [sys.executable, "-c", code, str(self.database)],
            text=True, capture_output=True, check=True, timeout=15, cwd=ROOT,
        )
        self.assertEqual(out.stdout.strip(), "False")
        self.assertEqual(out.stderr, "")
        self.assertEqual(self.count(), 2)

    def test_concurrent_threads_exactly_one_accepts(self):
        with ThreadPoolExecutor(max_workers=12) as pool:
            results = list(pool.map(
                lambda _n: self.store.claim_pair_once(CH, NO, retain_until=RETAIN_UNTIL),
                range(16),
            ))
        self.assertEqual(results.count(True), 1)
        self.assertEqual(results.count(False), 15)
        self.assertEqual(self.count(), 2)

    def test_concurrent_separate_processes_exactly_one_accepts(self):
        code = (
            "from tools.ghcr_replay_sqlite import SQLiteAtomicReplay; import sys; "
            "print(int(SQLiteAtomicReplay(sys.argv[1]).claim_pair_once('a'*64,'b'*64,retain_until=1800000000)))"
        )
        children = [subprocess.Popen(
            [sys.executable, "-c", code, str(self.database)],
            text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=ROOT,
        ) for _ in range(8)]
        outputs = []
        for child in children:
            stdout, stderr = child.communicate(timeout=20)
            self.assertEqual(child.returncode, 0, stderr)
            self.assertEqual(stderr, "")
            outputs.append(stdout.strip())
        self.assertEqual(outputs.count("1"), 1)
        self.assertEqual(outputs.count("0"), 7)
        self.assertEqual(self.count(), 2)

    def test_abandoned_uncommitted_transaction_is_rolled_back(self):
        # Simulates a process dying after the first write but BEFORE commit.
        code = (
            "import os, sqlite3, sys; c=sqlite3.connect(sys.argv[1],isolation_level=None); "
            "c.execute('BEGIN IMMEDIATE'); "
            "c.execute(\"INSERT INTO ghcr_replay_v1 VALUES ('\"+'a'*64+\"','challenge',1800000000)\"); "
            "os._exit(37)"
        )
        child = subprocess.run([sys.executable, "-c", code, str(self.database)],
                               cwd=ROOT, timeout=15)
        self.assertEqual(child.returncode, 37)
        self.assertEqual(self.count(), 0)
        self.assertTrue(self.store.claim_pair_once(CH, NO, retain_until=RETAIN_UNTIL))
        self.assertEqual(self.count(), 2)

    def test_injected_sql_error_in_second_insert_rolls_back_first(self):
        real_connect = self.store._connect

        class FaultyConnection:
            def __init__(self, conn):
                self.conn = conn

            @property
            def in_transaction(self):
                return self.conn.in_transaction

            def execute(self, sql, *args):
                if "INSERT INTO ghcr_replay_v1" in sql and "'nonce'" in sql:
                    raise sqlite3.OperationalError("synthetic second insert failed")
                return self.conn.execute(sql, *args)

            def close(self):
                self.conn.close()

        with patch.object(self.store, "_connect", side_effect=lambda: FaultyConnection(real_connect())):
            self.denied("STORE_UNAVAILABLE", lambda: self.store.claim_pair_once(CH, NO, retain_until=RETAIN_UNTIL))
        self.assertEqual(self.count(), 0)
        self.assertTrue(self.store.claim_pair_once(CH, NO, retain_until=RETAIN_UNTIL))

    def test_unexpected_trigger_added_after_constructor_is_rejected(self):
        with closing(sqlite3.connect(self.database)) as conn:
            conn.execute("""CREATE TRIGGER tamper BEFORE INSERT ON ghcr_replay_v1
                            WHEN NEW.kind='nonce' BEGIN SELECT RAISE(IGNORE); END""")
        self.denied("INVALID_SCHEMA", lambda: self.store.claim_pair_once(CH, NO, retain_until=RETAIN_UNTIL))
        self.assertEqual(self.count(), 0)

    def test_invalid_keys_and_retention_fail_before_database_write(self):
        cases = [("f" * 63, NO, RETAIN_UNTIL), ("G" * 64, NO, RETAIN_UNTIL),
                 (None, NO, RETAIN_UNTIL), (CH, CH, RETAIN_UNTIL),
                 (CH, "z" * 64, RETAIN_UNTIL), (CH, NO, True),
                 (CH, NO, 0), (CH, NO, -5), (CH, NO, 2**63),
                 (CH, NO, "later")]
        for ch, nonce, deadline in cases:
            with self.subTest(ch=ch, nonce=nonce, deadline=deadline):
                self.denied("INVALID_INPUT", lambda: self.store.claim_pair_once(
                    ch, nonce, retain_until=deadline))
        self.assertEqual(self.count(), 0)

    def test_database_file_is_newly_created_private_regular_file(self):
        info = self.database.stat()
        self.assertTrue(stat.S_ISREG(info.st_mode))
        self.assertEqual(stat.S_IMODE(info.st_mode), 0o600)
        self.assertEqual(info.st_nlink, 1)

    def test_existing_world_readable_db_is_refused(self):
        os.chmod(self.database, 0o644)
        self.denied("UNSAFE_STORAGE_PATH", lambda: replay.SQLiteAtomicReplay(self.database))
        self.denied("UNSAFE_STORAGE_PATH", lambda: self.store.claim_pair_once(CH, NO, retain_until=RETAIN_UNTIL))

    def test_symlink_database_and_symlink_parent_are_refused(self):
        database_link = self.root / "alias.sqlite3"
        database_link.symlink_to(self.database)
        self.denied("UNSAFE_STORAGE_PATH", lambda: replay.SQLiteAtomicReplay(database_link))
        parent_link = self.root / "link-dir"
        parent_link.symlink_to(self.root, target_is_directory=True)
        self.denied("UNSAFE_STORAGE_PATH", lambda: replay.SQLiteAtomicReplay(parent_link / "new.sqlite3"))

    def test_missing_non_private_or_relative_parent_is_refused(self):
        self.denied("INVALID_PATH", lambda: replay.SQLiteAtomicReplay("replay.db"))
        self.denied("STORE_UNAVAILABLE", lambda: replay.SQLiteAtomicReplay(self.root / "absent" / "x.db"))
        self.denied("INVALID_PATH", lambda: replay.SQLiteAtomicReplay(None))
        parent = self.root / "public"
        parent.mkdir(mode=0o755)
        self.denied("UNSAFE_STORAGE_PATH", lambda: replay.SQLiteAtomicReplay(parent / "x.db"))

    def test_corrupt_database_fails_closed_and_sanitizes_error(self):
        self.database.write_bytes(b"not-a-sqlite-database")
        self.denied("STORE_UNAVAILABLE", lambda: replay.SQLiteAtomicReplay(self.database))
        self.denied("STORE_UNAVAILABLE", lambda: self.store.claim_pair_once(CH, NO, retain_until=RETAIN_UNTIL))

    def test_unexpected_schema_cannot_silently_remove_uniqueness(self):
        with closing(sqlite3.connect(self.database)) as conn:
            conn.execute("DROP TABLE ghcr_replay_v1")
            conn.execute("CREATE TABLE ghcr_replay_v1 (key_hash TEXT, kind TEXT, retain_until INTEGER)")
        self.denied("INVALID_SCHEMA", lambda: replay.SQLiteAtomicReplay(self.database))

    def test_future_schema_version_is_rejected(self):
        with closing(sqlite3.connect(self.database)) as conn:
            conn.execute("PRAGMA user_version=97")
        self.denied("INVALID_SCHEMA", lambda: replay.SQLiteAtomicReplay(self.database))

    def test_locked_or_unavailable_backend_does_not_grant_claim(self):
        with patch.object(self.store, "_connect",
                          side_effect=sqlite3.OperationalError("database is locked, private path")):
            self.denied("STORE_UNAVAILABLE", lambda: self.store.claim_pair_once(
                CH, NO, retain_until=RETAIN_UNTIL))
        self.assertEqual(self.count(), 0)

    def test_added_trigger_cannot_bypass_atomic_uniqueness(self):
        self.assertTrue(self.store.claim_pair_once(CH, NO, retain_until=RETAIN_UNTIL))
        with closing(sqlite3.connect(self.database)) as conn:
            conn.execute("""CREATE TRIGGER bypass BEFORE INSERT ON ghcr_replay_v1
                            WHEN NEW.kind='nonce' BEGIN SELECT RAISE(IGNORE); END""")
            conn.commit()
        self.denied("INVALID_SCHEMA", lambda: replay.SQLiteAtomicReplay(self.database))
        self.denied("INVALID_SCHEMA", lambda: self.store.claim_pair_once(CH2, NO2,
                    retain_until=RETAIN_UNTIL))
        self.assertEqual(self.count(), 2)

    def test_no_network_or_external_integration_and_only_hashed_keys(self):
        import inspect
        source = inspect.getsource(replay)
        for forbidden in ("GITHUB_TOKEN", "GH_TOKEN", "workflow_dispatch", "docker push",
                          "urllib", "requests", "Ed25519PrivateKey", "AWS_", "secrets."):
            self.assertNotIn(forbidden, source)
        self.assertNotIn("DELETE FROM ghcr_replay_v1", source)
        self.assertFalse(self.database.with_suffix(".sqlite3-wal").exists())
        self.assertFalse(self.database.with_suffix(".sqlite3-shm").exists())


if __name__ == "__main__":
    unittest.main()
