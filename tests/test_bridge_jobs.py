"""Owner-approved jobs from Git (U8a, building block A): strict, synthetic, no network."""
import base64
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from bridge.api import BridgeHandler
from bridge.auth import ClientAuthorizer
from bridge.jobs import JobRejected, JobSource, job_policy, parse_job, validate_job
from bridge.settings import ConfigurationError, load_settings
from tools.private_release_candidate import CandidatePolicy

SHA = "a" * 40
DIGEST = "sha256:" + "b" * 64
OPERATION = "c" * 32


def job(**changes):
    doc = {"job_schema": 1, "job_id": "sdui-ha-1-0-16-install", "project_id": "sdui-ha",
           "action": "install", "version": "1.0.16", "source_commit": SHA, "digest": DIGEST,
           "target": "ha_app", "artifact_name": "sdui-ha-1.0.16.zip", "operation_id": ""}
    doc.update(changes)
    return doc


def encoded(doc):
    return json.dumps(doc).encode()


class ParseTests(unittest.TestCase):
    def test_valid_job_round_trips(self):
        self.assertEqual(job(), parse_job(encoded(job()), "sdui-ha"))

    def test_every_field_is_required_and_no_extra_field_is_allowed(self):
        for key in job():
            doc = job()
            del doc[key]
            with self.assertRaises(JobRejected, msg=key):
                validate_job(doc, "sdui-ha")
        with self.assertRaises(JobRejected):
            validate_job(job(extra="x"), "sdui-ha")

    def test_project_must_match_the_requested_file(self):
        with self.assertRaises(JobRejected):
            validate_job(job(), "Delivery")

    def test_invalid_values_are_rejected(self):
        bad = [dict(job_schema=2), dict(job_schema=True), dict(action="deploy"),
               dict(version="1.0"), dict(source_commit="A" * 40), dict(digest="sha256:xyz"),
               dict(job_id="short"), dict(job_id="Upper-Case-Id"), dict(version=1),
               dict(operation_id=OPERATION)]
        for change in bad:
            with self.assertRaises(JobRejected, msg=change):
                validate_job(job(**change), "sdui-ha")

    def test_operation_id_only_on_operation_actions(self):
        for action in ("rollback", "resolve", "abandon"):
            self.assertEqual(action, validate_job(job(action=action), "sdui-ha")["action"])
            self.assertEqual(action, validate_job(job(action=action, operation_id=OPERATION), "sdui-ha")["action"])
            with self.assertRaises(JobRejected):
                validate_job(job(action=action, operation_id="xyz"), "sdui-ha")

    def test_duplicate_keys_constants_size_and_encoding(self):
        raw = encoded(job())[:-1] + b', "action": "rollback"}'
        for data in (raw, b'{"job_schema": NaN}', b"x" * 9000, b"\xff\xfe", b""):
            with self.assertRaises(JobRejected):
                parse_job(data, "sdui-ha")

    def test_policy_is_validated_by_candidate_policy(self):
        pin = job_policy(job(), "fab242/SDUI")
        self.assertIsInstance(pin, CandidatePolicy)
        self.assertEqual(("fab242/SDUI", "1.0.16"), (pin.repository, pin.version))
        with self.assertRaises(Exception):
            job_policy(job(target="ha_spaceship"), "fab242/SDUI")


class FakeGitHub:
    def __init__(self, meta):
        self.meta, self.calls = meta, []

    def get_contents(self, repository, path):
        self.calls.append((repository, path))
        return self.meta


def contents(data):
    return {"type": "file", "encoding": "base64", "size": len(data),
            "content": base64.b64encode(data).decode()}


class SourceTests(unittest.TestCase):
    def test_reads_the_fixed_path_of_the_control_repository(self):
        github = FakeGitHub(contents(encoded(job())))
        self.assertEqual(job(), JobSource(github, "fab242/MCP", "ops/jobs").load("sdui-ha"))
        self.assertEqual([("fab242/MCP", "/repos/fab242/MCP/contents/ops/jobs/sdui-ha.json")], github.calls)

    def test_missing_file_means_no_job(self):
        self.assertIsNone(JobSource(FakeGitHub(None), "fab242/MCP", "ops/jobs").load("sdui-ha"))

    def test_unexpected_metadata_is_rejected(self):
        good = contents(encoded(job()))
        for meta in ({**good, "type": "dir"}, {**good, "encoding": "none"}, {**good, "size": 1},
                     {**good, "content": "!!!"}, [], {**good, "size": 10 ** 6}):
            with self.assertRaises(JobRejected):
                JobSource(FakeGitHub(meta), "fab242/MCP", "ops/jobs").load("sdui-ha")

    def test_project_and_directory_are_checked(self):
        with self.assertRaises(JobRejected):
            JobSource(FakeGitHub(None), "fab242/MCP", "ops/jobs").load("../x")
        for directory in ("../ops", "ops//jobs", "/ops", "ops/jobs/"):
            with self.assertRaises(ValueError):
                JobSource(FakeGitHub(None), "fab242/MCP", directory)


class FakeSource:
    def __init__(self, value=None, error=None):
        self.value, self.error = value, error

    def load(self, project):
        if self.error:
            raise self.error
        return self.value


class FakeService:
    def __init__(self):
        self.calls = []

    def resolve_candidate(self, project, version, *, policy):
        self.calls.append((project, version, policy))
        return {"candidate_schema": 1, "project_id": project, "version": version}


