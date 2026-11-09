# P1: Private release candidates (source and synthetic offline tests only)

**NOT an installer, signing facility, release workflow, GHCR publisher, or live deployment.**
No installation approval is granted by a candidate or by a PR merge.

## Trust boundary

Only `bridge.github_releases.ReleaseService.resolve_candidate(project, version,
policy=CandidatePolicy(...))` is the supported entry point for candidate
resolution. It uses the pre-existing `list_releases` chain, which checks:

- allowlisted project repository, final non-draft/non-prerelease GitHub release,
  version tag, manifest project/repository/version, and exact tagged commit;
- the original manifest bytes against a Sigstore bundle, pinned GitHub
  repository/workflow/tag/commit/event identity;
- an actual release asset ID matching the signed manifest for HA artifacts.

`tools.private_release_candidate.project_candidate()` is a **pure policy
projection**, not an authenticator. Do not feed it arbitrary JSON, a `verified`
flag or an unsigned document and treat the output as trusted. Its returned
JSON is mutable and **must never** be accepted as a deployment authorization.
Future executors must revalidate independently and obtain their own R3 approval.

## Exact, trusted candidate policy

`CandidatePolicy` is an immutable local/operator allowlist: exact project ID,
repository, 40-hex source commit, stable version, target, SHA-256 digest and
artifact identifier. For HA the identifier is a single filename; for Unraid it
is the exact GHCR package path (no tag or digest in the package name).
Untrusted client-provided policy JSON is not supported. No wildcard repo,
branch, image tag, prerelease, or implicit permission is supported.

For HA (`ha_app`, `ha_integration`, `ha_card`), `resolve_candidate` downloads
that exact signed release asset and checks the SHA-256 of its contents in one
resolution path, failing closed on mismatch. This is not an HA install test.

For Unraid (`unraid_container`), the signed Release Contract v1 binds the OCI
package and immutable digest, **but no live registry manifest or platform
inspection occurs in P1**. The returned `pending_checks` explicitly require
registry digest, image platform, target compatibility, and separate approval.

All candidates include `deployment_authorized: false`. That flag is only a
warning, not a policy switch; a future installer must reject all unapproved
requests regardless of what the candidate JSON says.

## Deliberate deferrals

- No new bridge HTTP route. All existing endpoints remain GET-only.
- No change to Sigstore trust policy, versioned release schema, GitHub App
  permissions, signing workflows, package namespace, GHCR gate or CI actions.
- No real GitHub App key, registry credentials, Tailscale, HA token, Unraid key,
  private release generation, signing, workflow dispatch or deployment.
- The current GHCR read-only image publication is **not** itself a verified
  bridge release. P1 requires a separately signed GitHub Release Contract v1
  to produce an OCI candidate; GHCR publication alone is insufficient.
- Existing Flow Card `private-ha-deploy.yml` distributes commit-identified
  JavaScript, not a signed Bridge Release Contract. Do not silently treat its
  commit-based deployment as a verified P1 candidate.

## Synthetic acceptance

`python3 -m unittest tests.test_private_release_candidate -v`

All tests use fabricated project names, commit SHA, payloads, mocked GitHub
responses and mocked signer outcomes. They cover HA app/integration/card and
OCI candidates, exact policy binding, signature rejection, tag/commit mismatch,
asset ID mismatch, payload digest mismatch, malformed data, duplicate releases,
and absence of installation actions. They do NOT demonstrate a genuine Sigstore
positive signature, an accessible private GitHub release or a real OCI image.
The existing Bridge/Signature/Manifest tests remain authoritative for the
unchanged cryptographic verifier and the Release Contract schema.
