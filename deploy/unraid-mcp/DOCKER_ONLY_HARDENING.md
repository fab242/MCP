# Isolated Docker-only MCP hardening (SOURCE PR; NO INSTALLATION)

Target: private fab242/MCP, base main c03d00fd569fe8db816d56fddca116262f33b5c9.
This branch is NOT deployment-ready. No OpenAI tunnel, Unraid, HA or Docker writes
occurred during implementation.

## Four-tool security boundary

- MCP SDK v2 `MCPServer` exposes only docker_list_allowed,
  docker_get_status, docker_start_allowed, docker_stop_allowed.
- The MCP service receives `UNRAID_READ_API_KEY`, never
  `UNRAID_WRITE_API_KEY`, approval journals, or operator signing keys.
- The authority verifies immutable full container ID + configured name,
  Ed25519 signature and domain, precise action/request identity, <=120s expiry.
- Each write invokes a **mandatory external** atomic, persistent,
  independently hosted `consume_if_unused` before a fixed Unraid GraphQL
  mutation. With no external anchor all writes fail closed. In-memory
  fake anchors in tests are NOT an installable solution.
- Operator signs permits outside all MCP endpoints; the authority's HTTP
  handler obtains them only from a separately provided operator channel.
  No operator-channel backend, independent anchor client or authority runtime
  is configured here. No private key is generated.
- A local SQLite or restored Docker volume is not considered rollback-resistant.
  Host-admin compromise is beyond protection of a locally deployed authority.
- Both GraphQL and internal authority HTTP clients refuse redirects; GraphQL
  requires HTTPS with certificate validation, no ambient proxies, fixed queries,
  10-second timeout and bounded payloads.
- MCP v2 uses named host allowlist and protected stateless Streamable HTTP;
  the mounted ASGI lifespan starts the manager. Four tools only.

## Safe deployment remains BLOCKED

1. Implement and validate an independent operator permit inbox and an external
   durable non-rollbackable consume anchor, including journaling and outages.
2. Perform real MCP SDK v2 and HTTP/ASGI protocol integration tests with a
   pinned and hash-locked runtime. CI here exercises the offline security policy
   but does not install SDK v2; no protocol-test success is claimed.
3. Verify the installed Unraid 7.3.4 GraphQL Docker ID formatting,
   `PrefixedID!` documents and precise key scopes with separate live approval.
4. Supply reviewed OCI manifest digests, a non-empty complete Python wheel
   hash lock, a verified base image, SBOM and provenance. The included
   Dockerfile fails with an empty lock. No image was built or published.
5. Validate egress firewall, dedicated service users, trusted certificate chain,
   protected configuration mount and authority isolation in Unraid.
   The proposal Compose is not deployable: it has no real file mounts or
   authority entrypoint, and no verified image digests.
6. Separate approval is still required for merge, publishing, key creation,
   tunnel registration, installation and any live Unraid action.

## Offline tests

Existing offline tests remain. New tests cover independently signed permits,
action/target/request binding, expiry, bad signatures, restart and replay,
parallel race, fail-closed outage, unknown API outcomes, fixed GraphQL documents,
HTTPS and forbidden operation attempts. These tests never contact Unraid.

There are **no deployment-ready secrets, image digests or API credentials**
in this repository.
