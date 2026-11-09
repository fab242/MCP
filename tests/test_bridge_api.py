import hashlib
import io
import json
import unittest
from types import SimpleNamespace
from bridge.api import BridgeHandler
from bridge.auth import ClientAuthorizer


class FakeService:
    def __init__(self):self.calls=[];self.fail=False
    def list_releases(self,project):
        self.calls.append(("list",project))
        return [{"project_id":project,"version":"1.2.3"}]
    def artifact(self,project,version):
        self.calls.append(("asset",project,version))
        return b"abc"
    def resolve_candidate(self,project,version,*,policy):
        self.calls.append(("candidate",project,version,policy))
        if self.fail:raise RuntimeError("internal secret detail")
        return {"candidate_schema":1,"project_id":project,"version":version,"deployment_authorized":False}


class TestAPI(unittest.TestCase):
    def setUp(self):
        self.token="twenty-or-more-characters-of-test-only-token"
        auth=ClientAuthorizer([{"sha256":hashlib.sha256(self.token.encode()).hexdigest(),"projects":["spotify-flex-flow-card"]}])
        self.service=FakeService()
        self.pin=SimpleNamespace(version="1.2.3",project_id="spotify-flex-flow-card")
        self.server=SimpleNamespace(authorizer=auth,service=self.service,
                                    candidates={"spotify-flex-flow-card":self.pin})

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

    def test_candidate_requires_authentication_and_project_acl(self):
        self.assertIn(b"forbidden",self.call("/v1/projects/spotify-flex-flow-card/candidate"))
        self.assertIn(b"forbidden",self.call("/v1/projects/haushaltsplan-dashboard/candidate",self.token))
        self.assertEqual([],self.service.calls)

    def test_candidate_uses_only_the_operator_pin(self):
        reply=self.call("/v1/projects/spotify-flex-flow-card/candidate",self.token)
        self.assertIn(b"200 OK",reply)
        self.assertIn(b'"deployment_authorized": false',reply)
        self.assertEqual([("candidate","spotify-flex-flow-card","1.2.3",self.pin)],self.service.calls)
        self.assertIs(self.pin,self.service.calls[0][3])

    def test_candidate_without_pin_is_not_found_and_never_resolved(self):
        self.server.candidates={}
        reply=self.call("/v1/projects/spotify-flex-flow-card/candidate",self.token)
        self.assertIn(b"404",reply)
        self.assertIn(b"no_pinned_candidate",reply)
        self.assertEqual([],self.service.calls)

    def test_pin_existence_is_not_revealed_to_unauthorized_callers(self):
        self.server.candidates={}
        self.assertIn(b"forbidden",self.call("/v1/projects/haushaltsplan-dashboard/candidate",self.token))
        self.assertNotIn(b"no_pinned_candidate",self.call("/v1/projects/haushaltsplan-dashboard/candidate"))

    def test_candidate_caller_cannot_choose_version_or_policy(self):
        for path in ("/v1/projects/spotify-flex-flow-card/candidate/1.2.4",
                     "/v1/projects/spotify-flex-flow-card/candidate/"+"a"*40+"/sha256:"+"b"*64,
                     "/v1/projects/spotify-flex-flow-card/releases/1.2.4/candidate"):
            self.assertIn(b"404",self.call(path,self.token))
        self.assertIn(b"bad_request",self.call("/v1/projects/spotify-flex-flow-card/candidate?version=9.9.9",self.token))
        self.assertEqual([],self.service.calls)

    def test_candidate_errors_do_not_leak_details(self):
        self.service.fail=True
        reply=self.call("/v1/projects/spotify-flex-flow-card/candidate",self.token)
        self.assertIn(b"502",reply)
        self.assertIn(b"release_unavailable",reply)
        self.assertNotIn(b"secret",reply)

    def test_candidate_is_read_only(self):
        for verb in ("do_POST","do_PUT","do_PATCH","do_DELETE"):
            reply=self.call("/v1/projects/spotify-flex-flow-card/candidate",self.token,verb)
            self.assertIn(b"method_not_allowed",reply)
        self.assertEqual([],self.service.calls)

    def test_server_without_candidate_attribute_has_no_pin(self):
        del self.server.candidates
        self.assertIn(b"no_pinned_candidate",self.call("/v1/projects/spotify-flex-flow-card/candidate",self.token))
