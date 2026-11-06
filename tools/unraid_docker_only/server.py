"""Four-tool Streamable HTTP MCP adapter; runtime NOT deployed or integrated."""
from __future__ import annotations
import contextlib
import hmac
import os
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from .core import ApprovalStore, DockerOnly, UnraidGraphQL, load_targets

def build_application():
    from mcp.server.fastmcp import FastMCP
    from starlette.applications import Starlette
    from starlette.routing import Mount

    token = os.environ['DOCKER_ONLY_MCP_TOKEN']
    if len(token.encode()) < 32:
        raise RuntimeError('MCP bearer token too short')
    verify_key = serialization.load_pem_public_key(
        Path(os.environ['DOCKER_ONLY_APPROVAL_PUBLIC_KEY']).read_bytes())
    if not isinstance(verify_key, Ed25519PublicKey):
        raise RuntimeError('Approval authority must be Ed25519')
    svc = DockerOnly(UnraidGraphQL(os.environ['UNRAID_URL'], os.environ['UNRAID_API_KEY']),
        load_targets(Path(os.environ['DOCKER_ONLY_ALLOWLIST'])),
        ApprovalStore(Path(os.environ['DOCKER_ONLY_APPROVAL_DB']), verify_key))
    mcp = FastMCP('Unraid Docker Only', json_response=True, stateless_http=True)

    @mcp.tool()
    def docker_list_allowed() -> list[dict]:
        """List only exact allowlisted Unraid Docker containers."""
        return svc.docker_list_allowed()

    @mcp.tool()
    def docker_get_status(name: str) -> dict:
        """Read status by exact configured allowlisted container name."""
        return svc.docker_get_status(name)

    @mcp.tool()
    def docker_start_allowed(name: str) -> dict:
        """Start a container only with independent, signed, single-use approval."""
        return svc.docker_start_allowed(name)

    @mcp.tool()
    def docker_stop_allowed(name: str) -> dict:
        """Stop a container only with independent, signed, single-use approval."""
        return svc.docker_stop_allowed(name)

    @contextlib.asynccontextmanager
    async def lifespan(app):
        async with mcp.session_manager.run():
            yield

    class BearerASGI:
        def __init__(self, inner):
            self.inner = inner

        async def __call__(self, scope, receive, send):
            if scope['type'] == 'http':
                authorization = dict(scope.get('headers', [])).get(b'authorization', b'')
                if not hmac.compare_digest(authorization, b'Bearer ' + token.encode()):
                    await send({'type': 'http.response.start', 'status': 401,
                                'headers': [(b'content-type', b'text/plain')]})
                    await send({'type': 'http.response.body', 'body': b'Unauthorized'})
                    return
            await self.inner(scope, receive, send)

    app = Starlette(routes=[Mount('/', app=mcp.streamable_http_app())], lifespan=lifespan)
    return BearerASGI(app)

def main():
    import uvicorn
    uvicorn.run(build_application(), host='0.0.0.0', port=3000, proxy_headers=False)

if __name__ == '__main__':
    main()
