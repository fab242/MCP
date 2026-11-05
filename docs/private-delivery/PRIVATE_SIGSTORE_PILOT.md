# Private Sigstore Signing Pilot – gated code only

## This repository is not a signing service

This pull request adds only a manually dispatchable GitHub Actions signer,
offline draft-manifest tools, isolated fake fixture and defensive tests.
No tag, GitHub Release, release upload, Sigstore signature, GitHub App, secret
or HA/Unraid installation is created by the PR. **Do not run the workflow**
without a separate express approval for the actual signing event and disclosure.

## Public Rekor disclosure is irreversible

Keyless Sigstore via GitHub OIDC creates a publicly discoverable transparency
log entry. Private repository/workflow identity, ref, source commit and
artifact hash may become public, even if GitHub release contents remain private.
A user entering the dispatch confirmation is not a substitute for obtaining
separate express disclosure approval first.

## Required separate live approvals and ordering

1. Approve merge of this PR *separately*; the new workflow has only
   `workflow_dispatch`, no `push`, `pull_request`, `release` or schedule.
2. Approve tag `v0.0.1` at a reviewed, verified commit, assess tag
   protections and ensure the intended workflow code is pinned by the ref.
3. Approve a **draft-only** GitHub Release with tag `v0.0.1`,
   `target_commitish` set to that exact 40-character commit, and
   `prerelease: false`, `draft: true`.
4. Separately approve uploading the harmless, non-installable
   `tests/fixtures/private-pilot/pilot-card.js` file to the draft.
   Capture the numeric Release and uploaded asset IDs. GitHub must report
   `state: uploaded`, size and `sha256:` digest equal to source bytes.
   No other release assets are permitted during preparation.
5. Obtain explicit public-Sigstore-log privacy approval and permission
   to sign **in this named repository at this named tag**.
6. Only then manually dispatch `private-sigstore-pilot.yml` on tag
   `v0.0.1` with the approved numeric Release/asset IDs and the exact
   confirmation string `I_AUTHORIZE_PUBLIC_SIGSTORE_LOG`.
7. The workflow reads the draft through a read-only GitHub API token,
   verifies the metadata and local asset digest, creates the contract-v1
   JSON manifest and signs the original bytes via GitHub OIDC.
8. It verifies the signature via `SigstoreVerifier.verify()` and
   `workflow_dispatch` issuer/workflow/commit/ref matching, and saves
   only `release-manifest.json` and `release-manifest.sigstore.json`
   as a **one-day private GitHub Actions artifact**. The runner has no
   GitHub Release write permission.
9. Attaching the signed files to the Release needs a **new independent**
   GitHub asset-upload approval. Publishing the Release also needs an
   independent separate publication approval. Do not treat either as
   included in running this workflow.
10. Future GitHub App setup, Bridge access to private Release assets,
    HA or Unraid installers and any host actions each need their own approval.

## Offline validation (safe with no credentials)

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-bridge.lock
.venv/bin/python -m unittest discover -s tests -p "test_*.py" -v
.venv/bin/python -m compileall -q bridge tools tests
```

The existing PR-only workflow runs these tests; it never dispatches the
signing workflow. Tests cover allowed/different tag, commit, ID, asset filename,
asset state, size, actual SHA-256, missing GitHub server digest, duplicates,
unexpected additional assets and default-denied configuration. Synthetic data
in `release-draft.json` is *not* an actual GitHub Release.

## CLI design

Both tools are local-only. They accept an already obtained JSON snapshot
from a protected draft Release and a local copy of the reviewed test fixture.
Run them as Python modules so the existing `bridge` package is importable:

```sh
python -m tools.pilot_prepare_manifest \
  --release-json draft-release.json \
  --artifact tests/fixtures/private-pilot/pilot-card.js \
  --release-id <AUTHORIZED_DRAFT_ID> \
  --asset-id <AUTHORIZED_ASSET_ID> \
  --tag v0.0.1 --commit <ACTUAL_TAG_COMMIT_SHA> \
  --output release-manifest.json

python -m tools.pilot_verify_signed_bundle \
  --manifest release-manifest.json --bundle release-manifest.sigstore.json \
  --release-json draft-release.json \
  --artifact tests/fixtures/private-pilot/pilot-card.js \
  --release-id <AUTHORIZED_DRAFT_ID> \
  --asset-id <AUTHORIZED_ASSET_ID> \
  --tag v0.0.1 --commit <ACTUAL_TAG_COMMIT_SHA>
