"""Automatic mode of both HA executors (U8a, building block B): synthetic, loopback only."""
import contextlib
import hashlib
import io
import json
import os
import stat
import tempfile
import unittest
from unittest import mock

from tools.ha_app_executor import app
from tools.ha_executor import __main__ as cli
from tools.ha_executor.client import BridgeClient
from tools.ha_executor.core import ExecutorError
from tools.ha_executor.jobs import JobLedger, self_token, validate_job

from tests.test_ha_executor import COMMIT, FILES, Bridge, ConfigDir, candidate, code_of, make_zip, pin_for

OPERATION = "e" * 32
BRIDGE_TOKEN = "b" * 40


def job(project="sdui-ha", **changes):
    doc = {"job_schema": 1, "job_id": "job-%s-1" % project.lower(), "project_id": project,
           "action": "install", "version": "1.0.16", "source_commit": "a" * 40,
           "digest": "sha256:" + "c" * 64, "target": "ha_app", "artifact_name": "x.zip", "operation_id": ""}
    doc.update(changes)
    return doc


class DataDir:
    def __init__(self, test):
        self.dir = tempfile.TemporaryDirectory()
        test.addCleanup(self.dir.cleanup)
        self.path = os.path.realpath(self.dir.name)


class JobModuleTests(unittest.TestCase):
    def test_job_validation_restricts_actions_per_executor(self):
        self.assertEqual("install", validate_job(job(), "sdui-ha", ("install",))["action"])
        self.assertEqual(code_of(self, validate_job, job(action="abandon", operation_id=OPERATION),
                                 "sdui-ha", ("install",)), "job_action_unsupported")
        for bad in (job(project="other"), dict(job(), extra=1), job(job_schema=2), job(version="x"),
                    job(action="rollback", operation_id="xyz"), job(operation_id=OPERATION)):
            self.assertEqual(code_of(self, validate_job, bad, "sdui-ha", ("install", "rollback")),
                             "job_invalid", bad)

    def test_self_token_is_created_once_private_and_only_hashed(self):
        data = DataDir(self).path
        token, fingerprint = self_token(data)
        self.assertGreaterEqual(len(token), 43)
        self.assertEqual(fingerprint, hashlib.sha256(token.encode()).hexdigest())
        mode = stat.S_IMODE(os.stat(os.path.join(data, "bridge_token")).st_mode)
        self.assertEqual(mode, 0o600)
        self.assertEqual((token, fingerprint), self_token(data))

    def test_self_token_refuses_unsafe_files(self):
        data = DataDir(self).path
        path = os.path.join(data, "bridge_token")
        with open(path, "w") as handle:
            handle.write("x" * 50)
        os.chmod(path, 0o644)
        self.assertEqual(code_of(self, self_token, data), "data_file_unsafe")
        os.chmod(path, 0o600)
        with open(path, "w") as handle:
            handle.write("short")
        self.assertEqual(code_of(self, self_token, data), "data_file_unsafe")
        os.unlink(path)
        os.symlink("/etc/hostname", path)
        self.assertEqual(code_of(self, self_token, data), "data_file_unsafe")
        self.assertEqual(code_of(self, self_token, "relative"), "data_dir_invalid")

    def test_ledger_records_once_and_stays_bounded(self):
        ledger = JobLedger(DataDir(self).path)
        self.assertFalse(ledger.done("job-one-11"))
        ledger.record("job-one-11")
        self.assertTrue(ledger.done("job-one-11"))
        for index in range(250):
            ledger.record("job-many-%03d" % index)
        self.assertFalse(ledger.done("job-one-11"))
        self.assertTrue(ledger.done("job-many-249"))


class ClientJobTests(unittest.TestCase):
    def test_job_route_results(self):
        replies = {
            "/v1/projects/sdui-ha/job": (200, json.dumps({"job": job(), "candidate": {"a": 1}}).encode(), {}),
            "/v1/projects/none/job": (404, b"{}", {}),
            "/v1/projects/bad/job": (409, b"{}", {}),
            "/v1/projects/denied/job": (403, b"{}", {}),
            "/v1/projects/garbage/job": (200, b'{"job": 1}', {}),
        }
        bridge = Bridge(self, lambda path: replies[path])
        client = BridgeClient(bridge.url, BRIDGE_TOKEN)
        self.assertEqual((job(), {"a": 1}), client.job("sdui-ha"))
        self.assertIsNone(client.job("none"))
        self.assertEqual(code_of(self, client.job, "bad"), "job_invalid")
        self.assertEqual(code_of(self, client.job, "denied"), "bridge_forbidden")
        self.assertEqual(code_of(self, client.job, "garbage"), "bridge_unavailable")
        self.assertEqual(code_of(self, client.job, "../x"), "invalid_pin")
        self.assertTrue(all(auth == "Bearer " + BRIDGE_TOKEN for _path, auth in bridge.seen))


