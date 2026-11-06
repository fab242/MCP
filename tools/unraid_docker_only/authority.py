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
