"""Standard-library-only workflow-run identity for the GHCR handoff v2.

Extracted unchanged from ``tools/ghcr_handoff_v2.py`` so that the read-only
challenge run can derive its challenge on the runner's system Python without
installing third-party packages (``ghcr_handoff_v2`` imports ``cryptography``
through the evidence verifier). ``ghcr_handoff_v2`` re-exports every name.

No I/O, no network, no keys.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

REPOSITORY = "fab242/MCP"
CHALLENGE_WORKFLOW_PATH = ".github/workflows/ghcr-readonly-token-preflight.yml"
CONSUMER_WORKFLOW_PATH = ".github/workflows/ghcr-readonly-private-publish.yml"
WORKFLOW_BRANCH = "main"
WORKFLOW_EVENT = "workflow_dispatch"
CHALLENGE_DOMAIN = b"MCP-GHCR-CHALLENGE-RUN-V2\x00"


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


def derive_challenge(run: RunRecord) -> str:
    """Deterministic, domain-separated 128-bit challenge for challenge run P.

    Only identity fields are bound (repository, path, run_id, run_attempt,
    head_sha); status and timestamps deliberately are not.
    """
    if not isinstance(run, RunRecord):
        raise HandoffV2Denied("INVALID_INPUT")
    identity = json.dumps(
        {"head_sha": run.head_sha, "path": run.path, "repository": run.repository,
         "run_attempt": run.run_attempt, "run_id": run.run_id},
        sort_keys=True, separators=(",", ":"), ensure_ascii=True,
    ).encode("ascii")
    return hashlib.sha256(CHALLENGE_DOMAIN + identity).hexdigest()[:32]