class FakeCoordinator:
    calls = []
    install_result = "INSTALLED"

    def __init__(self, client):
        pass

    def check(self, candidate, archive, pin):
        FakeCoordinator.calls.append(("check", pin.version))
        return {"result": "DIFFERENT"}

    def install(self, candidate, archive, pin, approved=False):
        FakeCoordinator.calls.append(("install", pin.version, approved))
        return {"result": FakeCoordinator.install_result, "operation_id": "d" * 32}

    def rollback(self, operation_id, approved=False):
        FakeCoordinator.calls.append(("rollback", operation_id, approved))
        return {"result": "ROLLED_BACK", "operation_id": operation_id}

    def resolve(self, operation_id, approved=False):
        FakeCoordinator.calls.append(("resolve", operation_id, approved))
        return {"result": "INSTALLED", "operation_id": operation_id}

    def abandon(self, operation_id, approved=False):
        FakeCoordinator.calls.append(("abandon", operation_id, approved))
        return {"result": "ABANDONED", "operation_id": operation_id}

    def status(self):
        return {"result": "IDLE"}


class FakeBridge:
    served = None
    project = "sdui-ha"
    tokens = []

    def __init__(self, url, token):
        FakeBridge.tokens.append(token)

    def job(self, project):
        assert project in ("sdui-ha", "ha-spotify-flex-app")
        return FakeBridge.served if project == FakeBridge.project else None

    def artifact(self, project, version):
        return b"zip"


def app_options(**changes):
    value = {"action": "auto", "target": "sdui-ha", "version": "", "source_commit": "", "digest": "", "operation_id": "",
             "bridge_url": "http://192.0.2.1:8766", "bridge_token": ""}
    value.update(changes)
    return value


