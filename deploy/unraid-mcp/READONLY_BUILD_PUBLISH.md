# Read-only MCP: build and publication safety contract (source only)

Scope: `fab242/MCP`, independent read-only inventory MCP added by merged PR #19.
This PR **does not build, run, push, deploy or authorize publication**.

## Verified inputs and source limitations

- Reuse the 28 SHA256-hash-pinned Python 3.12/linux/amd64 wheels from
  `deploy/unraid-mcp/requirements.docker-only.lock`, already downloaded,
  hash-validated and executed in prior PR SDK2 CI. The read-only runtime
  uses **the same complete locked set**, not a claim of minimal dependency count.
- Build base pinned to
  `python:3.12-slim-bookworm@sha256:935c3c5b12357a7e10caa9c1e6ca5692344d97cf229832ef584be2cec9fc03df`,
  which was used in the successful manually approved GHCR run 42353171300.
  This verifies identity and previous use, **not** current vulnerability-free status.
- The dedicated `Dockerfile.ci-readonly` copies *only* `tools/unraid_readonly`
  and the frozen lock; never `tools/unraid_docker_only`, Authority, operator
  approvals, Docker socket, host filesystem or new network helper.
- `compose.readonly.yaml` continues to have no host ports. It needs a
  **future** separately published private immutable read-only image digest;
  no existing Docker-only or Authority image may be substituted.

## Published Unraid schema evidence (not a live host test)

Documentation:
- https://docs.unraid.net/API/how-to-use-the-api/
- https://github.com/unraid/api/blob/main/api/generated-schema.graphql

The upstream *current main* generated GraphQL schema confirms
`Query.vars: Vars!` / `Vars.version: String`,
`Query.docker: Docker` / `Docker.containers` (id/names/state/status),
and `Docker.networks` / `DockerNetwork` (id/name/driver/scope).
The publicly documented quickstart also shows
`dockerContainers` as a top-level query. **These are distinct versions or
surface conventions, not proof that an installed host supports every query.**
The local Unraid build, precise role/permission names and TLS trust remain
unverified. No GraphQL introspection or live API calls are performed by PR CI.

When a live host differs, the current reader denies the field request.
There is no broad fallback, arbitrary GraphQL, mutation, docker.sock or
independent backup status reader.
`unraid_get_backup_status` always returns `unsupported` until an
independently reviewed authoritative metadata source exists.

## Required PR-only verification

- `validate`: synthetic/fake GraphQL schema failures, missing/null fields,
  fail-closed GHCR modes/identity, Compose isolation, locked Dockerfile policy.
- `sdk2_runtime`: installs existing 28 SHA-256-checked wheels offline, then
  executes both old Docker-only and **new** real MCP-SDK-v2/ASGI protocol tests.
  New tests verify initialize, tool discovery, four tool calls, deny unauthorized
  bearer, deny wrong Host, deny unknown writer tool.
- Tests do **not** start Docker, contact Unraid, create packages, open a tunnel
  or prove a private GHCR digest.
- A separately authorized later build review may use `docker buildx build
  --push=false` and/or CI-local loading; no build is performed by this PR.

## Current gate (handoff v2, since 09.11.2026)

The sections below on the list-endpoint preflight are **historical and superseded**.
The listing endpoint `GET /users/fab242/packages` is not enabled for GitHub App
tokens (`GITHUB_TOKEN`), which caused the CI HTTP 400. Current flow:

1. **Challenge run** `ghcr-readonly-token-preflight.yml` (read-only, `mode` input):
   single-package repo view (`tools/ghcr_repo_view.py`; both private controls
   PRIVATE, target NOT_VISIBLE for bootstrap / PRIVATE for publish; 404 is never
   absence) and output of the derived challenge.
2. **Local issuer** `tools/ghcr_issue_evidence.py` on the owner's machine (classic
   PAT `read:packages` via getpass, complete namespace observation, SQLite ledger,
   Ed25519 key pinned in `tools/ghcr_trust.py`): signed evidence valid 5 minutes.
3. **Publish workflow** with `challenge_run_id` and `evidence` inputs (env only):
   `ghcr_gate_v2 preflight` → `push` (single consumer, attempt 1) → build/push →
   `after` (repo view PRIVATE) and the unchanged digest/attestation checks.

Never re-run; on any failure start again with a fresh challenge run. First private
publication: `ghcr.io/fab242/unraid-readonly-mcp@sha256:7e9e96818daf8f58fa888de586662738040e3edd026339238081d1e05255a65c`
(run 42579532569, 09.11.2026).

## GHCR publication gate: separate R3 approval required

Only `.github/workflows/ghcr-readonly-private-publish.yml` may publish the
single new package `ghcr.io/fab242/unraid-readonly-mcp`. It has
**workflow_dispatch only**; its presence after merging does not authorize
a run. Never reuse `ghcr-private-publish.yml`: it targets two unrelated
immutable images.

