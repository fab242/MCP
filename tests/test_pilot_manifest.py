"""Offline draft/asset tests; positive cryptography is tested separately."""
import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from bridge.manifest import parse_manifest
from tools.pilot_prepare_manifest import PilotError, build_manifest, load_draft, main as prepare_main
from tools.pilot_verify_signed_bundle import verify_signed

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "private-pilot"
COMMIT = "a" * 40
TAG = "v0.0.1"
RELEASE_ID = 41
ASSET_ID = 99


class DraftContractTests(unittest.TestCase):
    def setUp(self):
        self.release = load_draft((FIXTURES / "release-draft.json").read_bytes())
        self.payload = (FIXTURES / "pilot-card.js").read_bytes()

    def prepare(self, *, draft=None, artifact=None, commit=COMMIT, tag=TAG,
                release_id=RELEASE_ID, asset_id=ASSET_ID):
        return build_manifest(
            self.release if draft is None else draft,
            self.payload if artifact is None else artifact,
            tag=tag, source_commit=commit, release_id=release_id, asset_id=asset_id
        )

    def test_schema_valid_manifest_and_real_digest(self):
        obj = parse_manifest(self.prepare())
        self.assertEqual("MCP", obj["project_id"])
        self.assertEqual("fab242/MCP", obj["source_repository"])
        self.assertEqual(ASSET_ID, obj["artifact"]["asset_id"])
        self.assertEqual("sha256:" + hashlib.sha256(self.payload).hexdigest(),
                         obj["artifact"]["digest"])
        self.assertEqual("release-manifest.sigstore.json", obj["signature"]["artifact"])
        self.assertFalse(obj["activation"]["reload_required"])

    def test_output_deterministic(self):
        self.assertEqual(self.prepare(), self.prepare())
        self.assertTrue(self.prepare().endswith(b"\n"))

    def test_published_release_rejected(self):
        d = copy.deepcopy(self.release); d["draft"] = False
        with self.assertRaises(PilotError): self.prepare(draft=d)

    def test_prerelease_rejected(self):
        d = copy.deepcopy(self.release); d["prerelease"] = True
        with self.assertRaises(PilotError): self.prepare(draft=d)

    def test_unapproved_tag_rejected(self):
        with self.assertRaises(PilotError): self.prepare(tag="v0.0.2")

    def test_bad_source_sha_rejected(self):
        with self.assertRaises(PilotError): self.prepare(commit="a" * 39)

    def test_draft_wrong_commit_rejected(self):
        d = copy.deepcopy(self.release); d["target_commitish"] = "b" * 40
        with self.assertRaises(PilotError): self.prepare(draft=d)

    def test_draft_release_id_mismatch_rejected(self):
        with self.assertRaises(PilotError): self.prepare(release_id=42)

    def test_asset_id_mismatch_rejected(self):
        with self.assertRaises(PilotError): self.prepare(asset_id=100)

    def test_asset_name_state_and_size_rejected(self):
        for key,value in (("name","other.js"),("state","starter"),("size",1)):
            with self.subTest(key=key):
                d=copy.deepcopy(self.release);d["assets"][0][key]=value
                with self.assertRaises(PilotError): self.prepare(draft=d)

    def test_extra_asset_rejected(self):
        d=copy.deepcopy(self.release);d["assets"].append({"id":101,"name":"extra"})
        with self.assertRaises(PilotError): self.prepare(draft=d)

    def test_tampered_payload_rejected(self):
        with self.assertRaises(PilotError): self.prepare(artifact=self.payload+b"tamper")

    def test_missing_and_forged_github_asset_digests_rejected(self):
        for digest in (None,"sha256:"+"0"*64):
            with self.subTest(digest=digest):
                d=copy.deepcopy(self.release)
                if digest is None: del d["assets"][0]["digest"]
                else: d["assets"][0]["digest"]=digest
                with self.assertRaises(PilotError): self.prepare(draft=d)

    def test_bool_ids_rejected(self):
        with self.assertRaises(PilotError): self.prepare(release_id=True)
        with self.assertRaises(PilotError): self.prepare(asset_id=True)

    def test_duplicate_json_keys_rejected(self):
        with self.assertRaises(PilotError): load_draft(b'{"id":41,"id":42}')

    def test_oversized_artifact_rejected(self):
        with self.assertRaises(PilotError): self.prepare(artifact=b"A"*(1024*1024+1))

    def test_verified_metadata_passes_only_into_mock_orchestration(self):
        # Mock intentionally covers argument binding, NOT cryptography.
        fake=Mock()
        verify_signed(self.prepare(),b"dummy test bundle",self.release,self.payload,
                      release_id=RELEASE_ID,asset_id=ASSET_ID,tag=TAG,commit=COMMIT,
                      verifier=fake)
        fake.verify.assert_called_once()
        self.assertEqual("workflow_dispatch",fake.verify.call_args.kwargs["policy"].event)
        self.assertEqual(COMMIT,fake.verify.call_args.kwargs["source_commit"])

    def test_modified_manifest_rejected_before_cryptography(self):
        x=parse_manifest(self.prepare());x["artifact"]["digest"]="sha256:"+"0"*64
        fake=Mock()
        with self.assertRaises(PilotError):
            verify_signed(json.dumps(x).encode(),b"dummy",self.release,self.payload,
                          release_id=RELEASE_ID,asset_id=ASSET_ID,tag=TAG,commit=COMMIT,
                          verifier=fake)
        fake.verify.assert_not_called()

    def test_cli_generates_only_local_unsigned_manifest(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"release-manifest.json"
            result=prepare_main(["--release-json",str(FIXTURES/"release-draft.json"),
                                "--artifact",str(FIXTURES/"pilot-card.js"),
                                "--release-id","41","--asset-id","99",
                                "--tag",TAG,"--commit",COMMIT,"--output",str(path)])
            self.assertEqual(0,result)
            self.assertEqual(self.prepare(),path.read_bytes())

    def test_no_network_or_signing_code_in_prepare(self):
        import inspect
        from tools import pilot_prepare_manifest
        src=inspect.getsource(pilot_prepare_manifest)
        for forbidden in ("sigstore sign","requests.post(","urllib.request.urlopen(","gh release"):
            self.assertNotIn(forbidden,src)

    def test_malformed_draft_rejected(self):
        with self.assertRaises(PilotError): load_draft(b"\xff\xfe")
