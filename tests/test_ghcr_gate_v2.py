"""Synthetic, zero-network tests for the phase-1 GHCR gate CLI (challenge run P).

No real token, GitHub API call, workflow dispatch or GHCR use. HTTP responses
are in-memory fakes; GitHub Actions environment values are fabricated.
"""
from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import unittest
from pathlib import Path
from urllib.error import HTTPError

from tools import ghcr_gate_v2 as gate
from tools import ghcr_handoff_v2 as v2
from tools import ghcr_inventory_evidence as evidence
from tools import ghcr_repo_view as view
from tools import ghcr_run_identity as identity

ROOT = Path(__file__).resolve().parents[1]
TOKEN = "synthetic-token-never-real"
SHA = "a" * 40
RUN_ID = "42500000001"


def actions_env(**changes) -> dict:
    env = {
        "GITHUB_REPOSITORY": "fab242/MCP",
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_WORKFLOW_REF":
            "fab242/MCP/.github/workflows/ghcr-readonly-token-preflight.yml@refs/heads/main",
        "GITHUB_RUN_ID": RUN_ID,
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_SHA": SHA,
        "SOURCE_SHA": SHA,
        "GH_TOKEN": TOKEN,
        "PACKAGE": view.TARGET,
    }
    env.update(changes)
    return {key: value for key, value in env.items() if value is not None}


class FakeResponse:
    def __init__(self, body: bytes):
        self._body = body
        self.status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, limit=-1):
        return self._body if limit < 0 else self._body[:limit]


class FakeGitHub:
    """Fake single-package endpoint; `states` maps package -> PRIVATE/404/public."""

    def __init__(self, target="404", **overrides):
        self.states = {name: "private" for name in view.CONTROLS}
        self.states.update({name: "private" for name in view.PACKAGES if name not in view.CONTROLS})
        self.states[view.TARGET] = target
        self.states.update({k.replace("_", "-"): v for k, v in overrides.items()})
        self.calls = []

    def __call__(self, request, timeout=None):
        name = request.full_url.rsplit("/", 1)[1]
        self.calls.append((name, request.get_header("Authorization")))
        state = self.states[name]
        if state == "404":
            raise HTTPError(request.full_url, 404, "nf", {}, io.BytesIO(b"{}"))
        if state == "403":
            raise HTTPError(request.full_url, 403, "no", {}, io.BytesIO(b'{"message":"x"}'))
        return FakeResponse(json.dumps({
            "name": name, "package_type": "container", "visibility": state,
            "owner": {"login": "fab242"}, "repository": {"full_name": "fab242/MCP"},
        }).encode())


def run_main(argv, env, opener):
    out, err = io.StringIO(), io.StringIO()
    if argv[:1] and argv[0] in ("challenge", "preflight", "push", "after") \
            and "--package" not in argv:
        argv = list(argv) + ["--package", view.TARGET]
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = gate.main(argv, env=env, opener=opener)
    return code, out.getvalue(), err.getvalue()


