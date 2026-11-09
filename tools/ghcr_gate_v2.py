"""Manual GHCR gate CLI v2 (handoff v2). Not wired into the publish workflow yet.

Subcommands:

``challenge`` (phase 1, used by ``ghcr-readonly-token-preflight.yml``)
    Challenge run P: validates its own Actions identity, evaluates the
    repository-scoped single-package view for stage ``before`` (both private
    controls PRIVATE; target NOT_VISIBLE for ``bootstrap`` - precondition
    only, NEVER absence - or PRIVATE for ``publish``) and prints the
    challenge-run identity plus the derived challenge. No evidence, signing,
    writes or rights.

``preflight`` / ``push`` (phase 2, for a future consumer run Q)
    Validates Q's Actions identity and the existing exact publication
    confirmation, reads ``CHALLENGE_RUN_ID`` and ``EVIDENCE`` only from the
    environment (strict formats), requires a pinned issuer key
    (``tools/ghcr_trust.py``; an empty pin -> ``NO_TRUSTED_ISSUER``),
    fetches Q's and P's run records and the single-consumer listing with Q's
    ``GITHUB_TOKEN``, reads the repo view and calls
    ``ghcr_handoff_v2.verify_handoff_v2``. ``push`` additionally requires
    run_attempt 1. The evidence is never printed. The gate never pushes.

``after`` (phase 2)
    Validates identity, confirmation and digest format and requires the
    freshly pushed target to be PRIVATE in the repo view.

Import rule: this module and the ``challenge``/``after`` paths MUST stay
standard-library-only (the challenge workflow uses the runner's system
Python). ``preflight``/``push`` import ``cryptography``-dependent modules
lazily. Every denial is a fixed, data-free code.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import time
from typing import Mapping

from tools import ghcr_packages
from tools import ghcr_repo_view as repo_view
from tools.check_readonly_ghcr_package import GateDenied, approval
from tools.ghcr_run_identity import (
    CHALLENGE_WORKFLOW_PATH, CONSUMER_WORKFLOW_PATH, REPOSITORY, WORKFLOW_BRANCH,
    WORKFLOW_EVENT, RunRecord, derive_challenge,
)

MODES = ("bootstrap", "publish")
VERIFY_PURPOSES = ("preflight", "push")
EXPECTED_REF = "refs/heads/" + WORKFLOW_BRANCH
EXPECTED_WORKFLOW_REF = REPOSITORY + "/" + CHALLENGE_WORKFLOW_PATH + "@" + EXPECTED_REF
CONSUMER_WORKFLOW_REF = REPOSITORY + "/" + CONSUMER_WORKFLOW_PATH + "@" + EXPECTED_REF
MAX_EVIDENCE_INPUT = 8192
_RUN_ID = re.compile(r"[1-9][0-9]{0,19}\Z")
_RUN_ATTEMPT = re.compile(r"[1-9][0-9]{0,3}\Z")
_SHA = re.compile(r"[0-9a-f]{40}\Z")
_EVIDENCE = re.compile(r"\{[\x20-\x7e]{0,%d}\}\Z" % (MAX_EVIDENCE_INPUT - 2))
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")


class GateV2Denied(RuntimeError):
    """Fixed-code denial; never contains tokens, responses, evidence or inventory."""


def _env(env: Mapping[str, str], name: str) -> str:
    value = env.get(name, "")
    return value if isinstance(value, str) else ""


def _run_env(env: Mapping[str, str], workflow_ref: str) -> tuple[int, int, str]:
    """Validate the Actions run identity for one exact workflow file on main."""
    if _env(env, "GITHUB_REPOSITORY") != REPOSITORY:
        raise GateV2Denied("WRONG_REPOSITORY")
    if _env(env, "GITHUB_EVENT_NAME") != WORKFLOW_EVENT:
        raise GateV2Denied("WRONG_EVENT")
    if _env(env, "GITHUB_REF") != EXPECTED_REF:
        raise GateV2Denied("WRONG_REF")
    if _env(env, "GITHUB_WORKFLOW_REF") != workflow_ref:
        raise GateV2Denied("WRONG_WORKFLOW")
    run_id, run_attempt = _env(env, "GITHUB_RUN_ID"), _env(env, "GITHUB_RUN_ATTEMPT")
    if not _RUN_ID.fullmatch(run_id) or not _RUN_ATTEMPT.fullmatch(run_attempt):
        raise GateV2Denied("INVALID_RUN_IDENTITY")
    sha = _env(env, "GITHUB_SHA")
    if not _SHA.fullmatch(sha) or _env(env, "SOURCE_SHA") != sha:
        raise GateV2Denied("SOURCE_SHA_MISMATCH")
    return int(run_id), int(run_attempt), sha


def challenge_identity(env: Mapping[str, str]) -> RunRecord:
    """Validate and normalize the challenge run's own identity from Actions env."""
    run_id, run_attempt, sha = _run_env(env, EXPECTED_WORKFLOW_REF)
    # Timestamps/status are not part of the challenge identity (see
    # derive_challenge); the consumer re-derives from the API run record.
    return RunRecord(
        repository=REPOSITORY, path=CHALLENGE_WORKFLOW_PATH, run_id=run_id,
        run_attempt=run_attempt, head_sha=sha, head_branch=WORKFLOW_BRANCH,
        event=WORKFLOW_EVENT, status="in_progress", conclusion=None,
        created_at=0, updated_at=0,
    )


