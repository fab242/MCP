# Docker-only MCP hardening — PR #15 (source-only, NOT deployed)

Target: private `fab242/MCP`, branch `feat/unraid-isolated-execution-authority`.
No API key, signing key, tunnel, Unraid installation or OCI image has been created.

## Implemented safety boundary

1. `server.py` exposes exactly four SDK-v2 tools: allowlisted Docker list,
   status, start and stop. The MCP process has only `UNRAID_READ_API_KEY`.
   `GraphQL` is read-only by default; no general mutation interpreter exists.
2. Start/stop is routed to `docker-authority` over a single authenticated,
   fixed internal HTTP endpoint. The write API key exists **only** there.
3. Operator independently signs a domain-separated Ed25519 envelope bound to
   authority ID, exact 64-character Docker ID and name, start/stop action,
   request ID, nonce and a <=120-second validity window.
   `operator_cli.py` reads a PREEXISTING operator private key and emits a
   permission-restricted file locally. It never provisions a key or exposes an
   approval endpoint to MCP. The resulting signed file needs an independently
   authorized secure transfer to the authority-only read-only inbox.
4. `operator_channel.py` reads the signed file with `openat`/`O_NOFOLLOW`,
   bounded size and restrictive permissions; never exposes operator signing
   material. The Authority rechecks the exact target identity and valid state.
5. An **independent external** replay ledger must durably record each
   authority ID / request ID / nonce before any Unraid mutation.
   `remote_anchor.py` implements HTTPS, verified CA, no proxy, no redirects,
   bounded response and a no-retry consume client.
   `external_anchor.py` provides an independently hosted reference service
   with SQLite `BEGIN IMMEDIATE`, `synchronous=FULL`, distinct uniqueness
   constraints, no runtime database recreation, an authenticated endpoint
   bound to 127.0.0.1 and an independently configured HTTPS reverse proxy.
   A separate machine/admin/backup domain is **essential**. Rolling back the
   Unraid machine cannot roll back this remote ledger. Compromise or rollback
   of the independently operated remote machine is OUTSIDE this guarantee.
6. `authority.py` provides a bounded, single-process HTTP server and
   fails at startup without the public signing key, distinct internal bearer,
   external HTTPS ledger and operator inbox. The default Compose **hard-locks**
   `AUTHORITY_ENABLE_WRITES: "disabled"`, independent of environment files.
   No writer can start from this Compose without a separately reviewed edit.
7. `transport.py` rejects redirects, arbitrary GraphQL documents, wrong
   IDs, HTTP transport and ambient proxy use. TLS certificate verification
   and response size/time bounds are required.

## CI and package verification

- `requirements.docker-only.lock` contains **28 pinned Python 3.12 /
  Linux x86_64 wheels with actual SHA256 values** captured from automatic
  PR CI job 127880494058. The dedicated `sdk2_runtime` job downloads only
  these wheels with `--require-hashes`, verifies the wheel set and installs
  it strictly offline. It then runs REAL `mcp==2.0.0` Starlette/ASGI HTTP
  protocol tests (initialize, four-tool discovery, Host 421 and bearer 401).
- The existing `validate` job runs offline policy tests and new local
  HTTP tests against a FAKE Unraid GraphQL endpoint, including signed
  operator files, replay, durable independent ledger restart, parallel
  requests, malicious HTTP inputs and no-permit failures.
- The Dockerfile only consumes pinned package wheels and requires an
  externally supplied, reviewed immutable Python base-image digest.
  **No base or resulting OCI digest is invented, built or published.**
  `tools/check_docker_only_build.py` validates lock and digest *syntax*
  offline; it does NOT attest image registry identity.
- Python SDK v2 is documented at https://py.sdk.modelcontextprotocol.io/ .
  The official Unraid API mutation schema remains to be checked against the
  target's actual Unraid 7.3.4 API before any live write.

## External prerequisites: NOT satisfied by GitHub source code

- The reference anchor MUST actually run on a separate protected host with
  independently controlled durable storage, approved backup/restore process,
  dedicated credential, trusted TLS reverse proxy, and allowlisted client.
  A local Docker-volume ledger does not qualify as rollback-resistant.
  Neither this PR nor Compose deploys the external service.
- The operator signing key and signer environment MUST stay outside MCP and
  authority containers. A trusted independent mechanism for delivering the
  signed approval to the authority inbox must be designed and separately
  approved. This PR exposes no upload or signing HTTP endpoint.
- Real Unraid 7.3.4 GraphQL field types, permission scopes and the dedicated
  read/write API keys require separate LIVE verification and authorization.
  Network egress allowlists/firewall, trust-store mounts, runtime image
  manifests, base digest, SBOM/signatures and image publishing remain open.
- The three-service Compose template is deliberately **NOT DEPLOYABLE**:
  writer flag hard-disabled, secrets/paths/digests absent, no host ports,
  and no registered live tunnel. GitHub PR creation/merge is not installation.
- Merge, image build/publish, release, key creation, external service setup,
  Docker/Unraid/HA/OpenAI changes each require their own explicit permission.

## Operator-facing workflow (documentation only; DO NOT execute for this PR)

1. Independently authenticate a person and show exact request ID / action /
   container name and full ID.
2. On a trusted operator device with a preexisting 0600 Ed25519 key, run
   `python -m tools.unraid_docker_only.operator_cli` with explicit flags.
   It writes an atomic 0600 signed file, never a private key.
3. Deliver that signed file by a separately approved authenticated channel
   into an authority-only read-only inbox (not reachable by MCP).
4. A separately approved external host answers `POST /v1/consume` over
   verified HTTPS using an atomic durable uniqueness guarantee.
5. Only after a distinct deployment review and live permission may the
   hard-disabled writer flag be changed in a separate reviewed change.

Production claims are blocked until actual deployed, independently verified
credentials, registry images and external services are proved.
