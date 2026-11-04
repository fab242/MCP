import json
import unittest
from pathlib import Path
from bridge.manifest import InvalidManifest, parse_manifest, candidate_bundle_name
from bridge.settings import load_settings, ConfigurationError

ROOT=Path(__file__).resolve().parent/"fixtures"/"bridge"


class TestManifestValidation(unittest.TestCase):
    def setUp(self):
        self.payload=(ROOT/"verified-manifest.json").read_bytes()

    def test_structural_manifest_validity(self):
        doc=parse_manifest(self.payload)
        self.assertEqual(doc["project_id"],"spotify-flex-flow-card")
        self.assertEqual("verified-manifest.sigstore.json",candidate_bundle_name(self.payload))

    def test_wrong_digest(self):
        bad=json.loads(self.payload)
        bad["artifact"]["digest"]="sha256:bad"
        with self.assertRaises(InvalidManifest):
            parse_manifest(json.dumps(bad).encode())

    def test_duplicate_json_keys(self):
        with self.assertRaises(InvalidManifest):
            parse_manifest(b'{"project_id":"a","project_id":"b"}')

    def test_oversize(self):
        with self.assertRaises(InvalidManifest):
            parse_manifest(b"x"*(1024*1024+1))

    def test_path_traversal_in_untrusted_signature(self):
        bad=json.loads(self.payload)
        bad["signature"]["artifact"]="../other"
        with self.assertRaises(InvalidManifest):
            candidate_bundle_name(json.dumps(bad).encode())

    def test_demo_policy_refuses_missing_secrets(self):
        with self.assertRaises(ConfigurationError):
            load_settings(Path(__file__).resolve().parents[1]/"config"/"bridge-policy.example.toml",environ={})
