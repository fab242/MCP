"""Coordinator transaction tests: fake Supervisor at the HTTPConnection boundary,
temporary /addons/local and /data, sockets forbidden throughout."""
import io
import json
from pathlib import Path
import re
import socket
import tempfile
import unittest
from unittest.mock import patch

from tools.ha_app_executor import coordinator as coord, source_swap
from tools.ha_app_executor.coordinator import Coordinator
from tools.ha_app_executor.core import ExecutorError, SLUG
from tools.ha_app_executor.source_swap import SourceSwap, SwapJournal, slug_folders, tree_digest
from tools.ha_app_executor.supervisor import SupervisorClient
from tests.test_ha_app_executor import package

OLD_CONFIG = b'name: "SDUI"\nslug: "sdui_ha"\nversion: "1.0.13"\n'


class FakeSupervisor:
    """Store offer follows the live folder only after /store/reload."""

    def __init__(self, live):
        self.live = live
        self.version, self.state, self.offered = "1.0.13", "started", "1.0.13"
        self.auto_update = False
        self.posts, self.jobs, self.backups = [], {}, {}
        self.fail_post = None          # action whose POST response is lost
        self.job_done = True
        self.job_errors = False
        self.vanish = False            # Supervisor drops the finished update job: GET /jobs/<id> -> 404
        self.hide_get = False          # GET /jobs/<id> fails although /jobs/info lists the job
        self.update_noop = False       # update job ends without changing the version
        self.after_update_state = "started"   # app state right after a finished update

    def _live_version(self):
        text = (self.live / "config.yaml").read_text()
        match = re.search(r'"version"\s*:\s*"([0-9.]+)"|version:\s*"([0-9.]+)"', text)
        return match.group(1) or match.group(2)

    def finish(self):
        for job in self.jobs.values():
            job["done"] = True

    def dropped(self, job):
        return self.vanish and job["action"] == "update" and job["done"]

    def apply_finished(self):
        # Supervisor applies a job's effect when it ends, whether or not anyone asks.
        for job in self.jobs.values():
            if job["done"] and not job["applied"]:
                job["applied"] = True
                job["effect"]()

    def connect(self, host, port, timeout):
        assert (host, port) == ("supervisor", 80)
        server = self

        class Connection:
            def request(self, method, path, body, headers):
                self.method, self.path = method, path
                self.body = json.loads(body) if body else None

            def getresponse(self):
                try:
                    data = server.handle(self.method, self.path, self.body)
                except LookupError:
                    response = io.BytesIO(json.dumps({"result": "error", "message": "x"}).encode())
                    response.status = 404
                    return response
                response = io.BytesIO(json.dumps({"result": "ok", "data": data}).encode())
                response.status = 200
                return response

            def close(self):
                pass
        return Connection()

    def handle(self, method, path, body):
        if method == "GET" and path == "/core/info":
            return {"version": "2026.11.1"}
        if method == "GET" and path == "/addons/%s/info" % SLUG:
            return {"slug": SLUG, "repository": "local", "version": self.version, "state": self.state,
                    "build": True, "auto_update": self.auto_update, "options": {"password": "SECRET_SENTINEL"}}
        if method == "GET" and path == "/store/addons/" + SLUG:
            return {"slug": SLUG, "repository": "local", "version_latest": self.offered, "available": True}
        if method == "POST" and path == "/store/reload":
            self.posts.append("reload")
            self.offered = self._live_version()
            return {}
        if method == "GET" and path == "/jobs/info":
            self.apply_finished()
            listed = [job_id for job_id, job in self.jobs.items() if not self.dropped(job)]
            return {"jobs": [{"uuid": "other", "done": False, "errors": [],
                              "child_jobs": [{"uuid": job_id, "done": self.jobs[job_id]["done"],
                                              "errors": [], "child_jobs": []} for job_id in listed]}]}
        if method == "GET" and path.startswith("/jobs/"):
            job_id = path.split("/")[2]
            job = self.jobs[job_id]
            if job["done"] and not job["applied"]:
                job["applied"] = True
                job["effect"]()
            if self.dropped(job) or (self.hide_get and job["action"] == "update"):
                raise LookupError(job_id)
            return {"uuid": job_id, "done": job["done"], "errors": ["x"] if self.job_errors else [],
                    "child_jobs": [], "reference": job["reference"]}
        if method == "GET" and path.startswith("/backups/") and path.endswith("/info"):
            slug = path.split("/")[2]
            return {"slug": slug, "addons": [{"slug": SLUG, "version": self.backups[slug]}],
                    "homeassistant": False, "folders": []}
        if method == "POST":
            action = ("backup" if path == "/backups/new/partial" else
                      "update" if path.endswith("/update") else "restore")
            self.posts.append(action)
            job_id = "job%d" % len(self.jobs)
            reference = None
            if action == "backup":
                reference = "bk%d" % len(self.backups)
                version = self.version
                effect = lambda: self.backups.__setitem__(reference, version)
            elif action == "update":
                def effect():
                    if not self.update_noop:
                        self.version = self.offered
                    self.state = self.after_update_state
            else:
                slug = path.split("/")[2]
                effect = lambda: setattr(self, "version", self.backups[slug])
            self.jobs[job_id] = {"done": self.job_done, "applied": False, "effect": effect,
                                 "reference": reference, "action": action}
            if self.fail_post == action:
                raise TimeoutError("lost")
            return {"job_id": job_id}
        raise AssertionError((method, path))


