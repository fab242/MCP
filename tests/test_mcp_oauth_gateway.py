"""Offline tests for the single-user OAuth gateway (stdlib only, loopback only).

Never contacts claude.ai, Tailscale or Unraid. The end-to-end test runs the
real stdlib HTTP server on 127.0.0.1 against a fake upstream MCP.
"""
from __future__ import annotations

import base64
import contextlib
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
from tools.mcp_oauth_gateway.__main__ import main as cli_main
from tools.mcp_oauth_gateway.core import (CLAUDE_REDIRECT_URI, AuthorizeError, ConfigError, Gateway,
                                          OAuthError, RefreshStore, hash_passphrase, load_config,
                                          verify_passphrase)

ROOT = Path(__file__).resolve().parents[1]
PASS = "korrekte-pferde-batterie-heftklammer"
BASE = "https://unraid-mcp.example.ts.net"
UPSTREAM_TOKEN = "u" * 64
HASH = hash_passphrase(PASS, log_n=14)


def pkce():
    verifier = base64.urlsafe_b64encode(os.urandom(48)).rstrip(b"=").decode()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def env(**overrides):
    values = {"OAUTH_PUBLIC_BASE_URL": BASE, "OAUTH_SIGNING_KEY": "ab" * 32,
              "OAUTH_ADMIN_PASSPHRASE_SCRYPT": HASH, "OAUTH_STATE_DB": "/tmp/x.sqlite3",
              "UNRAID_READONLY_MCP_TOKEN": UPSTREAM_TOKEN}
    values.update(overrides)
    return values


class Clock:
    def __init__(self, t=1_800_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class GatewayCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = load_config(env(OAUTH_STATE_DB=self.tmp.name + "/state.sqlite3"))
        self.clock = Clock()
        self.gw = Gateway(self.config, now=self.clock)

    def client(self):
        return self.gw.register(json.dumps({"redirect_uris": [CLAUDE_REDIRECT_URI],
                                            "client_name": "Claude",
                                            "token_endpoint_auth_method": "none"}).encode())["client_id"]

    def params(self, client_id, challenge, **extra):
        p = {"client_id": client_id, "redirect_uri": CLAUDE_REDIRECT_URI, "response_type": "code",
             "code_challenge": challenge, "code_challenge_method": "S256", "state": "st-1",
             "scope": core.SCOPE, "resource": BASE + "/mcp"}
        p.update(extra)
        return {k: v for k, v in p.items() if v is not None}

    def code_for(self, client_id, challenge):
        location = self.gw.approve(self.params(client_id, challenge), PASS)
        query = parse_qs(urlsplit(location).query)
        self.assertEqual(query["state"], ["st-1"])
        self.assertEqual(query["iss"], [BASE])
        return query["code"][0]

    def tokens(self):
        cid = self.client()
        verifier, challenge = pkce()
        code = self.code_for(cid, challenge)
        out = self.gw.token({"grant_type": "authorization_code", "code": code, "client_id": cid,
                             "redirect_uri": CLAUDE_REDIRECT_URI, "code_verifier": verifier})
        return cid, out


class PassphraseAndConfigTests(unittest.TestCase):
    def test_scrypt_roundtrip_and_rejections(self):
        self.assertTrue(verify_passphrase(HASH, PASS))
        self.assertFalse(verify_passphrase(HASH, PASS + "x"))
        self.assertFalse(verify_passphrase(HASH, ""))
        with self.assertRaises(ConfigError):
            hash_passphrase("zu-kurz")
        for bad in ("", "scrypt:15:8:1:aa", "bcrypt:15:8:1:aaaaaaaaaaaaaaaaaaaaaa:bbbb",
                    HASH.replace("scrypt:14", "scrypt:10")):
            with self.assertRaises(ConfigError):
                core.parse_passphrase_hash(bad)

    def test_config_validation(self):
        self.assertEqual(load_config(env()).resource, BASE + "/mcp")
        bad = [{"OAUTH_PUBLIC_BASE_URL": "http://unraid-mcp.example.ts.net"},
               {"OAUTH_PUBLIC_BASE_URL": BASE + "/mcp"},
               {"OAUTH_PUBLIC_BASE_URL": BASE + ":8443"},
               {"OAUTH_PUBLIC_BASE_URL": "https://Unraid-MCP.example.ts.net"},
               {"OAUTH_PUBLIC_BASE_URL": "https://user@unraid-mcp.example.ts.net"},
               {"OAUTH_SIGNING_KEY": "ab" * 16}, {"OAUTH_SIGNING_KEY": "zz" * 32},
               {"OAUTH_ADMIN_PASSPHRASE_SCRYPT": "plain"},
               {"UNRAID_READONLY_MCP_TOKEN": "short"},
               {"OAUTH_STATE_DB": "relative.sqlite3"},
               {"OAUTH_LISTEN_HOST": "192.168.0.83"}, {"OAUTH_LISTEN_PORT": "80"}]
        for override in bad:
            with self.subTest(override=override), self.assertRaises(ConfigError):
                load_config(env(**override))

    def test_cli_hash_passphrase_appends_0600_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, "gateway.env")
            with mock.patch("getpass.getpass", side_effect=[PASS, PASS]), \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(cli_main(["hash-passphrase", "--append-to", target]), 0)
            self.assertNotIn(PASS, out.getvalue())
            line = Path(target).read_text().strip()
            self.assertTrue(line.startswith("OAUTH_ADMIN_PASSPHRASE_SCRYPT=scrypt:15:8:1:"))
            self.assertNotIn(PASS, line)
            self.assertEqual(os.stat(target).st_mode & 0o777, 0o600)
            self.assertTrue(verify_passphrase(line.split("=", 1)[1], PASS))
            with mock.patch("getpass.getpass", side_effect=[PASS, PASS + "x"]), \
                    contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(cli_main(["hash-passphrase", "--append-to", target]), 2)


