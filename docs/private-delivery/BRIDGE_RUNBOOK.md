# Bridge Runbook – dry-run / future live handoff

## Not installed

This pull request provides Python source and offline tests only. No GitHub App, secret, host service, reverse proxy, Docker container, Unraid template, HA integration or release is created.

## Future prerequisites (each needs its own authorization)

1. Create a GitHub App on selected private repositories with `Contents: read`, store private key in a protected non-repo file.
2. Create an independent long-random client token; store **only its SHA-256** in a mode-0600 JSON ACL file outside Git. Source token storage/revocation is an operator task.
3. Place a reviewed TOML policy file outside repo; configure allowed repositories, signing workflows and max asset sizes.
4. Prepare host's Sigstore trust material (TUF) with a documented update/rotation procedure. Verification uses `sigstore verify github --offline`; if trust material is absent or invalid verification fails closed.
5. Build/sign real release-manifest.json bytes using a separately approved release workflow with GitHub OIDC. Ensure SHA/tag/identity match policies.
6. Obtain explicit Host/Unraid and HA live permissions before exposing any private network endpoint or connecting a client.

## Local-only manual start (not executed by PR)

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-bridge.lock
export BRIDGE_POLICY_FILE=/private/bridge-policy.toml
export BRIDGE_GITHUB_APP_PRIVATE_KEY_FILE=/private/github-app.pem
export BRIDGE_CLIENTS_FILE=/private/client-hashes.json
.venv/bin/python -m bridge
```

All three paths are illustrative. The application refuses to start without them and binds only to loopback.

## Failure/rollback

- Missing app key, client ACL or signing trust: do not start or serve releases.
- GitHub 401/403/timeout, altered tag, wrong commit, untrusted certificate identity, wrong digest: do not serve the release.
- The bridge never modifies the app being run, so stopping the bridge leaves installed software unchanged.
- Backups and rollback of actual HA/Unraid deployments are outside this codebase and must be checked before those later live steps.

## Security review notes

- No automatic GitHub release/asset publishing, no Docker push/pull/install and no HA operations.
- Do not expose the loopback service through a public ingress. A later private reverse proxy must enforce TLS, client authentication, mTLS or equivalent, rate limiting and restricted ACLs.
- The sample Sigstore bundle fixture is **not** a valid production release signature. Positive verification against a real authorized signing workflow requires a later independently approved signing source.

## Realer Positivtest ohne neue Signatur

Die Prüfungsanleitung und unveränderte Testherkunft stehen in [SIGSTORE_POSITIVE_TEST.md](SIGSTORE_POSITIVE_TEST.md) beziehungsweise [PROVENANCE.md](../../tests/fixtures/sigstore-positive/PROVENANCE.md). Der veröffentlichte Sigstore-Testdatensatz enthält ein öffentliches Wheel-Artefakt mit GitHub-Actions-Bundle. Für den Test dürfen weder ein eigenes GitHub-Release erzeugt noch private GitHub-App-Schlüssel eingesetzt werden.

Das positive Testresultat gilt ausschließlich für die richtige öffentliche Signiereridentität. Es ersetzt weder den eigenen Release Contract v1 noch die noch ausstehende private Verifikationskette, Host-/HA-/Unraid-Bereitstellung oder Trust-Root-Pflege.

## Manual private signer pilot – no authorized execution

Follow [PRIVATE_SIGSTORE_PILOT.md](PRIVATE_SIGSTORE_PILOT.md). The code-only workflow requires an **already approved** tag and draft Release, the uploaded asset ID and GitHub-reported SHA-256, followed by a **separate** signing and public-disclosure authorization. It cannot publish a Release because its GitHub token has only read access. Before later release use, verify immutable tag protections, review actual manual run and short-lived signed Actions artifacts; never treat the pilot's JS fixture as a Home Assistant resource.
