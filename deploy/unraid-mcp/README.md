# Unraid 7.3.4 + ChatGPT Secure MCP Tunnel (code-only proposal)

**NOT DEPLOYED.** Nothing in this branch/PR installs, starts, changes or exposes
Unraid, Docker, Home Assistant, ChatGPT or the OpenAI Platform. No keys or
real addresses belong in GitHub. No GitHub push, merge or Release is a
deployment. A separate, target-specific **Unraid/Platform live approval** is
required for any installation, key generation, tunnel setup, or updates.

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

## Proposed rights matrix — write access, not read-only forever

| Capability | Initial permission | Mutation gate | Authorization |
| --- | --- | --- | --- |
| System/array status | narrow read | none | allowed after live setup |
| Container inventory/logs | DOCKER read | none | allowed after live setup |
| Start/stop/pause container | DOCKER UPDATE only | routine enabled | explicit per-operation approval |
| Image pull/update | not enabled | destructive gate needed | separate reviewed upgrade |
| Docker removal | not enabled | destructive gate needed | separate reviewed upgrade |
| VM/array control | no scopes | deny via token | separate scope + review |
| Appdata/config overwrite | disabled; NO mounts | file-write gate | separate backup, exact path, SHA, approval |
| Shell, host filesystem, Docker socket | none | never supplied | excluded |
| Git-based deployment | proposal only | no automatic workflow | separate deployment system + approval |

The Unraid API key MUST be limited to verified Docker read/update scopes and
only additional read permissions actually needed. Do not grant ADMIN or global
mutation permissions. Even with mutation tools *listed*, server-side API
authorization must reject out-of-scope tools. The upstream MCP routine mutation
surface includes non-Docker actions, so do not rely solely on tool names.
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
3. Create a separate, least-privilege Unraid API key: initially DOCKER
   read/update, only needed system read; no VM/ARRAY mutations, no ADMIN.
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
7. Only after separately approving a named noncritical test container,
   exercise one start or stop mutation, confirm the state through a second
   independent read, and record safe rollback. No array, VM or other writes.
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
socket, host folder mounts, or broad configuration editing. The first
implementable write operation is Docker lifecycle management with server-side
least privilege. Configuration editing and image deployments need a later
specific, independently reviewed step.