class ApiTests(unittest.TestCase):
    token = "twenty-or-more-characters-of-test-only-token"

    def server(self, source, candidates=None):
        auth = ClientAuthorizer([{"sha256": hashlib.sha256(self.token.encode()).hexdigest(),
                                  "projects": ["sdui-ha"]}])
        self.service = FakeService()
        return SimpleNamespace(authorizer=auth, service=self.service, jobs=source,
                               repositories={"sdui-ha": "fab242/SDUI"}, candidates=candidates or {})

    def call(self, server, path="/v1/projects/sdui-ha/job", token=token):
        handler = object.__new__(BridgeHandler)
        handler.path, handler.command = path, "GET"
        handler.request_version, handler.requestline = "HTTP/1.1", "GET " + path + " HTTP/1.1"
        handler.wfile, handler._headers_buffer = io.BytesIO(), []
        handler.headers = {"Authorization": "Bearer " + token} if token else {}
        handler.server = server
        handler.do_GET()
        raw = handler.wfile.getvalue()
        status = int(raw.split(b" ", 2)[1])
        return status, json.loads(raw.split(b"\r\n\r\n", 1)[1])

    def test_install_job_returns_job_and_verified_candidate(self):
        status, body = self.call(self.server(FakeSource(job())))
        self.assertEqual(200, status)
        self.assertEqual(job(), body["job"])
        self.assertEqual("1.0.16", body["candidate"]["version"])
        (project, version, policy), = self.service.calls
        self.assertEqual(("sdui-ha", "1.0.16", "fab242/SDUI"), (project, version, policy.repository))

    def test_operation_job_needs_no_candidate(self):
        status, body = self.call(self.server(FakeSource(job(action="rollback", operation_id=OPERATION))))
        self.assertEqual((200, None), (status, body["candidate"]))
        self.assertEqual([], self.service.calls)

    def test_authentication_and_project_acl_come_first(self):
        server = self.server(FakeSource(job()))
        self.assertEqual(403, self.call(server, token=None)[0])
        self.assertEqual(403, self.call(server, path="/v1/projects/Delivery/job")[0])
        self.assertEqual([], self.service.calls)

    def test_no_job_invalid_job_and_disabled_route(self):
        self.assertEqual((404, {"error": "no_job"}), self.call(self.server(FakeSource(None))))
        self.assertEqual((409, {"error": "job_invalid"}),
                         self.call(self.server(FakeSource(error=JobRejected("x")))))
        self.assertEqual((404, {"error": "jobs_disabled"}), self.call(self.server(None)))

    def test_conflicting_operator_pin_wins_over_job(self):
        other = job_policy(job(version="1.0.15"), "fab242/SDUI")
        status, body = self.call(self.server(FakeSource(job()), {"sdui-ha": other}))
        self.assertEqual((409, {"error": "job_pin_conflict"}), (status, body))
        self.assertEqual([], self.service.calls)
        same = job_policy(job(), "fab242/SDUI")
        self.assertEqual(200, self.call(self.server(FakeSource(job()), {"sdui-ha": same}))[0])

    def test_internal_errors_do_not_leak(self):
        status, body = self.call(self.server(FakeSource(error=RuntimeError("secret detail"))))
        self.assertEqual((502, {"error": "release_unavailable"}), (status, body))


BASE = """
[bridge]
app_id = 1
installation_id = 2

[projects.sdui-ha]
repository = "fab242/SDUI"
workflow = ".github/workflows/sdui-ha-release.yml"
event = "workflow_dispatch"
max_asset_bytes = 1048576
"""


class SettingsTests(unittest.TestCase):
    def load(self, text):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            key, clients, policy = root / "key.pem", root / "clients.json", root / "policy.toml"
            for item in (key, clients):
                item.write_text("test-only")
                item.chmod(0o600)
            policy.write_text(text)
            return load_settings(policy, environ={"BRIDGE_GITHUB_APP_PRIVATE_KEY_FILE": str(key),
                                                  "BRIDGE_CLIENTS_FILE": str(clients)})

    def test_jobs_section_is_optional_and_strict(self):
        self.assertIsNone(self.load(BASE).jobs)
        jobs = self.load(BASE + '[jobs]\nrepository = "fab242/MCP"\ndirectory = "ops/jobs"\n').jobs
        self.assertEqual(("fab242/MCP", "ops/jobs"), (jobs.repository, jobs.directory))
        for section in ('[jobs]\nrepository = "fab242/MCP"\n',
                        '[jobs]\nrepository = "fab242/MCP"\ndirectory = "../x"\n',
                        '[jobs]\nrepository = "not a repo"\ndirectory = "ops/jobs"\n',
                        '[jobs]\nrepository = "fab242/MCP"\ndirectory = "ops/jobs"\nref = "dev"\n'):
            with self.assertRaises(ConfigurationError, msg=section):
                self.load(BASE + section)


class ExampleTests(unittest.TestCase):
    def test_example_job_files_are_valid(self):
        root = Path(__file__).resolve().parents[1] / "ops" / "jobs"
        for path in root.glob("*.json.example"):
            project = path.name[: -len(".json.example")]
            validate_job(json.loads(path.read_text()), project)


if __name__ == "__main__":
    unittest.main()