class CoordinatorTests(unittest.TestCase):
    def setUp(self):
        network = patch.object(socket.socket, "connect", side_effect=AssertionError("network forbidden"))
        network.start()
        self.addCleanup(network.stop)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        (self.root / "addons" / "local").mkdir(parents=True)
        (self.root / "data").mkdir(mode=0o700)
        self.live = self.root / "addons" / "local" / "sdui_ha"
        self.live.mkdir()
        (self.live / "config.yaml").write_bytes(OLD_CONFIG)
        (self.live / "app").mkdir()
        (self.live / "app" / "main.py").write_bytes(b"# old\n")
        (self.root / "addons" / "local" / "termine_chat").mkdir()
        (self.root / "addons" / "local" / "termine_chat" / "config.yaml").write_text('slug: "termine_chat"\n')
        self.server = FakeSupervisor(self.live)
        self.candidate, self.archive, self.pin, policy = package()
        for target, value in (("tools.ha_app_executor.supervisor.http.client.HTTPConnection", self.server.connect),
                              ("tools.ha_app_executor.supervisor.TARGET_STATE_DIRECTORY", str(self.root / "data" / "target")),
                              ("tools.ha_app_executor.coordinator.OPS_DIRECTORY", str(self.root / "data" / "ops")),
                              ("tools.ha_app_executor.source_swap.ADDONS_LOCAL", str(self.root / "addons" / "local")),
                              ("tools.ha_app_executor.coordinator.POLICY", policy)):
            patcher = patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.old_tree = tree_digest(self.live)

    def coordinator(self, wait=None, **kwargs):
        return Coordinator(SupervisorClient("t" * 32), wait=wait or (lambda seconds: None), **kwargs)

    def install(self, c=None):
        return (c or self.coordinator()).install(self.candidate, self.archive, self.pin, approved=True)

    def assert_no_secret(self):
        for file in (self.root / "data").rglob("*.json"):
            self.assertNotIn("SECRET_SENTINEL", file.read_text())
            self.assertNotIn("t" * 32, file.read_text())

    def test_install_then_rollback_round_trip(self):
        result = self.install()
        self.assertEqual(result["result"], "INSTALLED")
        self.assertEqual(self.server.version, "1.0.14")
        self.assertEqual(self.server.posts, ["backup", "reload", "update"])
        # Displaced folder is gone (Supervisor would see a second sdui_ha); tar keeps it.
        self.assertEqual(slug_folders(), ["local/sdui_ha"])
        self.assertEqual(sorted(p.name for p in (self.root / "addons" / "local").iterdir()),
                         ["sdui_ha", "termine_chat"])
        self.assertEqual(self.coordinator().check(self.candidate, self.archive, self.pin)["result"], "IDENTICAL")
        self.assertTrue((self.root / "data" / "ops" / result["operation_id"] / "prev-src.tar").is_file())
        back = self.coordinator().rollback(result["operation_id"], approved=True)
        self.assertEqual(back["result"], "ROLLED_BACK")
        self.assertEqual(self.server.version, "1.0.13")
        self.assertEqual(tree_digest(self.live), self.old_tree)
        self.assertEqual(self.server.posts, ["backup", "reload", "update", "reload", "restore"])
        self.assertEqual(self.coordinator().status()["result"], "IDLE")
        self.assert_no_secret()

    def test_approval_required_and_nothing_sent(self):
        with self.assertRaises(ExecutorError):
            self.coordinator().install(self.candidate, self.archive, self.pin)
        with self.assertRaises(ExecutorError):
            self.coordinator().rollback("a" * 32)
        self.assertEqual(self.server.posts, [])

    def test_duplicate_slug_folder_blocks_before_any_change(self):
        twin = self.root / "addons" / "local" / "sdui-ha"
        twin.mkdir()
        (twin / "config.yaml").write_bytes(OLD_CONFIG)
        with self.assertRaisesRegex(ExecutorError, "slug_ambiguous"):
            self.install()
        self.assertEqual(self.server.posts, [])

    def test_stale_copy_anywhere_in_the_app_tree_blocks(self):
        for relative in ("sdui-ha", "local/.hidden-copy"):
            with self.subTest(relative=relative):
                twin = self.root / "addons" / relative
                twin.mkdir()
                (twin / "config.yaml").write_bytes(OLD_CONFIG)
                with self.assertRaisesRegex(ExecutorError, "slug_ambiguous"):
                    self.install()
                (twin / "config.yaml").unlink()
                twin.rmdir()
        self.assertEqual(self.server.posts, [])

    def test_auto_update_or_pending_offer_blocks(self):
        self.server.auto_update = True
        with self.assertRaisesRegex(ExecutorError, "install_precondition"):
            self.install()
        self.server.auto_update = False
        self.server.offered = "1.0.15"
        with self.assertRaisesRegex(ExecutorError, "install_precondition"):
            self.install()
        self.assertEqual(self.server.posts, [])

    def test_tampered_archive_rejected_before_any_change(self):
        with self.assertRaises(ExecutorError):
            self.coordinator().install(self.candidate, self.archive + b"x", self.pin, approved=True)
        self.assertEqual(self.server.posts, [])

    def test_pending_backup_resumes_without_resubmission(self):
        self.server.job_done = False
        first = self.install(self.coordinator(max_polls=1))
        self.assertEqual(first["result"], "PENDING")
        self.server.finish()
        self.server.job_done = True
        self.assertEqual(self.install()["result"], "INSTALLED")
        self.assertEqual(self.server.posts.count("backup"), 1)

    def test_lost_update_response_stops_and_blocks_rollback(self):
        self.server.fail_post = "update"
        result = self.install()
        self.assertEqual(result["result"], "UNKNOWN")
        self.server.fail_post = None
        self.assertEqual(self.install()["result"], "UNKNOWN")
        self.assertEqual(self.server.posts.count("update"), 1)
        live_before, posts_before = tree_digest(self.live), list(self.server.posts)
        status_before = self.coordinator().status()
        with self.assertRaisesRegex(ExecutorError, "update_unresolved"):
            self.coordinator().rollback(result["operation_id"], approved=True)
        self.assertEqual(tree_digest(self.live), live_before)
        self.assertEqual(self.server.posts, posts_before)
        self.assertEqual(self.coordinator().status(), status_before)
        self.assertEqual(status_before["stopped"], "update_unknown")

    def test_other_install_blocked_while_operation_unfinished(self):
        self.server.fail_post = "update"
        self.install()
        candidate, archive, pin, policy = package({"bootstrap.py": b"# other\n"})
        with patch("tools.ha_app_executor.coordinator.POLICY", policy):
            with self.assertRaisesRegex(ExecutorError, "operation_active"):
                self.coordinator().install(candidate, archive, pin, approved=True)

    def test_offered_version_mismatch_stops_then_rollback_restores(self):
        original = self.server.handle
        def no_reload(method, path, body):
            if path == "/store/reload":
                self.server.posts.append("reload")
                return {}
            return original(method, path, body)
        with patch.object(self.server, "handle", side_effect=no_reload):
            result = self.install()
        self.assertEqual((result["result"], result["reason"]), ("STOPPED", "offered_version_mismatch"))
        self.assertNotIn("update", self.server.posts)
        back = self.coordinator().rollback(result["operation_id"], approved=True)
        self.assertEqual(back["result"], "ROLLED_BACK")
        self.assertEqual(tree_digest(self.live), self.old_tree)
        self.assertNotIn("restore", self.server.posts)     # no update sent: no partial restore

    def test_update_pending_blocks_rollback_until_resolved(self):
        coordinator = self.coordinator(max_polls=2)
        original = self.server.handle
        def update_stays_pending(method, path, body):
            data = original(method, path, body)
            if method == "POST" and path.endswith("/update"):
                self.server.jobs[data["job_id"]]["done"] = False
            return data
        with patch.object(self.server, "handle", side_effect=update_stays_pending):
            result = self.install(coordinator)
        self.assertEqual(result["result"], "PENDING")
        with self.assertRaisesRegex(ExecutorError, "update_unresolved"):
            self.coordinator().rollback(result["operation_id"], approved=True)
        self.server.finish()
        back = self.coordinator().rollback(result["operation_id"], approved=True)
        self.assertEqual(back["result"], "ROLLED_BACK")
        self.assertEqual(self.server.posts.count("update"), 1)
        self.assertEqual(self.server.posts.count("restore"), 1)

    # -- resolve: Supervisor dropped the finished update job -------------------------
    def unknown_update(self, **flags):
        for key, value in flags.items():
            setattr(self.server, key, value)
        result = self.install()
        self.assertEqual((result["result"], result["reason"], result["phase"]),
                         ("UNKNOWN", "update_unknown", "RELOADED"))
        self.assertEqual(self.server.posts.count("update"), 1)
        return result["operation_id"]

    def test_vanished_successful_update_completes_install_by_itself(self):
        self.server.vanish = True
        result = self.install()
        self.assertEqual(result["result"], "INSTALLED")
        self.assertEqual(self.server.version, "1.0.14")
        self.assertEqual(self.server.posts.count("update"), 1)       # nothing resubmitted
        self.assertEqual(self.coordinator().status()["result"], "IDLE")
        self.assertEqual(self.coordinator().check(self.candidate, self.archive, self.pin)["result"], "IDENTICAL")
        update_journal = next((self.root / "data" / "ops").glob("*/update"))
        self.assertIn('"JOB_SUCCEEDED"', "".join(f.read_text() for f in update_journal.rglob("*.json")))
        self.server.vanish = False
        back = self.coordinator().rollback(result["operation_id"], approved=True)
        self.assertEqual(back["result"], "ROLLED_BACK")
        self.assertEqual((self.server.version, tree_digest(self.live)), ("1.0.13", self.old_tree))
        self.assert_no_secret()

    def test_vanished_update_waits_for_started(self):
        self.server.vanish = True
        self.server.after_update_state = "startup"
        calls = []
        def wait(seconds):
            calls.append(seconds)
            if len(calls) == 3:
                self.server.state = "started"
        result = self.install(self.coordinator(wait=wait))
        self.assertEqual(result["result"], "INSTALLED")
        self.assertEqual(len(calls), 3)

    def test_vanished_update_never_started_stays_unknown_then_resolve(self):
        self.server.after_update_state = "startup"
        operation = self.unknown_update(vanish=True)
        self.assertEqual(self.server.version, "1.0.14")      # the update did run
        with self.assertRaisesRegex(ExecutorError, "update_unresolved"):
            self.coordinator().rollback(operation, approved=True)
        self.server.state = "started"
        posts = list(self.server.posts)
        result = self.coordinator().resolve(operation, approved=True)
        self.assertEqual((result["result"], result["operation_id"]), ("INSTALLED", operation))
        self.assertEqual(self.server.posts, posts)            # nothing submitted
        self.assertEqual(self.coordinator().status()["result"], "IDLE")

    def test_vanished_update_with_foreign_live_folder_stays_unknown(self):
        original = self.server.handle
        def tamper(method, path, body):
            data = original(method, path, body)
            if method == "POST" and path.endswith("/update"):
                (self.live / "app" / "main.py").write_bytes(b"# changed by someone\n")
            return data
        self.server.vanish = True
        with patch.object(self.server, "handle", side_effect=tamper):
            result = self.install()
        self.assertEqual((result["result"], result["reason"]), ("UNKNOWN", "update_unknown"))
        self.assertEqual(self.server.posts.count("update"), 1)

    def test_vanished_failed_update_resolves_to_job_failed_then_rolls_back(self):
        operation = self.unknown_update(vanish=True, update_noop=True)
        self.assertEqual(self.server.version, "1.0.13")
        result = self.coordinator().resolve(operation, approved=True)
        self.assertEqual((result["result"], result["reason"]), ("JOB_FAILED", "update_job_failed"))
        self.assertEqual(self.coordinator().status()["active"], True)
        self.server.vanish = False
        back = self.coordinator().rollback(operation, approved=True)
        self.assertEqual(back["result"], "ROLLED_BACK")
        self.assertEqual(tree_digest(self.live), self.old_tree)
        self.assertEqual(self.server.posts.count("update"), 1)

    def test_resolve_refused_while_supervisor_still_lists_the_job(self):
        operation = self.unknown_update(hide_get=True)
        for job in self.server.jobs.values():
            if job["action"] == "update":
                job["done"] = False                     # still running, only GET is broken
        before = (tree_digest(self.live), list(self.server.posts), self.coordinator().status())
        with self.assertRaisesRegex(ExecutorError, "update_running"):
            self.coordinator().resolve(operation, approved=True)
        self.assertEqual((tree_digest(self.live), list(self.server.posts), self.coordinator().status()), before)

    def test_resolve_refused_when_evidence_does_not_match(self):
        self.server.after_update_state = "startup"           # install cannot settle by itself
        operation = self.unknown_update(vanish=True)
        self.server.state = "started"
        (self.live / "app" / "main.py").write_bytes(b"# changed by someone\n")
        with self.assertRaisesRegex(ExecutorError, "resolve_refused"):
            self.coordinator().resolve(operation, approved=True)
        self.server.version = "1.0.99"
        with self.assertRaisesRegex(ExecutorError, "resolve_refused"):
            self.coordinator().resolve(operation, approved=True)
        status = self.coordinator().status()
        self.assertEqual((status["result"], status["stopped"]), ("RELOADED", "update_unknown"))
        with self.assertRaisesRegex(ExecutorError, "update_unresolved"):
            self.coordinator().rollback(operation, approved=True)

    def test_resolve_needs_approval_active_operation_and_confirmed_job(self):
        with self.assertRaisesRegex(ExecutorError, "approval_required"):
            self.coordinator().resolve("a" * 32)
        with self.assertRaisesRegex(ExecutorError, "operation_unknown"):
            self.coordinator().resolve("a" * 32, approved=True)
        self.server.fail_post = "update"              # POST answer lost: no job id
        result = self.install()
        self.server.fail_post = None
        with self.assertRaisesRegex(ExecutorError, "resolve_job_unconfirmed"):
            self.coordinator().resolve(result["operation_id"], approved=True)
        self.assertEqual(self.server.posts.count("update"), 1)

    def test_resolve_not_applicable_outside_unknown_update(self):
        result = self.install()
        self.assertEqual(result["result"], "INSTALLED")
        with self.assertRaisesRegex(ExecutorError, "operation_not_active"):
            self.coordinator().resolve(result["operation_id"], approved=True)
        self.setUp()
        coordinator = self.coordinator(max_polls=1)
        self.server.job_done = True
        original = self.server.handle
        def update_stays_pending(method, path, body):
            data = original(method, path, body)
            if method == "POST" and path.endswith("/update"):
                self.server.jobs[data["job_id"]]["done"] = False
            return data
        with patch.object(self.server, "handle", side_effect=update_stays_pending):
            pending = self.install(coordinator)
        self.assertEqual(pending["result"], "PENDING")
        with self.assertRaisesRegex(ExecutorError, "resolve_not_applicable"):
            self.coordinator().resolve(pending["operation_id"], approved=True)

    def test_crash_after_each_transaction_write_resumes(self):
        for crash_at in range(1, 8):
            with self.subTest(crash_at=crash_at):
                self.setUp()
                calls = {"n": 0}
                original = coord.TransactionJournal.write
                def crashing(journal, state, _original=original, _calls=calls, _limit=crash_at):
                    _original(journal, state)
                    _calls["n"] += 1
                    if _calls["n"] == _limit:
                        raise OSError("simulated crash")
                with patch.object(coord.TransactionJournal, "write", crashing):
                    with self.assertRaises(OSError):
                        self.install()
                self.assertEqual(self.install()["result"], "INSTALLED")
                self.assertEqual(self.server.posts.count("backup"), 1)
                self.assertEqual(self.server.posts.count("update"), 1)
                self.assertEqual(self.server.version, "1.0.14")

    def test_pending_backup_then_install_and_rollback(self):
        self.server.job_done = False
        result = self.install(self.coordinator(max_polls=0))
        self.assertEqual(result["result"], "PENDING")      # backup still running
        self.server.finish()
        self.server.job_done = True
        result = self.install()
        self.assertEqual(result["result"], "INSTALLED")
        self.assertEqual(self.coordinator().rollback(result["operation_id"], approved=True)["result"], "ROLLED_BACK")

    def test_superseded_operation_cannot_be_rolled_back(self):
        first = self.install()
        (self.live / "app" / "main.py").write_bytes(b"# changed by someone else\n")
        with self.assertRaisesRegex(ExecutorError, "operation_superseded"):
            self.coordinator().rollback(first["operation_id"], approved=True)
        self.assertNotIn("restore", self.server.posts)

    def test_abandon_only_before_sources_change(self):
        self.server.job_errors = True                       # backup job fails
        result = self.install()
        self.assertEqual(result["result"], "JOB_FAILED")
        with self.assertRaisesRegex(ExecutorError, "nothing_to_roll_back"):
            self.coordinator().rollback(result["operation_id"], approved=True)
        with self.assertRaises(ExecutorError):
            self.coordinator().abandon(result["operation_id"])
        self.assertEqual(self.coordinator().abandon(result["operation_id"], approved=True)["result"], "ABANDONED")
        self.assertEqual(self.coordinator().status(result["operation_id"])["result"], "ABANDONED")
        self.assertEqual(self.coordinator().status()["result"], "IDLE")
        self.assertEqual(tree_digest(self.live), self.old_tree)
        self.server.job_errors = False
        self.assertEqual(self.install()["result"], "INSTALLED")

    def test_abandon_refused_after_swap(self):
        self.server.fail_post = "update"
        result = self.install()
        with self.assertRaisesRegex(ExecutorError, "abandon_not_allowed"):
            self.coordinator().abandon(result["operation_id"], approved=True)

    def test_rollback_requires_known_operation(self):
        with self.assertRaisesRegex(ExecutorError, "operation_unknown"):
            self.coordinator().rollback("f" * 32, approved=True)


class SourceSwapTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        self.base = root / "local"
        self.base.mkdir()
        self.live = self.base / "sdui_ha"
        self.live.mkdir()
        (self.live / "config.yaml").write_bytes(OLD_CONFIG)
        patcher = patch("tools.ha_app_executor.source_swap.ADDONS_LOCAL", str(self.base))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.journal_dir = root / "swap"
        self.journal_dir.mkdir(mode=0o700)
        self.back_dir = root / "swap-back"
        self.back_dir.mkdir(mode=0o700)
        self.files = {"config.yaml": b'{"version": "1.0.14"}', "app/main.py": b"# new\n"}
        self.op = "c" * 32
        from tools.ha_app_executor.source_swap import files_digest
        self.expected = files_digest(self.files)

    def run_swap(self):
        from tools.ha_app_executor.source_swap import files_digest
        return SourceSwap(SwapJournal(self.journal_dir)).run(
            "install", self.op, self.expected, self.files,
            retire_expected=files_digest({"config.yaml": OLD_CONFIG}))

    def test_crash_between_renames_resumes_from_filesystem(self):
        import os
        real = os.rename
        calls = {"n": 0}
        def crash_second(src, dst):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("crash")
            real(src, dst)
        with patch("tools.ha_app_executor.source_swap.os.rename", side_effect=crash_second):
            with self.assertRaises(OSError):
                self.run_swap()
        self.assertFalse(self.live.exists())
        self.assertEqual(self.run_swap()["result"], "DONE")
        self.assertEqual(tree_digest(self.live), self.expected)

    def test_rename_done_but_journal_not_written(self):
        original = SwapJournal.write
        calls = {"n": 0}
        def crash_after_displace(journal, state):
            calls["n"] += 1
            if state["phase"] == "DISPLACED":
                raise OSError("crash")
            original(journal, state)
        with patch.object(SwapJournal, "write", crash_after_displace):
            with self.assertRaises(OSError):
                self.run_swap()
        self.assertEqual(self.run_swap()["result"], "DONE")

    def test_unexpected_filesystem_state_is_unknown(self):
        original = SwapJournal.write
        def crash(journal, state):
            original(journal, state)
            if state["phase"] == "STAGED":
                raise OSError("crash")
        with patch.object(SwapJournal, "write", crash):
            with self.assertRaises(OSError):
                self.run_swap()
        (self.base / (".sdui_ha.old-" + self.op)).mkdir()
        with self.assertRaisesRegex(ExecutorError, "swap_state_unknown"):
            self.run_swap()
        self.assertTrue(self.live.exists())

    def test_restore_direction_and_retire(self):
        self.assertEqual(self.run_swap()["result"], "DONE")
        self.assertFalse((self.base / (".sdui_ha.old-" + self.op)).exists())
        old_files = {"config.yaml": OLD_CONFIG}
        from tools.ha_app_executor.source_swap import files_digest
        back = SourceSwap(SwapJournal(self.back_dir)).run(
            "restore", self.op, files_digest(old_files), old_files, retire_expected=self.expected)
        self.assertEqual(back["result"], "DONE")
        self.assertEqual([p.name for p in self.base.iterdir()], ["sdui_ha"])
        self.assertEqual((self.live / "config.yaml").read_bytes(), OLD_CONFIG)

    def test_crash_before_retire_resumes(self):
        original = SwapJournal.write
        def crash(journal, state):
            original(journal, state)
            if state["phase"] == "DONE":
                raise OSError("crash")
        with patch.object(SwapJournal, "write", crash):
            with self.assertRaises(OSError):
                self.run_swap()
        self.assertTrue((self.base / (".sdui_ha.old-" + self.op)).exists())
        self.assertEqual(self.run_swap()["result"], "DONE")
        self.assertEqual([p.name for p in self.base.iterdir()], ["sdui_ha"])

    def test_changed_displaced_folder_is_kept(self):
        original = SwapJournal.write
        def crash(journal, state):
            original(journal, state)
            if state["phase"] == "DONE":
                raise OSError("crash")
        with patch.object(SwapJournal, "write", crash):
            with self.assertRaises(OSError):
                self.run_swap()
        old = self.base / (".sdui_ha.old-" + self.op)
        (old / "edited.txt").write_text("owner edit")
        with self.assertRaisesRegex(ExecutorError, "displaced_unexpected"):
            self.run_swap()
        self.assertTrue((old / "edited.txt").exists())

    def test_symlinked_folder_in_tree_refused(self):
        from tools.ha_app_executor.source_swap import slug_folders as scan
        (self.base / "linked").symlink_to(self.live)
        with self.assertRaisesRegex(ExecutorError, "addons_tree_unsafe"):
            scan()

    def test_tar_round_trip_and_hostile_names(self):
        import tarfile, io as _io
        from tools.ha_app_executor.source_swap import archive_tree, tar_digest, tar_files
        target = self.journal_dir.parent / "prev.tar"
        archive_tree(self.live, target)
        self.assertEqual(tar_digest(target), tree_digest(self.live))
        bad = self.journal_dir.parent / "bad.tar"
        with tarfile.open(bad, "w") as archive:
            info = tarfile.TarInfo("../escape")
            info.size = 1
            archive.addfile(info, _io.BytesIO(b"x"))
        with self.assertRaisesRegex(ExecutorError, "source_archive_invalid"):
            tar_files(bad)

    def test_symlink_in_source_rejected(self):
        (self.live / "link").symlink_to("/etc/passwd")
        with self.assertRaisesRegex(ExecutorError, "source_entry_unsafe"):
            tree_digest(self.live)


if __name__ == "__main__":
    unittest.main()
