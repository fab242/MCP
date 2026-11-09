"""Static guard tests for the handoff-v2 read-only GHCR publish workflow.

Pure text checks of the reviewed workflow and lock files; nothing is run,
dispatched or published.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

from tools import pilot_check_wheelhouse as wheelhouse

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/ghcr-readonly-private-publish.yml"
GATE_LOCK = ROOT / "requirements-ghcr-gate.lock"
CI_LOCK = ROOT / "requirements-bridge.lock"


def workflow() -> str:
    return WORKFLOW.read_text(encoding="utf-8")


def job(text: str, name: str) -> str:
    start = text.index("\n  " + name + ":\n")
    following = re.search(r"\n  [a-z_]+:\n", text[start + 1:])
    return text[start: start + 1 + following.start()] if following else text[start:]


def run_blocks(text: str) -> list[str]:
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


class PublishWorkflowV2Tests(unittest.TestCase):
    def test_manual_trigger_and_v2_inputs(self):
        text = workflow()
        triggers = text.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
        self.assertIn("  workflow_dispatch:\n", triggers)
        for forbidden in ("  push:", "  pull_request:", "  schedule:", "  workflow_run:",
                          "  repository_dispatch:", "  workflow_call:"):
            self.assertNotIn(forbidden, triggers)
        for name in ("source_sha", "mode", "confirmation", "challenge_run_id", "evidence"):
            with self.subTest(name=name):
                self.assertIn("\n      " + name + ":\n", triggers)

    def test_permissions_are_exact_and_minimal(self):
        text = workflow()
        self.assertIn("\npermissions: {}\n", text)
        preflight = job(text, "private_package_preflight")
        publish = job(text, "ghcr_publish")
        self.assertIn("    permissions:\n      contents: read\n      packages: read\n"
                      "      actions: read\n", preflight)
        self.assertIn("    permissions:\n      contents: read\n      packages: write\n"
                      "      actions: read\n", publish)
        self.assertEqual(text.count("packages: write"), 1)
        self.assertEqual(text.count("actions: read"), 2)
        for forbidden in ("id-token", "actions: write", "contents: write", "write-all",
                          "read-all", "environment:", "pull-requests:", "attestations:"):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, text)

    def test_inputs_reach_the_shell_only_through_step_env(self):
        text = workflow()
        for block in run_blocks(text):
            self.assertNotIn("${{", block)
        for name, variable in (("evidence", "EVIDENCE"), ("challenge_run_id", "CHALLENGE_RUN_ID")):
            with self.subTest(name=name):
                line = "          " + variable + ": ${{ inputs." + name + " }}\n"
                self.assertEqual(text.count(line), 2)
                self.assertEqual(text.count("inputs." + name), 2)
                # Never at job level (6-space indent) where every step would see it.
                self.assertNotIn("\n      " + variable + ":", text)

    def test_gate_v2_replaces_the_list_endpoint_gate_in_order(self):
        text = workflow()
        self.assertNotIn("check_readonly_ghcr_package", text)
        self.assertNotIn("/users/fab242/packages?", text)
        calls = {purpose: "tools.ghcr_gate_v2 " + purpose + ' --mode "${MODE}"'
                 for purpose in ("preflight", "push", "after")}
        for call in calls.values():
            self.assertEqual(text.count(call), 1)
        self.assertEqual(text.count("tools.ghcr_gate_v2"), 3)
        self.assertIn(calls["preflight"], job(text, "private_package_preflight"))
        positions = [text.index(calls["preflight"]), text.index("\n  ghcr_publish:\n"),
                     text.index(calls["push"]), text.index("docker/login-action@"),
                     text.index("docker/build-push-action@"), text.index(calls["after"]),
                     text.index("imagetools inspect")]
        self.assertEqual(positions, sorted(positions))
        self.assertIn("/tmp/mcp-gate-venv/bin/python -m " + calls["preflight"], text)
        self.assertIn("/tmp/mcp-gate-venv/bin/python -m " + calls["push"], text)
        # after is standard-library-only and runs on the system interpreter.
        self.assertIn("PYTHONPATH=source python3 -m " + calls["after"], text)

    def test_gate_wheels_are_hash_pinned_and_verified_before_install(self):
        text = workflow()
        for name, lock in (("private_package_preflight", "requirements-ghcr-gate.lock"),
                           ("ghcr_publish", "source/requirements-ghcr-gate.lock")):
            with self.subTest(job=name):
                body = job(text, name)
                download = body.index("pip download --only-binary=:all: --require-hashes")
                check = body.index("tools.pilot_check_wheelhouse")
                install = body.index("-m pip install --no-index")
                gate = body.index("tools.ghcr_gate_v2")
                self.assertLess(download, check)
                self.assertLess(check, install)
                self.assertLess(install, gate)
                self.assertEqual(body.count("-r " + lock), 2)
                self.assertIn("--lock " + lock, body)
                self.assertIn("--find-links=/tmp/mcp-gate-wheelhouse --only-binary=:all:", body)
        self.assertEqual(text.count("pip install"), 2)
        self.assertEqual(text.count("pip install --no-index"), 2)
        self.assertEqual(text.count("--require-hashes"), 4)

    def test_minimal_gate_lock_is_a_verbatim_subset_of_the_ci_verified_lock(self):
        gate_lock = GATE_LOCK.read_text(encoding="ascii")
        ci_lines = set(CI_LOCK.read_text(encoding="ascii").splitlines())
        requirements = [line for line in gate_lock.splitlines()
                        if line.strip() and not line.startswith("#")]
        self.assertEqual(len(requirements), 3)
        for line in requirements:
            with self.subTest(line=line.split(" ", 1)[0]):
                self.assertIn(line, ci_lines)
        self.assertEqual(set(wheelhouse.parse_lock(gate_lock)),
                         {"cffi", "cryptography", "pycparser"})

    def test_existing_publication_safeguards_remain(self):
        text = workflow()
        for expected in (
            "group: mcp-private-ghcr-readonly-inventory",
            "cancel-in-progress: false",
            "inputs.source_sha == github.sha",
            "github.ref == 'refs/heads/main'",
            "github.repository == 'fab242/MCP'",
            "needs: private_package_preflight",
            "AUTHORIZE_FIRST_PRIVATE_READONLY_GHCR_<sha>",
            'test -z "$(git -C source status --porcelain)"',
            "ghcr.io/fab242/unraid-readonly-mcp:sha-${{ inputs.source_sha }}",
            "docker/login-action@c94ce9fb468520275223c153574b00df6fe4bcc9",
            "docker/build-push-action@10e90e3645eae34f1e60eeb005ba3a3d33f178e8",
            "docker/setup-buildx-action@8d2750c68a42422c14e847fe6c8ac0403b4cbd6f",
            "'attestation-manifest'",
            "Missing exact linux/amd64 manifest",
            "Repeat private package gate before GHCR login",
            "Verify PRIVATE and OCI digest with attached attestations",
        ):
            with self.subTest(expected=expected[:50]):
                self.assertIn(expected, text)
        self.assertEqual(text.count(
            "actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683"), 2)
        self.assertEqual(text.count("persist-credentials: false"), 2)
        for forbidden in ("unraid-docker-authority", "UNRAID_WRITE_API_KEY", "upload-artifact",
                          "gh api", "curl ", "wget ", "-X PATCH", "--method", "DELETE"):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, text)


if __name__ == "__main__":
    unittest.main()
