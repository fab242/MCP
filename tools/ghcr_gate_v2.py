"""Manual GHCR gate CLI v2 - phase 1: only the read-only ``challenge`` subcommand.

Used by ``.github/workflows/ghcr-readonly-token-preflight.yml`` (challenge run
P of the handoff v2 model). It

1. validates the GitHub Actions run identity from the environment (exact
   repository, workflow file on ``refs/heads/main``, ``workflow_dispatch``,
   run id/attempt, source SHA == workflow SHA),
2. reads the repository-scoped single-package view with the job's
   ``GITHUB_TOKEN`` (``packages: read``) and evaluates the stage ``before``
   precondition for the requested mode: both private controls PRIVATE; target
   NOT_VISIBLE for ``bootstrap`` (precondition only, NEVER absence) or PRIVATE
   for ``publish``,
3. prints the challenge-run identity and the derived v2 challenge. Printing is
   a convenience: consumers recompute the challenge from the authenticated run
   record and never trust this output.

It produces no evidence, signs nothing, writes nothing and grants nothing.

This module MUST stay importable with the Python standard library only: the
challenge workflow runs on the runner's system Python without installing
packages. Future subcommands needing ``cryptography`` must import it lazily.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from typing import Mapping

from tools import ghcr_repo_view as repo_view
from tools.ghcr_run_identity import (
    CHALLENGE_WORKFLOW_PATH, REPOSITORY, WORKFLOW_BRANCH, WORKFLOW_EVENT,
    RunRecord, derive_challenge,
)

MODES = ("bootstrap", "publish")
EXPECTED_REF = "refs/heads/" + WORKFLOW_BRANCH
EXPECTED_WORKFLOW_REF = REPOSITORY + "/" + CHALLENGE_WORKFLOW_PATH + "@" + EXPECTED_REF
_RUN_ID = re.compile(r"[1-9][0-9]{0,19}\Z")
_RUN_ATTEMPT = re.compile(r"[1-9][0-9]{0,3}\Z")
_SHA = re.compile(r"[0-9a-f]{40}\Z")


class GateV2Denied(RuntimeError):
    """Fixed-code denial; never contains tokens, responses or inventory."""


def _env(env: Mapping[str, str], name: str) -> str:
    value = env.get(name, "")
    return value if isinstance(value, str) else ""


def challenge_identity(env: Mapping[str, str]) -> RunRecord:
    """Validate and normalize the challenge run's own identity from Actions env."""
    if _env(env, "GITHUB_REPOSITORY") != REPOSITORY:
        raise GateV2Denied("WRONG_REPOSITORY")
    if _env(env, "GITHUB_EVENT_NAME") != WORKFLOW_EVENT:
        raise GateV2Denied("WRONG_EVENT")
    if _env(env, "GITHUB_REF") != EXPECTED_REF:
        raise GateV2Denied("WRONG_REF")
    if _env(env, "GITHUB_WORKFLOW_REF") != EXPECTED_WORKFLOW_REF:
        raise GateV2Denied("WRONG_WORKFLOW")
    run_id, run_attempt = _env(env, "GITHUB_RUN_ID"), _env(env, "GITHUB_RUN_ATTEMPT")
    if not _RUN_ID.fullmatch(run_id) or not _RUN_ATTEMPT.fullmatch(run_attempt):
        raise GateV2Denied("INVALID_RUN_IDENTITY")
    sha = _env(env, "GITHUB_SHA")
    if not _SHA.fullmatch(sha) or _env(env, "SOURCE_SHA") != sha:
        raise GateV2Denied("SOURCE_SHA_MISMATCH")
    # Timestamps/status are not part of the challenge identity (see
    # derive_challenge); the consumer re-derives from the API run record.
    return RunRecord(
        repository=REPOSITORY, path=CHALLENGE_WORKFLOW_PATH, run_id=int(run_id),
        run_attempt=int(run_attempt), head_sha=sha, head_branch=WORKFLOW_BRANCH,
        event=WORKFLOW_EVENT, status="in_progress", conclusion=None,
        created_at=0, updated_at=0,
    )


def run_challenge(mode: str, env: Mapping[str, str], opener=None) -> list[str]:
    """Return fixed-format output lines; raise GateV2Denied on any failure."""
    if mode not in MODES:
        raise GateV2Denied("INVALID_MODE")
    identity = challenge_identity(env)
    try:
        observations = repo_view.observe_all(_env(env, "GH_TOKEN"), opener)
        view_result = repo_view.evaluate(mode, "before", observations)
    except repo_view.RepoViewDenied as exc:
        # RepoViewDenied codes are fixed and data-free by construction.
        raise GateV2Denied(str(exc)) from None
    return [
        "GHCR_CHALLENGE_REPO_VIEW=" + view_result,
        "GHCR_CHALLENGE_MODE=" + mode,
        "GHCR_CHALLENGE_RUN_ID=" + str(identity.run_id),
        "GHCR_CHALLENGE_RUN_ATTEMPT=" + str(identity.run_attempt),
        "GHCR_CHALLENGE_SOURCE_SHA=" + identity.head_sha,
        "GHCR_CHALLENGE=" + derive_challenge(identity),
        "No absence proof, no evidence, no signing; no publishing rights tested or granted.",
    ]


def main(argv=None, env: Mapping[str, str] | None = None, opener=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.ghcr_gate_v2")
    commands = parser.add_subparsers(dest="command", required=True)
    challenge = commands.add_parser("challenge", help="read-only challenge run P")
    challenge.add_argument("--mode", choices=MODES, required=True)
    args = parser.parse_args(argv)
    try:
        lines = run_challenge(args.mode, os.environ if env is None else env, opener)
    except GateV2Denied as exc:
        print("GHCR challenge denied: " + str(exc), file=sys.stderr)
        return 1
    for line in lines:
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