def _package(package: object, env: Mapping[str, str]) -> str:
    """The selected package must be a reviewed table entry AND equal the env value."""
    if not isinstance(package, str) or package not in ghcr_packages.PACKAGES:
        raise GateV2Denied("UNKNOWN_PACKAGE")
    if _env(env, "PACKAGE") != package:
        raise GateV2Denied("PACKAGE_MISMATCH")
    return package


def run_challenge(mode: str, env: Mapping[str, str], opener=None,
                  package: str = "") -> list[str]:
    """Return fixed-format output lines; raise GateV2Denied on any failure."""
    if mode not in MODES:
        raise GateV2Denied("INVALID_MODE")
    package = _package(package, env)
    identity = challenge_identity(env)
    try:
        observations = repo_view.observe_all(_env(env, "GH_TOKEN"), opener)
        view_result = repo_view.evaluate(mode, "before", observations, package)
    except repo_view.RepoViewDenied as exc:
        # RepoViewDenied codes are fixed and data-free by construction.
        raise GateV2Denied(str(exc)) from None
    return [
        "GHCR_CHALLENGE_REPO_VIEW=" + view_result,
        "GHCR_CHALLENGE_MODE=" + mode,
        "GHCR_CHALLENGE_PACKAGE=" + package,
        "GHCR_CHALLENGE_RUN_ID=" + str(identity.run_id),
        "GHCR_CHALLENGE_RUN_ATTEMPT=" + str(identity.run_attempt),
        "GHCR_CHALLENGE_SOURCE_SHA=" + identity.head_sha,
        "GHCR_CHALLENGE=" + derive_challenge(identity),
        "No absence proof, no evidence, no signing; no publishing rights tested or granted.",
    ]


def _consumer_context(mode: str, env: Mapping[str, str],
                      package: str) -> tuple[int, int, str]:
    if mode not in MODES:
        raise GateV2Denied("INVALID_MODE")
    package = _package(package, env)
    run_id, run_attempt, sha = _run_env(env, CONSUMER_WORKFLOW_REF)
    try:
        # Exact, separately approved, package-bound publication confirmation.
        approval(_env(env, "SOURCE_SHA"), sha, mode, _env(env, "CONFIRMATION"), package)
    except GateDenied:
        raise GateV2Denied("APPROVAL_DENIED") from None
    return run_id, run_attempt, sha


def _pinned_issuers(trusted: Mapping[str, bytes] | None) -> Mapping[str, bytes]:
    if trusted is None:
        from tools import ghcr_trust
        try:
            trusted = ghcr_trust.trusted_issuers()
        except ghcr_trust.TrustDenied:
            raise GateV2Denied("INVALID_TRUST_PIN") from None
    if not isinstance(trusted, Mapping) or not trusted:
        raise GateV2Denied("NO_TRUSTED_ISSUER")
    return trusted