class MetadataAndRegistrationTests(GatewayCase):
    def test_metadata_matches_claude_requirements(self):
        prm = self.gw.protected_resource_metadata()
        self.assertEqual(prm["resource"], BASE + "/mcp")
        self.assertEqual(prm["authorization_servers"], [BASE])
        asm = self.gw.authorization_server_metadata()
        self.assertEqual(asm["issuer"], BASE)
        self.assertEqual(asm["code_challenge_methods_supported"], ["S256"])
        self.assertEqual(asm["token_endpoint_auth_methods_supported"], ["none"])
        self.assertEqual(asm["registration_endpoint"], BASE + "/register")
        self.assertNotIn("client_id_metadata_document_supported", asm)
        self.assertIn('resource_metadata="%s/.well-known/oauth-protected-resource"' % BASE,
                      self.gw.www_authenticate())

    def test_registration_only_claude_callback_and_public_clients(self):
        out = self.gw.register(json.dumps({"redirect_uris": [CLAUDE_REDIRECT_URI]}).encode())
        self.assertEqual(out["redirect_uris"], [CLAUDE_REDIRECT_URI])
        self.assertEqual(out["token_endpoint_auth_method"], "none")
        bad = [b"not json", b"[]", json.dumps({}).encode(),
               json.dumps({"redirect_uris": ["https://evil.example/cb"]}).encode(),
               json.dumps({"redirect_uris": [CLAUDE_REDIRECT_URI, "http://localhost:1/cb"]}).encode(),
               json.dumps({"redirect_uris": [CLAUDE_REDIRECT_URI],
                           "token_endpoint_auth_method": "client_secret_basic"}).encode(),
               json.dumps({"redirect_uris": [CLAUDE_REDIRECT_URI],
                           "grant_types": ["client_credentials"]}).encode()]
        for body in bad:
            with self.subTest(body=body), self.assertRaises(OAuthError):
                self.gw.register(body)

    def test_client_id_is_tamper_evident_and_key_bound(self):
        cid = self.client()
        _, challenge = pkce()
        self.gw.validate_authorize(self.params(cid, challenge))
        forged = cid[:-2] + ("AA" if not cid.endswith("AA") else "BB")
        other = Gateway(load_config(env(OAUTH_SIGNING_KEY="cd" * 32,
                                        OAUTH_STATE_DB=self.tmp.name + "/o.sqlite3")))
        for gateway, value in ((self.gw, forged), (other, cid), (self.gw, "c.e30.AAAA")):
            with self.assertRaises(AuthorizeError) as ctx:
                gateway.validate_authorize(self.params(value, challenge))
            self.assertIsNone(ctx.exception.redirect)


