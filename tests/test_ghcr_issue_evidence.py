"""Synthetic, zero-network tests for the local GHCR evidence issuer (handoff v2).

Key seeds are PUBLIC TEST MATERIAL written to temporary private files only.
GitHub responses are in-memory fakes. No real token, key, ledger or request.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tools import check_local_ghcr_inventory as inventory
from tools import ghcr_gate_v2 as gate
from tools import ghcr_handoff_v2 as v2
from tools import ghcr_inventory_evidence as evidence
from tools import ghcr_issue_evidence as issuer
from tools import ghcr_repo_view as view
from tools.ghcr_replay_sqlite import SQLiteAtomicReplay

TOKEN = "synthetic-pat-never-real"
NOW = 1_800_000_000  # 2027-01-15T08:00:00Z
SHA = "a" * 40
P_ID, Q_ID = 42_000_000_001, 42_000_000_009
KEY_ID = "synthetic-issuer"
SEED_KEY = Ed25519PrivateKey.from_private_bytes(
    hashlib.sha256(b"public MCP synthetic issuer seed").digest())
PUBLIC = SEED_KEY.public_key().public_bytes(
    encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw)
PASSPHRASE = "synthetic-test-passphrase"


class InvResponse:
    def __init__(self, payload, link=""):
        self._body = json.dumps(payload).encode()
        self.status = 200
        self.headers = {"Link": link}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, limit=-1):
        return self._body if limit < 0 else self._body[:limit]


class FakeInventory:
    """Fake /user + /user/packages (single complete page)."""

    def __init__(self, target=None, identity=None, fail=None):
        owner = {"login": "fab242", "id": 4242, "type": "User"}
        self.identity = identity or dict(owner)
        self.packages = [{"name": name, "package_type": "container", "visibility": "private",
                          "owner": owner} for name in sorted(inventory.PRIVATE_CONTROLS)]
        # Planner and bridge are published and private (established) since U2b-4d.
        self.packages += [{"name": name, "package_type": "container", "visibility": "private",
                           "owner": owner} for name in ("mcp-release-bridge", "mcp-update-planner")]
        if target:
            self.packages.append({"name": inventory.TARGET, "package_type": "container",
                                  "visibility": target, "owner": owner})
        self.fail = fail
        self.calls = []

    def __call__(self, request, timeout=None):
        self.calls.append(request.full_url)
        assert request.get_header("Authorization") == "Bearer " + TOKEN
        if self.fail:
            raise HTTPError(request.full_url, self.fail, "x", {}, io.BytesIO(b"{}"))
        if request.full_url == inventory.IDENTITY_URL:
            return InvResponse(self.identity)
        if request.full_url.startswith(inventory.PACKAGES_URL + "?"):
            return InvResponse(self.packages)
        raise AssertionError("unexpected URL")


class PrivateDir:
    """Temporary 0700 directory with helpers for key and ledger files."""

    def __enter__(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name)
        os.chmod(self.path, 0o700)
        return self

    def __exit__(self, *exc):
        self._tmp.cleanup()
        return False

    def key_file(self, key=SEED_KEY, mode=0o600, password=None, name="issuer.pem"):
        encryption = (serialization.BestAvailableEncryption(password.encode())
                      if password else serialization.NoEncryption())
        data = key.private_bytes(serialization.Encoding.PEM,
                                 serialization.PrivateFormat.PKCS8, encryption)
        path = self.path / name
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, mode)
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.chmod(path, mode)
        return path

    def ledger(self):
        return SQLiteAtomicReplay(self.path / "issuer-ledger.sqlite3")


def do_issue(ledger, *, mode="bootstrap", target=None, attempt=1, opener=None, **kwargs):
    params = dict(challenge_run_id=P_ID, challenge_run_attempt=attempt, source_sha=SHA,
                  mode=mode, key_id=KEY_ID, signing_key=SEED_KEY, ledger=ledger,
                  token=TOKEN, opener=opener or FakeInventory(target=target),
                  now=NOW - 60)
    params.update(kwargs)
    return issuer.issue(**params)


class IssueTests(unittest.TestCase):
    def assertIssueDenied(self, code, func, *args, **kwargs):
        with self.assertRaises(issuer.IssueDenied) as ctx:
            func(*args, **kwargs)
        self.assertEqual(str(ctx.exception), code)
        self.assertNotIn(TOKEN, str(ctx.exception))

    def test_bootstrap_evidence_is_bound_to_challenge_run_and_verifies(self):
        with PrivateDir() as d:
            document = do_issue(d.ledger())
        claims = json.loads(document)["claims"]
        self.assertEqual((claims["run_id"], claims["run_attempt"], claims["source_sha"],
                          claims["mode"], claims["stage"], claims["result"]),
                         (P_ID, 1, SHA, "bootstrap", "before", "absent"))
        self.assertEqual(claims["expires_at"] - claims["checked_at"], evidence.MAX_AGE_SECONDS)
        self.assertNotIn(TOKEN, document.decode())
        challenge = issuer.challenge_for(P_ID, 1, SHA)
        self.assertEqual(claims["challenge"], challenge)
        result = evidence.verify_evidence(
            document, {KEY_ID: PUBLIC},
            evidence.ExpectedRun(SHA, "bootstrap", "before", P_ID, 1, challenge),
            now=NOW, replay=evidence.OfflineReplayLedger())
        self.assertEqual(result, "ABSENT_PROVISIONAL")

    def test_publish_mode_requires_private_target(self):
        with PrivateDir() as d:
            document = do_issue(d.ledger(), mode="publish", target="private")
        self.assertEqual(json.loads(document)["claims"]["result"], "private")

    def test_state_mismatch_does_not_burn_the_challenge(self):
        with PrivateDir() as d:
            ledger = d.ledger()
            self.assertIssueDenied("STATE_MISMATCH", do_issue, ledger, target="private")
            self.assertIssueDenied("STATE_MISMATCH", do_issue, ledger, mode="publish")
            self.assertIssueDenied("INVENTORY_TARGET_NOT_PRIVATE", do_issue, ledger,
                                   mode="publish", target="public")
            self.assertTrue(do_issue(ledger))

    def test_each_challenge_is_signed_at_most_once(self):
        with PrivateDir() as d:
            ledger = d.ledger()
            do_issue(ledger)
            self.assertIssueDenied("ALREADY_ISSUED", do_issue, ledger)
            self.assertIssueDenied("ALREADY_ISSUED", do_issue, d.ledger(), now=NOW)
            self.assertTrue(do_issue(ledger, attempt=2))

    def test_inventory_failures_map_to_fixed_codes(self):
        with PrivateDir() as d:
            ledger = d.ledger()
            self.assertIssueDenied("INVENTORY_HTTP_401", do_issue, ledger,
                                   opener=FakeInventory(fail=401))
            self.assertIssueDenied(
                "INVENTORY_WRONG_IDENTITY", do_issue, ledger,
                opener=FakeInventory(identity={"login": "other", "id": 1, "type": "User"}))
            self.assertIssueDenied("INVENTORY_INVALID_TOKEN", do_issue, ledger, token="")

    def test_invalid_inputs_are_rejected_before_network(self):
        opener = FakeInventory()
        cases = [
            ("INVALID_MODE", {"mode": "deploy"}),
            ("INVALID_KEY_ID", {"key_id": "Bad Key"}),
            ("WRONG_KEY_TYPE", {"signing_key": "not-a-key"}),
            ("INVALID_CHALLENGE_RUN", {"challenge_run_id": 0}),
            ("INVALID_CHALLENGE_RUN", {"challenge_run_id": True}),
            ("INVALID_CHALLENGE_RUN", {"challenge_run_attempt": 0}),
            ("INVALID_CHALLENGE_RUN", {"source_sha": "A" * 40}),
            ("INVALID_INPUT", {"now": 0}),
            ("INVALID_INPUT", {"nonce": "xyz"}),
        ]
        with PrivateDir() as d:
            ledger = d.ledger()
            for code, change in cases:
                with self.subTest(code=code, change=change):
                    self.assertIssueDenied(code, do_issue, ledger, opener=opener, **change)
        self.assertEqual(opener.calls, [])

    def test_ledger_failures_fail_closed(self):
        class Broken:
            def claim_pair_once(self, *a, **k):
                raise RuntimeError("detail")

        class Truthy:
            def claim_pair_once(self, *a, **k):
                return 1

        self.assertIssueDenied("LEDGER_UNAVAILABLE", do_issue, Broken())
        self.assertIssueDenied("ALREADY_ISSUED", do_issue, Truthy())

    def test_self_check_failure_blocks_output(self):
        with PrivateDir() as d, patch.object(
                issuer.evidence, "verify_evidence",
                side_effect=evidence.EvidenceDenied("X")):
            self.assertIssueDenied("SELF_CHECK_FAILED", do_issue, d.ledger())


class EndToEndTests(unittest.TestCase):
    """Issuer output -> consumer gate (preflight + push) with fake GitHub."""

    def test_issued_evidence_passes_consumer_gate(self):
        api = "https://api.github.com/repos/fab242/MCP/actions/"
        pkg = "https://api.github.com/users/fab242/packages/container/"
        base = {"head_sha": SHA, "head_branch": "main", "event": "workflow_dispatch",
                "repository": {"full_name": "fab242/MCP"}, "run_attempt": 1}
        q = dict(base, id=Q_ID, path=".github/workflows/ghcr-readonly-private-publish.yml",
                 status="in_progress", conclusion=None,
                 created_at="2027-01-15T07:58:00Z", updated_at="2027-01-15T07:59:00Z")
        p = dict(base, id=P_ID, path=".github/workflows/ghcr-readonly-token-preflight.yml",
                 status="completed", conclusion="success",
                 created_at="2027-01-15T07:50:00Z", updated_at="2027-01-15T07:51:00Z")

        def github(request, timeout=None):
            url = request.full_url
            if url.startswith(pkg):
                name = url[len(pkg):]
                if name == view.TARGET:
                    raise HTTPError(url, 404, "nf", {}, io.BytesIO(b"{}"))
                return InvResponse({"name": name, "package_type": "container",
                                    "visibility": "private", "owner": {"login": "fab242"}})
            if url == api + "runs/" + str(Q_ID) + "?exclude_pull_requests=true":
                return InvResponse(q)
            if url == api + "runs/" + str(P_ID) + "?exclude_pull_requests=true":
                return InvResponse(p)
            if "/workflows/ghcr-readonly-private-publish.yml/runs?" in url:
                return InvResponse({"total_count": 1, "workflow_runs": [q]})
            raise AssertionError("unexpected URL")

        with PrivateDir() as d:
            document = do_issue(d.ledger()).decode("ascii")
        env = {
            "GITHUB_REPOSITORY": "fab242/MCP", "GITHUB_EVENT_NAME": "workflow_dispatch",
            "GITHUB_REF": "refs/heads/main",
            "GITHUB_WORKFLOW_REF":
                "fab242/MCP/.github/workflows/ghcr-readonly-private-publish.yml@refs/heads/main",
            "GITHUB_RUN_ID": str(Q_ID), "GITHUB_RUN_ATTEMPT": "1", "GITHUB_SHA": SHA,
            "SOURCE_SHA": SHA, "CONFIRMATION": "AUTHORIZE_FIRST_PRIVATE_READONLY_GHCR_" + SHA,
            "CHALLENGE_RUN_ID": str(P_ID), "EVIDENCE": document,
            "GH_TOKEN": "synthetic-actions-token", "PACKAGE": view.TARGET,
        }
        for purpose in ("preflight", "push"):
            with self.subTest(purpose=purpose):
                lines = gate.run_verify(purpose, "bootstrap", env, github,
                                        {KEY_ID: PUBLIC}, clock=lambda: NOW,
                                        package=view.TARGET)
                self.assertEqual(lines[0], "GHCR_GATE_V2=" + purpose + "/bootstrap/"
                                 + view.TARGET + ":"
                                 + v2.BOOTSTRAP_OK)


class LoadKeyTests(unittest.TestCase):
    def assertKeyDenied(self, code, path, prompt=None):
        with self.assertRaises(issuer.IssueDenied) as ctx:
            issuer.load_signing_key(path, prompt or (lambda _p: self.fail("prompted")))
        self.assertEqual(str(ctx.exception), code)

    def test_private_unencrypted_and_encrypted_keys_load(self):
        with PrivateDir() as d:
            key = issuer.load_signing_key(d.key_file(), lambda _p: self.fail("prompted"))
            self.assertEqual(key.public_key().public_bytes(
                serialization.Encoding.Raw, serialization.PublicFormat.Raw), PUBLIC)
            prompts = []
            encrypted = d.key_file(password=PASSPHRASE, name="enc.pem", mode=0o400)
            key = issuer.load_signing_key(encrypted, lambda p: prompts.append(p) or PASSPHRASE)
            self.assertIsInstance(key, Ed25519PrivateKey)
            self.assertEqual(len(prompts), 1)
            self.assertKeyDenied("KEY_UNAVAILABLE", encrypted, lambda _p: "wrong")

    def test_unsafe_or_invalid_key_files_are_rejected(self):
        with PrivateDir() as d:
            good = d.key_file()
            self.assertKeyDenied("KEY_PATH_NOT_ABSOLUTE", os.path.relpath(good))
            self.assertKeyDenied("UNSAFE_KEY_FILE", d.key_file(mode=0o644, name="open.pem"))
            self.assertKeyDenied("UNSAFE_KEY_FILE", d.key_file(mode=0o640, name="group.pem"))
            link = d.path / "link.pem"
            link.symlink_to(good)
            self.assertKeyDenied("UNSAFE_KEY_FILE", link)
            hard = d.path / "hard.pem"
            os.link(good, hard)
            self.assertKeyDenied("UNSAFE_KEY_FILE", hard)
            os.unlink(hard)
            empty = d.path / "empty.pem"
            os.close(os.open(empty, os.O_CREAT | os.O_WRONLY, 0o600))
            self.assertKeyDenied("UNSAFE_KEY_FILE", empty)
            self.assertKeyDenied("KEY_UNAVAILABLE", d.path / "missing.pem")
            garbage = d.path / "garbage.pem"
            fd = os.open(garbage, os.O_CREAT | os.O_WRONLY, 0o600)
            os.write(fd, b"this is not a PEM encoded key\n")
            os.close(fd)
            self.assertKeyDenied("KEY_UNAVAILABLE", garbage)
            self.assertKeyDenied("WRONG_KEY_TYPE", d.key_file(
                key=ec.derive_private_key(12345, ec.SECP256R1()), name="ec.pem"))


class MainTests(unittest.TestCase):
    def run_main(self, argv, prompt, opener=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = issuer.main(argv, prompt=prompt, opener=opener or FakeInventory(),
                               clock=lambda: NOW - 60)
        return code, out.getvalue(), err.getvalue()

    def argv(self, d, **changes):
        key_file = d.path / "issuer.pem"
        if not key_file.exists():
            d.key_file()
        values = {"--challenge-run-id": str(P_ID), "--challenge-run-attempt": "1",
                  "--source-sha": SHA, "--mode": "bootstrap",
                  "--package": view.TARGET, "--key-id": KEY_ID,
                  "--key-file": str(key_file),
                  "--ledger": str(d.path / "issuer-ledger.sqlite3")}
        values.update(changes)
        return [item for pair in values.items() for item in pair]

    def test_main_prints_only_evidence_on_stdout_and_challenge_on_stderr(self):
        prompts = []
        with PrivateDir() as d:
            code, out, err = self.run_main(self.argv(d),
                                           lambda p: prompts.append(p) or TOKEN)
        self.assertEqual(code, 0)
        self.assertEqual(len(prompts), 1)
        self.assertIn("read:packages", prompts[0])
        document = out.strip()
        self.assertEqual(json.loads(document)["claims"]["run_id"], P_ID)
        self.assertEqual(len(out.strip().splitlines()), 1)
        self.assertIn("ISSUER_CHALLENGE=" + issuer.challenge_for(P_ID, 1, SHA), err)
        self.assertNotIn(TOKEN, out + err)

    def test_unsafe_ledger_or_bad_sha_stop_before_token_prompt(self):
        with PrivateDir() as d:
            shared = d.path / "shared"
            shared.mkdir(mode=0o755)
            os.chmod(shared, 0o755)
            cases = [
                (self.argv(d, **{"--ledger": str(shared / "l.sqlite3")}), "LEDGER_UNAVAILABLE"),
                (self.argv(d, **{"--source-sha": "b" * 39}), "INVALID_CHALLENGE_RUN"),
            ]
            for argv, code in cases:
                with self.subTest(code=code):
                    rc, out, err = self.run_main(argv, lambda _p: self.fail("prompted"))
                    self.assertEqual((rc, out), (1, ""))
                    self.assertEqual(err.strip(), "GHCR issuer denied: " + code)

    def test_cli_rejects_bad_numbers_and_token_arguments(self):
        with PrivateDir() as d:
            for change in ({"--challenge-run-id": "0"}, {"--challenge-run-attempt": "10000"},
                           {"--mode": "deploy"}, {"--token": TOKEN}):
                with self.subTest(change=change):
                    argv = self.argv(d, **change)
                    with contextlib.redirect_stderr(io.StringIO()):
                        with self.assertRaises(SystemExit) as ctx:
                            issuer.main(argv, prompt=lambda _p: self.fail("prompted"))
                    self.assertEqual(ctx.exception.code, 2)

    def test_prompt_interruption_is_a_fixed_denial(self):
        def interrupted(_prompt):
            raise EOFError

        with PrivateDir() as d:
            code, out, err = self.run_main(self.argv(d), interrupted)
        self.assertEqual((code, out, err.splitlines()[-1]),
                         (1, "", "GHCR issuer denied: INPUT_UNAVAILABLE"))


if __name__ == "__main__":
    unittest.main()
