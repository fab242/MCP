import json
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from bridge.signatures import SigstoreVerifier, SignatureError

ROOT=Path(__file__).resolve().parent/"fixtures"/"bridge"


class TestSigstoreIntegration(unittest.TestCase):
    def setUp(self):
        self.manifest=(ROOT/"verified-manifest.json").read_bytes()
        self.bundle=(ROOT/"verified-manifest.sigstore.json").read_bytes()
        self.policy=SimpleNamespace(repository="fab242/spotify-flex-flow-card",
                                    workflow=".github/workflows/release.yml",event="push")

    def test_exact_pinned_workflow_and_sha_args(self):
        with patch("bridge.signatures.subprocess.run",return_value=SimpleNamespace(returncode=0)) as mock:
            SigstoreVerifier().verify(self.manifest,self.bundle,policy=self.policy,
                                      version="1.2.3",source_commit="a"*40)
            args=mock.call_args.args[0]
            self.assertIn("--offline",args)
            self.assertIn("--cert-identity",args)
            self.assertIn("https://github.com/fab242/spotify-flex-flow-card/.github/workflows/release.yml@refs/tags/v1.2.3",args)
            self.assertIn("--repository",args)
            self.assertIn("--sha",args)
            self.assertIn("a"*40,args)
            self.assertIn("--ref",args)
            self.assertIn("refs/tags/v1.2.3",args)
            self.assertIn("--trigger",args)
            self.assertEqual("push",args[args.index("--trigger")+1])
            self.assertFalse(mock.call_args.kwargs["shell"]) if "shell" in mock.call_args.kwargs else None

    def test_rejected_bad_crypto(self):
        with patch("bridge.signatures.subprocess.run",return_value=SimpleNamespace(returncode=1)):
            with self.assertRaises(SignatureError):
                SigstoreVerifier().verify(self.manifest,self.bundle,policy=self.policy,
                                          version="1.2.3",source_commit="a"*40)

    def test_sigstore_timeout_fails_closed(self):
        with patch("bridge.signatures.subprocess.run",side_effect=subprocess.TimeoutExpired("sigstore",5)):
            with self.assertRaises(SignatureError):
                SigstoreVerifier().verify(self.manifest,self.bundle,policy=self.policy,
                                          version="1.2.3",source_commit="a"*40)

    def test_real_sigstore_cli_rejects_bundle_signed_for_different_file(self):
        # Bundle is genuine sigstore-python upstream v3 sample, but it was
        # signed over DIFFERENT bytes and a different identity; MUST reject.
        with self.assertRaises(SignatureError):
            SigstoreVerifier(timeout=20).verify(self.manifest,self.bundle,
                                                 policy=self.policy,version="1.2.3",source_commit="a"*40)

    def test_missing_bundle_rejected_without_subprocess(self):
        with patch("bridge.signatures.subprocess.run") as mock:
            with self.assertRaises(SignatureError):
                SigstoreVerifier().verify(self.manifest,b"",policy=self.policy,
                                          version="1.2.3",source_commit="a"*40)
            mock.assert_not_called()