class AppAutoTests(unittest.TestCase):
    def setUp(self):
        FakeCoordinator.calls, FakeCoordinator.install_result, FakeBridge.tokens = [], "INSTALLED", []
        FakeBridge.project = "sdui-ha"
        self.data = DataDir(self).path

    def run_app(self, served, **options):
        FakeBridge.served = served
        return app.run(app_options(**options), supervisor_token="s" * 40, bridge_factory=FakeBridge,
                       coordinator_factory=FakeCoordinator, data_dir=self.data)

    def one(self, served, **options):
        result = self.run_app(served, **options)
        self.assertEqual(1, len(result["jobs"]))
        return result, result["jobs"][0]

    def test_no_job_does_nothing(self):
        result = self.run_app(None)
        self.assertEqual(("NO_JOB", []), (result["result"], result["jobs"]))
        self.assertEqual([], FakeCoordinator.calls)

    def test_install_job_runs_once_with_own_token(self):
        result, first = self.one((job(), {"candidate": 1}))
        self.assertEqual(("AUTO_DONE", "sdui-ha", "INSTALLED", "job-sdui-ha-1", "install"),
                         (result["result"], first["project"], first["result"], first["job_id"], first["job_action"]))
        own, fingerprint = self_token(self.data)
        self.assertEqual(FakeBridge.tokens, [own])
        self.assertEqual(result["bridge_client_sha256"], fingerprint)
        self.assertEqual("ALREADY_DONE", self.one((job(), {"candidate": 1}))[1]["result"])
        self.assertEqual([("install", "1.0.16", True)], FakeCoordinator.calls)

    def test_spotify_job_runs_under_its_own_target(self):
        from tools.ha_app_executor import core, coordinator, source_swap
        seen = []

        class Recording(FakeCoordinator):
            def install(self, candidate, archive, pin, approved=False):
                seen.append((core.PROJECT, core.SLUG, source_swap.LIVE_NAME, coordinator.OPS_DIRECTORY))
                return super().install(candidate, archive, pin, approved)
        FakeBridge.project = "ha-spotify-flex-app"
        FakeBridge.served = (job(project="ha-spotify-flex-app", job_id="job-spotify-1", version="1.17.6"), {})
        result = app.run(app_options(), supervisor_token="s" * 40, bridge_factory=FakeBridge,
                         coordinator_factory=Recording, data_dir=self.data)
        self.assertEqual(("AUTO_DONE", "ha-spotify-flex-app", "INSTALLED"),
                         (result["result"], result["jobs"][0]["project"], result["jobs"][0]["result"]))
        self.assertEqual([("ha-spotify-flex-app", "local_spotify_flex", "spotify_flex", "/data/ops-ha-spotify-flex-app")], seen)
        self.assertEqual(("sdui-ha", "local_sdui_ha", "sdui_ha", "/data/ops"),
                         (core.PROJECT, core.SLUG, source_swap.LIVE_NAME, coordinator.OPS_DIRECTORY))

    def test_pending_install_is_not_recorded_and_resumes(self):
        FakeCoordinator.install_result = "PENDING"
        result, entry = self.one((job(), {}))
        self.assertEqual(("PENDING", "PENDING"), (result["result"], entry["result"]))
        FakeCoordinator.install_result = "INSTALLED"
        self.assertEqual("INSTALLED", self.one((job(), {}))[1]["result"])
        self.assertEqual("ALREADY_DONE", self.one((job(), {}))[1]["result"])
        self.assertEqual(2, len(FakeCoordinator.calls))

    def test_check_repeats_and_operations_use_the_job_operation_id(self):
        check = job(action="check", job_id="job-sdui-check")
        self.run_app((check, {}))
        self.run_app((check, {}))
        self.assertEqual([("check", "1.0.16")] * 2, FakeCoordinator.calls)
        for action in ("rollback", "resolve", "abandon"):
            self.run_app((job(action=action, operation_id=OPERATION, job_id="job-sdui-" + action), None))
            self.assertEqual((action, OPERATION, True), FakeCoordinator.calls[-1])

    def test_owner_token_still_wins_and_bad_jobs_are_refused(self):
        self.run_app(None, bridge_token=BRIDGE_TOKEN)
        self.assertEqual([BRIDGE_TOKEN], FakeBridge.tokens)
        self.assertFalse(os.path.exists(os.path.join(self.data, "bridge_token")))
        for bad in ((job(project="Delivery"), {}), (job(), None), (dict(job(), extra=1), {}),
                    (job(action="rollback", job_id="job-sdui-noop"), None)):
            result, entry = self.one(bad)
            self.assertEqual(("FAILED", "FAILED"), (result["result"], entry["result"]))
            self.assertTrue(entry["reason"])
        self.assertEqual([], FakeCoordinator.calls)
        with self.assertRaises(ExecutorError):
            app.load_options("/nonexistent")

    def test_unknown_target_option_is_refused(self):
        path = os.path.join(self.data, "options.json")
        for bad in ("other", ""):
            with open(path, "w") as handle:
                json.dump(app_options(target=bad), handle)
            with self.assertRaises(ExecutorError):
                app.load_options(path)

    def main_line(self, bridge):
        options_path = os.path.join(self.data, "options.json")
        with open(options_path, "w") as handle:
            json.dump(app_options(), handle)
        output = io.StringIO()
        env = {"EXECUTOR_OPTIONS_FILE": options_path, "SUPERVISOR_TOKEN": "s" * 40, "EXECUTOR_DATA_DIR": self.data}
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(output), \
                mock.patch.object(app, "Coordinator", FakeCoordinator), mock.patch.object(app, "BridgeClient", bridge):
            code = app.main()
        token, fingerprint = self_token(self.data)
        self.assertNotIn(token, output.getvalue())
        return code, json.loads(output.getvalue()), fingerprint

    def test_main_prints_fingerprint_never_the_token(self):
        FakeBridge.served = (job(), {})
        code, line, fingerprint = self.main_line(FakeBridge)
        self.assertEqual(0, code)
        self.assertEqual((line["result"], line["bridge_client_sha256"]), ("AUTO_DONE", fingerprint))
        self.assertEqual(line["jobs"], [{"project": "sdui-ha", "result": "INSTALLED", "job_id": "job-sdui-ha-1",
                                         "job_action": "install", "operation_id": "d" * 32}])

    def test_refused_client_still_reports_its_fingerprint(self):
        class Refusing(FakeBridge):
            def job(self, project):
                raise ExecutorError("bridge_forbidden")
        code, line, fingerprint = self.main_line(Refusing)
        self.assertEqual(1, code)
        self.assertEqual((line["result"], line["reason"], line["bridge_client_sha256"], line["jobs"]),
                         ("FAILED", "bridge_forbidden", fingerprint, []))
        self.assertEqual([], FakeCoordinator.calls)

    def test_client_allowed_for_one_project_only_is_fine(self):
        class SduiOnly(FakeBridge):
            def job(self, project):
                if project != "sdui-ha":
                    raise ExecutorError("bridge_forbidden")
                return None
        code, line, _ = self.main_line(SduiOnly)
        self.assertEqual((0, "NO_JOB"), (code, line["result"]))


