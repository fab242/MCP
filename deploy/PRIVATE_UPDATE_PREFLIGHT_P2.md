# P2 – offline update preflight (R3 source and synthetic tests only)

**NOT an installer, release verifier, signed attestation, deployment grant or live check.**

P1 is `ReleaseService.resolve_candidate`, backed by GitHub tag/commit/Sigstore and HA asset-byte verification. P2 is `tools.private_update_preflight.review_candidate`, a pure planning function accepting a P1 snapshot, immutable local `CandidatePolicy` and **synthetic/untrusted** observations. No network, filesystem, credentials, Docker, GHCR, HA/Unraid, signing or GitHub writes occur.

## Trust boundary

- P1 candidates are mutable JSON: P2 cannot authenticate the candidate merely by matching fields. Do **not** accept client-provided candidate JSON or untrusted observations as proof of signature, downloaded bytes, OCI platform or actual host state. The caller must obtain a real P1 candidate through `ReleaseService` before review.
- `REJECTED`: wrong project/commit/version/digest, malformed shape, incompatible version/platform, ownership conflict, forged install flag or invalid evidence.
- `PENDING`: missing observations or required backup/rollback evidence not demonstrated.
- `READY_FOR_LIVE_REVIEW`: **synthetic consistency only**, never `READY_TO_INSTALL`. All results contain `deployment_authorized: false`, `evidence_authenticated: false`, `live_checks_complete: false`.
- A future independently authorized R3 executor must re-resolve P1 through the trusted `ReleaseService`, independently authenticate actual artifact/registry/host facts, ensure version and digest have not changed, confirm backup/rollback and receive separate installation approval.

## Unraid / OCI

Require fixed `ghcr.io` package identity, exact digest and `linux/amd64`, and compare host version against the manifest's minimum. The existing private read-only GHCR image is **not automatically** a signed Release Contract v1 candidate. No live registry check, platform inspection, image pull, host access or container action is performed. Later pilot must independently verify OCI manifest digest and descriptor, preserve appdata, verify rollback, and use separate least-privilege access.

## Home Assistant

`ha_app` plans `supervisor` ownership. `ha_integration` and `ha_card` plan `native_ha` ownership. Any existing competing manager (HACS, Marketplace or other) is rejected rather than overwritten. Host minimum version, asset digest, restart/reload intent, current manager and safe rollback remain subject to independent live verification. Flow Card's commit-based deployment is **not** an authenticated P1 release candidate; changes in its repository require a separate approval.

## Recovery and failure modes

A signed `rollback.supported: true` value is only a claim. Missing synthetic recovery or required backup evidence yields `PENDING`. Even a complete offline planning result is never installation permission. Malformed, extra or contradictory fields deny closed. No new Bridge route, signer, GitHub workflow, GHCR publish gate, OAuth or live operation is introduced.

## Offline acceptance / limitations

`python3 -m unittest tests.test_private_update_preflight -v`, plus existing pull-request-only `release-contract-check.yml` suite. Synthetic tests exercise four targets, source/digest/target mutation, OCI platform mismatch, HA conflicting ownership, version and backup/rollback checks, forged authorization, wrong types, strict keys and no network call. No actual private Sigstore release, GHCR manifest, HA/Unraid installation or rollback is proved.

## Separate approvals

The authorization covers P2 source, synthetic tests, branch and PR in `fab242/MCP` **only**. No merge is approved. Real releases, signing, GHCR operations, HA/Unraid live checks or writes, deployment, other repositories, credentials and GitHub administration each require their own applicable scope-specific R3 authorization.