```

Those are future-use placeholders, **not** commands to execute before
authorizing and creating a private GitHub Release draft and signature.

## Trust boundaries and deployment gap

The test uses `project_id=MCP`, `target=ha_card` only because Release
Contract v1 does not yet offer an isolated `test_fixture` target. The JS file
is **NOT** an HA card, not installable, never part of a production allowlist,
and must never appear as an eligible HA update. The signature fixture accepted
in PR #4 was for a public foreign repository and also is not a private
Release Contract v1 end-to-end proof.

A real signed private manifest must pass the exact signer and digest checks
before any future installation route is developed or enabled. Offline tests
with a mocked verifier only test metadata orchestration; do not count them
as positive private cryptographic verification. No bridge is running in
Home Assistant, Unraid or on a host.

## Security hardening after PR #5 – external Ed25519 authorization gate (PR #6)

**This PR changes only code and tests. No signature, GitHub tag, draft,
asset upload, settings change or workflow execution is permitted.**

A manual dispatch no longer grants signing capability merely by typing
`I_AUTHORIZE_PUBLIC_SIGSTORE_LOG`. Two **separate jobs** protect the OIDC
operation:

1. `authorize` runs with `contents: read`, **without** `id-token: write`.
   It reads the existing GitHub Release draft and the live lightweight
   `refs/tags/v0.0.1` commit ref, checks the local non-installable test file,
   and verifies a canonical Ed25519 external approval with an independent,
   hard-pinned public-key SHA-256 fingerprint.
2. `sign-pilot` requires the first job to succeed. It re-fetches the
   current draft and tag and **re-verifies** the complete approval and payload
   digest immediately before signing. This also protects against stale job
   reruns and metadata changes between stages. Only this job has
   `id-token: write`. It has no GitHub Release write scope.

### Default-deny key activation

`tools/pilot_verify_approval.py` sets
`TRUSTED_APPROVER_ED25519_PUBLIC_KEY_SHA256 = None`.
**There is no authorized production approver key yet.** Thus even a valid
test-key signature is rejected by the actual CLI. This PR does not generate
or store any approval private key, public key, secret, or production fingerprint.

To enable actual signing later requires a *separate expressly approved
code PR* pinning the SHA-256 of an independently controlled approver's
32-byte Ed25519 **public key**, a separate merge, and successful review of
GitHub ref protection. The signer private key must be generated/stored
OFF the GitHub runner, repository and ChatGPT/Claude chat. Never accept a
fingerprint from workflow inputs, GitHub variables or environment variables;
the dispatch-supplied public key is untrusted until its hash matches the
hard-coded audited pin.

### Canonical signed approval format

For the future offline approver, UTF-8 JSON must be serialized with
`json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)`.
The cryptographic signature is Ed25519 over the exact bytes:

```text
b"MCP-SIGSTORE-PILOT-EXTERNAL-APPROVAL-V1\x00" + canonical_json_bytes
```

Exact fields (unknown/duplicate fields rejected):

| Field | Required value |
| --- | --- |
| `schema_version` | integer `1` |
| `purpose` | `private-sigstore-pilot-public-log-and-signature-v1` |
| `repository` | `fab242/MCP` |
| `workflow` | `.github/workflows/private-sigstore-pilot.yml` |
| `event` | `workflow_dispatch` |
| `ref` | `refs/tags/v0.0.1` |
| `source_commit` | verified lowercase 40-character commit SHA |
| `draft_release_id` and `asset_id` | exact approved positive numeric GitHub IDs |
| `artifact_sha256` | GitHub-confirmed `sha256:<64 lowercase hex>` for actual file bytes |
| `public_log_consent` | literal JSON `true` explicitly authorized |
| `issued_at`, `expires_at` | Unix seconds; maximum 15-minute lifetime |
| `nonce` | 32 lowercase hex characters, unique per approval |

The exact canonical payload, 64-byte signature and raw 32-byte public key
are supplied as **unpadded base64url** dispatch inputs. Their authenticity
is checked inside both jobs, and fields are compared with live read-only
GitHub metadata, actual file SHA-256 and the workflow's commit/tag.

The checker never signs, uploads or writes to GitHub. The positive test
uses ephemeral in-memory Ed25519 test keys with an in-test temporary patch
of the pin; the productive CLI **always rejects** without the approved pin.

### Residual risks and independent setup permissions

- **Replay:** A signed approval may be replayed during its short validity
  window; no stateful one-time-use ledger exists. A unique nonce alone is
  not anti-replay. Separate GitHub workflow run controls, immutable tag,
  manual oversight and any stronger anti-replay system require future
  authorization.
- **Mutable code/tag:** An actor allowed to replace the protected tag or
  edit the workflow can remove local safeguards. A separate, verified
  GitHub tag ruleset, workflow protection and limited bypass principals
  are necessary before any actual signing.
- **Environment reviewers:** Not configured or verified. Do **not** add
  `environment:` to the job and assume approval, because GitHub may
  auto-create an unprotected environment. Check plan availability and
  independently configure protections before relying on them.
- **Public disclosure:** Sigstore keyless signing can publicly disclose
  private repo name, workflow, ref, source SHA and digest. Consent and
  signing require a separate explicit user authorization.
- **Other workflows:** This gate controls only the pilot's checked
  workflow; it cannot prevent an authorized writer from creating an
  entirely different workflow without repository-level protections.
- **No installation:** Test `ha_card` is intentionally an inert fixture,
  not a Home Assistant update. No HA, Unraid or host operations authorized.

### Offline verification and acceptance

Run the existing PR-only workflow's full tests, including
`tests/test_pilot_approval.py` (real Ed25519 checks with ephemeral
memory-only keys), and `tests/test_pilot_workflow_guards.py`.
The tests must show: default deny, actual Ed25519 acceptance only under
a test-injected pin, signature tampering, wrong key, payload/scope/repo/
workflow/ref/commit/asset/digest, expired grants, broken/noncanonical
JSON, tag ref changes and missing public-log consent all rejected.
All previous real *public* Sigstore tests remain passing; there is
still **no real private signing integration test** until distinct
future permissions are granted.

## PR #7 – hash-locked runtime and OIDC-isolated three-job workflow

**Scope: code-only.** No tag, Release, draft, GitHub settings, private keys,
Sigstore signatures or public Rekor events are created or authorized.

1. The only workflow trigger is still `workflow_dispatch` on the fixed
   pilot `refs/tags/v0.0.1`. A separate external signed approval and
   literal public-log acknowledgement are still required.
2. `authorize` is an **unprivileged preparation job**, with
   `contents: read` only and NO OIDC. It downloads precisely the wheels
   pinned in `requirements-pilot-signing.lock` with pip
   `--only-binary=:all: --require-hashes`. A Python-stdlib-only
   `tools.pilot_check_wheelhouse` checks every exact filename, SHA-256,
   no extras, no symlinks and the Ubuntu 24.04/Python 3.12 x86_64 target.
   An isolated environment is populated using `--no-index`.
   It verifies actual Ed25519 approval, tag/draft and artifact SHA-256;
   only then it builds the exact canonical v1 manifest.
3. `authorize` places only the approved short-lived wheelhouse and
   unsigned manifest in a private one-day GitHub Actions artifact.
   **This is not a GitHub Release asset or an installation.**
4. `sign-pilot` is the **only** job with `id-token: write`.
   It obtains that specific artifact from the same run via the SHA-pinned
   `actions/download-artifact`. BEFORE installing any Python wheels it
   executes the stdlib-only exact SHA-256 wheelhouse check. Pip runs only
   with `--no-index --find-links --only-binary --require-hashes`, with
   no online resolver or dynamic Python dependencies.
5. The sign job re-fetches the GitHub draft and tag, rechecks the actual
   external Ed25519 proof and digest, regenerates the manifest and compares
   it **byte-for-byte** with the prior independently approved bytes.
   Only then may it invoke Sigstore. It uploads the bundle to an
   *unverified*, short-lived private Actions artifact, not to a Release.
6. `verify-and-store` runs WITHOUT OIDC or release write permissions.
   It independently rechecks wheel SHA-256 and external authorization,
   local byte-equality of approved and signed manifests, GitHub draft/tag,
   and the genuine offline `SigstoreVerifier.verify()`. Only successful
   verification may produce the final short-lived reviewed artifact.

### Platform and lock provenance

The wheel files were downloaded **in the unprivileged PR CI runner** on
Ubuntu 24.04 Python 3.12 Linux x86_64 in GitHub run
`41997601576`. The runner computed SHA-256 over the actual bytes of
**34 bridge wheels and 34 pilot wheels**. The two checked-in lock files
contain the exact filenames, versions and hashes of those real wheels.
The two closures differ (for example PyJWT), so mixing wheelhouse contents
is intentionally forbidden. The lock is platform-specific and must fail
closed on other Python versions, CPU architectures or operating systems.
No sdist fallback, unpinned transitive package or alternate file hash is
permitted. Separate reviewed code PRs are needed for any lock update.

### Remaining threat boundaries

- A GitHub Actions OIDC token permission applies to the WHOLE sign job;
  it is not granted only to the Sigstore step. Pinning actions, verifying
  the wheelhouse before installation and avoiding all online pip operations
  minimizes but cannot remove that inherent job-level capability.
- Untrusted GitHub artifacts are validated independently. GitHub's own
  artifact digest warning alone is not a fail-closed integrity check;
  wheel hashes and exact manifest bytes are hard requirements.
- A compromised *approved* dependency can still execute code, even with
  valid hashes; hashes ensure exact bytes, not benevolence. Do not activate
  the external approver key before GitHub tag/branch/workflow protections
  and an independent security review.
- The Ed25519 trust fingerprint is STILL `None` and never supplied by
  a workflow input. No private signer or approver identity is live.
- Public Sigstore entry consent is still a separate deliberate approval.
  Nor does this PR create releases or install in HA/Unraid.
