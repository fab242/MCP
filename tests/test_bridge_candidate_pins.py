"""Operator pins for planning candidates: strict, synthetic, no network."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from bridge.api import BridgeHTTPServer
from bridge.settings import ConfigurationError, Settings, load_settings
from tools.private_release_candidate import CandidatePolicy

ROOT = Path(__file__).resolve().parents[1]
SHA = "a" * 40
DIGEST = "sha256:" + "b" * 64
BASE = """
[bridge]
app_id = 123456
installation_id = 987654
bind_port = 8765

[projects.delivery]
repository = "fab242/Delivery"
workflow = ".github/workflows/release.yml"
event = "workflow_dispatch"
max_asset_bytes = 1048576
"""
PIN = """
[candidates.delivery]
version = "1.2.3"
source_commit = "%s"
target = "ha_integration"
digest = "%s"
artifact_name = "delivery.zip"
""" % (SHA, DIGEST)


class TestCandidatePins(unittest.TestCase):
    def load(self, text):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            key, clients, policy = root / "key.pem", root / "clients.json", root / "policy.toml"
            for item in (key, clients):
                item.write_text("test-only")
                item.chmod(0o600)
            policy.write_text(text)
            return load_settings(policy, environ={
                "BRIDGE_GITHUB_APP_PRIVATE_KEY_FILE": str(key),
                "BRIDGE_CLIENTS_FILE": str(clients)})

    def test_no_pin_section_means_no_candidates(self):
        self.assertEqual({}, self.load(BASE).candidates)

    def test_valid_pin_becomes_exact_policy_with_repository_from_projects(self):
        pin = self.load(BASE + PIN).candidates["delivery"]
        self.assertIs(CandidatePolicy, type(pin))
        self.assertEqual(("delivery", "fab242/Delivery", SHA, "1.2.3", "ha_integration", DIGEST, "delivery.zip"),
                         (pin.project_id, pin.repository, pin.source_commit, pin.version,
                          pin.target, pin.digest, pin.artifact_name))

    def test_pin_cannot_set_its_own_repository_or_extra_fields(self):
        for extra in ('repository = "fab242/Other"', 'project_id = "delivery"', 'note = "x"'):
            with self.assertRaises(ConfigurationError):
                self.load(BASE + PIN + extra + "\n")

    def test_pin_requires_every_field(self):
        for name in ("version", "source_commit", "target", "digest", "artifact_name"):
            text = "\n".join(l for l in PIN.splitlines() if not l.startswith(name + " ")) + "\n"
            with self.assertRaises(ConfigurationError):
                self.load(BASE + text)

    def test_pin_for_unknown_project_is_rejected(self):
        with self.assertRaises(ConfigurationError):
            self.load(BASE + PIN.replace("candidates.delivery", "candidates.other"))

    def test_invalid_pin_values_are_rejected(self):
        bad = (("1.2.3", "1.2"), (SHA, "abc"), (DIGEST, "sha256:xyz"),
               ("ha_integration", "windows"), ("delivery.zip", "../escape.zip"))
        for old, new in bad:
            with self.assertRaises(ConfigurationError, msg=old):
                self.load(BASE + PIN.replace(old, new))

    def test_candidates_must_be_a_table(self):
        with self.assertRaises(ConfigurationError):
            self.load('candidates = "x"\n' + BASE)

    def test_unknown_top_level_section_and_missing_projects_still_rejected(self):
        with self.assertRaises(ConfigurationError):
            self.load(BASE + "\n[other]\nx = 1\n")
        with self.assertRaises(ConfigurationError):
            self.load(BASE.split("[projects.delivery]")[0])

    def test_example_policy_has_no_pins(self):
        text = (ROOT / "config" / "private-pilot-policy.example.toml").read_text()
        active = [l for l in text.splitlines() if not l.lstrip().startswith("#")]
        self.assertFalse([l for l in active if "candidates" in l])
        self.assertEqual({}, self.load(text).candidates)

    def test_server_copies_pins_from_settings(self):
        pin = self.load(BASE + PIN).candidates["delivery"]
        settings = Settings(app_id=1, installation_id=1, private_key_file=Path("x"),
                            clients_file=Path("y"), cache_dir=Path("z"), projects={},
                            bind_port=0, candidates={"delivery": pin})
        server = BridgeHTTPServer(settings, authorizer=SimpleNamespace(), service=SimpleNamespace())
        try:
            self.assertEqual({"delivery": pin}, server.candidates)
            self.assertIsNot(settings.candidates, server.candidates)
        finally:
            server.server_close()


if __name__ == "__main__":
    unittest.main()
