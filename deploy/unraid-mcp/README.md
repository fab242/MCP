# Unraid 7.3.4 + ChatGPT Secure MCP Tunnel (code-only proposal)

**NOT DEPLOYED.** Nothing in this branch/PR installs, starts, changes or exposes
Unraid, Docker, Home Assistant, ChatGPT or the OpenAI Platform. No keys or
real addresses belong in GitHub. No GitHub push, merge or Release is a
deployment. A separate, target-specific **Unraid/Platform live approval** is
required for any installation, key generation, tunnel setup, or updates.

## Critical correction after PR #12: routine mutations are NOT Docker-only

PR #12 set `UNRAID_ALLOW_MUTATIONS=true` and described a Docker-focused
configuration. Upstream documents that this single flag also exposes array
start/stop, parity check controls, VM lifecycle, notification mutations and
newer API mutations. These are not made safe by ChatGPT prompts or by setting
`UNRAID_ALLOW_DESTRUCTIVE_MUTATIONS=false`. This hardening PR sets
`UNRAID_ALLOW_MUTATIONS=false` and keeps the Unraid API key **VIEWER**. The
proposed stack is therefore **read-only until a separate server-side
Docker-only tool allowlist is built, tested and separately approved**.

This is a deliberate safety correction, NOT completion of requested write
access. No image digest has been verified against live registry manifests:
placeholder references stay and deployment must remain blocked. The offline
preflight tests image-reference syntax and required configuration, NOT whether
a digest truly exists or is signed, or whether upstream images actually run.

## Proven upstream surfaces

- Unraid 7.2+ includes the official GraphQL API; Unraid 7.3.4 qualifies.
  UI: Settings > Management Access > API Keys. GraphQL request authentication:
  `x-api-key`. Verify the **actual local schema, API version and scope names**
  at deployment; the included API release may lag upstream docs.
- `lemanjo/unraid-mcp` is **third-party**, not official Unraid. Its reviewed
  1.0.1 documentation describes version-aware stable read tools, fixed GraphQL
  documents (not arbitrary GraphQL), Streamable HTTP at `/mcp`, independent
  bearer auth, read-only default, routine mutations with
  `UNRAID_ALLOW_MUTATIONS=true`, and a separate destructive mutation gate.
  The routine stable tool `unraid_control_docker_container` supports
  start, stop, pause, unpause. Image update and removal require the destructive
  gate; they are NOT enabled by this deployment.
- Official `openai/tunnel-client` supports Streamable HTTP and
  `MCP_EXTRA_HEADERS`, `MCP_DISCOVERY_EXTRA_HEADERS`, and `MCP_SERVER_URL`.
  Its Docker image is in `ghcr.io/openai/tunnel-client`. The client polls
  OpenAI outbound over HTTPS; the MCP server is never publicly exposed.
- Product references:
  https://docs.unraid.net/API/
  https://docs.unraid.net/API/how-to-use-the-api/
  https://github.com/lemanjo/unraid-mcp
  https://github.com/openai/tunnel-client/blob/master/docs/configuration.md
  https://github.com/openai/tunnel-client/blob/master/docs/deployment/docker.md
  https://developers.openai.com/api/docs/guides/secure-mcp-tunnels

These are supplier capabilities, NOT evidence of a working live connection.
Upstream sources change: review exact immutable digests/SBOM and compatibility
with the installed Unraid API and tunnel-client BEFORE any deployment.

## Proposed rights matrix — writes require a later Docker-only gateway

| Capability | Initial permission | Mutation gate | Authorization |
| --- | --- | --- | --- |
| System/array status | narrow read | none | allowed after live setup |
| Container inventory/logs | DOCKER read | none | allowed after live setup |
| Start/stop/pause container | **NOT enabled in this PR** | routine disabled; Docker-only gateway missing | separate gateway PR + per-operation approval |
| Image pull/update | not enabled | destructive gate needed | separate reviewed upgrade |
| Docker removal | not enabled | destructive gate needed | separate reviewed upgrade |
| VM/array control | no scopes | deny via token | separate scope + review |
| Appdata/config overwrite | disabled; NO mounts | file-write gate | separate backup, exact path, SHA, approval |
| Shell, host filesystem, Docker socket | none | never supplied | excluded |
| Git-based deployment | proposal only | no automatic workflow | separate deployment system + approval |

The Unraid API key MUST be limited to verified VIEWER/read-only scopes now.
Docker UPDATE can be considered only after the separate Docker-only gateway.
 Do not grant ADMIN or global
mutation permissions. Even with mutation tools *listed*, server-side API
authorization must reject out-of-scope tools. The upstream MCP routine mutation surface includes non-Docker actions.
Never turn on the upstream mutation switch by itself.
Configure **ChatGPT plugin permissions to always ask before writes**.
ChatGPT prompt text and a caller-provided confirmation string alone are not a
durable approval mechanism; a future production write gateway may enforce
operation-bound, short-lived approvals, allowlisted container IDs and audit logs.

