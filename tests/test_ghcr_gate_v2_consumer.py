"""Synthetic, zero-network tests for the v2 consumer gate (preflight/push/after)
and the deliberately empty issuer trust pin.

Signing seeds are PUBLIC TEST MATERIAL. GitHub API responses, run records and
Actions environment values are fabricated in-memory. No dispatch, push or
real credential.
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import io
import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tools import ghcr_gate_v2 as gate
from tools import ghcr_handoff_v2 as v2
from tools import ghcr_inventory_evidence as evidence
from tools import ghcr_repo_view as view
from tools import ghcr_trust as trust

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "synthetic-token-never-real"
NOW = 1_800_000_000  # 2027-01-15T08:00:00Z
SHA = "a" * 40
P_ID, Q_ID = 42_000_000_001, 42_000_000_009
NONCE = "d" * 32
DIGEST = "sha256:" + "c" * 64
KEY_ID = "synthetic-gate-signer"
SIGNER = Ed25519PrivateKey.from_private_bytes(
    hashlib.sha256(b"public MCP synthetic gate v2 seed").digest())
ROGUE = Ed25519PrivateKey.from_private_bytes(
    hashlib.sha256(b"public MCP synthetic gate v2 rogue seed").digest())
TRUSTED = {KEY_ID: SIGNER.public_key().public_bytes(
    encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw)}
API = "https://api.github.com/repos/fab242/MCP/actions/"
PACKAGE_API = "https://api.github.com/users/fab242/packages/container/"


def run_json(**changes) -> dict:
    data = {
        "id": Q_ID, "run_attempt": 1,
        "path": ".github/workflows/ghcr-readonly-private-publish.yml",
        "head_sha": SHA, "head_branch": "main", "event": "workflow_dispatch",
        "status": "in_progress", "conclusion": None,
        "created_at": "2027-01-15T07:58:00Z", "updated_at": "2027-01-15T07:59:00Z",
        "repository": {"full_name": "fab242/MCP"}, "pull_requests": [],
    }
    data.update(changes)
    return data


def p_json(**changes) -> dict:
    data = {"id": P_ID, "path": ".github/workflows/ghcr-readonly-token-preflight.yml",
            "status": "completed", "conclusion": "success",
            "created_at": "2027-01-15T07:50:00Z", "updated_at": "2027-01-15T07:51:00Z"}
    data.update(changes)
    return run_json(**data)


def signed(mode="bootstrap", key=SIGNER, p=None, **changes) -> str:
    p_record = v2.parse_run_record(p or p_json())
    claims = {
        "repository": "fab242/MCP", "namespace": "fab242",
        "package": "unraid-readonly-mcp", "source_sha": SHA, "mode": mode,
        "stage": "before", "run_id": p_record.run_id,
        "run_attempt": p_record.run_attempt,
        "challenge": v2.derive_challenge(p_record), "nonce": NONCE,
        "checked_at": NOW - 60, "expires_at": NOW + 200,
        "identity_verified": True, "inventory_complete": True,
        "controls": {"unraid-docker-authority": "private",
                     "unraid-docker-only-mcp": "private"},
        "result": "absent" if mode == "bootstrap" else "private", "digest": None,
    }
    claims.update(changes)
    envelope = {"schema_version": 1, "algorithm": "Ed25519", "key_id": KEY_ID,
                "claims": claims}
    signature = key.sign(evidence.SIGNATURE_DOMAIN + evidence._canonical(envelope))
    envelope["signature"] = base64.urlsafe_b64encode(signature).rstrip(b"=").decode()
    return evidence._canonical(envelope).decode("ascii")


def consumer_env(mode="bootstrap", **changes) -> dict:
    prefix = ("AUTHORIZE_FIRST_PRIVATE_READONLY_GHCR_" if mode == "bootstrap"
              else "AUTHORIZE_PRIVATE_READONLY_GHCR_")
    env = {
        "GITHUB_REPOSITORY": "fab242/MCP", "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_WORKFLOW_REF":
            "fab242/MCP/.github/workflows/ghcr-readonly-private-publish.yml@refs/heads/main",
        "GITHUB_RUN_ID": str(Q_ID), "GITHUB_RUN_ATTEMPT": "1", "GITHUB_SHA": SHA,
        "SOURCE_SHA": SHA, "CONFIRMATION": prefix + SHA,
        "CHALLENGE_RUN_ID": str(P_ID), "EVIDENCE": signed(mode),
        "DIGEST": DIGEST, "GH_TOKEN": TOKEN, "PACKAGE": view.TARGET,
    }
    env.update(changes)
    return {key: value for key, value in env.items() if value is not None}


class FakeResponse:
    def __init__(self, payload):
        self._body = json.dumps(payload).encode()
        self.status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, limit=-1):
        return self._body if limit < 0 else self._body[:limit]


class FakeGitHub:
    """Routes the exact fixed URLs used by run_records and repo_view."""

    def __init__(self, *, q=None, p=None, listing=None, target="404", packages=None,
                 fail=None):
        self.q = q or run_json()
        self.p = p or p_json()
        self.listing = listing if listing is not None else [self.q]
        self.packages = {name: "private" for name in view.CONTROLS}
        self.packages.update({name: "private" for name in view.PACKAGES
                              if name not in view.CONTROLS})
        self.packages[view.TARGET] = target
        self.packages.update(packages or {})
        self.fail = fail or {}
        self.urls = []

    def __call__(self, request, timeout=None):
        url = request.full_url
        self.urls.append(url)
        assert request.get_header("Authorization") == "Bearer " + TOKEN
        for marker, code in self.fail.items():
            if marker in url:
                raise HTTPError(url, code, "x", {}, io.BytesIO(b'{"message":"detail"}'))
        if url.startswith(PACKAGE_API):
            name = url[len(PACKAGE_API):]
            state = self.packages[name]
            if state == "404":
                raise HTTPError(url, 404, "nf", {}, io.BytesIO(b"{}"))
            return FakeResponse({"name": name, "package_type": "container",
                                 "visibility": state, "owner": {"login": "fab242"},
                                 "repository": {"full_name": "fab242/MCP"}})
        if url == API + "runs/" + str(self.q["id"]) + "?exclude_pull_requests=true":
            return FakeResponse(self.q)
        if url == API + "runs/" + str(P_ID) + "?exclude_pull_requests=true":
            return FakeResponse(self.p)
        if url.startswith(API + "workflows/ghcr-readonly-private-publish.yml/runs?"):
            return FakeResponse({"total_count": len(self.listing),
                                 "workflow_runs": self.listing})
        raise AssertionError("unexpected URL")


def run_main(argv, env, github, trusted=TRUSTED, now=NOW):
    out, err = io.StringIO(), io.StringIO()
    if argv[:1] and argv[0] in ("preflight", "push", "after") and "--package" not in argv:
        argv = list(argv) + ["--package", view.TARGET]
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = gate.main(argv, env=env, opener=github, trusted=trusted, clock=lambda: now)
    return code, out.getvalue(), err.getvalue()


APPROVED_KEY_ID = "fab242-ghcr-issuer-2026-11"
APPROVED_PUBLIC_KEY = bytes.fromhex(
    "7aaf22222dfc9df78b3b3e01f6d50a21721016615b4dee2c7bee1f95e66203be")
APPROVED_FINGERPRINT = "be146bf55951c0d91ef6a07efc15878fef6782bd5d89d59ebe44c0a9c3b53039"
SIGSTORE_APPROVER_FINGERPRINT = (
    "cfd978f03831869739119286ea3243db271683d99420850b5a4284c0915028cd")


class TrustPinTests(unittest.TestCase):
    def test_exactly_the_approved_issuer_key_is_pinned_and_immutable(self):
        pinned = trust.trusted_issuers()
        self.assertEqual(dict(pinned), {APPROVED_KEY_ID: APPROVED_PUBLIC_KEY})
        self.assertEqual(hashlib.sha256(pinned[APPROVED_KEY_ID]).hexdigest(),
                         APPROVED_FINGERPRINT)
        self.assertEqual(dict(trust._PINNED_FINGERPRINTS),
                         {APPROVED_KEY_ID: APPROVED_FINGERPRINT})
        with self.assertRaises(TypeError):
            pinned["x"] = b"\0" * 32  # type: ignore[index]

    def test_pinned_key_is_neither_a_test_key_nor_the_sigstore_approver(self):
        from tools import pilot_verify_approval
        self.assertEqual(pilot_verify_approval.TRUSTED_APPROVER_ED25519_PUBLIC_KEY_SHA256,
                         SIGSTORE_APPROVER_FINGERPRINT)
        self.assertNotEqual(APPROVED_FINGERPRINT, SIGSTORE_APPROVER_FINGERPRINT)
        test_seeds = (b"public MCP synthetic gate v2 seed",
                      b"public MCP synthetic gate v2 rogue seed",
                      b"public MCP synthetic issuer seed",
                      b"public MCP synthetic handoff v2 seed",
                      b"public MCP synthetic handoff seed v1")
        for seed in test_seeds:
            with self.subTest(seed=seed):
                public = Ed25519PrivateKey.from_private_bytes(
                    hashlib.sha256(seed).digest()).public_key().public_bytes(
                    encoding=serialization.Encoding.Raw,
                    format=serialization.PublicFormat.Raw)
                self.assertNotEqual(public, APPROVED_PUBLIC_KEY)

    def test_empty_pin_still_fails_closed_without_network(self):
        with patch.dict(trust._PINNED, {}, clear=True), \
                patch.dict(trust._PINNED_FINGERPRINTS, {}, clear=True):
            for purpose in ("preflight", "push"):
                with self.subTest(purpose=purpose):
                    github = FakeGitHub()
                    code, out, err = run_main([purpose, "--mode", "bootstrap"],
                                              consumer_env(), github, trusted=None)
                    self.assertEqual((code, out), (1, ""))
                    self.assertEqual(err.strip(), "GHCR gate denied: NO_TRUSTED_ISSUER")
                    self.assertEqual(github.urls, [])

    def test_default_gate_rejects_evidence_not_signed_by_the_pinned_key(self):
        for purpose in ("preflight", "push"):
            with self.subTest(purpose=purpose):
                github = FakeGitHub()
                code, out, err = run_main([purpose, "--mode", "bootstrap"],
                                          consumer_env(), github, trusted=None)
                self.assertEqual((code, out), (1, ""))
                self.assertEqual(err.strip(), "GHCR gate denied: HANDOFF_EVIDENCE_DENIED")

    def test_fingerprint_mismatch_or_incomplete_pin_is_rejected(self):
        cases = [
            ({APPROVED_KEY_ID: APPROVED_PUBLIC_KEY}, {APPROVED_KEY_ID: "0" * 64}),
            ({APPROVED_KEY_ID: APPROVED_PUBLIC_KEY}, {}),
            ({}, {APPROVED_KEY_ID: APPROVED_FINGERPRINT}),
            ({APPROVED_KEY_ID: APPROVED_PUBLIC_KEY},
             {APPROVED_KEY_ID: APPROVED_FINGERPRINT.upper()}),
            ({APPROVED_KEY_ID: bytes(32)}, {APPROVED_KEY_ID: APPROVED_FINGERPRINT}),
        ]
        for pinned, fingerprints in cases:
            with self.subTest(pinned=list(pinned), fingerprints=list(fingerprints.values())):
                with patch.dict(trust._PINNED, pinned, clear=True), \
                        patch.dict(trust._PINNED_FINGERPRINTS, fingerprints, clear=True):
                    with self.assertRaises(trust.TrustDenied):
                        trust.trusted_issuers()
                    code, _, err = run_main(["preflight", "--mode", "bootstrap"],
                                            consumer_env(), FakeGitHub(), trusted=None)
                self.assertEqual(code, 1)
                self.assertEqual(err.strip(), "GHCR gate denied: INVALID_TRUST_PIN")

    def test_invalid_pin_is_rejected(self):
        for bad in ({"Bad Id": b"\0" * 32}, {"ok-id": b"short"}, {"ok-id": "x" * 32}):
            with self.subTest(bad=list(bad)):
                prints = {key: hashlib.sha256(value).hexdigest()
                          if isinstance(value, bytes) else "0" * 64
                          for key, value in bad.items()}
                with patch.dict(trust._PINNED, bad, clear=True), \
                        patch.dict(trust._PINNED_FINGERPRINTS, prints, clear=True):
                    with self.assertRaises(trust.TrustDenied):
                        trust.trusted_issuers()
                    code, _, err = run_main(["preflight", "--mode", "bootstrap"],
                                            consumer_env(), FakeGitHub(), trusted=None)
                self.assertEqual(code, 1)
                self.assertEqual(err.strip(), "GHCR gate denied: INVALID_TRUST_PIN")


class VerifyHappyPathTests(unittest.TestCase):
    def test_preflight_and_push_for_both_modes(self):
        for mode, target, expected in (("bootstrap", "404", v2.BOOTSTRAP_OK),
                                       ("publish", "private", v2.PUBLISH_OK)):
            for purpose in ("preflight", "push"):
                with self.subTest(mode=mode, purpose=purpose):
                    env = consumer_env(mode)
                    github = FakeGitHub(target=target)
                    code, out, err = run_main([purpose, "--mode", mode], env, github)
                    self.assertEqual((code, err), (0, ""))
                    self.assertEqual(out.splitlines()[0],
                                     "GHCR_GATE_V2=" + purpose + "/" + mode + "/" + view.TARGET + ":" + expected)
                    self.assertNotIn(env["EVIDENCE"], out)
                    self.assertNotIn(NONCE, out)
                    self.assertNotIn(TOKEN, out)

    def test_fetch_order_and_listing_filter(self):
        github = FakeGitHub()
        run_main(["preflight", "--mode", "bootstrap"], consumer_env(), github)
        self.assertEqual(github.urls[0], API + "runs/" + str(Q_ID) + "?exclude_pull_requests=true")
        self.assertEqual(github.urls[1], API + "runs/" + str(P_ID) + "?exclude_pull_requests=true")
        self.assertTrue(github.urls[2].endswith("&created=%3E%3D2027-01-15T07:50:00Z"))
        self.assertEqual(sorted(u[len(PACKAGE_API):] for u in github.urls[3:]),
                         sorted(view.PACKAGES))

    def test_preflight_twice_then_push_in_same_run(self):
        env = consumer_env()
        for argv in (["preflight", "--mode", "bootstrap"], ["preflight", "--mode", "bootstrap"],
                     ["push", "--mode", "bootstrap"]):
            with self.subTest(argv=argv):
                self.assertEqual(run_main(argv, env, FakeGitHub())[0], 0)


class VerifyDenialTests(unittest.TestCase):
    def assertDenied(self, argv, env, github, code, *, network=True, **kwargs):
        rc, out, err = run_main(argv, env, github, **kwargs)
        self.assertEqual((rc, out), (1, ""))
        self.assertEqual(err.strip(), "GHCR gate denied: " + code)
        self.assertNotIn(TOKEN, err)
        self.assertNotIn(NONCE, err)
        if not network:
            self.assertEqual(github.urls, [])

    def test_input_validation_happens_before_network(self):
        argv = ["preflight", "--mode", "bootstrap"]
        cases = {
            "WRONG_WORKFLOW": {"GITHUB_WORKFLOW_REF":
                "fab242/MCP/.github/workflows/ghcr-readonly-token-preflight.yml@refs/heads/main"},
            "WRONG_REF": {"GITHUB_REF": "refs/heads/feature"},
            "SOURCE_SHA_MISMATCH": {"SOURCE_SHA": "b" * 40},
            "APPROVAL_DENIED": {"CONFIRMATION": "AUTHORIZE_PRIVATE_READONLY_GHCR_" + SHA},
            "INVALID_CHALLENGE_RUN_ID": {"CHALLENGE_RUN_ID": "0"},
        }
        for code, change in cases.items():
            with self.subTest(code=code):
                self.assertDenied(argv, consumer_env(**change), FakeGitHub(), code,
                                  network=False)
        for value in (None, "", "0x1", "1 2", "1" * 21):
            with self.subTest(challenge_run_id=value):
                self.assertDenied(argv, consumer_env(CHALLENGE_RUN_ID=value), FakeGitHub(),
                                  "INVALID_CHALLENGE_RUN_ID", network=False)
        for value in (None, "", "[]", "x" + signed(), signed() + "\n",
                      signed()[:-1] + "\u00e9}", "{" + "a" * 8192 + "}"):
            with self.subTest(evidence=str(value)[:20]):
                self.assertDenied(argv, consumer_env(EVIDENCE=value), FakeGitHub(),
                                  "INVALID_EVIDENCE_INPUT", network=False)

    def test_consumer_api_record_must_match_environment(self):
        argv = ["preflight", "--mode", "bootstrap"]
        self.assertDenied(argv, consumer_env(), FakeGitHub(q=run_json(run_attempt=2)),
                          "CONSUMER_ENV_MISMATCH")
        self.assertDenied(argv, consumer_env(), FakeGitHub(q=run_json(head_sha="e" * 40)),
                          "CONSUMER_ENV_MISMATCH")

    def test_push_is_denied_on_reattempt(self):
        env = consumer_env(GITHUB_RUN_ATTEMPT="2")
        github = FakeGitHub(q=run_json(run_attempt=2))
        self.assertEqual(run_main(["preflight", "--mode", "bootstrap"], env, github)[0], 0)
        self.assertDenied(["push", "--mode", "bootstrap"], env, FakeGitHub(q=run_json(run_attempt=2)),
                          "HANDOFF_CONSUMER_REATTEMPT_DENIED")

    def test_handoff_failures_map_to_fixed_codes(self):
        argv = ["push", "--mode", "bootstrap"]
        second = run_json(id=Q_ID + 1, created_at="2027-01-15T07:59:00Z")
        cases = [
            (FakeGitHub(listing=[run_json(), second]), consumer_env(), NOW,
             "HANDOFF_SECOND_CONSUMER"),
            (FakeGitHub(p=p_json(conclusion="failure")), consumer_env(), NOW,
             "HANDOFF_CHALLENGE_RUN_MISMATCH"),
            (FakeGitHub(target="private"), consumer_env(), NOW, "HANDOFF_REPO_VIEW_DENIED"),
            (FakeGitHub(), consumer_env(EVIDENCE=signed(key=ROGUE)), NOW,
             "HANDOFF_EVIDENCE_DENIED"),
            (FakeGitHub(), consumer_env(), NOW + 400, "HANDOFF_EVIDENCE_DENIED"),
            (FakeGitHub(), consumer_env(EVIDENCE=signed(mode="publish")), NOW,
             "HANDOFF_EVIDENCE_DENIED"),
        ]
        for github, env, now, code in cases:
            with self.subTest(code=code):
                self.assertDenied(argv, env, github, code, now=now)

    def test_api_errors_map_to_fixed_codes(self):
        argv = ["preflight", "--mode", "bootstrap"]
        self.assertDenied(argv, consumer_env(), FakeGitHub(fail={"runs/" + str(P_ID): 403}),
                          "RUN_RECORDS_ERROR=HTTP_403")
        self.assertDenied(argv, consumer_env(),
                          FakeGitHub(fail={"/runs?per_page": 500}),
                          "RUN_RECORDS_ERROR=HTTP_500")
        self.assertDenied(argv, consumer_env(),
                          FakeGitHub(fail={"container/unraid-docker-authority": 403}),
                          "REPO_VIEW_ERROR=HTTP_403")

    def test_wrong_issuer_mapping_is_denied(self):
        self.assertDenied(["preflight", "--mode", "bootstrap"], consumer_env(), FakeGitHub(),
                          "HANDOFF_EVIDENCE_DENIED", trusted={"other-key": TRUSTED[KEY_ID]})

    def test_run_verify_rejects_unknown_purpose(self):
        with self.assertRaises(gate.GateV2Denied) as ctx:
            gate.run_verify("deploy", "bootstrap", consumer_env(), FakeGitHub(), TRUSTED, package=view.TARGET)
        self.assertEqual(str(ctx.exception), "INVALID_PURPOSE")


class AfterTests(unittest.TestCase):
    def test_after_requires_private_target_and_digest(self):
        for mode in ("bootstrap", "publish"):
            with self.subTest(mode=mode):
                code, out, err = run_main(["after", "--mode", mode], consumer_env(mode),
                                          FakeGitHub(target="private"), trusted=None)
                self.assertEqual((code, err), (0, ""))
                self.assertEqual(out.splitlines()[:2], [
                    "GHCR_GATE_V2=after/" + mode + "/" + view.TARGET + ":" + view.TARGET_PRIVATE,
                    "GHCR_GATE_V2_DIGEST=" + DIGEST])

    def test_after_denials(self):
        code, out, err = run_main(["after", "--mode", "bootstrap"], consumer_env(),
                                  FakeGitHub(target="404"))
        self.assertEqual((code, out, err.strip()),
                         (1, "", "GHCR gate denied: TARGET_NOT_PRIVATE"))
        for digest in (None, "", "sha256:" + "C" * 64, "sha512:" + "c" * 64, DIGEST + "\n"):
            with self.subTest(digest=digest):
                github = FakeGitHub(target="private")
                code, _, err = run_main(["after", "--mode", "bootstrap"],
                                        consumer_env(DIGEST=digest), github)
                self.assertEqual((code, err.strip()), (1, "GHCR gate denied: INVALID_DIGEST"))
                self.assertEqual(github.urls, [])
        code, _, err = run_main(["after", "--mode", "bootstrap"],
                                consumer_env(CONFIRMATION="nope"), FakeGitHub(target="private"))
        self.assertEqual((code, err.strip()), (1, "GHCR gate denied: APPROVAL_DENIED"))

    def test_after_path_needs_only_the_standard_library(self):
        code = (
            "import io, json, sys\n"
            "for name in ('cryptography', 'jsonschema', 'requests', 'jwt', 'sigstore'):\n"
            "    sys.modules[name] = None\n"
            "from tools import ghcr_gate_v2 as gate\n"
            "class R:\n"
            "    status = 200\n"
            "    def __init__(self, n): self.b = json.dumps({'name': n, 'package_type': "
            "'container', 'visibility': 'private', 'owner': {'login': 'fab242'}}).encode()\n"
            "    def __enter__(self): return self\n"
            "    def __exit__(self, *a): return False\n"
            "    def read(self, n=-1): return self.b\n"
            "opener = lambda req, timeout=None: R(req.full_url.rsplit('/', 1)[1])\n"
            f"env = {consumer_env('publish')!r}\n"
            "print(gate.run_after('publish', env, opener, 'unraid-readonly-mcp')[0])\n"
            "assert 'tools.ghcr_handoff_v2' not in sys.modules\n"
        )
        result = subprocess.run([sys.executable, "-c", code], cwd=ROOT,
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(),
                         "GHCR_GATE_V2=after/publish/unraid-readonly-mcp:" + view.TARGET_PRIVATE)


if __name__ == "__main__":
    unittest.main()
