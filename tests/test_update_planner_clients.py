"""Clients against a real loopback HTTP server: no proxy, no redirects, bounded reads."""
import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from tools.update_planner import clients
from tools.update_planner.clients import BridgeClient, Unavailable, UnraidReadonlyClient

TOKEN = "t" * 40


class Server:
    """Routes: handler(method, path, headers, body) -> (status, body bytes, extra headers)."""

    def __init__(self, handler):
        outer = self
        self.seen = []

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                return

            def _go(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                outer.seen.append((self.command, self.path, dict(self.headers), body))
                status, data, extra = handler(self.command, self.path, self.headers, body)
                self.send_response(status)
                for k, v in extra.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            do_GET = do_POST = _go

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def js(value, status=200, extra=None):
    return status, json.dumps(value).encode(), extra or {}


class BridgeClientTests(unittest.TestCase):
    def serve(self, handler):
        s = Server(handler)
        self.addCleanup(s.close)
        return s

    def test_releases_and_bearer_header(self):
        s = self.serve(lambda m, p, h, b: js({"releases": [{"version": "1.0.0"}]}))
        self.assertEqual([{"version": "1.0.0"}], BridgeClient(s.url, TOKEN).releases("delivery"))
        method, path, headers, _ = s.seen[0]
        self.assertEqual(("GET", "/v1/projects/delivery/releases"), (method, path))
        self.assertEqual("Bearer " + TOKEN, headers["Authorization"])

    def test_candidate_present_absent_and_other_404(self):
        s = self.serve(lambda m, p, h, b: js({"candidate": {"version": "1.0.0"}}))
        self.assertEqual({"version": "1.0.0"}, BridgeClient(s.url, TOKEN).candidate("delivery"))
        s2 = self.serve(lambda m, p, h, b: js({"error": "no_pinned_candidate"}, 404))
        self.assertIsNone(BridgeClient(s2.url, TOKEN).candidate("delivery"))
        s3 = self.serve(lambda m, p, h, b: js({"error": "not_found"}, 404))
        with self.assertRaises(Unavailable) as ctx:
            BridgeClient(s3.url, TOKEN).candidate("delivery")
        self.assertEqual("bridge_unavailable", ctx.exception.code)

    def test_errors_map_to_fixed_codes_without_upstream_text(self):
        cases = ((403, "bridge_forbidden"), (502, "bridge_unavailable"), (500, "bridge_unavailable"))
        for status, code in cases:
            s = self.serve(lambda m, p, h, b, st=status: js({"error": "secret upstream text"}, st))
            with self.assertRaises(Unavailable) as ctx:
                BridgeClient(s.url, TOKEN).releases("delivery")
            self.assertEqual(code, ctx.exception.code)
            self.assertNotIn("secret", str(ctx.exception))

    def test_bad_shapes_and_non_json(self):
        for body in (b"not json", json.dumps({"releases": "x"}).encode(), json.dumps([1]).encode()):
            s = self.serve(lambda m, p, h, b, body=body: (200, body, {}))
            with self.assertRaises(Unavailable):
                BridgeClient(s.url, TOKEN).releases("delivery")

    def test_redirects_are_not_followed_and_token_never_leaves(self):
        target = self.serve(lambda m, p, h, b: js({"releases": []}))
        s = self.serve(lambda m, p, h, b: (302, b"", {"Location": target.url + "/steal"}))
        with self.assertRaises(Unavailable):
            BridgeClient(s.url, TOKEN).releases("delivery")
        self.assertEqual([], target.seen)

    def test_response_size_is_bounded(self):
        s = self.serve(lambda m, p, h, b: (200, b"x" * (clients.MAX_RESPONSE + 10), {}))
        with self.assertRaises(Unavailable) as ctx:
            BridgeClient(s.url, TOKEN).releases("delivery")
        self.assertEqual("response_too_large", ctx.exception.code)

    def test_unreachable_host_and_invalid_project(self):
        with self.assertRaises(Unavailable) as ctx:
            BridgeClient("http://127.0.0.1:9", TOKEN).releases("delivery")
        self.assertEqual("network_error", ctx.exception.code)
        for bad in ("../x", "a/b", "", None, "x" * 80):
            with self.assertRaises(Unavailable):
                BridgeClient("http://127.0.0.1:9", TOKEN).releases(bad)

    def test_environment_proxies_are_ignored(self):
        s = self.serve(lambda m, p, h, b: js({"releases": []}))
        with mock.patch.dict(os.environ, {"http_proxy": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9"}):
            self.assertEqual([], BridgeClient(s.url, TOKEN).releases("delivery"))


def mcp_handler(containers, status="ok", is_error=False, wrapped=False):
    def handler(method, path, headers, body):
        req = json.loads(body)
        if req["method"] == "initialize":
            return js({"jsonrpc": "2.0", "id": req["id"], "result": {"protocolVersion": "2025-06-18"}})
        payload = {"status": status, "data": containers}
        if wrapped:
            payload = {"result": payload}
        return js({"jsonrpc": "2.0", "id": req["id"],
                   "result": {"isError": is_error, "structuredContent": payload,
                              "content": [{"type": "text", "text": json.dumps(payload)}]}})
    return handler


class UnraidClientTests(unittest.TestCase):
    def client(self, handler):
        s = Server(handler)
        self.addCleanup(s.close)
        self.server = s
        return UnraidReadonlyClient(s.url + "/mcp", TOKEN)

    def test_containers_whitelisted_fields_only(self):
        raw = [{"id": "x" * 129, "names": ["/a"], "state": "RUNNING", "status": "Up", "image": "r/i@sha256:" + "a" * 64,
                "image_id": "sha256:" + "b" * 64, "secret": "never"}]
        result = self.client(mcp_handler(raw)).containers()
        self.assertEqual([{"names": ["/a"], "state": "RUNNING", "image": "r/i@sha256:" + "a" * 64}], result)
        self.assertEqual(["initialize", "tools/call"], [json.loads(s[3])["method"] for s in self.server.seen])
        self.assertEqual("Bearer " + TOKEN, self.server.seen[1][2]["Authorization"])

    def test_wrapped_result_and_text_fallback(self):
        raw = [{"names": ["/a"], "state": "EXITED", "image": None}]
        self.assertEqual("EXITED", self.client(mcp_handler(raw, wrapped=True)).containers()[0]["state"])

    def test_malformed_entries_are_dropped_and_values_sanitized(self):
        raw = ["x", {"names": "no"}, {"names": ["/ok", 5, "n" * 500], "state": "bad state!", "image": "i" * 400}]
        self.assertEqual([{"names": ["/ok"], "state": None, "image": None}], self.client(mcp_handler(raw)).containers())

    def test_errors_map_to_fixed_codes(self):
        for handler in (mcp_handler([], status="unavailable"), mcp_handler([], is_error=True),
                        lambda m, p, h, b: (401, b"Unauthorized", {}),
                        lambda m, p, h, b: (200, b"garbage", {}),
                        mcp_handler(["x"] * 600)):
            with self.assertRaises(Unavailable):
                self.client(handler).containers()


if __name__ == "__main__":
    unittest.main()


class BridgeContractTests(unittest.TestCase):
    """The planner client against the REAL bridge handler (PR #44), fake service only."""

    def setUp(self):
        import hashlib
        from pathlib import Path
        from bridge.api import BridgeHTTPServer
        from bridge.auth import ClientAuthorizer
        from bridge.settings import Settings
        from tools.private_release_candidate import CandidatePolicy

        self.pin = CandidatePolicy(project_id="delivery", repository="fab242/Delivery", source_commit="a" * 40,
                                   version="1.2.3", target="ha_integration", digest="sha256:" + "b" * 64,
                                   artifact_name="delivery.zip")
        parent = self

        class Service:
            def list_releases(self, project):
                return [{"project_id": project, "version": "1.2.3"}]

            def resolve_candidate(self, project, version, *, policy):
                parent.resolved = (project, version, policy)
                return {"candidate_schema": 1, "project_id": project, "version": version,
                        "deployment_authorized": False}

        auth = ClientAuthorizer([{"sha256": hashlib.sha256(TOKEN.encode()).hexdigest(),
                                  "projects": ["delivery", "unpinned"]}])
        settings = Settings(app_id=1, installation_id=1, private_key_file=Path("x"), clients_file=Path("y"),
                            cache_dir=Path("z"), projects={}, bind_port=0, candidates={"delivery": self.pin})
        self.httpd = BridgeHTTPServer(settings, authorizer=auth, service=Service())
        threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.addCleanup(lambda: (self.httpd.shutdown(), self.httpd.server_close()))
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        self.client = BridgeClient(self.url, TOKEN)

    def test_pinned_candidate_roundtrip(self):
        candidate = self.client.candidate("delivery")
        self.assertEqual("1.2.3", candidate["version"])
        self.assertIs(False, candidate["deployment_authorized"])
        self.assertIs(self.pin, self.resolved[2])

    def test_unpinned_project_is_none(self):
        self.assertIsNone(self.client.candidate("unpinned"))

    def test_releases_roundtrip(self):
        self.assertEqual("1.2.3", self.client.releases("delivery")[0]["version"])

    def test_wrong_token_and_other_project_are_forbidden(self):
        with self.assertRaises(Unavailable) as ctx:
            BridgeClient(self.url, "w" * 40).candidate("delivery")
        self.assertEqual("bridge_forbidden", ctx.exception.code)
        with self.assertRaises(Unavailable) as ctx:
            self.client.candidate("not-allowed")
        self.assertEqual("bridge_forbidden", ctx.exception.code)
