"""In-memory HTTP server responses, with sockets forbidden throughout."""
import copy
import io
import json
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch

from tools.ha_app_executor.core import ExecutorError, Pin, SLUG
from tools.ha_app_executor.supervisor import (
    JournaledSupervisor, SupervisorClient, SupervisorJournal, MAX_RESPONSE,
)


class FakeHTTPServer:
    def __init__(self):
        self.requests = []
        self.posts = []
        self.failure = None
        self.job = {"uuid": "job123", "done": False, "errors": [], "child_jobs": []}
        self.info = {"slug": SLUG, "repository": "local", "version": "1.0.13",
                     "state": "started", "build": True, "auto_update": False,
                     "options": {"password": "SECRET_SENTINEL"}}
        self.offered = {"slug": SLUG, "repository": "local", "version_latest": "1.0.14", "available": True}
        self.backup = {"slug": "backup123", "addons": [{"slug": SLUG, "version": "1.0.13"}]}
        self.response_status = 200
        self.raw_response = None
        self.closed = 0

    def connect(self, host, port, timeout):
        assert (host, port) == ("supervisor", 80)
        server = self

        class Connection:
            def request(self, method, path, body, headers):
                self.method, self.path = method, path
                server.requests.append((method, path, json.loads(body) if body else None))
                assert headers["Authorization"] == "Bearer " + "t" * 32
                if method == "POST":
                    server.posts.append(path)

            def getresponse(self):
                if server.failure == "timeout" and self.method == "POST":
                    raise TimeoutError("SECRET_SENTINEL")
                if self.method == "POST":
                    data = {"job_id": "job123"}
                elif self.path.startswith("/jobs/"):
                    data = server.job
                elif self.path.startswith("/backups/"):
                    data = server.backup
                elif self.path.startswith("/store/"):
                    data = server.offered
                else:
                    data = server.info
                response = io.BytesIO(server.raw_response if server.raw_response is not None else
                                      json.dumps({"result": "ok", "data": data}).encode())
                response.status = server.response_status
                return response

            def close(self):
                server.closed += 1

        return Connection()