class AuthorizeTests(GatewayCase):
    def test_unverified_redirect_never_receives_error(self):
        cid = self.client()
        _, challenge = pkce()
        with self.assertRaises(AuthorizeError) as ctx:
            self.gw.validate_authorize(self.params(cid, challenge, redirect_uri="https://evil.example/cb"))
        self.assertIsNone(ctx.exception.redirect)

    def test_redirectable_errors(self):
        cid = self.client()
        _, challenge = pkce()
        cases = {"unsupported_response_type": {"response_type": "token"},
                 "invalid_request": {"code_challenge_method": "plain"},
                 "invalid_scope": {"scope": "mcp:write"},
                 "invalid_target": {"resource": "https://evil.example/mcp"}}
        for error, override in cases.items():
            with self.subTest(error=error), self.assertRaises(AuthorizeError) as ctx:
                self.gw.validate_authorize(self.params(cid, challenge, **override))
            query = parse_qs(urlsplit(ctx.exception.redirect).query)
            self.assertTrue(ctx.exception.redirect.startswith(CLAUDE_REDIRECT_URI + "?"))
            self.assertEqual(query["error"], [error])
            self.assertEqual(query["state"], ["st-1"])
        with self.assertRaises(AuthorizeError) as ctx:
            self.gw.validate_authorize(self.params(cid, None))
        self.assertIn("error=invalid_request", ctx.exception.redirect)

    def test_consent_page_escapes_and_names_redirect_host(self):
        cid = self.client()
        _, challenge = pkce()
        params = self.params(cid, challenge, state='"><script>x</script>')
        page = self.gw.consent_page(self.gw.validate_authorize(params), params)
        self.assertIn("<strong>claude.ai</strong>", page)
        self.assertNotIn("<script>", page)
        self.assertIn('type="password" name="passphrase"', page)

    def test_wrong_passphrase_and_lockout(self):
        cid = self.client()
        _, challenge = pkce()
        params = self.params(cid, challenge)
        for _ in range(core.MAX_FAILURES):
            with self.assertRaises(AuthorizeError) as ctx:
                self.gw.approve(params, "falsch-falsch-falsch-falsch")
            self.assertEqual(ctx.exception.error, "access_denied")
            self.assertIsNone(ctx.exception.redirect)
        self.assertTrue(self.gw.locked())
        with self.assertRaises(AuthorizeError) as ctx:
            self.gw.approve(params, PASS)
        self.assertEqual(ctx.exception.error, "temporarily_unavailable")
        self.clock.t += core.LOCKOUT_SECONDS + 1
        self.assertIn("code=", self.gw.approve(params, PASS))


class OpenCodeRedirectTests(GatewayCase):
    URI = "http://127.0.0.1:19876/callback"

    def gateway(self):
        config = load_config(env(OAUTH_STATE_DB=self.tmp.name + "/opencode.sqlite3",
                                 OAUTH_OPENCODE_REDIRECT_URI=self.URI))
        return Gateway(config, now=self.clock)

    def test_config_validation(self):
        self.assertEqual(load_config(env(OAUTH_OPENCODE_REDIRECT_URI=self.URI)).opencode_redirect_uri,
                         self.URI)
        for bad in ("https://127.0.0.1:19876/callback",
                    "http://192.168.0.5:19876/callback",
                    "http://127.0.0.1:80/callback",
                    "http://127.0.0.1:19876/other",
                    "http://127.0.0.1:19876/callback?x=1",
                    "http://user@127.0.0.1:19876/callback"):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                load_config(env(OAUTH_OPENCODE_REDIRECT_URI=bad))

    def test_loopback_is_rejected_without_explicit_configuration(self):
        with self.assertRaises(OAuthError):
            self.gw.register(json.dumps({"redirect_uris": [self.URI]}).encode())

    def test_configured_loopback_registers_and_completes_flow(self):
        gw = self.gateway()
        cid = gw.register(json.dumps({"redirect_uris": [self.URI]}).encode())["client_id"]
        verifier, challenge = pkce()
        params = {"client_id": cid, "redirect_uri": self.URI, "response_type": "code",
                  "code_challenge": challenge, "code_challenge_method": "S256",
                  "state": "st-opencode", "scope": core.SCOPE, "resource": BASE + "/mcp"}
        location = gw.approve(params, PASS)
        self.assertTrue(location.startswith(self.URI + "?"))
        self.assertEqual(parse_qs(urlsplit(location).query)["state"], ["st-opencode"])
        code = parse_qs(urlsplit(location).query)["code"][0]
        out = gw.token({"grant_type": "authorization_code", "code": code, "client_id": cid,
                        "redirect_uri": self.URI, "code_verifier": verifier})
        self.assertTrue(out["access_token"])
        with self.assertRaises(AuthorizeError):
            gw.validate_authorize(dict(params, redirect_uri="http://127.0.0.1:19877/callback"))