class IdentityTests(unittest.TestCase):
    def test_valid_actions_environment(self):
        record = gate.challenge_identity(actions_env(GITHUB_RUN_ATTEMPT="3"))
        self.assertEqual(record.repository, "fab242/MCP")
        self.assertEqual(record.path, identity.CHALLENGE_WORKFLOW_PATH)
        self.assertEqual(record.run_id, int(RUN_ID))
        self.assertEqual(record.run_attempt, 3)
        self.assertEqual(record.head_sha, SHA)

    def test_identity_violations_are_denied_with_fixed_codes(self):
        cases = {
            "WRONG_REPOSITORY": [{"GITHUB_REPOSITORY": "fab242/mcp"},
                                 {"GITHUB_REPOSITORY": "fab242/other"},
                                 {"GITHUB_REPOSITORY": None}],
            "WRONG_EVENT": [{"GITHUB_EVENT_NAME": "push"},
                            {"GITHUB_EVENT_NAME": "workflow_run"}],
            "WRONG_REF": [{"GITHUB_REF": "refs/heads/feature"},
                          {"GITHUB_REF": "refs/tags/v1"}],
            "WRONG_WORKFLOW": [
                {"GITHUB_WORKFLOW_REF":
                    "fab242/MCP/.github/workflows/ghcr-readonly-private-publish.yml@refs/heads/main"},
                {"GITHUB_WORKFLOW_REF":
                    "fab242/MCP/.github/workflows/ghcr-readonly-token-preflight.yml@refs/heads/x"},
                {"GITHUB_WORKFLOW_REF": None},
            ],
            "INVALID_RUN_IDENTITY": [{"GITHUB_RUN_ID": "0"}, {"GITHUB_RUN_ID": "12a"},
                                     {"GITHUB_RUN_ID": "1" * 21}, {"GITHUB_RUN_ID": ""},
                                     {"GITHUB_RUN_ATTEMPT": "0"},
                                     {"GITHUB_RUN_ATTEMPT": "12345"},
                                     {"GITHUB_RUN_ATTEMPT": "1\n"}],
            "SOURCE_SHA_MISMATCH": [{"SOURCE_SHA": "b" * 40}, {"SOURCE_SHA": None},
                                    {"GITHUB_SHA": "A" * 40, "SOURCE_SHA": "A" * 40},
                                    {"GITHUB_SHA": "a" * 39, "SOURCE_SHA": "a" * 39}],
        }
        for code, changes in cases.items():
            for change in changes:
                with self.subTest(code=code, change=change):
                    with self.assertRaises(gate.GateV2Denied) as ctx:
                        gate.challenge_identity(actions_env(**change))
                    self.assertEqual(str(ctx.exception), code)

    def test_non_string_environment_values_are_rejected(self):
        with self.assertRaises(gate.GateV2Denied):
            gate.challenge_identity(actions_env(GITHUB_RUN_ID=42500000001))


