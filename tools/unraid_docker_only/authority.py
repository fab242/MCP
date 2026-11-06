"""Independent HTTP write authority adapter.

No standalone runnable entrypoint. Deployment MUST independently supply:
- a protected operator channel for signed permits (never an MCP tool),
- a durable external non-rollbackable consume anchor, and
- a dedicated Unraid Docker-only write credential in THIS process only.
The default anchor in secure.py is DENY-ALL.
"""
from __future__ import annotations
import hmac
import json
from http.server import BaseHTTPRequestHandler
from .core import Denied
from .secure import AuthorizedWriter, UnconfiguredAnchor

MAX_BODY = 2048

def make_handler(authority: AuthorizedWriter, internal_token: bytes, operator_channel):
    if not isinstance(internal_token, bytes) or len(internal_token) < 32:
        raise Denied('Independent internal bearer required')
    if not hasattr(operator_channel, 'get_signed_permit'):
        raise Denied('Independent operator channel required')
    expected = b'Bearer ' + internal_token

    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.0'

        def setup(self):
            super().setup()
            self.connection.settimeout(3)

        def log_message(self, format, *args):
            pass  # No HTTP headers or credentials in the log.

        def reply(self, status: int, body=b'{}'):
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self.reply(405)

        def do_POST(self):
            token = self.headers.get('Authorization', '').encode('utf-8', 'replace')[:1024]
            if not hmac.compare_digest(token, expected):
                return self.reply(401)
            if self.path != '/execute' or self.headers.get('Content-Type') != 'application/json':
                return self.reply(404)
            size = self.headers.get('Content-Length', '')
            if not size.isdecimal() or not 1 <= int(size) <= MAX_BODY:
                return self.reply(413)
            try:
                body = json.loads(self.rfile.read(int(size)))
                if not isinstance(body, dict) or set(body) != {'name','action','request_id'}:
                    raise Denied('Malformed request')
                if any(type(value) is not str or len(value) > 128 for value in body.values()):
                    raise Denied('Malformed parameters')
                signed = operator_channel.get_signed_permit(body['request_id'])
                result = authority.execute(name=body['name'], action=body['action'],
                    request_id=body['request_id'], signed=signed)
                return self.reply(200, json.dumps(result, separators=(',', ':')).encode())
            except Exception:
                return self.reply(403)

    return Handler


def main():
    """Start only when every externally authorized prerequisite exists.

    This is NOT a key-registration or installer command. The external
    consume service must guarantee globally atomic, durable uniqueness and
    must be administered outside the Unraid restore/security domain.
    """
    import os
    from http.server import HTTPServer
    from pathlib import Path
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from .core import load_targets
    from .transport import GraphQL
    from .operator_channel import OperatorInbox
    from .remote_anchor import RemoteConsumeAnchor

    if os.environ.get('AUTHORITY_ENABLE_WRITES') != 'yes-after-separate-live-approval':
        raise Denied('Authority writes blocked until distinct operational approval')
    public_key = serialization.load_pem_public_key(
        Path(os.environ['AUTHORITY_PUBLIC_KEY']).read_bytes())
    if not isinstance(public_key, Ed25519PublicKey):
        raise Denied('Operator verification key must be Ed25519')
    token = os.environ['AUTHORITY_INTERNAL_TOKEN'].encode()
    executor = AuthorizedWriter(
        authority_id=os.environ['AUTHORITY_ID'],
        targets=load_targets(Path(os.environ['AUTHORITY_ALLOWLIST'])),
        public_key=public_key,
        anchor=RemoteConsumeAnchor(
            os.environ['ANCHOR_URL'], os.environ['ANCHOR_TOKEN'],
            ca_file=os.environ.get('ANCHOR_CA_FILE') or None),
        graphql=GraphQL(
            os.environ['UNRAID_URL'], os.environ['UNRAID_WRITE_API_KEY'], allow_writes=True))
    inbox = OperatorInbox(Path(os.environ['AUTHORITY_APPROVAL_INBOX']))
    server = HTTPServer(('0.0.0.0', 3900), make_handler(executor, token, inbox))
    server.timeout = 3
    server.serve_forever(poll_interval=0.5)


if __name__ == '__main__':
    main()
