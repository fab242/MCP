"""Real offline Sigstore-positive test; never mock the verifier's crypto result.

The public upstream fixture is explicitly NOT a trusted private release.
Run via the existing pull_request-only workflow.
"""
from __future__ import annotations

import hashlib
import subprocess
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from bridge.signatures import SigstoreVerifier, SignatureError


ROOT = Path(__file__).resolve().parent / "fixtures" / "sigstore-positive"
PAYLOAD = ROOT / "bundle_v3_github.whl"
BUNDLE = ROOT / "bundle_v3_github.whl.sigstore"

REPO = "trailofbits/rfc8785.py"
WORKFLOW = ".github/workflows/release.yml"
COMMIT = "d8b4a6445f38c48b9137a8099706d9b8073146e4"
VERSION = "0.1.2"
EVENT = "release"
IDENTITY = f"https://github.com/{REPO}/{WORKFLOW}@refs/tags/v{VERSION}"
EXPECTED_SHA256 = "c4e92e9ecc828bef2aa7dba1de8ac983511f7532a0df11c770d39099a25cf201"


class RealSigstorePositiveTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.payload = PAYLOAD.read_bytes()
        cls.bundle = BUNDLE.read_bytes()

    def policy(self, repository=REPO, workflow=WORKFLOW, event=EVENT):
        return SimpleNamespace(repository=repository, workflow=workflow, event=event)

    def verify(self, *, payload=None, bundle=None, policy=None, version=VERSION, commit=COMMIT):
        SigstoreVerifier(timeout=40).verify(
            self.payload if payload is None else payload,
            self.bundle if bundle is None else bundle,
            policy=self.policy() if policy is None else policy,
            version=version,
            source_commit=commit,
        )

    def test_01_exact_signed_binary_sha256(self):
        self.assertEqual(9172, len(self.payload))
        self.assertEqual(EXPECTED_SHA256, hashlib.sha256(self.payload).hexdigest())
        self.assertGreater(len(self.bundle), 0)

    def test_02_real_sigstore_cli_positive_without_mocks(self):
        command = [
            sys.executable, "-m", "sigstore", "verify", "github", "--offline",
            "--bundle", str(BUNDLE),
            "--cert-identity", IDENTITY,
            "--repository", REPO,
            "--sha", COMMIT,
            "--ref", "refs/tags/v" + VERSION,
            "--trigger", EVENT,
            str(PAYLOAD),
        ]
        result = subprocess.run(
            command, stdin=subprocess.DEVNULL, text=True,
            capture_output=True, timeout=60, check=False
        )
        self.assertEqual(
            0, result.returncode,
            f"Real Sigstore CLI failed (no success mock). stderr: {result.stderr[-1800:]}",
        )

    def test_03_bridge_wrapper_accepts_real_signature(self):
        self.verify()  # must return without raising SignatureError

    def test_04_tampered_binary_rejected(self):
        changed = bytearray(self.payload)
        changed[-1] ^= 0x01
        with self.assertRaises(SignatureError):
            self.verify(payload=bytes(changed))

    def test_05_wrong_signer_repository_rejected(self):
        with self.assertRaises(SignatureError):
            self.verify(policy=self.policy(repository="fab242/MCP"))

    def test_06_wrong_workflow_rejected(self):
        with self.assertRaises(SignatureError):
            self.verify(policy=self.policy(workflow=".github/workflows/other.yml"))

    def test_07_wrong_commit_rejected(self):
        with self.assertRaises(SignatureError):
            self.verify(commit="0" * 40)

    def test_08_wrong_tag_rejected(self):
        with self.assertRaises(SignatureError):
            self.verify(version="0.1.3")

    def test_09_wrong_trigger_rejected(self):
        with self.assertRaises(SignatureError):
            self.verify(policy=self.policy(event="push"))

    def test_10_empty_bundle_rejected(self):
        with self.assertRaises(SignatureError):
            self.verify(bundle=b"")

    def test_11_damaged_bundle_rejected(self):
        with self.assertRaises(SignatureError):
            self.verify(bundle=self.bundle[: min(len(self.bundle), 32)])

    def test_12_fixture_is_never_private_release_credential(self):
        self.assertNotEqual(REPO, "fab242/MCP")
        self.assertTrue(IDENTITY.startswith("https://github.com/trailofbits/"))


if __name__ == "__main__":
    unittest.main()
