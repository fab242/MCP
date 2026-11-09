# OAuth gateway for claude.ai (single user) – `tools/mcp_oauth_gateway`

**Source and tests only. A merge does not install, expose or configure anything.**
Running it on Unraid, enabling Tailscale Funnel and adding the claude.ai connector each need their own live approval.

## Why

claude.ai custom connectors connect from Anthropic's cloud. They require OAuth with dynamic client registration and PKCE, because static request headers are a limited beta that is not available here. The read-only MCP (`tools/unraid_readonly`) keeps its static bearer and stays unchanged. The gateway is the only component that is reachable publicly.

```
claude.ai ──HTTPS──▶ Tailscale Funnel ──▶ mcp-oauth-gateway (127.0.0.1:8080 in the tailscale netns)
                                             │  verified access token → static upstream bearer
                                             ▼
                                   unraid-readonly-mcp:3000/mcp (unchanged, no host ports)
```

## Security properties

- **Standard library only.** No new dependencies and no new image. It runs in the already pinned `python:3.12-slim-bookworm@sha256:935c3c…` with the source of a merged commit mounted read-only and verified by SHA-256.
- **Exactly one approver.** Authorization requires a long passphrase, stored only as a scrypt hash (`hash-passphrase`). After 5 failures, the approval endpoint is locked for 15 minutes.
- **Redirects** go only to `https://claude.ai/api/mcp/auth_callback`, a fixed constant. Errors are never redirected to an unverified target.
- **PKCE S256 is mandatory.** Authorization codes are single-use and expire after 60 s. The `iss` parameter is included in the authorization response.
- **Dynamic client registration is stateless.** The `client_id` is HMAC-signed. Registration grants nothing without the passphrase, and only public clients (`none`) are accepted.
- **Access tokens** are HMAC-signed, expire after 1 h and are bound to `<public base>/mcp` and the scope `mcp:read`.
- **Refresh tokens** are opaque and stored only as SHA-256 hashes in SQLite. They rotate on every use; reusing a rotated token revokes the whole grant. They expire after 30 days.
- **Forwarding:** The upstream URL is fixed in code. No proxies and no redirects are followed. Only a fixed allowlist of headers is forwarded; `Origin` and the client's `Authorization` header are dropped. Request bodies are capped at 64 KB, responses at 1 MB.
- **HTTP hardening:**
  - Requests are accepted only for the configured public host (otherwise 421) and only on fixed paths (otherwise 404).
  - Chunked request bodies are refused.
  - Every response carries `Cache-Control: no-store`.
  - The consent page sends CSP and `X-Frame-Options`.
  - Logs contain method, path and status only; queries, codes and tokens are never logged.

## Configuration (environment variables, file mode 0600, never in Git)

| Variable | Meaning |
| --- | --- |
| `OAUTH_PUBLIC_BASE_URL` | `https://<host>`, lowercase, without path or port (for example the Funnel host) |
| `OAUTH_SIGNING_KEY` | at least 32 random bytes as hex (`openssl rand -hex 32`) |
| `OAUTH_ADMIN_PASSPHRASE_SCRYPT` | output of `python -m tools.mcp_oauth_gateway hash-passphrase --append-to <file>` |
| `OAUTH_STATE_DB` | absolute path of the refresh-token SQLite file (writable volume) |
| `UNRAID_READONLY_MCP_TOKEN` | the existing upstream bearer of the read-only MCP |
| `OAUTH_LISTEN_HOST` / `OAUTH_LISTEN_PORT` | default `127.0.0.1` / `8080` |

Start command: `python -m tools.mcp_oauth_gateway serve`.

## Rollback

- Disable Funnel.
- Delete the claude.ai connector.
- Stop the gateway container.
- Rotate `OAUTH_SIGNING_KEY` (invalidates all clients and access tokens) and delete the state database (invalidates all refresh tokens).

The read-only MCP stays unaffected.

## Offline tests

```
python3 -m unittest tests.test_mcp_oauth_gateway -v
```

The tests cover:
- metadata and registration,
- PKCE, code reuse and expiry,
- passphrase lockout,
- refresh rotation and reuse detection,
- token binding,
- an end-to-end flow over loopback against a fake upstream: the forwarded `Host`, the upstream bearer, `Origin` removed, and no secrets in the logs.

The tests do not prove that claude.ai accepts the flow; that needs the separately approved live step.
