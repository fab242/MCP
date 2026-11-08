# Combined Unraid MCP and future capability module contracts

**SOURCE-ONLY SECURITY DESIGN – NOT DEPLOYABLE, NOT A REQUEST TO START ANY SERVICE.**
Separate permission is required for every later merge, publish, installation,
tunnel registration, key creation, operator infrastructure, authority enabling,
Unraid/HA/ChatGPT live action and any actual container mutation.

## Current scope

- `deploy/unraid-mcp/compose.combined-proposal.yaml` is a **new independent draft**.
  Do not concatenate or run it together with the legacy Compose proposals.
- Two distinct ChatGPT MCP tools surfaces: `unraid-readonly-mcp` and
  `docker-only-mcp`. Each has its **own tunnel client, tunnel ID, runtime API
  key and MCP bearer**. No shared ingress network between them.
- The read-only process receives only a dedicated Unraid VIEWER credential;
  docker-only MCP receives a separate Docker READ credential.
  Neither MCP receives the write API key.
- `docker-authority` receives a dedicated Unraid **Docker-specific** write
  credential and independently controlled operator/anchor secrets, but is
  **hard-disabled** by `AUTHORITY_ENABLE_WRITES: "disabled"`. Its existing
  entrypoint refuses to start until a **separate reviewed modification**,
  independent live sign-off and complete external infrastructure verification.
- Allowlisted Docker targets must match full immutable 64-hex Docker IDs and
  exact names, never management containers. No arbitrary Docker mutations.
- Existing signed write permits are tied to action, target name/full ID,
  distinct request ID, Authority identity, nonce and short expiry; the
  independent Ed25519 operator signing environment **never lives inside
  either MCP**, and a durable atomic replay ledger must live **outside Unraid
  rollback/restore/admin control**.
- Read-only inventory's backup status still reports `unsupported`.
  A future capability proposal cannot silently make this successful.

## Explicit non-deployability: missing prerequisites are intentional

The draft specifies `readonly_tunnel_link` and `docker_tunnel_link` as
internal-only Docker networks. In this state the tunnel-client containers
**do not have an external route to OpenAI**. This is a deliberate source-level
inert draft, not a deployable configuration and not a successful networking
design. Later secure deployment must add separately bounded and approved
outbound paths for **each** tunnel without exposing the Authority or opening
host ports. Docker bridges are not destination egress firewall ACLs.

The draft also requires verified private OCI digests (the new read-only image
is not yet published), a verified official tunnel-client digest, authenticated
registry pulls, correct TLS/GraphQL schema and exact permission scopes, real
private secrets, existing container inventory, reviewed allowlist, backups,
restore proof and an independent operator/anchor system. A successful
GitHub merge is not an image build or Unraid installation.

The proposal contains all five named services solely as a wiring contract:
the Authority is intentionally non-startable. Never run `docker compose up`
on this file. A future *read-only pilot* needs its own **separately reviewed
and authorized** subset/configuration omitting the disabled Authority, not
an attempt to bypass this hard lock.

## Future capabilities: *inert* contracts, not implemented tools

`future-capabilities.json` is an offline, data-only planning catalog.
It does not appear in either Docker image, is not imported by either MCP
server, carries no runtime feature switch, no new API keys and no dispatch
functions. `tools/unraid_capabilities/contracts.py` verifies that each
proposed capability stays `disabled`, `registration=none`,
`credential_scope=none` and retains the security invariants.

| Module | Proposed eventual responsibilities | Required independent review |
| --- | --- | --- |
| `docker_lifecycle` | create/delete/reconfigure containers | exact Docker IDs, policy-limited operations, impact/rollback and signed authorization |
| `backup_read_status` | authoritative backup metadata | trusted source, no backup-file mounts or directory-based success claims |
| `backup_management` | create/restore/prune | verification of restorable backup, irreversible effects and distinct permission |
| `system_settings` | system settings/services/reboot | highly privileged separate actor, never generic GraphQL mutation or shell |
| `storage_management` | array/pool/volume changes | highest-risk delete/format controls, offline restore plan |
| `share_management` | share create/change/delete | bounded identifiers and per-share authorization |
| `user_management` | users/permissions | identity-administration security and no credential exposure |

The catalog is **not** a universal future approval or a pledge that Unraid
has suitable API endpoints. Each future module must receive a *new,
explicit R2/R3 implementation scope* and an independently reviewed interface,
separate least-privilege credentials, signed one-time approval, replay
protection, authorization boundary, tests and rollback. A JSON edit, merge,
config/env flag or ChatGPT button cannot activate these modules. Particular
destructive capabilities may need to remain permanently unsupported.

## Offline acceptance

`python3 -m unittest tests.test_unraid_combined_architecture -v` checks
both independently named tunnels/credentials, exactly the original MCP tool
counts, disabled Authority, absence of host/socket privileges, complete
capability contracts, denial of tampered policy records and future-tool
absence. PR CI should run the same checks through existing offline discovery.

**Not exercised:** live GraphQL, Docker Compose, external anchor or signing
infrastructure, real tunnel routing, GHCR access, image build, container
startup, runtime API scopes or actual Unraid host backups.

## Rollback and separation

No live action is authorized here. A future independently approved pilot
must document inventory and backups, verify rollback first, permit stopping
only newly deployed components, independently revoke only their credentials
and never stop an unrelated container. The Docker/write side must be
independently disconnectable while retaining read-only inventory.
