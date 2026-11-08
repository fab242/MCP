"""Offline-only GHCR evidence handoff contract v2 (NOT a publish gate).

Why v2: the v1 contract (``ghcr_evidence_handoff``) binds signed evidence to the
run_id/run_attempt of the *consuming* workflow run. Those values only exist
after dispatch, while ``workflow_dispatch`` inputs are fixed at dispatch, so
evidence could never reach the consuming run. v1 also requires a durable
cross-runner replay store that ephemeral GitHub runners do not have, and its
consume-once rule conflicts with the publish workflow verifying the same
gate in two jobs.

v2 model (R0 analysis 08.11.2026, option A):

* **Challenge run P**: a completed, successful manual run of the read-only
  challenge workflow on ``main``. Its challenge is *derived* from P's public
  identity (domain-separated SHA-256), so nothing secret has to travel.
  Authenticity comes only from the independently pinned issuer key; existence
  and freshness come from P's GitHub run record, fetched by Q via an
  authenticated API call (injected here; this module performs no I/O).
* **Signed evidence** (unchanged v1 schema, verified by the unchanged
  ``verify_evidence``) binds repository, package, source SHA, mode, stage
  ``before``, P's run_id/run_attempt and the derived challenge.
* **Consumer run Q**: the publish workflow run that verifies the evidence.
* **Single-consumer rule** instead of a distributed replay store: Q must be
  the ONLY run of the publish workflow created since P. Order-independent:
  any second consumer denies *all* consumers (fail closed), without relying
  on run-id ordering.
* **purpose**: ``preflight`` verifies without consuming anything and may be
  repeated (also in a re-attempt). ``push`` - the step with side effects -
  additionally requires Q's run_attempt == 1, so a push can never be retried
  with the same evidence. Both jobs of one Q can therefore verify the same
  document (resolves the v1 double-verification conflict).
* **Repository-view consistency**: the repo-scoped single-package view
  (``ghcr_repo_view``) must agree: bootstrap needs the target NOT_VISIBLE
  (precondition only, never absence), publish needs it PRIVATE, and both
  private controls must be PRIVATE.

Only stage ``before`` is covered by signed evidence. The ``after`` check is a
repo-view PRIVATE check on the freshly pushed, repository-linked package.

Not included and separately approval-bound: challenge workflow changes, run
record fetching, issuer CLI, real keys, workflow integration, dispatch,
publishing. All denial codes are fixed and contain no evidence or inventory.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Mapping, Sequence

from tools import ghcr_repo_view as repo_view
from tools.ghcr_inventory_evidence import (
    EvidenceDenied, ExpectedRun, MAX_EVIDENCE_BYTES, MAX_FUTURE_SKEW_SECONDS,
    OfflineReplayLedger, REPOSITORY, verify_evidence,
)

CHALLENGE_WORKFLOW_PATH = ".github/workflows/ghcr-readonly-token-preflight.yml"
CONSUMER_WORKFLOW_PATH = ".github/workflows/ghcr-readonly-private-publish.yml"
WORKFLOW_BRANCH = "main"
WORKFLOW_EVENT = "workflow_dispatch"
CHALLENGE_DOMAIN = b"MCP-GHCR-CHALLENGE-RUN-V2\x00"
CHALLENGE_RUN_MAX_AGE_SECONDS = 1800
MAX_CONSUMER_LISTING = 100
PURPOSES = ("preflight", "push")
MODES = ("bootstrap", "publish")

BOOTSTRAP_OK = "BOOTSTRAP_PRECONDITIONS_MET"
PUBLISH_OK = "PUBLISH_PRECONDITIONS_MET"

_SHA = re.compile(r"[0-9a-f]{40}\Z")
_TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z\Z")
_RUN_FIELDS = ("id", "run_attempt", "path", "head_sha", "head_branch", "event",
               "status", "conclusion", "created_at", "updated_at", "repository")


class HandoffV2Denied(ValueError):
    """Fixed-code denial; never includes evidence, claims, nonces or inventory."""


@dataclass(frozen=True)
class RunRecord:
    """Normalized GitHub workflow-run record. Trusted only if fetched by the
    consumer itself from the authenticated GitHub API, never from dispatch
    inputs or evidence."""

    repository: str
    path: str
    run_id: int
    run_attempt: int
    head_sha: str
    head_branch: str
    event: str
    status: str
    conclusion: str | None
    created_at: int
    updated_at: int


def _positive_int(value: object) -> bool:
    return type(value) is int and value > 0


def _timestamp(value: object) -> int:
    if not isinstance(value, str) or not _TIMESTAMP.fullmatch(value):
        raise HandoffV2Denied("INVALID_RUN_RECORD")
    try:
        parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        raise HandoffV2Denied("INVALID_RUN_RECORD") from None
    return int(parsed.replace(tzinfo=timezone.utc).timestamp())


def parse_run_record(obj: object) -> RunRecord:
    """Strictly normalize one GitHub REST 'workflow run' JSON object."""
    if not isinstance(obj, Mapping) or any(field not in obj for field in _RUN_FIELDS):
        raise HandoffV2Denied("INVALID_RUN_RECORD")
    repository = obj["repository"]
    conclusion = obj["conclusion"]
    if (not isinstance(repository, Mapping)
            or not isinstance(repository.get("full_name"), str)
            or not _positive_int(obj["id"])
            or not _positive_int(obj["run_attempt"])
            or not all(isinstance(obj[field], str) and obj[field]
                       for field in ("path", "head_branch", "event", "status"))
            or not isinstance(obj["head_sha"], str)
            or not _SHA.fullmatch(obj["head_sha"])
            or not (conclusion is None or (isinstance(conclusion, str) and conclusion))):
        raise HandoffV2Denied("INVALID_RUN_RECORD")
    created_at = _timestamp(obj["created_at"])
    updated_at = _timestamp(obj["updated_at"])
    if updated_at < created_at:
        raise HandoffV2Denied("INVALID_RUN_RECORD")
    return RunRecord(
        repository=repository["full_name"], path=obj["path"], run_id=obj["id"],
        run_attempt=obj["run_attempt"], head_sha=obj["head_sha"],
        head_branch=obj["head_branch"], event=obj["event"], status=obj["status"],
        conclusion=conclusion, created_at=created_at, updated_at=updated_at,
    )


def parse_consumer_listing(obj: object) -> tuple[RunRecord, ...]:
    """Normalize a complete, single-page GitHub 'list workflow runs' response.

    Incomplete (total_count != len) or oversized listings fail closed: the
    single-consumer rule is only meaningful over a complete listing.
    """
    if not isinstance(obj, Mapping):
        raise HandoffV2Denied("INCOMPLETE_LISTING")
    total, runs = obj.get("total_count"), obj.get("workflow_runs")
    if (type(total) is not int or not isinstance(runs, list)
            or total != len(runs) or not 1 <= total <= MAX_CONSUMER_LISTING):
        raise HandoffV2Denied("INCOMPLETE_LISTING")
    records = tuple(parse_run_record(item) for item in runs)
    if len({record.run_id for record in records}) != len(records):
        raise HandoffV2Denied("INCOMPLETE_LISTING")
    return records


def derive_challenge(run: RunRecord) -> str:
    """Deterministic, domain-separated 128-bit challenge for challenge run P."""
    if not isinstance(run, RunRecord):
        raise HandoffV2Denied("INVALID_INPUT")
    identity = json.dumps(
        {"head_sha": run.head_sha, "path": run.path, "repository": run.repository,
         "run_attempt": run.run_attempt, "run_id": run.run_id},
        sort_keys=True, separators=(",", ":"), ensure_ascii=True,
    ).encode("ascii")
    return hashlib.sha256(CHALLENGE_DOMAIN + identity).hexdigest()[:32]


def _check_consumer(consumer: RunRecord, purpose: str, now: int) -> None:
    if (consumer.repository != REPOSITORY
            or consumer.path != CONSUMER_WORKFLOW_PATH
            or consumer.head_branch != WORKFLOW_BRANCH
            or consumer.event != WORKFLOW_EVENT
            or consumer.status != "in_progress"
            or consumer.conclusion is not None
            or consumer.created_at > now + MAX_FUTURE_SKEW_SECONDS):
        raise HandoffV2Denied("CONSUMER_MISMATCH")
    if purpose == "push" and consumer.run_attempt != 1:
        raise HandoffV2Denied("CONSUMER_REATTEMPT_DENIED")


def _check_challenge_run(challenge_run: RunRecord, consumer: RunRecord, now: int) -> None:
    if (challenge_run.repository != REPOSITORY
            or challenge_run.path != CHALLENGE_WORKFLOW_PATH
            or challenge_run.head_branch != WORKFLOW_BRANCH
            or challenge_run.event != WORKFLOW_EVENT
            or challenge_run.status != "completed"
            or challenge_run.conclusion != "success"
            or challenge_run.head_sha != consumer.head_sha
            or challenge_run.run_id == consumer.run_id):
        raise HandoffV2Denied("CHALLENGE_RUN_MISMATCH")
    if (consumer.created_at < challenge_run.updated_at
            or challenge_run.created_at > now + MAX_FUTURE_SKEW_SECONDS
            or now - challenge_run.created_at > CHALLENGE_RUN_MAX_AGE_SECONDS):
        raise HandoffV2Denied("CHALLENGE_RUN_STALE")


def _check_single_consumer(consumer: RunRecord, challenge_run: RunRecord,
                           listing: Sequence[RunRecord]) -> None:
    if (not isinstance(listing, (tuple, list))
            or not all(isinstance(record, RunRecord) for record in listing)):
        raise HandoffV2Denied("INCOMPLETE_LISTING")
    if any(record.repository != REPOSITORY or record.path != CONSUMER_WORKFLOW_PATH
           for record in listing):
        raise HandoffV2Denied("INCOMPLETE_LISTING")
    own = [record for record in listing if record.run_id == consumer.run_id]
    if len(own) != 1 or own[0].created_at != consumer.created_at:
        raise HandoffV2Denied("CONSUMER_NOT_LISTED")
    if any(record.run_id != consumer.run_id
           and record.created_at >= challenge_run.created_at
           for record in listing):
        raise HandoffV2Denied("SECOND_CONSUMER")


def _untrusted_checked_at(document: bytes) -> int:
    """Pre-signature parse only; the same bytes are then strictly verified."""
    if not isinstance(document, bytes) or not 1 <= len(document) <= MAX_EVIDENCE_BYTES:
        raise HandoffV2Denied("INVALID_DOCUMENT")
    try:
        checked_at = json.loads(document.decode("utf-8"))["claims"]["checked_at"]
    except (TypeError, ValueError, UnicodeError, KeyError, RecursionError, OverflowError):
        raise HandoffV2Denied("INVALID_DOCUMENT") from None
    if type(checked_at) is not int:
        raise HandoffV2Denied("INVALID_DOCUMENT")
    return checked_at


def verify_handoff_v2(
    document: bytes,
    *,
    purpose: str,
    mode: str,
    consumer: RunRecord,
    challenge_run: RunRecord,
    consumer_listing: Sequence[RunRecord],
    repo_view_observations: Mapping[str, str],
    trusted_issuers: Mapping[str, bytes],
    now: int,
) -> str:
    """Verify a synthetic v2 handoff. Never authorizes a GHCR push by itself.

    Preconditions outside this code: run records fetched by the consumer via
    the authenticated GitHub API, issuer public keys pinned by a reviewed
    change (never from inputs), an accurate runner clock, and a separately
    approved workflow integration.
    """
    if (purpose not in PURPOSES or mode not in MODES
            or type(now) is not int or now <= 0
            or not isinstance(consumer, RunRecord)
            or not isinstance(challenge_run, RunRecord)
            or not isinstance(trusted_issuers, Mapping) or not trusted_issuers):
        raise HandoffV2Denied("INVALID_INPUT")
    _check_consumer(consumer, purpose, now)
    _check_challenge_run(challenge_run, consumer, now)
    _check_single_consumer(consumer, challenge_run, consumer_listing)
    try:
        view_result = repo_view.evaluate(mode, "before", repo_view_observations)
    except repo_view.RepoViewDenied:
        raise HandoffV2Denied("REPO_VIEW_DENIED") from None
    if _untrusted_checked_at(document) < challenge_run.created_at:
        raise HandoffV2Denied("EVIDENCE_BEFORE_CHALLENGE")
    expected = ExpectedRun(
        source_sha=consumer.head_sha, mode=mode, stage="before",
        run_id=challenge_run.run_id, run_attempt=challenge_run.run_attempt,
        challenge=derive_challenge(challenge_run), digest=None,
    )
    try:
        # Fresh process-local ledger on purpose: consumption is bound to the
        # consumer run (single-consumer rule + push attempt 1), not to a
        # per-verification store, so both jobs of one run may verify.
        evidence_result = verify_evidence(
            document, trusted_issuers, expected, now=now,
            replay=OfflineReplayLedger(),
        )
    except EvidenceDenied:
        raise HandoffV2Denied("EVIDENCE_DENIED") from None
    except Exception:
        raise HandoffV2Denied("VERIFIER_UNAVAILABLE") from None
    if mode == "bootstrap":
        if (evidence_result != "ABSENT_PROVISIONAL"
                or view_result != repo_view.BOOTSTRAP_PRECONDITION):
            raise HandoffV2Denied("STATE_MISMATCH")
        return BOOTSTRAP_OK
    if evidence_result != "TARGET_PRIVATE" or view_result != repo_view.TARGET_PRIVATE:
        raise HandoffV2Denied("STATE_MISMATCH")
    return PUBLISH_OK
