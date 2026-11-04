import hashlib
import io
import json
import unittest
from types import SimpleNamespace
from bridge.api import BridgeHandler
from bridge.auth import ClientAuthorizer


class FakeService:
    def __init__(self):self.calls=[]
    def list_releases(self,project):
        self.calls.append(("list",project))
        return [{"project_id":project,"version":"1.2.3"}]
    def artifact(self,project,version):
        self.calls.append(("asset",project,version))
        return b"abc"


class TestAPI(unittest.TestCase):
    def setUp(self):
        self.token="twenty-or-more-characters-of-test-only-token"
        auth=ClientAuthorizer([{"sha256":hashlib.sha256(self.token.encode()).hexdigest(),"projects":["spotify-flex-flow-card"]}])
        self.service=FakeService()
        self.server=SimpleNamespace(authorizer=auth,service=self.service)

    def call(self,path,token=None,verb="do_GET"):
        handler=object.__new__(BridgeHandler)
        handler.path=path
        handler.request_version="HTTP/1.1"
        handler.command="GET"
        handler.requestline="GET "+path+" HTTP/1.1"
        handler.wfile=io.BytesIO()
        handler._headers_buffer=[]
        handler.headers={"Authorization":"Bearer "+token} if token else {}
        handler.server=self.server
        getattr(handler,verb)()
        response=handler.wfile.getvalue()
        return response

    def test_unauthenticated_denied(self):
        reply=self.call("/v1/projects/spotify-flex-flow-card/releases")
        self.assertIn(b"forbidden",reply)
        self.assertEqual([],self.service.calls)

    def test_valid_client_lists(self):
        reply=self.call("/v1/projects/spotify-flex-flow-card/releases",self.token)
        self.assertIn(b"1.2.3",reply)
        self.assertEqual([("list","spotify-flex-flow-card")],self.service.calls)

    def test_cross_project_denied(self):
        reply=self.call("/v1/projects/haushaltsplan-dashboard/releases",self.token)
        self.assertIn(b"forbidden",reply)

    def test_binary_artifact(self):
        reply=self.call("/v1/projects/spotify-flex-flow-card/releases/1.2.3/artifact",self.token)
        self.assertIn(b"abc",reply)
        self.assertEqual([("asset","spotify-flex-flow-card","1.2.3")],self.service.calls)

    def test_put_is_disallowed(self):
        reply=self.call("/v1/projects/spotify-flex-flow-card/releases",self.token,"do_PUT")
        self.assertIn(b"method_not_allowed",reply)
        self.assertEqual([],self.service.calls)

    def test_encoded_traversal_refused(self):
        reply=self.call("/v1/projects/%2e%2e/releases",self.token)
        self.assertIn(b"bad_request",reply)

    def test_no_secret_health(self):
        reply=self.call("/v1/health")
        self.assertIn(b"running",reply)
        self.assertNotIn(b"token",reply)