class IntegrationAutoTests(unittest.TestCase):
    """Real core and real client against a loopback bridge, like the existing CLI tests."""

    def setUp(self):
        self.archive = make_zip()
        self.pin = pin_for(self.archive)
        self.config = ConfigDir(self)
        self.data = DataDir(self).path
        self.jobs = {}

        def routes(path):
            project = path.split("/")[3]
            if path.endswith("/job"):
                if project not in self.jobs:
                    return 404, b'{"error":"no_job"}', {}
                if project == "spotify-flex" and self.jobs[project] == "forbidden":
                    return 403, b"{}", {}
                found = self.jobs[project]
                body = {"job": found, "candidate": candidate(self.pin) if found["action"] != "rollback" else None}
                return 200, json.dumps(body).encode(), {}
            return 200, self.archive, {}

        self.bridge = Bridge(self, routes)

    def delivery_job(self, **changes):
        doc = {"job_schema": 1, "job_id": "delivery-0-13-3-install", "project_id": "Delivery",
               "action": "install", "version": "0.13.3", "source_commit": COMMIT, "digest": self.pin.digest,
               "target": "ha_integration", "artifact_name": "delivery-0.13.3.zip", "operation_id": ""}
        doc.update(changes)
        return doc

    def run_main(self):
        options = {"action": "auto", "project": "Delivery", "version": "", "source_commit": "", "digest": "",
                   "bridge_url": self.bridge.url, "bridge_token": ""}
        path = os.path.join(self.config.root, "options.json")
        with open(path, "w") as handle:
            json.dump(options, handle)
        output = io.StringIO()
        env = {"EXECUTOR_OPTIONS_FILE": path, "EXECUTOR_CONFIG_ROOT": self.config.root,
               "EXECUTOR_DATA_DIR": self.data}
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(output):
            code = cli.main()
        token, _ = self_token(self.data)
        self.assertNotIn(token, output.getvalue())
        return code, json.loads(output.getvalue())

    def test_install_once_then_rollback_job(self):
        self.jobs["Delivery"] = self.delivery_job()
        self.jobs["spotify-flex"] = "forbidden"
        code, result = self.run_main()
        self.assertEqual((code, result["result"]), (0, "AUTO_DONE"))
        self.assertEqual([{"project": "Delivery", "job_id": "delivery-0-13-3-install", "job_action": "install",
                           "result": "INSTALLED", "restart_required": True}], result["jobs"])
        self.assertEqual(self.config.tree(), FILES)
        code, result = self.run_main()
        self.assertEqual(result["jobs"][0]["result"], "ALREADY_DONE")
        self.jobs["Delivery"] = self.delivery_job(action="rollback", job_id="delivery-rollback-1")
        code, result = self.run_main()
        self.assertEqual(result["jobs"][0].get("reason"), None, result)
        self.assertEqual(result["jobs"][0]["result"], "ROLLED_BACK")
        code, result = self.run_main()
        self.assertEqual(result["jobs"][0]["result"], "ALREADY_DONE")

    def test_no_jobs_and_failing_job(self):
        code, result = self.run_main()
        self.assertEqual((code, result["result"], result["jobs"]), (0, "NO_JOB", []))
        self.assertRegex(result["bridge_client_sha256"], r"^[0-9a-f]{64}$")
        self.jobs["Delivery"] = self.delivery_job(source_commit="0" * 40)
        code, result = self.run_main()
        self.assertEqual((code, result["result"]), (1, "FAILED"))
        self.assertEqual(result["jobs"][0]["reason"], "candidate_pin_mismatch")
        self.jobs["Delivery"] = self.delivery_job(action="abandon", operation_id=OPERATION, job_id="delivery-abandon")
        self.assertEqual(self.run_main()[1]["jobs"][0]["reason"], "job_action_unsupported")


if __name__ == "__main__":
    unittest.main()
