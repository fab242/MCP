"""Synthetic, zero-network tests for the multi-package GHCR gate (U2b-4a).

Negative cases dominate: unknown package, package/evidence/confirmation
mismatch, cross-package replay, non-private controls or published packages.
Keys are PUBLIC TEST MATERIAL; every GitHub response is an in-memory fake.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tools import check_local_ghcr_inventory as inventory
from tools import ghcr_gate_v2 as gate
from tools import ghcr_handoff_v2 as v2
from tools import ghcr_inventory_evidence as evidence
from tools import ghcr_issue_evidence as issuer
from tools import ghcr_packages as packages
from tools import ghcr_repo_view as view
from tools.check_readonly_ghcr_package import GateDenied, approval
from tools.ghcr_replay_sqlite import SQLiteAtomicReplay

ROOT = Path(__file__).resolve().parents[1]
LEGACY, PLANNER, BRIDGE = "unraid-readonly-mcp", "mcp-update-planner", "mcp-release-bridge"
SHA = "a" * 40
NOW = 1_800_000_000
P_ID = 42_000_000_001
KEY_ID = "synthetic-issuer"
KEY = Ed25519PrivateKey.from_private_bytes(
    hashlib.sha256(b"public MCP synthetic multi package seed").digest())
PUBLIC = KEY.public_key().public_bytes(
    encoding=serialization.Encoding.Raw, format=serialization.PublicFormat.Raw)
TOKEN = "synthetic-pat-never-real"


def obs(**states):
    data = {name: view.PRIVATE for name in view.CONTROLS}
    data[LEGACY] = view.PRIVATE
    data[PLANNER] = view.NOT_VISIBLE
    data[BRIDGE] = view.NOT_VISIBLE
    data.update({k.replace("_", "-"): v for k, v in states.items()})
    return data


class FirstPublication(unittest.TestCase):
    """Models the state BEFORE the first publication of planner and bridge.

    Since U2b-4d the real table marks both as established. These classes keep
    covering the first-publication (bootstrap) mechanics against that earlier
    table; the real table is covered by EstablishedStateTests and RegistryTests.
    """

    def setUp(self):
        before = {name: replace(packages._TABLE[name], established=False)
                  for name in (PLANNER, BRIDGE)}
        patcher = patch.dict(packages._TABLE, before)
        patcher.start()
        self.addCleanup(patcher.stop)


class RegistryTests(unittest.TestCase):
    def test_exactly_three_reviewed_packages(self):
        self.assertEqual(set(packages.PACKAGES), {LEGACY, PLANNER, BRIDGE})
        self.assertEqual(packages.NAMES, tuple(sorted(packages.PACKAGES)))
        self.assertEqual(set(view.PACKAGES), set(packages.PACKAGES) | set(view.CONTROLS))
        self.assertEqual(sorted(n for n, e in packages.PACKAGES.items() if e.established),
                         sorted([LEGACY, PLANNER, BRIDGE]))

    def test_recipe_lines_come_only_from_the_table(self):
        self.assertEqual(packages.resolve_lines(PLANNER), [
            "IMAGE=ghcr.io/fab242/mcp-update-planner",
            "RECIPE_DOCKERFILE=deploy/update-planner/Dockerfile",
            "RECIPE_LOCK=deploy/unraid-mcp/requirements.docker-only.lock",
            "RECIPE_TITLE=mcp-update-planner",
            "RECIPE_STATIC_CHECK=tools.check_planner_bridge_dockerfiles"])
        self.assertIn("RECIPE_LOCK=requirements-bridge.lock", packages.resolve_lines(BRIDGE))
        # Regression: the first published package keeps its exact previous recipe.
        self.assertEqual(packages.resolve_lines(LEGACY), [
            "IMAGE=ghcr.io/fab242/unraid-readonly-mcp",
            "RECIPE_DOCKERFILE=deploy/unraid-mcp/Dockerfile.ci-readonly",
            "RECIPE_LOCK=deploy/unraid-mcp/requirements.docker-only.lock",
            "RECIPE_TITLE=unraid-readonly-mcp",
            "RECIPE_STATIC_CHECK="])

    def test_unknown_or_malformed_names_are_denied(self):
        for name in ("", "unraid-docker-authority", "unraid-docker-only-mcp", "../x",
                     LEGACY + "\n", LEGACY.upper(), None, 5, "mcp-update-planner;id"):
            with self.subTest(name=name), self.assertRaises(packages.PackageDenied):
                packages.get(name)

    def test_every_recipe_file_and_static_check_exists(self):
        for entry in packages.PACKAGES.values():
            with self.subTest(package=entry.name):
                self.assertTrue((ROOT / entry.dockerfile).is_file())
                self.assertTrue((ROOT / entry.lock).is_file())
                if entry.static_check:
                    self.assertTrue((ROOT / (entry.static_check.replace(".", "/") + ".py")).is_file())

    def test_table_validation_rejects_bad_entries(self):
        good = dict(packages._TABLE)
        bad_entries = {
            "control name": replace(good[PLANNER], name="unraid-docker-only-mcp"),
            "path traversal": replace(good[PLANNER], dockerfile="../Dockerfile"),
            "same prefixes": replace(good[PLANNER], confirm_publish=good[PLANNER].confirm_first),
            "bad prefix": replace(good[PLANNER], confirm_first="AUTHORIZE_x_"),
            "duplicate prefix": replace(good[BRIDGE], confirm_first=good[PLANNER].confirm_first),
            "bad module": replace(good[PLANNER], static_check="os; rm"),
        }
        for label, entry in bad_entries.items():
            table = dict(good)
            table[entry.name if label != "control name" else PLANNER] = entry
            with self.subTest(label=label), patch.object(packages, "_TABLE", table):
                with self.assertRaises(packages.PackageDenied):
                    packages._validate_table()


class EstablishedStateTests(unittest.TestCase):
    """Real table after U2b-4d: all three packages are published and private."""

    ALL = (LEGACY, PLANNER, BRIDGE)

    def all_private(self, **states):
        return obs(**{LEGACY: view.PRIVATE, PLANNER: view.PRIVATE, BRIDGE: view.PRIVATE, **states})

    def test_every_package_is_established_in_the_real_table(self):
        self.assertTrue(all(packages.PACKAGES[name].established for name in self.ALL))

    def test_publish_and_after_need_every_other_package_private(self):
        for target in self.ALL:
            for mode, stage in (("publish", "before"), ("publish", "after")):
                with self.subTest(target=target, mode=mode, stage=stage):
                    self.assertEqual(view.evaluate(mode, stage, self.all_private(), target),
                                     view.TARGET_PRIVATE)
                    for other in self.ALL:
                        if other == target:
                            continue
                        with self.assertRaises(view.RepoViewDenied) as ctx:
                            view.evaluate(mode, stage,
                                          self.all_private(**{other: view.NOT_VISIBLE}), target)
                        self.assertEqual(str(ctx.exception), "ESTABLISHED_NOT_VISIBLE")

    def test_a_vanished_or_deleted_package_blocks_every_other_target(self):
        for target in self.ALL:
            for other in self.ALL:
                if other == target:
                    continue
                with self.subTest(target=target, other=other):
                    with self.assertRaises(view.RepoViewDenied) as ctx:
                        view.evaluate("publish", "before",
                                      self.all_private(**{other: view.NOT_VISIBLE}), target)
                    self.assertEqual(str(ctx.exception), "ESTABLISHED_NOT_VISIBLE")

    def test_bootstrap_of_an_already_published_package_is_denied(self):
        for target in self.ALL:
            with self.subTest(target=target):
                with self.assertRaises(view.RepoViewDenied) as ctx:
                    view.evaluate("bootstrap", "before", self.all_private(), target)
                self.assertEqual(str(ctx.exception), "TARGET_ALREADY_VISIBLE")

    def test_local_inventory_requires_the_other_published_packages(self):
        everything = {PLANNER: "private", BRIDGE: "private"}
        for target in self.ALL:
            with self.subTest(target=target, case="complete"):
                self.assertEqual(
                    inventory.observe(TOKEN, FakeInventory(everything), target), "private")
        for target, missing in ((LEGACY, (PLANNER,)), (LEGACY, (BRIDGE,)),
                                (PLANNER, (LEGACY,)), (BRIDGE, (LEGACY,))):
            with self.subTest(target=target, missing=missing):
                states = {k: v for k, v in everything.items() if k not in missing}
                with self.assertRaises(inventory.InventoryDenied) as ctx:
                    inventory.observe(TOKEN, FakeInventory(states, missing=missing), target)
                self.assertEqual(str(ctx.exception), "ESTABLISHED_PACKAGE_MISSING")
        for target, missing in ((PLANNER, BRIDGE), (BRIDGE, PLANNER)):
            with self.subTest(target=target, missing=missing):
                states = {k: v for k, v in everything.items() if k != missing}
                with self.assertRaises(inventory.InventoryDenied) as ctx:
                    inventory.observe(TOKEN, FakeInventory(states), target)
                self.assertEqual(str(ctx.exception), "ESTABLISHED_PACKAGE_MISSING")


class ApprovalTests(unittest.TestCase):
    PREFIX = {
        (LEGACY, "bootstrap"): "AUTHORIZE_FIRST_PRIVATE_READONLY_GHCR_",
        (LEGACY, "publish"): "AUTHORIZE_PRIVATE_READONLY_GHCR_",
        (PLANNER, "bootstrap"): "AUTHORIZE_FIRST_PRIVATE_UPDATE_PLANNER_GHCR_",
        (PLANNER, "publish"): "AUTHORIZE_PRIVATE_UPDATE_PLANNER_GHCR_",
        (BRIDGE, "bootstrap"): "AUTHORIZE_FIRST_PRIVATE_RELEASE_BRIDGE_GHCR_",
        (BRIDGE, "publish"): "AUTHORIZE_PRIVATE_RELEASE_BRIDGE_GHCR_",
    }

    def test_confirmation_is_bound_to_package_and_mode(self):
        for (package, mode), prefix in self.PREFIX.items():
            for (other_package, other_mode), other in self.PREFIX.items():
                with self.subTest(package=package, mode=mode, other=other_package, other_mode=other_mode):
                    if (package, mode) == (other_package, other_mode):
                        approval(SHA, SHA, mode, prefix + SHA, package)
                    else:
                        with self.assertRaises(GateDenied):
                            approval(SHA, SHA, mode, other + SHA, package)

    def test_legacy_default_and_unknown_package(self):
        approval(SHA, SHA, "bootstrap", "AUTHORIZE_FIRST_PRIVATE_READONLY_GHCR_" + SHA)
        for package in ("", "other", None):
            with self.subTest(package=package), self.assertRaises(GateDenied):
                approval(SHA, SHA, "bootstrap", "AUTHORIZE_FIRST_PRIVATE_READONLY_GHCR_" + SHA, package)


class RepoViewTests(FirstPublication):
    def test_new_package_bootstrap_and_publish(self):
        for package in (PLANNER, BRIDGE):
            other = BRIDGE if package == PLANNER else PLANNER
            with self.subTest(package=package):
                self.assertEqual(view.evaluate("bootstrap", "before", obs(), package),
                                 view.BOOTSTRAP_PRECONDITION)
                self.assertEqual(view.evaluate("bootstrap", "before",
                                               obs(**{other: view.PRIVATE}), package),
                                 view.BOOTSTRAP_PRECONDITION)
                self.assertEqual(view.evaluate("publish", "before",
                                               obs(**{package: view.PRIVATE}), package),
                                 view.TARGET_PRIVATE)
                self.assertEqual(view.evaluate("bootstrap", "after",
                                               obs(**{package: view.PRIVATE}), package),
                                 view.TARGET_PRIVATE)

    def test_denials(self):
        cases = [
            ("ESTABLISHED_NOT_VISIBLE", "bootstrap", obs(**{LEGACY: view.NOT_VISIBLE}), PLANNER),
            ("CONTROLS_NOT_VISIBLE", "bootstrap", obs(unraid_docker_authority=view.NOT_VISIBLE), PLANNER),
            ("CONTROLS_NOT_VISIBLE", "bootstrap", obs(unraid_docker_only_mcp=view.NOT_VISIBLE), BRIDGE),
            ("TARGET_ALREADY_VISIBLE", "bootstrap", obs(**{PLANNER: view.PRIVATE}), PLANNER),
            ("TARGET_NOT_PRIVATE", "publish", obs(), PLANNER),
            ("INVALID_OBSERVATIONS", "bootstrap", {k: v for k, v in obs().items() if k != BRIDGE}, PLANNER),
            ("INVALID_OBSERVATIONS", "bootstrap", dict(obs(), extra=view.PRIVATE), PLANNER),
            ("INVALID_OBSERVATIONS", "bootstrap", obs(**{BRIDGE: "public"}), PLANNER),
            ("UNEXPECTED_PACKAGE", "bootstrap", obs(), "unraid-docker-authority"),
            ("UNEXPECTED_PACKAGE", "bootstrap", obs(), ""),
        ]
        for code, mode, observations, package in cases:
            with self.subTest(code=code, package=package):
                with self.assertRaises(view.RepoViewDenied) as ctx:
                    view.evaluate(mode, "before", observations, package)
                self.assertEqual(str(ctx.exception), code)

    def test_target_state_of_one_package_never_satisfies_another(self):
        published = obs(**{PLANNER: view.PRIVATE})
        with self.assertRaises(view.RepoViewDenied):
            view.evaluate("publish", "before", published, BRIDGE)
        with self.assertRaises(view.RepoViewDenied):
            view.evaluate("bootstrap", "before", published, PLANNER)

    def test_observe_denies_a_public_new_package(self):
        body = json.dumps({"name": PLANNER, "package_type": "container", "visibility": "public",
                           "owner": {"login": "fab242"}}).encode()

        class R:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, n=-1): return body

        with self.assertRaises(view.RepoViewDenied) as ctx:
            view.observe(PLANNER, TOKEN, lambda request, timeout=None: R())
        self.assertEqual(str(ctx.exception), "NOT_PRIVATE")


class FakeInventory:
    def __init__(self, visibility=None, missing=()):
        owner = {"login": "fab242", "id": 4242, "type": "User"}
        self.owner = owner
        names = set(inventory.PRIVATE_CONTROLS) | {LEGACY}
        self.packages = [{"name": n, "package_type": "container", "visibility": "private",
                          "owner": owner} for n in sorted(names - set(missing))]
        for name, vis in (visibility or {}).items():
            self.packages.append({"name": name, "package_type": "container",
                                  "visibility": vis, "owner": owner})

    def __call__(self, request, timeout=None):
        class R:
            status = 200
            headers = {"Link": ""}
            def __init__(self, payload): self.b = json.dumps(payload).encode()
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, n=-1): return self.b
        if request.full_url == inventory.IDENTITY_URL:
            return R(self.owner)
        return R(self.packages)


class LocalInventoryTests(FirstPublication):
    def test_new_package_absent_or_private(self):
        self.assertEqual(inventory.observe(TOKEN, FakeInventory(), PLANNER), "absent")
        self.assertEqual(inventory.observe(TOKEN, FakeInventory({PLANNER: "private"}), PLANNER), "private")
        self.assertEqual(inventory.observe(TOKEN, FakeInventory({PLANNER: "private"}), BRIDGE), "absent")

    def test_denials(self):
        cases = [
            ("REGISTERED_PACKAGE_NOT_PRIVATE", FakeInventory({BRIDGE: "public"}), PLANNER),
            ("REGISTERED_PACKAGE_NOT_PRIVATE", FakeInventory({PLANNER: "public"}), BRIDGE),
            ("TARGET_NOT_PRIVATE", FakeInventory({PLANNER: "public"}), PLANNER),
            ("ESTABLISHED_PACKAGE_MISSING", FakeInventory(missing=(LEGACY,)), PLANNER),
            ("PRIVATE_CONTROLS_MISSING", FakeInventory(missing=("unraid-docker-authority",)), BRIDGE),
            ("UNEXPECTED_PACKAGE", FakeInventory(), "unraid-docker-authority"),
            ("UNEXPECTED_PACKAGE", FakeInventory(), None),
        ]
        for code, opener, package in cases:
            with self.subTest(code=code, package=package):
                with self.assertRaises(inventory.InventoryDenied) as ctx:
                    inventory.observe(TOKEN, opener, package)
                self.assertEqual(str(ctx.exception), code)

    def test_legacy_target_still_works_without_new_packages(self):
        self.assertEqual(inventory.observe(TOKEN, FakeInventory(missing=(LEGACY,)), LEGACY), "absent")
        self.assertEqual(inventory.observe(TOKEN, FakeInventory(), LEGACY), "private")


def iso(epoch):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def records():
    p = v2.parse_run_record({
        "id": P_ID, "run_attempt": 1, "path": v2.CHALLENGE_WORKFLOW_PATH, "head_sha": SHA,
        "head_branch": "main", "event": "workflow_dispatch", "status": "completed",
        "conclusion": "success", "created_at": iso(NOW - 600), "updated_at": iso(NOW - 540),
        "repository": {"full_name": "fab242/MCP"}})
    q = v2.parse_run_record({
        "id": 42_000_000_009, "run_attempt": 1, "path": v2.CONSUMER_WORKFLOW_PATH,
        "head_sha": SHA, "head_branch": "main", "event": "workflow_dispatch",
        "status": "in_progress", "conclusion": None, "created_at": iso(NOW - 120),
        "updated_at": iso(NOW - 60), "repository": {"full_name": "fab242/MCP"}})
    return p, q


def issue(package, *, mode="bootstrap", opener=None):
    with tempfile.TemporaryDirectory() as tmp:
        os.chmod(tmp, 0o700)
        ledger = SQLiteAtomicReplay(Path(tmp) / "ledger.sqlite3")
        return issuer.issue(
            challenge_run_id=P_ID, challenge_run_attempt=1, source_sha=SHA, mode=mode,
            key_id=KEY_ID, signing_key=KEY, ledger=ledger, token=TOKEN,
            opener=opener or FakeInventory(), now=NOW - 30, package=package)


def verify(document, package, observations, mode="bootstrap"):
    p, q = records()
    return v2.verify_handoff_v2(
        document, purpose="preflight", mode=mode, consumer=q, challenge_run=p,
        consumer_listing=(q,), repo_view_observations=observations,
        trusted_issuers={KEY_ID: PUBLIC}, now=NOW, package=package)


class EvidenceBindingTests(FirstPublication):
    def test_issued_evidence_names_its_package_and_verifies_for_it(self):
        for package in (PLANNER, BRIDGE, LEGACY):
            with self.subTest(package=package):
                opener = FakeInventory(missing=(LEGACY,) if package == LEGACY else ())
                document = issue(package, opener=opener)
                self.assertEqual(json.loads(document)["claims"]["package"], package)
                self.assertEqual(verify(document, package, obs(**{package: view.NOT_VISIBLE,
                                                                  LEGACY: view.NOT_VISIBLE
                                                                  if package == LEGACY else view.PRIVATE})),
                                 v2.BOOTSTRAP_OK)

    def test_cross_package_replay_is_denied(self):
        document = issue(PLANNER)
        for other in (BRIDGE, LEGACY):
            with self.subTest(other=other):
                observations = obs(**{other: view.NOT_VISIBLE})
                with self.assertRaises(v2.HandoffV2Denied) as ctx:
                    verify(document, other, observations)
                self.assertEqual(str(ctx.exception), "EVIDENCE_DENIED")

    def test_verifier_requires_a_known_expected_package(self):
        document = issue(PLANNER)
        for package in ("", "other", "unraid-docker-authority", None):
            with self.subTest(package=package), self.assertRaises(v2.HandoffV2Denied):
                verify(document, package, obs())

    def test_forged_package_claim_needs_a_valid_signature(self):
        document = json.loads(issue(PLANNER))
        document["claims"]["package"] = BRIDGE
        with self.assertRaises(v2.HandoffV2Denied) as ctx:
            verify(json.dumps(document, separators=(",", ":"), sort_keys=True).encode(),
                   BRIDGE, obs())
        self.assertEqual(str(ctx.exception), "EVIDENCE_DENIED")

    def test_issuer_denials(self):
        with self.assertRaises(issuer.IssueDenied) as ctx:
            issue("unraid-docker-authority")
        self.assertEqual(str(ctx.exception), "INVALID_PACKAGE")
        with self.assertRaises(issuer.IssueDenied) as ctx:
            issue(PLANNER, opener=FakeInventory({BRIDGE: "public"}))
        self.assertEqual(str(ctx.exception), "INVENTORY_REGISTERED_PACKAGE_NOT_PRIVATE")
        with self.assertRaises(issuer.IssueDenied) as ctx:
            issue(PLANNER, mode="publish")
        self.assertEqual(str(ctx.exception), "STATE_MISMATCH")

    def test_issuer_cli_requires_a_package(self):
        with self.assertRaises(SystemExit), patch("sys.stderr", new=io.StringIO()):
            issuer.main(["--challenge-run-id", "1", "--challenge-run-attempt", "1",
                         "--source-sha", SHA, "--mode", "bootstrap", "--key-id", "k",
                         "--key-file", "/x", "--ledger", "/y"])


def consumer_env(package, **changes):
    first = packages.get(package).confirm_first
    env = {
        "GITHUB_REPOSITORY": "fab242/MCP", "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_WORKFLOW_REF":
            "fab242/MCP/.github/workflows/ghcr-readonly-private-publish.yml@refs/heads/main",
        "GITHUB_RUN_ID": "42000000009", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_SHA": SHA,
        "SOURCE_SHA": SHA, "CONFIRMATION": first + SHA, "PACKAGE": package,
    }
    env.update(changes)
    return {k: v for k, v in env.items() if v is not None}


class GateCliTests(unittest.TestCase):
    def denied(self, code, *args, **kwargs):
        with self.assertRaises(gate.GateV2Denied) as ctx:
            gate._consumer_context(*args, **kwargs)
        self.assertEqual(str(ctx.exception), code)

    def test_matching_package_and_confirmation_pass(self):
        for package in packages.NAMES:
            with self.subTest(package=package):
                self.assertEqual(gate._consumer_context("bootstrap", consumer_env(package), package)[2], SHA)

    def test_package_must_match_environment_and_table(self):
        self.denied("PACKAGE_MISMATCH", "bootstrap", consumer_env(PLANNER), BRIDGE)
        self.denied("PACKAGE_MISMATCH", "bootstrap", consumer_env(PLANNER, PACKAGE=None), PLANNER)
        self.denied("UNKNOWN_PACKAGE", "bootstrap", consumer_env(PLANNER, PACKAGE="x"), "x")
        self.denied("UNKNOWN_PACKAGE", "bootstrap", consumer_env(PLANNER), "")

    def test_confirmation_of_another_package_is_denied(self):
        for package in packages.NAMES:
            for other in packages.NAMES:
                if other != package:
                    with self.subTest(package=package, other=other):
                        env = consumer_env(package, CONFIRMATION=packages.get(other).confirm_first + SHA)
                        self.denied("APPROVAL_DENIED", "bootstrap", env, package)

    def test_cli_rejects_unknown_or_missing_package(self):
        for argv in (["challenge", "--mode", "bootstrap"],
                     ["challenge", "--mode", "bootstrap", "--package", "unraid-docker-only-mcp"],
                     ["after", "--mode", "bootstrap", "--package", "x"]):
            with self.subTest(argv=argv), self.assertRaises(SystemExit):
                with patch("sys.stderr", new=io.StringIO()):
                    gate.main(argv, env={})


class PackageStates:
    """Fake single-package endpoint: name -> PRIVATE (200) or 404."""

    def __init__(self, **states):
        self.states = {name: "private" for name in view.CONTROLS}
        self.states[LEGACY] = "private"
        self.states[PLANNER] = "404"
        self.states[BRIDGE] = "404"
        self.states.update({k.replace("_", "-"): v for k, v in states.items()})

    def __call__(self, request, timeout=None):
        name = request.full_url.rsplit("/", 1)[1]
        if self.states[name] == "404":
            raise HTTPError(request.full_url, 404, "nf", {}, io.BytesIO(b"{}"))
        body = json.dumps({"name": name, "package_type": "container", "visibility": "private",
                           "owner": {"login": "fab242"}}).encode()

        class R:
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, n=-1): return body
        return R()


def challenge_env(package):
    return {
        "GITHUB_REPOSITORY": "fab242/MCP", "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_WORKFLOW_REF":
            "fab242/MCP/.github/workflows/ghcr-readonly-token-preflight.yml@refs/heads/main",
        "GITHUB_RUN_ID": "42000000001", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_SHA": SHA,
        "SOURCE_SHA": SHA, "GH_TOKEN": TOKEN, "PACKAGE": package,
    }


def run_cli(argv, env, opener):
    import contextlib
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = gate.main(argv, env=env, opener=opener)
    return code, out.getvalue(), err.getvalue()


class ChallengeAndAfterPackageTests(FirstPublication):
    def test_challenge_evaluates_the_selected_package(self):
        for package in (PLANNER, BRIDGE):
            with self.subTest(package=package):
                code, out, err = run_cli(["challenge", "--mode", "bootstrap", "--package", package],
                                         challenge_env(package), PackageStates())
                self.assertEqual((code, err), (0, ""))
                self.assertIn("GHCR_CHALLENGE_PACKAGE=" + package, out.splitlines())
        # The legacy package is already private: a bootstrap challenge for it is denied.
        code, _, err = run_cli(["challenge", "--mode", "bootstrap", "--package", LEGACY],
                               challenge_env(LEGACY), PackageStates())
        self.assertEqual((code, err.strip()), (1, "GHCR challenge denied: TARGET_ALREADY_VISIBLE"))

    def test_challenge_denies_a_selected_package_that_is_already_visible(self):
        code, _, err = run_cli(["challenge", "--mode", "bootstrap", "--package", PLANNER],
                               challenge_env(PLANNER), PackageStates(**{PLANNER: "private"}))
        self.assertEqual((code, err.strip()), (1, "GHCR challenge denied: TARGET_ALREADY_VISIBLE"))

    def test_challenge_package_must_match_environment(self):
        code, _, err = run_cli(["challenge", "--mode", "bootstrap", "--package", PLANNER],
                               challenge_env(BRIDGE), PackageStates())
        self.assertEqual((code, err.strip()), (1, "GHCR challenge denied: PACKAGE_MISMATCH"))

    def test_after_requires_the_selected_package_private(self):
        digest = "sha256:" + "b" * 64
        env = consumer_env(PLANNER, DIGEST=digest, GH_TOKEN=TOKEN)
        code, out, err = run_cli(["after", "--mode", "bootstrap", "--package", PLANNER], env,
                                 PackageStates(**{PLANNER: "private"}))
        self.assertEqual((code, err), (0, ""))
        self.assertIn("GHCR_GATE_V2=after/bootstrap/" + PLANNER + ":" + view.TARGET_PRIVATE,
                      out.splitlines())
        # Legacy is private, the selected package is not: must be denied.
        code, _, err = run_cli(["after", "--mode", "bootstrap", "--package", PLANNER], env,
                               PackageStates())
        self.assertEqual((code, err.strip()), (1, "GHCR gate denied: TARGET_NOT_PRIVATE"))


WORKFLOWS = ROOT / ".github/workflows"
PUBLISH = (WORKFLOWS / "ghcr-readonly-private-publish.yml").read_text(encoding="utf-8")
CHALLENGE = (WORKFLOWS / "ghcr-readonly-token-preflight.yml").read_text(encoding="utf-8")


def run_blocks(text):
    blocks = []
    for match in re.finditer(r"\n( +)run: \|\n", text):
        indent = len(match.group(1))
        lines = []
        for line in text[match.end():].split("\n"):
            if line.strip() and len(line) - len(line.lstrip(" ")) <= indent:
                break
            lines.append(line)
        blocks.append("\n".join(lines))
    return blocks


class WorkflowTests(unittest.TestCase):
    def options(self, text):
        section = text.split("      package:\n", 1)[1].split("\npermissions:", 1)[0]
        section = re.split(r"\n      [a-z_]+:\n", section)[0]
        self.assertIn("type: choice", section)
        return re.findall(r"^\s+- (\S+)$", section, re.M)

    def test_package_choice_equals_the_reviewed_table(self):
        for name, text in (("publish", PUBLISH), ("challenge", CHALLENGE)):
            with self.subTest(workflow=name):
                self.assertEqual(sorted(self.options(text)), list(packages.NAMES))

    def test_every_gate_call_passes_the_package_from_step_env(self):
        for text, calls in ((CHALLENGE, ("challenge",)), (PUBLISH, ("preflight", "push", "after"))):
            for call in calls:
                with self.subTest(call=call):
                    self.assertEqual(text.count(
                        f'tools.ghcr_gate_v2 {call} --mode "${{MODE}}" --package "${{PACKAGE}}"'), 1)
            self.assertEqual(text.count("tools.ghcr_gate_v2"), len(calls))
        for text in (PUBLISH, CHALLENGE):
            for block in run_blocks(text):
                self.assertNotIn("${{", block)
        self.assertEqual(CHALLENGE.count("PACKAGE: ${{ inputs.package }}"), 1)
        # Exactly two uses in publish: preflight step env and publish job env (not secret).
        self.assertEqual(PUBLISH.count("inputs.package"), 2)

    def test_recipe_is_resolved_from_the_table_before_build_and_never_hardcoded(self):
        resolve = PUBLISH.index("tools.ghcr_packages resolve --package")
        static = PUBLISH.index('python3 -m "${RECIPE_STATIC_CHECK}"')
        push = PUBLISH.index('tools.ghcr_gate_v2 push')
        build = PUBLISH.index("docker/build-push-action@")
        self.assertLess(resolve, static)
        self.assertLess(static, push)
        self.assertLess(push, build)
        for expected in ("file: ./source/${{ env.RECIPE_DOCKERFILE }}",
                         "${{ env.IMAGE }}:sha-${{ inputs.source_sha }}",
                         "org.opencontainers.image.title=${{ env.RECIPE_TITLE }}"):
            self.assertIn(expected, PUBLISH)
        for forbidden in ("ghcr.io/fab242/", "Dockerfile.ci-readonly", "unraid-readonly-mcp",
                          "mcp-update-planner", "mcp-release-bridge"):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, PUBLISH.replace("grep -Eq '^IMAGE=ghcr\\.io/fab242/[a-z0-9-]+$'", "")
                                 .replace("          - mcp-release-bridge\n          - mcp-update-planner\n"
                                          "          - unraid-readonly-mcp\n", ""))

    def test_run_identity_paths_are_unchanged(self):
        self.assertEqual(v2.CONSUMER_WORKFLOW_PATH, ".github/workflows/ghcr-readonly-private-publish.yml")
        self.assertEqual(v2.CHALLENGE_WORKFLOW_PATH, ".github/workflows/ghcr-readonly-token-preflight.yml")


if __name__ == "__main__":
    unittest.main()
