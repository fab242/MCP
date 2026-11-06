"""Four-tool MCP SDK v2 Streamable HTTP facade. No write credential or permit DB."""
from __future__ import annotations
import contextlib
import hmac
import os
from pathlib import Path

from .authority_client import AuthorityClient
from .core import Denied, load_targets
from .proxy import DockerFacade
from .transport import GraphQL

def build_application():
    from mcp.server.mcpserver import MCPServer
    from mcp.server.transport_security import TransportSecuritySettings
    from starlette.applications import Starlette
    from starlette.routing import Mount

    bearer = os.environ['DOCKER_ONLY_MCP_TOKEN']
    if len(bearer.encode()) < 32:
        raise Denied('MCP bearer must have at least 32 bytes')
    reader = GraphQL(os.environ['UNRAID_URL'], os.environ['UNRAID_READ_API_KEY'])
    authority = AuthorityClient(os.environ['AUTHORITY_URL'],
                                os.environ['AUTHORITY_INTERNAL_TOKEN'])
    facade = DockerFacade(reader, authority, load_targets(Path(os.environ['DOCKER_ONLY_ALLOWLIST'])))
    mcp = MCPServer('Unraid Docker Only')

    @mcp.tool()
    def docker_list_allowed() -> list[dict]:
        """List only allowed Docker containers; no other Unraid data."""
        return facade.docker_list_allowed()

    @mcp.tool()
    def docker_get_status(name: str) -> dict:
        """Read exactly one allowed Docker container's status."""
        return facade.docker_get_status(name)

    @mcp.tool()
    def docker_start_allowed(name: str, request_id: str) -> dict:
        """Request an independently signed one-use Docker start."""
        return facade.docker_start_allowed(name, request_id)

    @mcp.tool()
    def docker_stop_allowed(name: str, request_id: str) -> dict:
        """Request an independently signed one-use Docker stop."""
        return facade.docker_stop_allowed(name, request_id)

    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=['docker-only-mcp', 'docker-only-mcp:3000'],
        allowed_origins=[])
    child = mcp.streamable_http_app(streamable_http_path='/',
        stateless_http=True, json_response=True, max_request_body_size=65536,
        transport_security=security, host='0.0.0.0')

    @contextlib.asynccontextmanager
    async def lifespan(app):
        async with mcp.session_manager.run():
            yield

    host = Starlette(routes=[Mount('/mcp', app=child)], lifespan=lifespan)
    token = ('Bearer ' + bearer).encode()

    class BearerASGI:
        async def __call__(self, scope, receive, send):
            if scope['type'] == 'http':
                given = dict(scope.get('headers', [])).get(b'authorization', b'')
                if not hmac.compare_digest(given, token):
                    await send({'type': 'http.response.start', 'status': 401,
                                'headers': [(b'content-type', b'text/plain'),
                                          (b'cache-control', b'no-store')]})
                    await send({'type': 'http.response.body', 'body': b'Unauthorized'})
                    return
            await host(scope, receive, send)

    return BearerASGI()

def main():
    import uvicorn
    uvicorn.run(build_application(), host='0.0.0.0', port=3000, proxy_headers=False)

if __name__ == '__main__':
    main()
