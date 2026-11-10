"""Offline tests for the second protected resource ``/planner/mcp`` (U2c).

Loopback only; never contacts claude.ai, Tailscale, Unraid or the planner.
Every token is bound to exactly one resource (``aud``); the upstream bearer of
one resource is never sent to the other.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlencode, urlsplit

from tools.mcp_oauth_gateway import core, server
from tools.mcp_oauth_gateway.core import (CLAUDE_REDIRECT_URI, AuthorizeError, ConfigError, Gateway,
                                          OAuthError, hash_passphrase, load_config)

ROOT = Path(__file__).resolve().parents[1]
PASS = "korrekte-pferde-batterie-heftklammer"
BASE = "https://unraid-mcp.example.ts.net"
MCP = BASE + "/mcp"
PLANNER = BASE + "/planner/mcp"
UNRAID_TOKEN = "u" * 64
PLANNER_TOKEN = "p" * 64
HASH = hash_passphrase(PASS, log_n=14)


def pkce():
    verifier = base64.urlsafe_b64encode(os.urandom(48)).rstrip(b"=").decode()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def env(planner=True, **overrides):
    values = {"OAUTH_PUBLIC_BASE_URL": BASE, "OAUTH_SIGNING_KEY": "ab" * 32,
              "OAUTH_ADMIN_PASSPHRASE_SCRYPT": HASH, "OAUTH_STATE_DB": "/tmp/x.sqlite3",
              "UNRAID_READONLY_MCP_TOKEN": UNRAID_TOKEN}
    if planner:
        values["PLANNER_MCP_TOKEN"] = PLANNER_TOKEN
    values.update(overrides)
    return values


class Case(unittest.TestCase):
    planner = True

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = load_config(env(self.planner, OAUTH_STATE_DB=self.tmp.name + "/state.sqlite3"))
        self.gw = Gateway(self.config, now=lambda: 1_800_000_000.0)

    def client(self):
        return self.gw.register(json.dumps({"redirect_uris": [CLAUDE_REDIRECT_URI]}).encode())["client_id"]

    def params(self, cid, challenge, resource=None):
        p = {"client_id": cid, "redirect_uri": CLAUDE_REDIRECT_URI, "response_type": "code",
             "code_challenge": challenge, "code_challenge_method": "S256", "state": "s",
             "scope": core.SCOPE}
        if resource is not None:
            p["resource"] = resource
        return p

    def issue(self, resource=None):
        cid = self.client()
        verifier, challenge = pkce()
        location = self.gw.approve(self.params(cid, challenge, resource), PASS)
        code = parse_qs(urlsplit(location).query)["code"][0]
        out = self.gw.token({"grant_type": "authorization_code", "code": code, "client_id": cid,
                             "redirect_uri": CLAUDE_REDIRECT_URI, "code_verifier": verifier})
        return cid, out


class ConfigTests(unittest.TestCase):
    def test_planner_resource_is_disabled_without_its_token(self):
        config = load_config(env(planner=False))
        self.assertFalse(config.planner_enabled)
        self.assertEqual(config.resources, (MCP,))

    def test_planner_resource_is_enabled_with_its_token(self):
        config = load_config(env())
        self.assertTrue(config.planner_enabled)
        self.assertEqual(config.resources, (MCP, PLANNER))
        self.assertEqual(config.resource, MCP)
        self.assertEqual(config.planner_resource, PLANNER)

    def test_planner_token_validation(self):
        for bad in ("short", "p" * 31, "p" * 20 + " " + "p" * 20, "p" * 40 + "\n",
                    "p" * 20 + "\t" + "p" * 20, "p" * 40 + "\u00e4", UNRAID_TOKEN):
            with self.subTest(token=bad[:8]), self.assertRaises(ConfigError):
                load_config(env(PLANNER_MCP_TOKEN=bad))


class MetadataTests(Case):
    def test_each_resource_has_its_own_metadata_and_challenge(self):
        self.assertEqual(self.gw.protected_resource_metadata()["resource"], MCP)
        self.assertEqual(self.gw.protected_resource_metadata(PLANNER)["resource"], PLANNER)
        self.assertEqual(self.gw.metadata_url_for(), BASE + "/.well-known/oauth-protected-resource")
        self.assertEqual(self.gw.metadata_url_for(PLANNER),
                         BASE + "/.well-known/oauth-protected-resource/planner/mcp")
        self.assertIn('resource_metadata="%s"' % self.gw.metadata_url_for(PLANNER),
                      self.gw.www_authenticate(None, PLANNER))
        self.assertIn('resource_metadata="%s"' % self.gw.metadata_url_for(),
                      self.gw.www_authenticate())

    def test_unknown_resource_has_no_metadata(self):
        for bad in (BASE + "/other", BASE + "/planner", "https://evil.example/planner/mcp", ""):
            with self.subTest(resource=bad), self.assertRaises(ValueError):
                self.gw.protected_resource_metadata(bad)


class DisabledPlannerTests(Case):
    planner = False

    def test_disabled_planner_is_not_a_valid_target_anywhere(self):
        cid = self.client()
        _, challenge = pkce()
        with self.assertRaises(AuthorizeError) as ctx:
            self.gw.validate_authorize(self.params(cid, challenge, PLANNER))
        self.assertEqual(ctx.exception.error, "invalid_target")
        self.assertEqual(self.gw.check_access("Bearer x", PLANNER), "invalid_token")
        with self.assertRaises(ValueError):
            self.gw.upstream_token_for(PLANNER)
        with self.assertRaises(ValueError):
            self.gw.metadata_url_for(PLANNER)

    def test_default_resource_still_works(self):
        _, tokens = self.issue()
        self.assertIsNone(self.gw.check_access("Bearer " + tokens["access_token"]))


class AudienceBindingTests(Case):
    def test_default_resource_is_the_unraid_mcp(self):
        _, tokens = self.issue()
        auth = "Bearer " + tokens["access_token"]
        self.assertIsNone(self.gw.check_access(auth, MCP))
        self.assertEqual(self.gw.check_access(auth, PLANNER), "invalid_token")

    def test_planner_token_works_only_on_the_planner(self):
        _, tokens = self.issue(PLANNER)
        auth = "Bearer " + tokens["access_token"]
        self.assertIsNone(self.gw.check_access(auth, PLANNER))
        self.assertEqual(self.gw.check_access(auth, MCP), "invalid_token")
        self.assertEqual(self.gw.check_access(auth), "invalid_token")

    def test_unknown_resource_in_check_access_is_denied(self):
        _, tokens = self.issue(PLANNER)
        self.assertEqual(self.gw.check_access("Bearer " + tokens["access_token"], BASE + "/x"),
                         "invalid_token")

    def test_authorize_rejects_unknown_resources(self):
        cid = self.client()
        _, challenge = pkce()
        for bad in (BASE + "/planner", BASE + "/planner/mcp/", "https://evil.example/planner/mcp"):
            with self.subTest(resource=bad), self.assertRaises(AuthorizeError) as ctx:
                self.gw.validate_authorize(self.params(cid, challenge, bad))
            self.assertEqual(ctx.exception.error, "invalid_target")

    def test_code_for_one_resource_cannot_be_exchanged_for_the_other(self):
        cid = self.client()
        verifier, challenge = pkce()
        location = self.gw.approve(self.params(cid, challenge, PLANNER), PASS)
        code = parse_qs(urlsplit(location).query)["code"][0]
        with self.assertRaises(OAuthError) as ctx:
            self.gw.token({"grant_type": "authorization_code", "code": code, "client_id": cid,
                           "redirect_uri": CLAUDE_REDIRECT_URI, "code_verifier": verifier,
                           "resource": MCP})
        self.assertEqual(ctx.exception.error, "invalid_target")

    def test_refresh_keeps_the_resource(self):
        cid, tokens = self.issue(PLANNER)
        refreshed = self.gw.token({"grant_type": "refresh_token", "client_id": cid,
                                   "refresh_token": tokens["refresh_token"]})
        auth = "Bearer " + refreshed["access_token"]
        self.assertIsNone(self.gw.check_access(auth, PLANNER))
        self.assertEqual(self.gw.check_access(auth, MCP), "invalid_token")

    def test_refresh_after_the_resource_was_disabled_is_denied(self):
        cid, tokens = self.issue(PLANNER)
        off = load_config(env(False, OAUTH_STATE_DB=self.tmp.name + "/state.sqlite3"))
        gw = Gateway(off, now=lambda: 1_800_000_000.0)
        with self.assertRaises(OAuthError) as ctx:
            gw.token({"grant_type": "refresh_token", "client_id": cid,
                      "refresh_token": tokens["refresh_token"]})
        self.assertEqual(ctx.exception.error, "invalid_target")

    def test_refresh_with_a_different_resource_is_denied(self):
        cid, tokens = self.issue(PLANNER)
        with self.assertRaises(OAuthError) as ctx:
            self.gw.token({"grant_type": "refresh_token", "client_id": cid,
                           "refresh_token": tokens["refresh_token"], "resource": MCP})
        self.assertEqual(ctx.exception.error, "invalid_target")

    def test_refresh_with_the_same_resource_works(self):
        cid, tokens = self.issue(PLANNER)
        out = self.gw.token({"grant_type": "refresh_token", "client_id": cid,
                             "refresh_token": tokens["refresh_token"], "resource": PLANNER})
        self.assertIsNone(self.gw.check_access("Bearer " + out["access_token"], PLANNER))

    def test_empty_resource_defaults_to_the_unraid_mcp(self):
        cid = self.client()
        _, challenge = pkce()
        params = self.params(cid, challenge, "")
        self.assertEqual(self.gw.validate_authorize(params).resource, MCP)

    def test_upstream_bearers_are_never_mixed(self):
        self.assertEqual(self.gw.upstream_token_for(MCP), UNRAID_TOKEN)
        self.assertEqual(self.gw.upstream_token_for(PLANNER), PLANNER_TOKEN)
        self.assertNotEqual(self.gw.upstream_token_for(MCP), self.gw.upstream_token_for(PLANNER))
        with self.assertRaises(ValueError):
            self.gw.upstream_token_for(BASE + "/other")

    def test_consent_page_names_the_resource(self):
        cid = self.client()
        _, challenge = pkce()
        for resource, text in ((PLANNER, "Update-Planer"), (MCP, "Unraid-MCP")):
            params = self.params(cid, challenge, resource)
            page = self.gw.consent_page(self.gw.validate_authorize(params), params)
            with self.subTest(resource=resource):
                self.assertIn(text, page)
                self.assertIn("nur lesend", page)


class Upstream(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.seen.append({"host": self.headers.get("Host"),
                                 "auth": self.headers.get("Authorization"),
                                 "path": self.path, "body": json.loads(body)})
        data = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"who": self.server.name}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class EndToEndTests(unittest.TestCase):
    planner = True

    def start_upstream(self, name):
        httpd = HTTPServer(("127.0.0.1", 0), Upstream)
        httpd.seen, httpd.name = [], name
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        return httpd

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.unraid = self.start_upstream("unraid")
        self.plan = self.start_upstream("planner")
        config = load_config(env(self.planner, OAUTH_STATE_DB=self.tmp.name + "/state.sqlite3",
                                 OAUTH_LISTEN_PORT="18080"))
        self.gw = Gateway(config)
        self.httpd = server.build_server(
            self.gw, "127.0.0.1", 0,
            upstream_url="http://127.0.0.1:%d/mcp" % self.unraid.server_address[1],
            planner_url="http://127.0.0.1:%d/mcp" % self.plan.server_address[1])
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        self.stderr = io.StringIO()
        patcher = mock.patch("sys.stderr", self.stderr)
        patcher.start()
        self.addCleanup(patcher.stop)

    def call(self, method, path, body=None, headers=None):
        req = urllib.request.Request(self.url + path, data=body, method=method)
        req.add_header("Host", "unraid-mcp.example.ts.net")
        for key, value in (headers or {}).items():
            req.add_header(key, value)
        try:
            with self.opener.open(req, timeout=10) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers), exc.read()

    def access_token(self, resource):
        cid = self.gw.register(json.dumps({"redirect_uris": [CLAUDE_REDIRECT_URI]}).encode())["client_id"]
        verifier, challenge = pkce()
        params = {"client_id": cid, "redirect_uri": CLAUDE_REDIRECT_URI, "response_type": "code",
                  "code_challenge": challenge, "code_challenge_method": "S256", "resource": resource}
        code = parse_qs(urlsplit(self.gw.approve(params, PASS)).query)["code"][0]
        return self.gw.token({"grant_type": "authorization_code", "code": code, "client_id": cid,
                              "redirect_uri": CLAUDE_REDIRECT_URI,
                              "code_verifier": verifier})["access_token"]

    def rpc(self, path, token):
        return self.call("POST", path, json.dumps({"jsonrpc": "2.0", "id": 1,
                                                   "method": "tools/list"}).encode(),
                         {"Content-Type": "application/json", "Authorization": "Bearer " + token})

    def test_planner_flow_reaches_only_the_planner_with_its_own_bearer(self):
        status, headers, _ = self.call("POST", "/planner/mcp", b"{}",
                                       {"Content-Type": "application/json"})
        self.assertEqual(status, 401)
        self.assertIn("/.well-known/oauth-protected-resource/planner/mcp",
                      headers["WWW-Authenticate"])
        status, _, body = self.call("GET", "/.well-known/oauth-protected-resource/planner/mcp")
        self.assertEqual((status, json.loads(body)["resource"]), (200, PLANNER))
        token = self.access_token(PLANNER)
        status, _, body = self.rpc("/planner/mcp", token)
        self.assertEqual((status, json.loads(body)["result"]), (200, {"who": "planner"}))
        self.assertEqual(self.unraid.seen, [])
        seen = self.plan.seen[-1]
        self.assertEqual(seen["host"], "mcp-update-planner:3000")
        self.assertEqual(seen["auth"], "Bearer " + PLANNER_TOKEN)
        self.assertEqual(seen["path"], "/mcp")
        logs = self.stderr.getvalue()
        for secret in (token, PLANNER_TOKEN, UNRAID_TOKEN, PASS):
            self.assertNotIn(secret, logs)

    def test_unraid_flow_is_unchanged_and_does_not_see_the_planner_bearer(self):
        token = self.access_token(MCP)
        status, _, body = self.rpc("/mcp", token)
        self.assertEqual((status, json.loads(body)["result"]), (200, {"who": "unraid"}))
        seen = self.unraid.seen[-1]
        self.assertEqual(seen["host"], "unraid-readonly-mcp:3000")
        self.assertEqual(seen["auth"], "Bearer " + UNRAID_TOKEN)
        self.assertEqual(self.plan.seen, [])

    def test_tokens_do_not_cross_over(self):
        planner_token = self.access_token(PLANNER)
        unraid_token = self.access_token(MCP)
        self.assertEqual(self.rpc("/mcp", planner_token)[0], 401)
        self.assertEqual(self.rpc("/planner/mcp", unraid_token)[0], 401)
        self.assertEqual(self.unraid.seen, [])
        self.assertEqual(self.plan.seen, [])

    def test_trailing_slash_and_query_do_not_reach_the_planner(self):
        token = self.access_token(PLANNER)
        self.assertEqual(self.call("POST", "/planner/mcp/", b"{}",
                                   {"Authorization": "Bearer " + token})[0], 404)
        self.assertEqual(self.plan.seen, [])
        self.rpc("/planner/mcp?x=1", token)
        self.assertEqual(self.plan.seen[-1]["path"], "/mcp")

    def test_planner_path_rules(self):
        self.assertEqual(self.call("PUT", "/planner/mcp", b"{}")[0], 405)
        self.assertEqual(self.call("GET", "/planner")[0], 404)
        self.assertEqual(self.call("POST", "/planner/mcp/x", b"{}")[0], 404)
        token = self.access_token(PLANNER)
        self.assertEqual(self.call("POST", "/planner/mcp", b"x" * (server.MAX_MCP_BODY + 1),
                                   {"Authorization": "Bearer " + token})[0], 413)
        self.assertEqual(self.plan.seen, [])


class DisabledEndToEndTests(EndToEndTests):
    planner = False

    def test_disabled_planner_is_not_found(self):
        self.assertEqual(self.call("POST", "/planner/mcp", b"{}")[0], 404)
        self.assertEqual(self.call("GET", "/.well-known/oauth-protected-resource/planner/mcp")[0], 404)
        self.assertEqual(self.call("GET", "/.well-known/oauth-protected-resource/mcp")[0], 200)
        self.assertEqual(self.plan.seen, [])

    # The inherited planner scenarios do not apply while the resource is off.
    test_planner_flow_reaches_only_the_planner_with_its_own_bearer = None
    test_tokens_do_not_cross_over = None
    test_planner_path_rules = None
    test_trailing_slash_and_query_do_not_reach_the_planner = None

    def test_unraid_flow_is_unchanged_and_does_not_see_the_planner_bearer(self):
        token = self.access_token(MCP)
        status, _, body = self.rpc("/mcp", token)
        self.assertEqual((status, json.loads(body)["result"]), (200, {"who": "unraid"}))
        self.assertEqual(self.plan.seen, [])


class SourceGuardTests(unittest.TestCase):
    def test_planner_upstream_is_a_fixed_constant(self):
        source = (ROOT / "tools/mcp_oauth_gateway/core.py").read_text()
        self.assertIn('PLANNER_UPSTREAM_URL = "http://mcp-update-planner:3000/mcp"', source)
        self.assertIn('PLANNER_UPSTREAM_HOST = "mcp-update-planner:3000"', source)
        self.assertIn('PLANNER_PATH = "/planner/mcp"', source)
        self.assertNotIn('environ.get("PLANNER_UPSTREAM', source)
        self.assertNotIn('env.get("PLANNER_UPSTREAM', source)
        self.assertEqual(source.count('env.get("PLANNER_MCP_TOKEN"'), 1)


if __name__ == "__main__":
    unittest.main()