class ChallengeTests(unittest.TestCase):
    def test_bootstrap_precondition_prints_identity_and_challenge(self):
        github = FakeGitHub(target="404")
        code, out, err = run_main(["challenge", "--mode", "bootstrap"], actions_env(), github)
        self.assertEqual((code, err), (0, ""))
        lines = out.splitlines()
        self.assertEqual(lines[0], "GHCR_CHALLENGE_REPO_VIEW=" + view.BOOTSTRAP_PRECONDITION)
        self.assertIn("GHCR_CHALLENGE_MODE=bootstrap", lines)
        self.assertIn("GHCR_CHALLENGE_RUN_ID=" + RUN_ID, lines)
        self.assertIn("GHCR_CHALLENGE_RUN_ATTEMPT=1", lines)
        self.assertIn("GHCR_CHALLENGE_SOURCE_SHA=" + SHA, lines)
        self.assertNotIn("ABSENT", out.upper())
        self.assertNotIn(TOKEN, out)
        self.assertEqual(sorted(name for name, _ in github.calls), sorted(view.PACKAGES))
        self.assertTrue(all(auth == "Bearer " + TOKEN for _, auth in github.calls))

    def test_printed_challenge_equals_consumer_derivation_from_api_record(self):
        code, out, _ = run_main(["challenge", "--mode", "bootstrap"],
                                actions_env(GITHUB_RUN_ATTEMPT="2"), FakeGitHub())
        self.assertEqual(code, 0)
        printed = [line.split("=", 1)[1] for line in out.splitlines()
                   if line.startswith("GHCR_CHALLENGE=")]
        api_record = v2.parse_run_record({
            "id": int(RUN_ID), "run_attempt": 2,
            "path": ".github/workflows/ghcr-readonly-token-preflight.yml",
            "head_sha": SHA, "head_branch": "main", "event": "workflow_dispatch",
            "status": "completed", "conclusion": "success",
            "created_at": "2026-11-08T21:00:00Z", "updated_at": "2026-11-08T21:01:00Z",
            "repository": {"full_name": "fab242/MCP"},
        })
        self.assertEqual(printed, [v2.derive_challenge(api_record)])

    def test_publish_mode_requires_private_target(self):
        code, out, _ = run_main(["challenge", "--mode", "publish"], actions_env(),
                                FakeGitHub(target="private"))
        self.assertEqual(code, 0)
        self.assertIn("GHCR_CHALLENGE_REPO_VIEW=" + view.TARGET_PRIVATE, out)
        code, out, err = run_main(["challenge", "--mode", "publish"], actions_env(),
                                  FakeGitHub(target="404"))
        self.assertEqual((code, out), (1, ""))
        self.assertEqual(err.strip(), "GHCR challenge denied: TARGET_NOT_PRIVATE")

    def test_denials_print_only_fixed_codes(self):
        cases = [
            (["challenge", "--mode", "bootstrap"], FakeGitHub(target="private"),
             "TARGET_ALREADY_VISIBLE"),
            (["challenge", "--mode", "bootstrap"],
             FakeGitHub(**{"unraid_docker_only_mcp": "404"}), "CONTROLS_NOT_VISIBLE"),
            (["challenge", "--mode", "bootstrap"], FakeGitHub(target="public"),
             "NOT_PRIVATE"),
            (["challenge", "--mode", "bootstrap"],
             FakeGitHub(**{"unraid_docker_authority": "403"}),
             "REPO_VIEW_ERROR=HTTP_403"),
        ]
        for argv, github, expected in cases:
            with self.subTest(expected=expected):
                code, out, err = run_main(argv, actions_env(), github)
                self.assertEqual((code, out), (1, ""))
                self.assertEqual(err.strip(), "GHCR challenge denied: " + expected)
                self.assertNotIn(TOKEN, err)

    def test_identity_is_checked_before_any_network_call(self):
        github = FakeGitHub()
        code, out, err = run_main(["challenge", "--mode", "bootstrap"],
                                  actions_env(GITHUB_REF="refs/heads/dev"), github)
        self.assertEqual((code, out), (1, ""))
        self.assertEqual(err.strip(), "GHCR challenge denied: WRONG_REF")
        self.assertEqual(github.calls, [])

    def test_missing_token_is_denied_without_network(self):
        github = FakeGitHub()
        code, _, err = run_main(["challenge", "--mode", "bootstrap"],
                                actions_env(GH_TOKEN=None), github)
        self.assertEqual(code, 1)
        self.assertEqual(err.strip(), "GHCR challenge denied: MISSING_TOKEN")
        self.assertEqual(github.calls, [])

    def test_invalid_cli_usage_exits_with_usage_error(self):
        for argv in ([], ["challenge"], ["challenge", "--mode", "deploy"],
                     ["deploy", "--mode", "bootstrap"], ["preflight"],
                     ["after", "--mode", "x"]):
            with self.subTest(argv=argv):
                with contextlib.redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit) as ctx:
                        gate.main(argv, env=actions_env(), opener=FakeGitHub())
                self.assertEqual(ctx.exception.code, 2)

    def test_run_challenge_rejects_unknown_mode_directly(self):
        with self.assertRaises(gate.GateV2Denied) as ctx:
            gate.run_challenge("deploy", actions_env(), FakeGitHub(), view.TARGET)
        self.assertEqual(str(ctx.exception), "INVALID_MODE")


class StandardLibraryOnlyTests(unittest.TestCase):
    def test_challenge_path_imports_without_third_party_packages(self):
        code = (
            "import sys\n"
            "for name in ('cryptography', 'jsonschema', 'requests', 'jwt', 'sigstore'):\n"
            "    sys.modules[name] = None\n"
            "import tools.ghcr_gate_v2, tools.ghcr_run_identity, tools.ghcr_repo_view\n"
            "assert 'tools.ghcr_inventory_evidence' not in sys.modules\n"
            "assert 'tools.ghcr_handoff_v2' not in sys.modules\n"
            "print('STDLIB_ONLY_OK')\n"
        )
        result = subprocess.run([sys.executable, "-c", code], cwd=ROOT,
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "STDLIB_ONLY_OK")

    def test_handoff_v2_reexports_identical_identity_objects(self):
        for name in ("RunRecord", "derive_challenge", "HandoffV2Denied",
                     "CHALLENGE_DOMAIN", "CHALLENGE_WORKFLOW_PATH",
                     "CONSUMER_WORKFLOW_PATH", "WORKFLOW_BRANCH", "WORKFLOW_EVENT"):
            with self.subTest(name=name):
                self.assertIs(getattr(v2, name), getattr(identity, name))
        self.assertEqual(identity.REPOSITORY, evidence.REPOSITORY)
        self.assertEqual(identity.REPOSITORY, view.REPOSITORY)


if __name__ == "__main__":
    unittest.main()
