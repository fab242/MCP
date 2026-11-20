"""mcp-operator projects_add (U8e): additive bridge policy and forwarder project list."""
import json
import stat
import tomllib
import unittest

from tests.test_mcp_operator import FakeDocker, state, tmpdir
from tools.mcp_operator.state import Applier, ClientsFile, StateError, add_projects, validate_state

POLICY = b'''[bridge]
app_id = 5708316
installation_id = 180779341

[projects.sdui-ha]
repository = "fab242/SDUI"
workflow = ".github/workflows/sdui-ha-release.yml"
event = "workflow_dispatch"
max_asset_bytes = 8388608

# U8a: owner-approved executor jobs from Git (merge = approval)
[jobs]
repository = "fab242/MCP"
directory = "ops/jobs"
'''
SPOTIFY = {"project": "ha-spotify-flex-app", "repository": "fab242/ha-spotify-flex-app",
           "workflow": ".github/workflows/release.yml", "event": "workflow_dispatch",
           "max_asset_bytes": 8388608}


class ProjectValidationTests(unittest.TestCase):
    def test_optional_and_strict(self):
        validate_state(state())  # still valid without the key
        validate_state(state(projects_add=[SPOTIFY]))
        for bad in ([dict(SPOTIFY, extra=1)], [dict(SPOTIFY, repository="other/x")],
                    [dict(SPOTIFY, workflow="../x.yml")], [dict(SPOTIFY, event="schedule")],
                    [dict(SPOTIFY, max_asset_bytes=0)], [dict(SPOTIFY, max_asset_bytes=True)],
                    [dict(SPOTIFY, project="a b")], [SPOTIFY, SPOTIFY], "x", [SPOTIFY] * 11):
            with self.subTest(bad=str(bad)[:40]), self.assertRaises(StateError):
                validate_state(state(projects_add=bad))

    def test_merge_is_additive_and_never_rewrites(self):
        after = add_projects(POLICY, [SPOTIFY], "2026-11-20-x")
        self.assertTrue(after.startswith(POLICY))
        data = tomllib.loads(after.decode())
        self.assertEqual({k: v for k, v in SPOTIFY.items() if k != "project"}, data["projects"]["ha-spotify-flex-app"])
        self.assertEqual(data["jobs"], {"repository": "fab242/MCP", "directory": "ops/jobs"})
        self.assertEqual(after, add_projects(after, [SPOTIFY], "2026-11-20-y"))  # already there: unchanged
        with self.assertRaises(StateError):
            add_projects(after, [dict(SPOTIFY, workflow=".github/workflows/other.yml")], "z")


class ProjectApplyTests(unittest.TestCase):
    def setUp(self):
        root = tmpdir(self)
        self.secure = root / "secure"
        self.secure.mkdir()
        self.clients = self.secure / "clients.json"
        self.clients.write_text(json.dumps([{"sha256": "b" * 64, "projects": ["sdui-ha"]}]))
        self.clients.chmod(0o400)
        self.key = self.secure / "app.pem"
        self.key.write_text("not a real key")
        self.key.chmod(0o400)
        self.policy = self.secure / "bridge-policy.toml"
        self.policy.write_bytes(POLICY)
        self.policy.chmod(0o640)
        self.docker = FakeDocker()
        self.docker.containers["mcp-release-bridge"]["Config"]["Env"] = [
            "BRIDGE_POLICY_FILE=/config/bridge-policy.toml", "BRIDGE_GITHUB_APP_PRIVATE_KEY_FILE=/secrets/app.pem",
            "BRIDGE_CLIENTS_FILE=/secrets/clients.json"]
        self.docker.containers["mcp-bridge-forwarder"]["Config"]["Env"] = ["A=1", "FORWARDER_PROJECTS=sdui-ha,Delivery"]
        self.backups = root / "backups"
        self.applier = Applier(self.docker, ClientsFile(self.clients, self.backups), wait=lambda s: None)

    def forwarder_env(self):
        return self.docker.containers["mcp-bridge-forwarder"]["Config"]["Env"]

    def test_adds_policy_and_forwarder_project_then_restarts(self):
        result = self.applier.apply(state(projects_add=[SPOTIFY]))
        self.assertEqual("APPLIED", result["result"], result)
        self.assertIn("ha-spotify-flex-app", tomllib.loads(self.policy.read_text())["projects"])
        self.assertEqual(0o640, stat.S_IMODE(self.policy.stat().st_mode))
        self.assertEqual(POLICY, (self.backups / "policy-2026-11-20-a.toml").read_bytes())
        self.assertIn("FORWARDER_PROJECTS=sdui-ha,Delivery,ha-spotify-flex-app", self.forwarder_env())
        self.assertIn("A=1", self.forwarder_env())
        bridge = self.docker.containers["mcp-release-bridge"]
        self.assertEqual("container:" + bridge["Id"],
                         self.docker.containers["mcp-bridge-forwarder"]["HostConfig"]["NetworkMode"])
        restarts = [entry[1] for entry in self.docker.log if entry[0] == "restart"]
        self.assertEqual("mcp-release-bridge", restarts[0])
        self.assertEqual(["policy", "mcp-bridge-forwarder"], result["changed"])
        self.assertFalse(list(self.secure.glob(".*")))  # no temporary files left

    def test_second_apply_with_same_project_changes_nothing(self):
        self.applier.apply(state(projects_add=[SPOTIFY]))
        text = self.policy.read_bytes()
        self.docker.log.clear()
        result = self.applier.apply(state(apply_id="2026-11-20-b", projects_add=[SPOTIFY]))
        self.assertEqual(("APPLIED", []), (result["result"], result["changed"]))
        self.assertEqual(text, self.policy.read_bytes())
        self.assertEqual([], self.docker.log)

    def test_bridge_loader_rejection_changes_nothing(self):
        self.key.chmod(0o644)  # the bridge loader refuses a readable key: the new policy is never written
        result = self.applier.apply(state(projects_add=[SPOTIFY]))
        self.assertEqual("FAILED", result["result"])
        self.assertEqual(POLICY, self.policy.read_bytes())
        self.assertIn("FORWARDER_PROJECTS=sdui-ha,Delivery", self.forwarder_env())

    def test_failure_after_policy_write_restores_policy_and_forwarder(self):
        self.docker.fail_start = {"mcp-bridge-forwarder"}
        before = self.docker.containers["mcp-bridge-forwarder"]["Id"]
        result = self.applier.apply(state(projects_add=[SPOTIFY]))
        self.assertEqual("FAILED", result["result"])
        self.assertEqual(POLICY, self.policy.read_bytes())
        self.assertEqual(before, self.docker.containers["mcp-bridge-forwarder"]["Id"])
        self.assertIn("policy", result["rolled_back"])

    def test_policy_name_comes_only_from_the_bridge_and_must_be_plain(self):
        self.docker.containers["mcp-release-bridge"]["Config"]["Env"][0] = "BRIDGE_POLICY_FILE=/config/../x"
        result = self.applier.apply(state(projects_add=[SPOTIFY]))
        self.assertEqual("FAILED", result["result"])
        self.assertEqual(POLICY, self.policy.read_bytes())


if __name__ == "__main__":
    unittest.main()
