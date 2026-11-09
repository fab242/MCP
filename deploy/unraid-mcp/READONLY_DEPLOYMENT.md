# Unraid Read-only Inventory – source proposal only

**NOT INSTALLED. NO LIVE ACCESS.** This source-only proposal is for a *separate* read-only MCP service, not the existing Docker-only execution/Authority system. A merge does not build an image, publish to GHCR, install on Unraid, or configure OpenAI.

## Operations

| MCP tool | Fixed query | Response |
| --- | --- | --- |
| `unraid_get_version` | `vars { version }` | Version only; API version marked unknown |
| `unraid_list_containers` | `docker { containers { id names state status image imageId } }` | Allowlisted fields only, no raw container inspection; `image` (strict OCI reference) and `image_id` (`sha256:` config digest, comparable to the registry manifest `config.digest`) become `null` when unexpected. `repoDigests` does not exist on Unraid 7.3.4 (verified read-only 09.11.2026). |
| `unraid_list_networks` | `docker { networks { id name driver scope } }` | Allowlisted fields only |
| `unraid_get_backup_status` | **No query** | Always `unsupported` until a separately reviewed, authoritative backup metadata source exists |

**API compatibility must be verified on the actual installed Unraid API before deployment.** GraphQL schemas differ by version; a missing field must fail closed. No introspection, arbitrary queries, schema autodiscovery, fallback to unsafe read fields or host shell is used. Published Unraid examples use differing top-level conventions across API releases. The source query contracts are candidates, not a claim of a verified host integration.

`unraid_get_backup_status` deliberately never reports a successful backup based on directory existence. A separate source review and authorization is required for accurate backup timestamps and health.

## Isolation and secrets

- Only the separate package `tools.unraid_readonly` is imported. No `tools.unraid_docker_only` authority, operator, replay or mutation interfaces.
- No Docker socket, host filesystem, appdata mounts, writable GraphQL credential, privileged mode or host ports.
- Dedicated read-only API key (**VIEWER** / exact required read permissions determined on the actual host), an independent >=32-byte MCP bearer, and restricted OpenAI tunnel runtime credentials are provisioned only after **separate live approval**.
- Fixed HTTPS `/graphql` URL, trusted TLS, no redirect, no ambient proxy, bounded response and timeout; reject API GraphQL errors and unsupported schema.
- **Pinned Unraid certificate (since 09.11.2026):** with `UNRAID_CA_CERT_PATH` the reader trusts *only* that PEM file (system CAs not loaded, hostname check off because the exact certificate is the anchor; LAN IP allowed). Mount only the **public** certificate read-only, e.g. extracted with `openssl x509 -in /boot/config/ssl/certs/<name>_unraid_bundle.pem -out unraid-cert.pem`; files containing a private key are refused. The file must be readable by UID 10001.
- Runtime never logs credentials, request/response payloads, raw `.env` or secrets. Privileged Docker admins may still read Compose environment values. Consider file-backed credentials only following a supported runtime review.
- No host ports. Docker bridge networks alone **do not constrain egress**: verify outbound destination policies before live use.
- Do not add the existing `docker-authority` service to `compose.readonly.yaml`. Never grant Docker UPDATE, global mutations, ADMIN, or other write scopes.

## Build, deployment and rollback prerequisites

The new image `UNRAID_READONLY_IMAGE` **does not exist** as a published artifact. The two existing verified images
`ghcr.io/fab242/unraid-docker-only-mcp` and `ghcr.io/fab242/unraid-docker-authority` are **different binaries**; do not reuse them in this Compose file. A future pinned image, runtime dependency lock, audited base digest, vulnerability review, SBOM/provenance, verified official `ghcr.io/openai/tunnel-client` digest and a manually authorized publication require their own review and approval.

Before any separately authorized installation, independently verify:
1. Actual Unraid OS/API version, permission names, `vars.version`, `docker.containers`, `docker.networks`, and type definitions, using a narrow read-only key.
2. The existing containers, networks, image architecture, registry credentials, TLS trust, verified current appdata/config backup and restore plan.
3. Correct network egress firewall, private tunnel linkage, private secret storage and `docker compose config` validation, **without starting any service**.
4. Exact MCP tool enumeration, bearer 401, DNS-rebinding Host rejection, no mutation path, absence of backup success, and successful read-only inventory.

Rollback (only after a **separately approved** live pilot): disconnect plugin/tunnel, stop/remove *only newly installed* stack containers, revoke *only new* credentials; never stop existing Unraid containers or restore host data without its own approval.

## Offline tests

Run from repository root: `python3 -m unittest tests.test_unraid_readonly_inventory -v`.

Tests use fake data/transport. They validate exact fixed query surface, rejected mutation names, HTTPS URL constraints, redaction, unsupported networks, unsupported backup, GraphQL denial and Compose isolation. PR CI's normal offline suite will also discover them. Tests do not prove host API schema compatibility, a GHCR artifact or a working tunnel.

## Permission boundaries

- **This PR only:** code, documentation, isolated Compose proposal and offline tests.
- **Not included:** merge, image build/push/release, registry login, API key or tunnel creation, Unraid/HA/OpenAI actions.
- Each later merge, publish or live operation requires its own target- and scope-specific authorization.