class TokenTests(GatewayCase):
    def test_full_code_exchange_and_single_use(self):
        cid = self.client()
        verifier, challenge = pkce()
        code = self.code_for(cid, challenge)
        form = {"grant_type": "authorization_code", "code": code, "client_id": cid,
                "redirect_uri": CLAUDE_REDIRECT_URI, "code_verifier": verifier}
        out = self.gw.token(form)
        self.assertEqual(out["token_type"], "Bearer")
        self.assertEqual(out["scope"], core.SCOPE)
        self.assertIsNone(self.gw.check_access("Bearer " + out["access_token"]))
        with self.assertRaises(OAuthError) as ctx:
            self.gw.token(form)
        self.assertEqual(ctx.exception.error, "invalid_grant")

    def test_code_rejections(self):
        cid = self.client()
        other_cid = self.client()
        verifier, challenge = pkce()
        for name, mutate in (("verifier", {"code_verifier": pkce()[0]}),
                             ("redirect", {"redirect_uri": "https://evil.example/cb"}),
                             ("client", {"client_id": other_cid}),
                             ("resource", {"resource": "https://evil.example/mcp"})):
            code = self.code_for(cid, challenge)
            form = {"grant_type": "authorization_code", "code": code, "client_id": cid,
                    "redirect_uri": CLAUDE_REDIRECT_URI, "code_verifier": verifier}
            form.update(mutate)
            with self.subTest(name=name), self.assertRaises(OAuthError):
                self.gw.token(form)
        code = self.code_for(cid, challenge)
        self.clock.t += core.CODE_TTL + 1
        with self.assertRaises(OAuthError):
            self.gw.token({"grant_type": "authorization_code", "code": code, "client_id": cid,
                           "redirect_uri": CLAUDE_REDIRECT_URI, "code_verifier": verifier})
        with self.assertRaises(OAuthError) as ctx:
            self.gw.token({"grant_type": "authorization_code", "client_id": "bogus"})
        self.assertEqual(ctx.exception.status, 401)
        with self.assertRaises(OAuthError) as ctx:
            self.gw.token({"grant_type": "client_credentials", "client_id": cid})
        self.assertEqual(ctx.exception.error, "unsupported_grant_type")

    def test_refresh_rotation_and_reuse_revokes_family(self):
        cid, first = self.tokens()
        second = self.gw.token({"grant_type": "refresh_token", "client_id": cid,
                                "refresh_token": first["refresh_token"]})
        self.assertNotEqual(second["refresh_token"], first["refresh_token"])
        third = self.gw.token({"grant_type": "refresh_token", "client_id": cid,
                               "refresh_token": second["refresh_token"]})
        with self.assertRaises(OAuthError) as ctx:
            self.gw.token({"grant_type": "refresh_token", "client_id": cid,
                           "refresh_token": first["refresh_token"]})
        self.assertIn("reuse", ctx.exception.description)
        with self.assertRaises(OAuthError):
            self.gw.token({"grant_type": "refresh_token", "client_id": cid,
                           "refresh_token": third["refresh_token"]})

    def test_refresh_bound_to_client_and_expiry_and_persisted_as_hash(self):
        cid, first = self.tokens()
        with self.assertRaises(OAuthError):
            self.gw.token({"grant_type": "refresh_token", "client_id": self.client(),
                           "refresh_token": first["refresh_token"]})
        raw = Path(self.config.state_db).read_bytes()
        self.assertNotIn(first["refresh_token"].encode(), raw)
        restarted = Gateway(self.config, now=self.clock)
        self.clock.t += core.REFRESH_TTL + 1
        with self.assertRaises(OAuthError):
            restarted.token({"grant_type": "refresh_token", "client_id": cid,
                             "refresh_token": first["refresh_token"]})

    def test_refresh_survives_restart(self):
        cid, first = self.tokens()
        restarted = Gateway(self.config, now=self.clock)
        out = restarted.token({"grant_type": "refresh_token", "client_id": cid,
                               "refresh_token": first["refresh_token"]})
        self.assertIsNone(restarted.check_access("Bearer " + out["access_token"]))

    def test_access_token_checks(self):
        _, out = self.tokens()
        token = out["access_token"]
        self.assertEqual(self.gw.check_access(None), "")
        self.assertEqual(self.gw.check_access("Basic abc"), "")
        self.assertEqual(self.gw.check_access("Bearer " + token[:-3] + "AAA"), "invalid_token")
        self.assertEqual(self.gw.check_access("Bearer " + "c" + token[1:]), "invalid_token")
        other = Gateway(load_config(env(OAUTH_PUBLIC_BASE_URL="https://other.example.ts.net",
                                        OAUTH_STATE_DB=self.tmp.name + "/o.sqlite3")), now=self.clock)
        self.assertEqual(other.check_access("Bearer " + token), "invalid_token")
        self.clock.t += core.ACCESS_TTL + 1
        self.assertEqual(self.gw.check_access("Bearer " + token), "invalid_token")


