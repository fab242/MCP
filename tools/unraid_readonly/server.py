"""MCP SDK-v2 read-only HTTP server exposing exactly four tools."""
from __future__ import annotations

import contextlib
import hmac
import os

from .graphql import Reader, Unavailable
from .inventory import Inventory


def build_application(*, inventory=None):
    from mcp.server.mcpserver import MCPServer
    from mcp.server.transport_security import TransportSecuritySettings
    from starlette.applications import Starlette
    from starlette.routing import Mount

    bearer = os.environ["UNRAID_READONLY_MCP_TOKEN"]
    if len(bearer.encode("utf-8")) < 32:
        raise Unavailable("MCP bearer must be at least 32 bytes")
    if inventory is None:
        inventory = Inventory(Reader(os.environ["UNRAID_URL"], os.environ["UNRAID_READ_API_KEY"],
                                     ca_file=os.environ.get("UNRAID_CA_CERT_PATH") or None))
    mcp = MCPServer("Unraid Read-only Inventory")

    @mcp.tool()
    def unraid_get_version() -> dict:
        """Return Unraid version without privileged system data."""
        return inventory.version()

    @mcp.tool()
    def unraid_list_containers() -> dict:
        """Return container ID, names, state, status, image reference and image ID (config digest)."""
        return inventory.containers()

    @mcp.tool()
    def unraid_list_networks() -> dict:
        """Return only network name, ID, driver and scope."""
        return inventory.networks()

    @mcp.tool()
    def unraid_get_backup_status() -> dict:
        """Explicitly unsupported until an independent metadata source is reviewed."""
        return inventory.backups()

    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=["unraid-readonly-mcp", "unraid-readonly-mcp:3000"],
        allowed_origins=[],
    )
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
