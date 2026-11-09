"""MCP SDK-v2 read-only HTTP server exposing exactly three planning tools."""
from __future__ import annotations

import contextlib
import hmac
import os

from .clients import BridgeClient, UnraidReadonlyClient
from .config import load_projects, validate_internal_url, validate_token
from .planner import Planner

HOSTS = ["mcp-update-planner", "mcp-update-planner:3000"]


def build_planner_from_env(environ=None) -> Planner:
    env = os.environ if environ is None else environ
    projects = load_projects(env["PLANNER_PROJECTS_FILE"])
    bridge = BridgeClient(validate_internal_url(env["PLANNER_BRIDGE_URL"], path=""),
                          validate_token(env["PLANNER_BRIDGE_TOKEN"]))
    unraid = UnraidReadonlyClient(validate_internal_url(env["PLANNER_UNRAID_MCP_URL"], path="/mcp"),
                                  validate_token(env["PLANNER_UNRAID_MCP_TOKEN"], minimum=32))
    return Planner(projects, bridge, unraid)


def build_application(*, planner=None, environ=None):
    from mcp.server.mcpserver import MCPServer
    from mcp.server.transport_security import TransportSecuritySettings
    from starlette.applications import Starlette
    from starlette.routing import Mount

    env = os.environ if environ is None else environ
    bearer = validate_token(env["PLANNER_MCP_TOKEN"], minimum=32)
    if planner is None:
        planner = build_planner_from_env(env)
    mcp = MCPServer("Update Planner (read-only)")

    @mcp.tool()
    def update_projects() -> dict:
        """List the fixed set of projects and their update target type."""
        return planner.projects()

    @mcp.tool()
    def update_check(project: str, ha_observation: dict | None = None) -> dict:
        """Plan one project: signed release, owner pin check, review and drift.

        Planning only; never an installation permission. For Home Assistant
        projects the optional ha_observation (installed_version, host_version,
        manager, existing_manager, backup_verified, rollback_verified) is
        reported as unauthenticated.
        """
        return planner.check(project, ha_observation)

    @mcp.tool()
    def update_overview() -> dict:
        """Short status of every project; planning only."""
        return planner.overview()

    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True, allowed_hosts=HOSTS, allowed_origins=[])
    child = mcp.streamable_http_app(
        streamable_http_path="/mcp", stateless_http=True, json_response=True,
        max_request_body_size=65536, transport_security=security, host="0.0.0.0")

    @contextlib.asynccontextmanager
    async def lifespan(app):
        async with mcp.session_manager.run():
            yield

    app = Starlette(routes=[Mount("/", app=child)], lifespan=lifespan)
    expected = ("Bearer " + bearer).encode()

    class AuthorizedApp:
        async def __call__(self, scope, receive, send):
            if scope["type"] == "http" and not hmac.compare_digest(
                    dict(scope.get("headers", [])).get(b"authorization", b""), expected):
                await send({"type": "http.response.start", "status": 401,
                            "headers": [(b"content-type", b"text/plain"),
                                        (b"cache-control", b"no-store")]})
                await send({"type": "http.response.body", "body": b"Unauthorized"})
                return
            await app(scope, receive, send)

    return AuthorizedApp()


def main():
    import uvicorn
    uvicorn.run(build_application(), host="0.0.0.0", port=3000, proxy_headers=False)


if __name__ == "__main__":
    main()