def run_verify(purpose: str, mode: str, env: Mapping[str, str], opener=None,
               trusted: Mapping[str, bytes] | None = None, clock=time.time,
               package: str = "") -> list[str]:
    """Consumer-side v2 verification (preflight or push). Never pushes."""
    if purpose not in VERIFY_PURPOSES:
        raise GateV2Denied("INVALID_PURPOSE")
    run_id, run_attempt, sha = _consumer_context(mode, env, package)
    challenge_run_id = _env(env, "CHALLENGE_RUN_ID")
    if not _RUN_ID.fullmatch(challenge_run_id):
        raise GateV2Denied("INVALID_CHALLENGE_RUN_ID")
    evidence = _env(env, "EVIDENCE")
    if not _EVIDENCE.fullmatch(evidence):
        raise GateV2Denied("INVALID_EVIDENCE_INPUT")
    issuers = _pinned_issuers(trusted)
    # Lazy: these modules require third-party packages (cryptography).
    from tools import ghcr_handoff_v2 as v2
    from tools import ghcr_run_records as records
    token = _env(env, "GH_TOKEN")
    try:
        consumer = records.fetch_run(run_id, token, opener)
        if consumer.run_attempt != run_attempt or consumer.head_sha != sha:
            raise GateV2Denied("CONSUMER_ENV_MISMATCH")
        challenge_run = records.fetch_run(int(challenge_run_id), token, opener)
        listing = records.fetch_consumer_listing(challenge_run.created_at, token, opener)
        observations = repo_view.observe_all(token, opener)
        result = v2.verify_handoff_v2(
            evidence.encode("ascii"), purpose=purpose, mode=mode, consumer=consumer,
            challenge_run=challenge_run, consumer_listing=listing,
            repo_view_observations=observations, trusted_issuers=issuers,
            now=int(clock()), package=package,
        )
    except GateV2Denied:
        raise
    except records.RunRecordsDenied as exc:
        raise GateV2Denied(str(exc)) from None
    except repo_view.RepoViewDenied as exc:
        raise GateV2Denied(str(exc)) from None
    except v2.HandoffV2Denied as exc:
        raise GateV2Denied("HANDOFF_" + str(exc)) from None
    return [
        "GHCR_GATE_V2=" + purpose + "/" + mode + "/" + package + ":" + result,
        "Evidence content is never printed; this gate performs no push.",
    ]


def run_after(mode: str, env: Mapping[str, str], opener=None,
              package: str = "") -> list[str]:
    """Post-push check: target PRIVATE in the repo view; digest format only."""
    _consumer_context(mode, env, package)
    digest = _env(env, "DIGEST")
    if not _DIGEST.fullmatch(digest):
        raise GateV2Denied("INVALID_DIGEST")
    try:
        observations = repo_view.observe_all(_env(env, "GH_TOKEN"), opener)
        result = repo_view.evaluate(mode, "after", observations, package)
    except repo_view.RepoViewDenied as exc:
        raise GateV2Denied(str(exc)) from None
    return [
        "GHCR_GATE_V2=after/" + mode + "/" + package + ":" + result,
        "GHCR_GATE_V2_DIGEST=" + digest,
        "No visibility change, deletion or retry is performed by this gate.",
    ]


def main(argv=None, env: Mapping[str, str] | None = None, opener=None,
         trusted: Mapping[str, bytes] | None = None, clock=time.time) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.ghcr_gate_v2")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (("challenge", "read-only challenge run P"),
                       ("preflight", "consumer verification without consumption"),
                       ("push", "consumer verification before push (attempt 1 only)"),
                       ("after", "post-push repo-view PRIVATE check")):
        sub_parser = commands.add_parser(name, help=text)
        sub_parser.add_argument("--mode", choices=MODES, required=True)
        sub_parser.add_argument("--package", choices=ghcr_packages.NAMES, required=True)
    args = parser.parse_args(argv)
    environment = os.environ if env is None else env
    try:
        if args.command == "challenge":
            lines = run_challenge(args.mode, environment, opener, args.package)
        elif args.command == "after":
            lines = run_after(args.mode, environment, opener, args.package)
        else:
            lines = run_verify(args.command, args.mode, environment, opener,
                               trusted, clock, args.package)
    except GateV2Denied as exc:
        prefix = "GHCR challenge denied: " if args.command == "challenge" else "GHCR gate denied: "
        print(prefix + str(exc), file=sys.stderr)
        return 1
    for line in lines:
        print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