class FakeUpstream(BaseHTTPRequestHandler):
    seen: list = []

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        FakeUpstream.seen.append({"host": self.headers.get("Host"),
                                  "auth": self.headers.get("Authorization"),
                                  "origin": self.headers.get("Origin"),
                                  "protocol": self.headers.get("MCP-Protocol-Version"),
                                  "body": json.loads(body)})
        data = json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"ok": True}}).encode()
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


class EndToEndHttpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        FakeUpstream.seen = []
        self.upstream = HTTPServer(("127.0.0.1", 0), FakeUpstream)
        threading.Thread(target=self.upstream.serve_forever, daemon=True).start()
        self.addCleanup(self.upstream.server_close)
        self.addCleanup(self.upstream.shutdown)
        config = load_config(env(OAUTH_STATE_DB=self.tmp.name + "/state.sqlite3",
                                 OAUTH_LISTEN_PORT="18080"))
        self.gw = Gateway(config)
        self.httpd = server.build_server(
            self.gw, "127.0.0.1", 0,
            upstream_url="http://127.0.0.1:%d/mcp" % self.upstream.server_address[1])
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        self.stderr = io.StringIO()
        patcher = mock.patch("sys.stderr", self.stderr)
        patcher.start()
        self.addCleanup(patcher.stop)

    def call(self, method, path, body=None, headers=None, host="unraid-mcp.example.ts.net"):
        req = urllib.request.Request(self.url + path, data=body, method=method)
        req.add_header("Host", host)
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with self.opener.open(req, timeout=10) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers), exc.read()

    def form(self, path, data):
        return self.call("POST", path, urlencode(data).encode(),
                         {"Content-Type": "application/x-www-form-urlencoded"})

    def test_full_claude_flow_and_forwarding(self):
        status, headers, body = self.call("POST", "/mcp", b"{}", {"Content-Type": "application/json"})
        self.assertEqual(status, 401)
        self.assertIn("resource_metadata=", headers["WWW-Authenticate"])
        status, _, body = self.call("GET", "/.well-known/oauth-protected-resource/mcp")
        self.assertEqual(json.loads(body)["resource"], BASE + "/mcp")
        status, _, body = self.call("GET", "/.well-known/oauth-authorization-server")
        self.assertEqual(json.loads(body)["token_endpoint"], BASE + "/token")
        status, _, body = self.call("POST", "/register",
                                    json.dumps({"redirect_uris": [CLAUDE_REDIRECT_URI]}).encode(),
                                    {"Content-Type": "application/json"})
        self.assertEqual(status, 201)
        cid = json.loads(body)["client_id"]
        verifier, challenge = pkce()
        params = {"client_id": cid, "redirect_uri": CLAUDE_REDIRECT_URI, "response_type": "code",
                  "code_challenge": challenge, "code_challenge_method": "S256", "state": "xyz",
                  "resource": BASE + "/mcp"}
        status, headers, body = self.call("GET", "/authorize?" + urlencode(params))
        self.assertEqual(status, 200)
        self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
        self.assertIn(b"Freigabe-Passphrase", body)
        status, _, body = self.form("/authorize", dict(params, passphrase="falsch-falsch-falsch"))
        self.assertEqual(status, 401)
        self.assertIn("Passphrase falsch".encode(), body)
        status, headers, _ = self.form("/authorize", dict(params, passphrase=PASS))
        self.assertEqual(status, 303)
        location = headers["Location"]
        self.assertTrue(location.startswith(CLAUDE_REDIRECT_URI + "?"))
        code = parse_qs(urlsplit(location).query)["code"][0]
        status, headers, body = self.form("/token", {
            "grant_type": "authorization_code", "code": code, "client_id": cid,
            "redirect_uri": CLAUDE_REDIRECT_URI, "code_verifier": verifier})
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        tokens = json.loads(body)
        status, headers, body = self.call(
            "POST", "/mcp", json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode(),
            {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
             "Authorization": "Bearer " + tokens["access_token"], "Origin": "https://claude.ai",
             "MCP-Protocol-Version": "2025-11-25"})
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["result"], {"ok": True})
        seen = FakeUpstream.seen[-1]
        self.assertEqual(seen["host"], "unraid-readonly-mcp:3000")
        self.assertEqual(seen["auth"], "Bearer " + UPSTREAM_TOKEN)
        self.assertIsNone(seen["origin"])
        self.assertEqual(seen["protocol"], "2025-11-25")
        logs = self.stderr.getvalue()
        for secret in (code, tokens["access_token"], tokens["refresh_token"], PASS, UPSTREAM_TOKEN):
            self.assertNotIn(secret, logs)
        self.assertIn("POST /token 200", logs)

    def test_http_level_rejections(self):
        self.assertEqual(self.call("GET", "/.well-known/oauth-authorization-server",
                                   host="evil.example")[0], 421)
        self.assertEqual(self.call("GET", "/")[0], 404)
        self.assertEqual(self.call("GET", "/token")[0], 404)
        self.assertEqual(self.call("PUT", "/mcp", b"{}")[0], 405)
        self.assertEqual(self.call("POST", "/token", b"{}", {"Content-Type": "application/json"})[0], 415)
        self.assertEqual(self.call("POST", "/mcp", b"x" * (server.MAX_MCP_BODY + 1),
                                   {"Authorization": "Bearer x"})[0], 401)
        status, _, body = self.call("GET", "/authorize?client_id=bogus&redirect_uri=https://evil.example/")
        self.assertEqual(status, 400)
        self.assertNotIn(b"evil.example", body)
        self.assertEqual(self.call("GET", "/authorize?a=1&a=2")[0], 400)
        status, _, body = self.form("/token", {"grant_type": "refresh_token", "client_id": "x"})
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(body)["error"], "invalid_client")

    def test_oversized_authorized_body_rejected(self):
        cid = self.gw.register(json.dumps({"redirect_uris": [CLAUDE_REDIRECT_URI]}).encode())["client_id"]
        verifier, challenge = pkce()
        params = {"client_id": cid, "redirect_uri": CLAUDE_REDIRECT_URI, "response_type": "code",
                  "code_challenge": challenge, "code_challenge_method": "S256"}
        code = parse_qs(urlsplit(self.gw.approve(params, PASS)).query)["code"][0]
        access = self.gw.token({"grant_type": "authorization_code", "code": code, "client_id": cid,
                                "redirect_uri": CLAUDE_REDIRECT_URI,
                                "code_verifier": verifier})["access_token"]
        status = self.call("POST", "/mcp", b"x" * (server.MAX_MCP_BODY + 1),
                           {"Authorization": "Bearer " + access})[0]
        self.assertEqual(status, 413)
        self.assertEqual(FakeUpstream.seen, [])


