"""Client of an independently operated, durable atomic consume service.

The remote service MUST live outside the Unraid backup/restore/admin domain.
Successful consume is not equivalent to an operation succeeding. Do not retry.
No local fallback. No proxy and no redirects. HTTPS CA validation mandatory.
"""
from __future__ import annotations
import json
import re
import ssl
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, ProxyHandler, HTTPSHandler, HTTPRedirectHandler
from .core import Denied

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None

class RemoteConsumeAnchor:
    def __init__(self, endpoint: str, token: str, *, ca_file: str | None = None, opener=None):
        parsed = urlsplit(endpoint)
        if (parsed.scheme != 'https' or not parsed.hostname or parsed.username
                or parsed.password or parsed.query or parsed.fragment
                or parsed.path != '/v1/consume' or not token or len(token.encode()) < 32):
            raise Denied('Exact externally-hosted HTTPS anchor endpoint and secret required')
        if parsed.hostname in {'localhost', '127.0.0.1', '::1', 'docker-authority', 'docker-only-mcp', 'host.docker.internal'}:
            raise Denied('Replay anchor cannot reside on local Docker infrastructure')
        self.endpoint, self.token = endpoint, token
        self.opener = opener or build_opener(
            ProxyHandler({}), NoRedirect(),
            HTTPSHandler(context=ssl.create_default_context(cafile=ca_file)))

    def consume_if_unused(self, authority_id: str, request_id: str, nonce: str) -> bool:
        if (type(authority_id) is not str or not 1 <= len(authority_id) <= 128
                or type(request_id) is not str or not re.fullmatch(r'[0-9a-f]{32}', request_id)
                or type(nonce) is not str or not re.fullmatch(r'[0-9a-f]{64}', nonce)):
            raise Denied('Invalid consume payload')
        payload = json.dumps({'authority_id': authority_id,
            'request_id': request_id, 'nonce': nonce},
            separators=(',', ':')).encode()
        request = Request(self.endpoint, data=payload, method='POST',
            headers={'Authorization': 'Bearer ' + self.token,
                     'Content-Type': 'application/json', 'Accept': 'application/json'})
        try:
            with self.opener.open(request, timeout=5) as response:
                if response.status != 200:
                    raise Denied('Anchor returned unexpected status')
                body = response.read(257)
        except HTTPError as exc:
            if exc.code == 409:
                return False
            raise Denied('Anchor refused consume') from exc
        except (URLError, OSError, TimeoutError) as exc:
            raise Denied('Anchor unreachable; no write and no retry') from exc
        if len(body) > 256:
            raise Denied('Oversized anchor reply')
        try:
            result = json.loads(body)
        except (ValueError, UnicodeError) as exc:
            raise Denied('Malformed anchor reply') from exc
        if result != {'consumed': True}:
            raise Denied('Remote anchor did not confirm durable consumption')
        return True
