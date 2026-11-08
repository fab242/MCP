"""Unit-test local read-only OCI validation; no Docker or external services."""
from __future__ import annotations

import hashlib
import io
import json
import tarfile
import tempfile
import unittest
from pathlib import Path
from tools.check_readonly_oci import SOURCE, BASE, COMMAND, USER, OciError, verify

ROOT = Path(__file__).resolve().parents[1]


def archive(path, *, wrong_user=False, missing_sbom=False, corrupt=False, foreign_tool=False):
    objects = {}
    def add(raw):
        sha = hashlib.sha256(raw).hexdigest()
        objects["blobs/sha256/" + sha] = raw
        return {"digest": "sha256:" + sha, "size": len(raw)}

    def record(obj):
        return add(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode())

    layer = io.BytesIO()
    with tarfile.open(fileobj=layer, mode="w") as inner:
        for name in ("opt/unraid-readonly/tools/unraid_readonly/server.py",
                     "opt/unraid-readonly/tools/unraid_readonly/graphql.py",
                     "opt/unraid-readonly/tools/unraid_readonly/inventory.py") + (
                         ("opt/unraid-readonly/tools/unraid_docker_only/authority.py",)
                         if foreign_tool else ()
                     ):
            body = b"# source-only synthetic offline test"
            item = tarfile.TarInfo(name)
            item.size = len(body)
            inner.addfile(item, io.BytesIO(body))
    layer_desc = add(layer.getvalue())
    cfg = record({"os": "linux", "architecture": "amd64",
                  "config": {"User": "0:0" if wrong_user else USER, "Cmd": COMMAND}})
    manifest = record({"schemaVersion": 2,
                       "config": {**cfg, "mediaType": "application/vnd.oci.image.config.v1+json"},
                       "layers": [{**layer_desc, "mediaType": "application/vnd.oci.image.layer.v1.tar"}]})
    attest_layers = []
    for pred in (["https://slsa.dev/provenance/v1"] if missing_sbom else
                 ["https://slsa.dev/provenance/v1", "https://spdx.dev/Document"]):
        value = record({"predicateType": pred, "predicate": {}})
        attest_layers.append({**value, "annotations": {"in-toto.io/predicate-type": pred}})
    att = record({"schemaVersion": 2, "config": {
                  "mediaType": "application/vnd.oci.empty.v1+json",
                  "digest": "sha256:" + "0" * 64, "size": 2}, "layers": attest_layers})
    index = {"schemaVersion": 2, "manifests": [
        {**manifest, "platform": {"os": "linux", "architecture": "amd64"}},
        {**att, "platform": {"os": "unknown", "architecture": "unknown"}}]}
    objects["index.json"] = json.dumps(index).encode()
    objects["oci-layout"] = b'{"imageLayoutVersion":"1.0.0"}'
    if corrupt:
        objects["blobs/sha256/" + manifest["digest"][7:]] += b"tamper"
    with tarfile.open(path, "w") as output:
        for name, body in objects.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(body)
            output.addfile(entry, io.BytesIO(body))


class ReadonlyOciTests(unittest.TestCase):
    def test_local_archive_validates(self):
        with tempfile.TemporaryDirectory() as temp:
            p = Path(temp) / "oci.tar"
            archive(p)
            self.assertRegex(verify(p, SOURCE), r"^sha256:[0-9a-f]{64}$")

    def test_deny_wrong_user_attestation_digest_and_foreign_tool(self):
        for key in ("wrong_user", "missing_sbom", "corrupt", "foreign_tool"):
            with self.subTest(key=key), tempfile.TemporaryDirectory() as temp:
                p = Path(temp) / "oci.tar"
                archive(p, **{key: True})
                with self.assertRaises(OciError):
                    verify(p, SOURCE)
        with tempfile.TemporaryDirectory() as temp:
            p = Path(temp) / "oci.tar"
            archive(p)
            with self.assertRaises(OciError):
                verify(p, "0" * 40)

    def test_readonly_buildfile_and_lock_frozen(self):
        file = (ROOT / "deploy/unraid-mcp/Dockerfile.ci-readonly").read_text()
        lock = (ROOT / "deploy/unraid-mcp/requirements.docker-only.lock").read_text()
        self.assertIn("COPY tools/unraid_readonly", file)
        self.assertNotIn("COPY tools/unraid_docker_only", file)
        self.assertIn("USER 10001:10001", file)
        self.assertIn("--require-hashes", file)
        self.assertIn("--no-index", file)
        self.assertIn("mcp==2.0.0 --hash=sha256:", lock)
        self.assertEqual(BASE.count("@sha256:"), 1)

    def test_pr_ci_never_pushes_or_logs_into_ghcr(self):
        wf = (ROOT / ".github/workflows/read-only-oci-build-check.yml").read_text()
        self.assertIn("  pull_request:", wf)
        self.assertIn("permissions:\n  contents: read", wf)
        self.assertIn(SOURCE, wf)
        self.assertIn(BASE, wf)
        self.assertIn('type=oci,dest=/tmp/unraid-readonly-mcp.oci.tar', wf)
        for unsafe in ("  workflow_dispatch:", "packages: write", "docker/login-action",
                       "--push", "push: true", "upload-artifact", "docker push",
                       "secrets.GITHUB_TOKEN", "ghcr.io/fab242/unraid-readonly-mcp:"):
            self.assertNotIn(unsafe, wf)
        self.assertNotIn("docker run", wf)


if __name__ == "__main__":
    unittest.main()
