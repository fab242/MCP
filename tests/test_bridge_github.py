import json
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from bridge.github_app import GitHubAppClient, GitHubError, API_ROOT


class FakeResponse:
    def __init__(self, status, content=b"", headers=None, data=None):
        self.status_code = status
        self.content = content
        self.headers = headers or {}
        self._data = data
        self.closed = False

    def json(self):
        return self._data if self._data is not None else json.loads(self.content)

    def iter_content(self, chunk_size=65536):
        yield self.content

    def close(self):
        self.closed = True


class TestGitHubClient(unittest.TestCase):
    def setUp(self):
        self.session=Mock()
        settings=SimpleNamespace(installation_id=123,app_id=456,private_key_file="/not-accessed")
        self.client=GitHubAppClient(settings, session=self.session)
        self.client._app_jwt=lambda:"offline-jwt"

    def test_scoped_token_request_and_reuse(self):
        expiry=(datetime.now(timezone.utc)+timedelta(minutes=55)).isoformat()
        self.session.post.return_value=FakeResponse(201, data={"token":"offline-token","expires_at":expiry})
        self.assertEqual("offline-token",self.client.token("fab242/MCP"))
        self.assertEqual("offline-token",self.client.token("fab242/MCP"))
        self.assertEqual(1,self.session.post.call_count)
        kwargs=self.session.post.call_args.kwargs
        self.assertEqual({"repositories":["MCP"],"permissions":{"contents":"read"}},kwargs["json"])
        self.assertFalse(kwargs["allow_redirects"])

    def test_contents_404_means_absent_and_paths_are_fixed(self):
        self.client.token=lambda _repo:"mock-install-token"
        self.session.get.return_value=FakeResponse(404)
        self.assertIsNone(self.client.get_contents("fab242/MCP","/repos/fab242/MCP/contents/ops/jobs/x.json"))
        self.session.get.return_value=FakeResponse(200,data={"type":"file"},content=b'{"type":"file"}')
        self.assertEqual({"type":"file"},self.client.get_contents("fab242/MCP","/repos/fab242/MCP/contents/ops/jobs/x.json"))
        self.session.get.return_value=FakeResponse(500)
        with self.assertRaises(GitHubError):
            self.client.get_contents("fab242/MCP","/repos/fab242/MCP/contents/ops/jobs/x.json")
        for path in ("/repos/fab242/Other/contents/x.json","/repos/fab242/MCP/contents/x.json?ref=dev"):
            with self.assertRaises(GitHubError):
                self.client.get_contents("fab242/MCP",path)

    def test_rejected_app_token_grant(self):
        self.session.post.return_value=FakeResponse(403)
        with self.assertRaises(GitHubError):
            self.client.token("fab242/MCP")

    def test_reject_untrusted_redirect(self):
        self.client.token=lambda _repo:"mock-install-token"
        self.session.get.return_value=FakeResponse(302,headers={"Location":"http://127.0.0.1/private"})
        with self.assertRaises(GitHubError):
            self.client.asset("fab242/MCP",22,64)
        self.assertEqual(1,self.session.get.call_count)

    def test_redirect_strips_authorization(self):
        self.client.token=lambda _repo:"mock-install-token"
        self.session.get.side_effect=[
            FakeResponse(302,headers={"Location":"https://release-assets.githubusercontent.com/artifact"}),
            FakeResponse(200,content=b"abc")]
        self.assertEqual(b"abc",self.client.asset("fab242/MCP",22,64))
        args=self.session.get.call_args_list
        self.assertIn("Authorization",args[0].kwargs["headers"])
        self.assertNotIn("Authorization",args[1].kwargs["headers"])
        self.assertFalse(args[1].kwargs["allow_redirects"])

    def test_size_limit(self):
        self.client.token=lambda _repo:"mock-install-token"
        self.session.get.return_value=FakeResponse(200,content=b"1234567")
        with self.assertRaises(GitHubError):
            self.client.asset("fab242/MCP",22,3)

    def test_no_arbitrary_path(self):
        self.client.token=lambda _repo:"offline-token"
        with self.assertRaises(GitHubError):
            self.client.get_json("fab242/MCP","//internal")

class TestReleaseService(unittest.TestCase):
    def setUp(self):
        import hashlib
        import tempfile
        from pathlib import Path
        from bridge.cache import VerifiedCache
        from bridge.github_releases import ReleaseService
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root=Path(__file__).resolve().parent/"fixtures"/"bridge"
        self.manifest=(root/"verified-manifest.json").read_bytes()
        self.bundle=(root/"verified-manifest.sigstore.json").read_bytes()
        self.payload=(root/"fake-payload.bin").read_bytes()
        self.release=json.loads((root/"release-response.json").read_text())
        self.github=Mock()
        self.github.asset.side_effect=lambda _repo, asset_id, _max: {
            21:self.manifest,22:self.payload,23:self.bundle}[asset_id]
        self.github.get_json.side_effect=self.get_json
        self.verifier=Mock()
        policy=SimpleNamespace(repository="fab242/spotify-flex-flow-card",
                               workflow=".github/workflows/release.yml",event="push",
                               max_asset_bytes=1024*1024)
        settings=SimpleNamespace(projects={"spotify-flex-flow-card":policy})
        self.service=ReleaseService(settings,self.github,self.verifier,VerifiedCache(self.tmp.name))

    def get_json(self,_repo,path):
        if path.endswith("/releases?per_page=20"):return [self.release]
        if "/git/ref/tags/" in path:return {"object":{"type":"commit","sha":"a"*40}}
        raise AssertionError("Unexpected mocked API path: "+path)

    def test_valid_release_metadata_with_mock_signer(self):
        data=self.service.list_releases("spotify-flex-flow-card")
        self.assertEqual(["1.2.3"],[x["version"] for x in data])
        self.verifier.verify.assert_called_once()
        self.assertEqual(self.manifest,self.verifier.verify.call_args.args[0])

    def test_verified_asset_digest(self):
        self.assertEqual(self.payload,self.service.artifact("spotify-flex-flow-card","1.2.3"))

    def test_wrong_payload_digest_rejected(self):
        from bridge.github_releases import ReleaseError
        self.github.asset.side_effect=lambda _repo, asset_id, _max: {
            21:self.manifest,22:b"altered",23:self.bundle}[asset_id]
        with self.assertRaises(ReleaseError):
            self.service.artifact("spotify-flex-flow-card","1.2.3")

    def test_unsigned_release_never_advertised(self):
        from bridge.signatures import SignatureError
        self.verifier.verify.side_effect=SignatureError("no valid signature")
        self.assertEqual([],self.service.list_releases("spotify-flex-flow-card"))

    def test_tag_commit_mismatch_hidden(self):
        self.github.get_json.side_effect=lambda _repo,path: (
            [self.release] if "/releases?" in path else
            {"object":{"type":"commit","sha":"b"*40}})
        self.assertEqual([],self.service.list_releases("spotify-flex-flow-card"))

    def test_nonstable_release_hidden(self):
        self.release["draft"]=True
        self.assertEqual([],self.service.list_releases("spotify-flex-flow-card"))
