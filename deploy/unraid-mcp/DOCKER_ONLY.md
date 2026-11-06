# Docker-only MCP source prototype (NOT installed; no live access)

This PR adds a separate FIRST-PARTY proposal. It does **not** modify the
existing Compose deployment or enable the broad upstream mutation switch.

Only four tools exist: `docker_list_allowed`, `docker_get_status`,
`docker_start_allowed`, `docker_stop_allowed`. Their fixed GraphQL documents
match the published Unraid API 4.35.1 schema's `docker.containers`,
`docker.container(id)`, `docker.start(id)`, and `docker.stop(id)`; **the
actual Unraid 7.3.4 bundled schema and scopes have not been checked live**.
Unraid API 7.2+ is included in the OS. No arbitrary GraphQL, Docker socket,
file system management, VM, parity, array, shell, container image update, or
host commands are exposed.

## Security contract

- Private exact full-64-character-ID container allowlist (name -> ID).
  The server rejects renamed/aliased/replaced containers. Management container
  names are excluded. Do not configure this with broadly shared Docker UPDATE
  scopes unless actual server API scopes are verified.
- Writes require a separate **operator-signed Ed25519 permit** for the exact
  action/name/full ID, valid for at most 120 seconds (default 60). The signer
  private key stays only with a trusted operator process, never inside MCP
  or ChatGPT; MCP has the public verification key. Operator provisions permit
  in shared SQLite via `python -m tools.unraid_docker_only.approval_cli`.
  Approval issuance is NOT an MCP tool, HTTP endpoint, or GitHub workflow.
- The MCP process verifies and consumes a permit atomically **before** a
  mutation; errors or timeouts do not restore it, preventing blind retries.
  Separate operator access, a protected database and audit logging are still
  needed: a compromised MCP worker with SQLite write permission can roll back
  the used flag or database snapshot. Production requires an isolated,
  rollback-resistant approval authority or an appropriate host-level security
  boundary. This code is NOT cleared for production writes.
- HTTP Streamable MCP requires an independent >=32-byte bearer token; use
  inside the private Docker network behind OpenAI Secure MCP Tunnel. No public
  listener, host volumes, root permission or shell access is authorized.
  Use official Python SDK `mcp>=1.30,<2` (patched for the 2026 session advisory),
  and `cryptography` (existing repository locked test dependency). The SDK
  transport is implemented but **has not been live/ASGI integration-tested**.
- Server file configuration requires: `DOCKER_ONLY_ALLOWLIST` JSON with
  `{"containers":{"approved-name":"docker:<64hex>"}}`,
  `DOCKER_ONLY_APPROVAL_DB` absolute SQLite path,
  `DOCKER_ONLY_APPROVAL_PUBLIC_KEY` PEM path, `UNRAID_URL` HTTPS origin,
  `UNRAID_API_KEY`, and `DOCKER_ONLY_MCP_TOKEN`.
  Do not put real paths, passwords, certificates or API tokens in GitHub.
  Public signing key and test-only fixtures are not private credentials.
- All GraphQL transport errors fail closed, TLS verification remains enabled.
  Full container ID and name are checked before each mutation; only the exact
  fixed operation is sent using bound `PrefixedID!` variables.

## Production blockers and independent approvals

1. Verify Unraid 7.3.4 runtime API schema, its full Docker ID format, exact
   `DOCKER:READ`/`DOCKER:UPDATE` permission names and rejection of array/VM
   scopes with the key created later under separate Unraid live permission.
2. Build an image from locked/vulnerability-audited dependencies; resolve
   authoritative multiarch OCI digest, signature/SBOM, and pin images.
   **No OCI digest is invented or pinned here.**
3. Design independently isolated operator permit creation, rollback-resistant
   replay protection, host access boundaries and append-only audit trail.
   This PR's SQLite permits are safe against ordinary clients and concurrent
   calls, but **not against a compromised MCP process rewriting SQLite**.
4. Review Compose integration, source build, trusted CA, startup, health
   checks, container security and persistent approval database separately.
   The existing Compose continues to be read-only and not deployable.
5. Separate authorizations are required for merge, Unraid installation,
   tunnel setup and API key creation, and for the first test-container write.
   A PR or merge does not install anything on Unraid or trigger deployment.

## Offline verification

Tests fake all GraphQL operations and create ephemeral signing keys. They
cover allowlist bypasses, invalid and reused approvals, spoofed signatures,
timeouts, identity changes, concurrent consumers and fixed query surfaces.
The Python MCP SDK is NOT installed or exercised by these unit tests.
Sources: https://docs.unraid.net/API/ and
https://github.com/S1N4X/unraid-mcp/blob/main/src/unraid_mcp/domains/docker.py
and https://github.com/modelcontextprotocol/python-sdk.