class SupervisorTests(unittest.TestCase):
    def setUp(self):
        self.server = FakeHTTPServer()
        transport = patch("tools.ha_app_executor.supervisor.http.client.HTTPConnection", self.server.connect)
        transport.start()
        self.addCleanup(transport.stop)
        network = patch.object(socket.socket, "connect", side_effect=AssertionError("network forbidden"))
        network.start()
        self.addCleanup(network.stop)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name).resolve()
        self.pin = Pin("1.0.14", "a" * 40, "sha256:" + "b" * 64)
        self.engine = self.new_engine()

    def new_engine(self):
        return JournaledSupervisor(SupervisorClient("t" * 32), SupervisorJournal(self.path))

    def update(self, engine=None):
        return (engine or self.engine).start("update", self.pin, backup_id="backup123", approved=True)

    def test_normal_update_and_new_client_resume(self):
        self.assertEqual(self.update()["result"], "PENDING")
        self.server.job["done"] = True
        self.assertEqual(self.new_engine().resume()["result"], "JOB_SUCCEEDED")
        self.assertEqual(self.update(self.new_engine())["result"], "JOB_SUCCEEDED")
        self.assertEqual(self.server.posts, ["/store/addons/local_sdui_ha/update"])
        self.assertNotIn("SECRET_SENTINEL", (self.path / "state.json").read_text())

    def test_response_loss_survives_restart_without_resubmission(self):
        self.server.failure = "timeout"
        self.assertEqual(self.update()["result"], "UNKNOWN")
        self.server.failure = None
        self.assertEqual(self.update(self.new_engine())["result"], "UNKNOWN")
        self.assertEqual(len(self.server.posts), 1)

    def test_crash_after_post_before_job_id_is_durable(self):
        original = self.engine.journal.write
        def crash(state):
            if state["phase"] == "PENDING":
                raise OSError("simulated disk failure")
            original(state)
        with patch.object(self.engine.journal, "write", side_effect=crash):
            with self.assertRaises(OSError):
                self.update()
        self.assertEqual(self.update(self.new_engine())["result"], "UNKNOWN")
        self.assertEqual(len(self.server.posts), 1)

    def test_crash_before_post_is_conservatively_unknown(self):
        original = self.engine.journal.write
        def crash(state):
            original(state)
            raise OSError("simulated process loss")
        with patch.object(self.engine.journal, "write", side_effect=crash):
            with self.assertRaises(OSError):
                self.update()
        self.assertEqual(self.new_engine().resume()["result"], "UNKNOWN")
        self.assertEqual(self.server.posts, [])

    def test_missing_job_and_recovery(self):
        self.update()
        self.server.response_status = 404
        self.assertEqual(self.new_engine().resume()["result"], "UNKNOWN")
        self.server.response_status = 200
        self.server.job["done"] = True
        self.assertEqual(self.new_engine().resume()["result"], "JOB_SUCCEEDED")
        self.assertEqual(len(self.server.posts), 1)

    def test_child_job_pending_and_error(self):
        self.update()
        self.server.job.update(done=True, child_jobs=[{"done": False, "errors": [], "child_jobs": []}])
        self.assertEqual(self.engine.resume()["result"], "PENDING")
        self.server.job["child_jobs"][0].update(done=True, errors=[{"message": "SECRET_SENTINEL"}])
        self.assertEqual(self.engine.resume()["result"], "JOB_FAILED")
        self.assertNotIn("SECRET_SENTINEL", (self.path / "state.json").read_text())

    def test_bad_job_is_unknown(self):
        self.update()
        self.server.job["uuid"] = "other"
        self.assertEqual(self.engine.resume()["result"], "UNKNOWN")

    def test_approval_and_operation_conflict(self):
        with self.assertRaisesRegex(ExecutorError, "approval_required"):
            self.engine.start("backup", self.pin)
        self.assertEqual(self.server.requests, [])
        self.update()
        with self.assertRaisesRegex(ExecutorError, "operation_conflict"):
            self.new_engine().start("backup", self.pin, approved=True)
        self.assertEqual(len(self.server.posts), 1)

    def test_update_preconditions(self):
        for section, key, value in ((self.server.info, "auto_update", True),
                                    (self.server.info, "build", False),
                                    (self.server.offered, "version_latest", "1.0.15"),
                                    (self.server.offered, "available", False)):
            with self.subTest(key=key):
                old = section[key]
                section[key] = value
                with self.assertRaisesRegex(ExecutorError, "supervisor_update_precondition"):
                    self.update()
                section[key] = old
        self.assertEqual(self.server.posts, [])

    def test_wrong_backup_is_rejected(self):
        self.server.backup["addons"][0]["version"] = "0.0.1"
        with self.assertRaisesRegex(ExecutorError, "supervisor_backup_invalid"):
            self.update()
        self.assertEqual(self.server.posts, [])

    def test_backup_and_restore_scope(self):
        self.engine.start("backup", self.pin, approved=True)
        body = self.server.requests[-1][2]
        self.assertEqual(body["addons"], [SLUG])
        self.assertFalse(body["homeassistant"])
        self.assertEqual(body["folders"], [])
        with tempfile.TemporaryDirectory() as folder:
            engine = JournaledSupervisor(SupervisorClient("t" * 32), SupervisorJournal(Path(folder).resolve()))
            old_pin = Pin("1.0.13", "c" * 40, "sha256:" + "d" * 64)
            engine.start("restore", old_pin, backup_id="backup123", approved=True)
        self.assertEqual(self.server.posts[-1], "/backups/backup123/restore/partial")

    def test_redirect_and_malformed_responses_never_replay(self):
        client = SupervisorClient("t" * 32)
        for status, raw in ((302, b'{}'), (200, b'not json'),
                            (200, b'x' * (MAX_RESPONSE + 1)),
                            (200, b'{"result":"error","message":"SECRET_SENTINEL"}')):
            with self.subTest(status=status, size=len(raw)):
                self.server.response_status, self.server.raw_response = status, raw
                with self.assertRaises(ExecutorError) as caught:
                    client.app_info()
                self.assertNotIn("SECRET_SENTINEL", str(caught.exception))
        self.assertEqual(len(self.server.requests), 4)
        self.assertEqual(self.server.closed, 4)

    def test_identifier_injection_rejected_before_request(self):
        with self.assertRaises(ExecutorError):
            self.engine.client.job("../core/restart")
        self.assertEqual(self.server.requests, [])

    def test_status_is_local_and_read_only(self):
        self.assertEqual(self.engine.status(), {"result": "IDLE"})
        self.assertEqual(list(self.path.iterdir()), [])
        self.assertEqual(self.server.requests, [])

    def test_parallel_access_rejected(self):
        with self.engine.journal.lock():
            with self.assertRaisesRegex(ExecutorError, "operation_busy"):
                self.update(self.new_engine())
        self.assertEqual(self.server.posts, [])

    def test_corrupt_journal_rejected_without_network(self):
        (self.path / "state.json").write_text('{"schema":1}')
        with self.assertRaisesRegex(ExecutorError, "state_invalid"):
            self.engine.resume()
        self.assertEqual(self.server.requests, [])


if __name__ == "__main__":
    unittest.main()