Before an expressly approved manual run, the operator must separately confirm:
1. Exact protected `main` source SHA (full 40 hex) and `main` branch.
   The workflow requires input SHA = workflow commit SHA = checked-out SHA.
2. `mode=bootstrap` **only** if GHCR package is absent; `publish`
   **only** if already private. The read-only preflight uses
   `packages:read` and checks its status before publication.
3. Exact confirmation phrase
   `AUTHORIZE_FIRST_PRIVATE_READONLY_GHCR_<SHA>` (bootstrap) or
   `AUTHORIZE_PRIVATE_READONLY_GHCR_<SHA>` (publish), supplied only after
   an independently informed **R3 private publication authorization**.
4. The single publisher job gets `packages:write` on an ephemeral
   GITHUB_TOKEN, rechecks the private/absent state immediately before login,
   publishes exactly one SHA tag, and checks post-push private visibility,
   OCI manifest digest, linux/amd64 descriptor and SBOM/provenance
   attestation-manifest. Never tag `latest` or generate public releases.
5. Initial GHCR package visibility cannot be verified until first push;
   bootstrap is not atomic. If post-push PRIVATE verification fails,
   STOP, investigate; no automatic privacy fix or retry.

The private package API preflight now reads the authenticated user's
visible container inventory through `GET /users/fab242/packages?package_type=container`,
paging through every page (maximum 100 pages at 100 entries, otherwise deny).
GitHub documents this as a listing of packages *accessible to the requester*,
including GitHub App installation tokens. `GET /users/fab242/packages/container/<name>`
is unsuitable as proof of private package access; it describes an individual
public package in the documented user endpoint contract.

The list must be valid, complete within the pagination bound, and include
**both** previously existing private control packages `unraid-docker-only-mcp`
and `unraid-docker-authority` with private visibility and the exact user
owner `fab242`. A target not present is considered provisionally `absent`
**only** after those positive controls succeed. HTTP 404, 401, 403, 429, 5xx,
malformed responses, duplicate names, missing control packages, unknown
visibility and partial listings stop publication. During `publish` and after
bootstrap the target itself must appear with visibility `private`.

**Residual limitation:** A `GITHUB_TOKEN` scoped to `fab242/MCP` might see
some private packages but not the entire private user namespace. Positive
controls prove private-package access, NOT exhaustive rights over all private
packages. Therefore the list alone cannot prove universally that the
namespace is unused, cannot independently prove the token can publish, and
cannot eliminate a race between list and push. The verified screenshots and
a separately authorized operator check remain essential for bootstrap.

**Non-atomic first push:** GitHub documents private-by-default first creation
of GHCR container packages, but there is no demonstrated atomic
"create-and-verify-private-or-rollback" operation. The post-push visibility
check cannot undo a public or otherwise mistaken publication. No automatic
retry, visibility rewrite, package deletion, or publish is authorized by
this source-only patch. A **new distinct R3 publication approval** must
explicitly consider these residual risks. No new credentials or live
checks have been provisioned.

Official documentation:
- https://docs.github.com/en/rest/packages/packages?apiVersion=2022-11-28
- https://docs.github.com/en/packages/working-with-a-github-packages-registry/working-with-the-container-registry

## Optional, separate read-only token preflight (source-only, never auto-run)

`.github/workflows/ghcr-readonly-token-preflight.yml` is a DISTINCT
`workflow_dispatch`-only workflow requiring an exact current `main` SHA.
It is **not** the publishing workflow and does not contain Docker login, build,
push, GHCR write permission, upload-artifact, package mutation or deployment.
Only `contents:read` (checkout) and `packages:read` are explicitly requested
in its sole job. The GITHUB_TOKEN is used transiently by the existing
`tools.check_readonly_ghcr_package.status` GET-only inventory function; the
result is checked with `check("bootstrap", "before", state)`. A pass means
**both** private known control packages are visible and this token's complete
accessible listing does not include `unraid-readonly-mcp`. Inventory records
and token values are not printed.

A failure is expected, safe and informative if the workflow token lacks access
to either control package, the endpoint rejects its token type, pagination
cannot complete, or the target already exists. **Do not relax the gate to make
a failed preflight pass.** Only offline/synthetic PR-CI exercises this new
workflow's contract. Any manual run needs a **separate authorization**;
merging this source alone neither runs it nor grants consent to run it.

Limitations: successful read-only access does **not** prove `packages:write`
for a different job, complete visibility of all private packages, an
uncontended namespace, or atomic/private first publication. Initial GHCR
private visibility is verified only after an independently authorized first
push; a failed post-push check cannot reverse the push. Any first private
GHCR bootstrap remains a separate, express R3 decision.

No publish, dispatch, user/organization settings, registry access, Unraid, HA,
OpenAI tunnel, API credential, merge, release or host modification is approved.