class SourceGuardTests(unittest.TestCase):
    def test_stdlib_only_and_fixed_upstream(self):
        allowed = {"__future__", "argparse", "base64", "getpass", "hashlib", "hmac", "html", "json",
                   "os", "re", "secrets", "sqlite3", "sys", "threading", "time", "dataclasses",
                   "typing", "urllib", "http"}
        for path in (ROOT / "tools/mcp_oauth_gateway").glob("*.py"):
            for line in path.read_text().splitlines():
                stripped = line.strip()
                if stripped.startswith("import ") or (stripped.startswith("from ")
                                                      and " import " in stripped):
                    module = stripped.split()[1]
                    if module.startswith("."):
                        continue
                    with self.subTest(path=path.name, line=stripped):
                        self.assertIn(module.split(".")[0], allowed)
        source = (ROOT / "tools/mcp_oauth_gateway/core.py").read_text()
        self.assertIn('UPSTREAM_URL = "http://unraid-readonly-mcp:3000/mcp"', source)
        self.assertIn('CLAUDE_REDIRECT_URI = "https://claude.ai/api/mcp/auth_callback"', source)
        self.assertNotIn("UPSTREAM_URL\", ", source)
        self.assertNotIn("environ.get(\"UPSTREAM", source)


if __name__ == "__main__":
    unittest.main()