## Network and secrets

`compose.yaml` joins both containers to the same private Docker bridge. It
publishes **zero host ports** (not even localhost ports). It does NOT mount
`/var/run/docker.sock`, `/mnt/user`, appdata or sensitive host paths.
The tunnel client must reach `api.openai.com:443` and `unraid-mcp:3000`
inside the Docker network; the MCP container must reach only the Unraid
HTTPS GraphQL API. Bridge network is not marked `internal` because the
client needs outbound access. **This Compose file does not enforce an egress
firewall**: if hard network isolation is required, add reviewed firewall/egress
controls on the Docker host before installation. No opening of router ports.

The Unraid GraphQL connection must use verified TLS; no skip-verification.
A private Unraid CA needs an additional separately reviewed read-only CA mount
and configuration; this proposal intentionally has no host mounts.
There are three distinct credentials: a minimally scoped Unraid API key, a
random internal MCP bearer token (32+ bytes), and a restricted OpenAI Platform
tunnel runtime key. Store them in **private deployment secrets** outside
GitHub; `.env.example` contains placeholders only. Compose environment
variables are visible to privileged host/Docker administrators. For stricter
secrecy, replace them in a future deployment review with file-backed secrets
where both images support them. Never print secrets in commands or logs.

## Separate live deployment checklist (not approved here)

1. Independently review upstream release versions, image digests, vulnerability
   data, signatures and the official Unraid API mutation schema **on 7.3.4**.
   Do not substitute `latest` or a tag for an immutable digest.
2. Take an Unraid appdata/config backup and note restore steps. Record baseline
   version, Docker state, and preexisting MCP/tunnel instances to avoid conflict.
3. Create a separate, least-privilege Unraid API key: **VIEWER only** for
   initial safe connectivity; do not grant DOCKER UPDATE or other writes until
   an independently tested Docker-only gateway exists.
   Keep GraphQL Sandbox disabled. Create an independent MCP bearer token.
4. In OpenAI Platform, verify the intended personal organization and ChatGPT
   workspace association, tunnel_id, Tunnels Read+Manage for setup, and
   Tunnels Read+Use for the restricted runtime credential. Confirm the
   ChatGPT plugin allows tool approvals (writes must require review).
5. In Unraid's Docker/Compose management UI (no Windows tooling), provision
   digest-pinned images, **private environment values**, and the reviewed
   Compose stack. `docker compose config` must expand successfully before
   any `up`. Do not make changes just by merging this PR.
6. Validate tunnel client `/readyz` from **within the private network**,
   and the MCP `/health` endpoint. Create/select the ChatGPT Tunnel custom
   plugin, then perform one read-only inventory request.
7. Read-only acceptance testing is supported by this PR. A write acceptance
   test is BLOCKED until a reviewed Docker-only gateway, scoped DOCKER UPDATE
   key and separate noncritical-container live-test authorization exist.
8. For Git-driven deployments, add a separately reviewed deployment agent or
   CI runner with narrow repository, target, environment and approval rules.
   A GitHub PR or merge **must not automatically deploy** to Unraid.

## Rollback

On a future separately authorized deployment: disable the ChatGPT custom
plugin/tunnel, stop the isolated stack, revoke the OpenAI runtime key and
Unraid API key, and restore appdata/config only if separately approved.
Neither GitHub code nor this Compose file modifies existing containers.

## Explicit non-goals for this PR

No live host access, API key, tunnel_id, GitHub Actions deployment workflow,
installer, image building/publishing, personal PC commands, root shell, container
socket, host folder mounts, or broad configuration editing. A future implementation can enable Docker lifecycle management only behind a
server-side tool and target allowlist. Configuration editing and image
deployments require a later, separately reviewed step.

## Offline pre-deployment guard (no network, no Docker)

`python -m tools.check_unraid_mcp_deploy --env-file /private/path/.env`
checks that both images use full 64-hex digest references at the **expected
registries**, that all required values are present, and that the local secret
fields are not obvious placeholders. It never prints secret values and does
not contact registries or hosts. It deliberately cannot attest a digest's
actual registry existence, signature, provenance, architecture, or vulnerability
status. Independently verify those with official registry tooling before any
live deployment. Never commit the private .env. This repository does not
include a digest or grant a live deployment permission.

The official `openai/tunnel-client` configuration accepts
`MCP_EXTRA_HEADERS` and `MCP_DISCOVERY_EXTRA_HEADERS`; bearer values are
expanded by Docker Compose from the private `.env`. The internal `http`
MCP endpoint is protected by bearer authentication, not transport TLS;
Docker network separation is necessary, and Docker network membership remains
a trust boundary. Runtime health checks and any platform registration have
not yet been performed.
