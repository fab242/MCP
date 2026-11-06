"""Offline negative tests for PR-only OCI build and verification."""
from __future__ import annotations
import hashlib
import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path
from tools.check_docker_only_oci import OCIError, SOURCE, verify

ROOT = Path(__file__).resolve().parents[1]
EXPECTED = "sha256:935c3c5b12357a7e10caa9c1e6ca5692344d97cf229832ef584be2cec9fc03df"

def make_archive(file: Path, *, include_sbom=True, broken_blob=False):
    blobs = {}
    def add(value: dict) -> dict:
        raw = json.dumps(value, sort_keys=True, separators=(',', ':')).encode()
        digest = hashlib.sha256(raw).hexdigest()
        blobs["blobs/sha256/" + digest] = raw
        return {"digest": "sha256:" + digest, "size": len(raw)}

    cfg = add({"architecture": "amd64", "os": "linux",
               "config": {"User": "10001:10001",
                          "Cmd": ["python", "-m", "tools.unraid_docker_only.server"]}})
    image_desc = add({"schemaVersion": 2, "mediaType":"application/vnd.oci.image.manifest.v1+json",
                      "config": {**cfg, "mediaType":"application/vnd.oci.image.config.v1+json"},
                      "layers": []})
    layers = []
    for predicate in (["https://spdx.dev/Document"] if include_sbom else []) + [
            "https://slsa.dev/provenance/v1"]:
        stmt = add({"predicateType": predicate, "predicate": {"buildType": "unit-test"}})
        layers.append({**stmt, "mediaType": "application/vnd.in-toto+json",
                       "annotations": {"in-toto.io/predicate-type": predicate}})
    attest = add({"schemaVersion": 2, "mediaType":"application/vnd.oci.image.manifest.v1+json",
                  "config": {"mediaType":"application/vnd.oci.empty.v1+json",
                             "digest":"sha256:"+"0"*64,"size":2}, "layers": layers})
    root = {
        "schemaVersion": 2,
        "manifests": [
            {**image_desc, "mediaType":"application/vnd.oci.image.manifest.v1+json",
             "platform":{"os":"linux","architecture":"amd64"}},
            {**attest, "mediaType":"application/vnd.oci.image.manifest.v1+json",
             "platform":{"os":"unknown","architecture":"unknown"}}
        ],
    }
    blobs.update({"index.json":json.dumps(root).encode(),
                  "oci-layout":b'{"imageLayoutVersion":"1.0.0"}'})
    if broken_blob:
        first = next(k for k in blobs if k.startswith("blobs/"))
        blobs[first] = blobs[first] + b"tampered"
    with tarfile.open(file, "w") as tar:
        for name, raw in blobs.items():
            info = tarfile.TarInfo(name)
            info.size = len(raw)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(raw))

class OciVerificationTests(unittest.TestCase):
    def test_complete_local_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "image.tar"
            make_archive(path)
            digest = verify(path, "docker-only-mcp", SOURCE)
            self.assertRegex(digest, r"^sha256:[0-9a-f]{64}$")

    def test_missing_sbom_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "image.tar"
            make_archive(path, include_sbom=False)
            with self.assertRaises(OCIError):
                verify(path, "docker-only-mcp", SOURCE)

    def test_corrupted_digest_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "image.tar"
            make_archive(path, broken_blob=True)
            with self.assertRaises(OCIError):
                verify(path, "docker-only-mcp", SOURCE)

    def test_wrong_target_or_source_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "image.tar"
            make_archive(path)
            for bad_target, bad_source in [
                    ("docker-authority", SOURCE), ("docker-only-mcp", "0"*40)]:
                with self.assertRaises(OCIError):
                    verify(path, bad_target, bad_source)

    def test_workflow_is_read_only_and_never_publishes(self):
        workflow = (ROOT / ".github/workflows/docker-only-oci-verify.yml").read_text()
        self.assertIn("pull_request:", workflow)
        self.assertIn("contents: read", workflow)
        self.assertIn(SOURCE, workflow)
        self.assertIn(EXPECTED, workflow)
        self.assertIn("--target", workflow)
        for prohibited in (
            "workflow_dispatch:", "packages: write", "docker/login-action",
            "docker push", "--push", "push: true", "upload-artifact",
            "docker buildx imagetools create", "release:", "create-release"):
            with self.subTest(value=prohibited):
                self.assertNotIn(prohibited, workflow.lower())

    def test_two_targets_have_different_commands(self):
        dockerfile = (ROOT / "deploy/unraid-mcp/Dockerfile.ci-images").read_text()
        self.assertIn("FROM runtime AS docker-only-mcp", dockerfile)
        self.assertIn("FROM runtime AS docker-authority", dockerfile)
        self.assertIn('"tools.unraid_docker_only.server"', dockerfile)
        self.assertIn('"tools.unraid_docker_only.authority"', dockerfile)
        self.assertIn("USER 10001:10001", dockerfile)
        self.assertIn("USER 10002:10002", dockerfile)

if __name__ == "__main__":
    unittest.main()
