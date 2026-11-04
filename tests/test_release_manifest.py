"""Offline contract tests: no GitHub, Home Assistant, Unraid or network calls."""

import copy
import importlib.util
import json
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'tools' / 'validate_release_manifest.py'
SPEC = importlib.util.spec_from_file_location('release_validator', SCRIPT)
validator = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(validator)
SCHEMA = validator.read_json(validator.SCHEMA)


class ReleaseContractTests(unittest.TestCase):
    def fixture(self, name, valid=True):
        group = 'valid' if valid else 'invalid'
        return validator.read_json(ROOT / 'tests' / 'fixtures' / group / name)

    def assert_valid(self, data):
        self.assertEqual([], validator.validate_manifest(data, SCHEMA))

    def assert_invalid(self, data):
        self.assertTrue(validator.validate_manifest(data, SCHEMA))

    def test_three_valid_targets(self):
        for name in ('ha-card.json', 'ha-app.json', 'unraid-oci.json'):
            with self.subTest(name=name): self.assert_valid(self.fixture(name))

    def test_three_invalid_fixtures(self):
        for name in ('path-traversal.json','missing-digest.json','unknown-target.json'):
            with self.subTest(name=name): self.assert_invalid(self.fixture(name, valid=False))

    def test_wrong_digest(self):
        data=self.fixture('ha-card.json');data['artifact']['digest']='sha256:xyz';self.assert_invalid(data)

    def test_bad_commit(self):
        data=self.fixture('ha-card.json');data['source_commit']='deadbeef';self.assert_invalid(data)

    def test_missing_signature_reference(self):
        data=self.fixture('ha-card.json');data.pop('signature');self.assert_invalid(data)

    def test_unexpected_field(self):
        data=self.fixture('ha-card.json');data['token']='leak';self.assert_invalid(data)

    def test_unsupported_schema_version(self):
        data=self.fixture('ha-card.json');data['schema_version']=2;self.assert_invalid(data)

    def test_incompatible_artifact_type(self):
        data=self.fixture('unraid-oci.json');data['target']='ha_card';self.assert_invalid(data)

    def test_incompatible_ha_image(self):
        data=self.fixture('ha-card.json');data['artifact']=self.fixture('unraid-oci.json')['artifact'];self.assert_invalid(data)

    def test_oci_image_traversal(self):
        data=self.fixture('unraid-oci.json');data['artifact']['image']='ghcr.io/fab242/../evil';self.assert_invalid(data)

    def test_missing_compatibility(self):
        data=self.fixture('ha-card.json');data['compatibility']={};self.assert_invalid(data)

    def test_rollback_needs_previous_version(self):
        data=self.fixture('ha-card.json');data['rollback'].pop('previous_version');self.assert_invalid(data)

    def test_duplicate_json_keys_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'duplicate.json';path.write_text('{"target":"ha_card","target":"ha_app"}', encoding='utf8')
            with self.assertRaisesRegex(ValueError,'duplicate JSON key'): validator.read_json(path)

    def test_cli_valid_and_invalid_exit_codes(self):
        for name, valid in [('ha-card.json',True),('missing-digest.json',False)]:
            group='valid' if valid else 'invalid'
            path=ROOT/'tests'/'fixtures'/group/name
            with self.subTest(name=name):
                proc=subprocess.run([sys.executable,str(SCRIPT),str(path)],capture_output=True,text=True,timeout=10)
                self.assertEqual(0 if valid else 1,proc.returncode,proc.stderr)
                if valid: self.assertIn('NOT signature-verified',proc.stdout)

    def test_cli_malformed_json(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'bad.json';path.write_text('{broken', encoding='utf8')
            proc=subprocess.run([sys.executable,str(SCRIPT),str(path)],capture_output=True,text=True,timeout=10)
            self.assertEqual(2,proc.returncode)

    def test_python_validator_never_needs_network(self):
        def no_network(*args,**kwargs): raise AssertionError('network usage not allowed')
        with patch.object(socket,'socket',side_effect=no_network):
            self.assert_valid(self.fixture('ha-card.json'))
            self.assert_invalid(self.fixture('missing-digest.json',False))

    def test_ci_is_read_only_and_pr_only(self):
        workflow=(ROOT/'.github/workflows/release-contract-check.yml').read_text(encoding='utf8')
        self.assertIn('  pull_request:',workflow)
        self.assertIn('  contents: read',workflow)
        self.assertNotIn('contents: write',workflow)
        self.assertNotIn('secrets.',workflow)
        self.assertNotIn('workflow_dispatch:',workflow)
        self.assertNotIn('  push:',workflow)
        self.assertNotIn('docker/build-push-action',workflow)


if __name__=='__main__':
    unittest.main()
