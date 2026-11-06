"""Strict Unraid GraphQL transport for the isolated authority/read-only MCP.

HTTPS only, no environment proxy, no HTTP redirects, fixed operation strings,
bounded response and timeout. No arbitrary caller-supplied GraphQL.
"""
from __future__ import annotations
import json
import ssl
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, HTTPSHandler, ProxyHandler, HTTPRedirectHandler
from urllib.error import HTTPError, URLError
from .core import Denied, FULL_ID

QUERIES = {
    'list': 'query { docker { containers { id names state status } } }',
    'get': 'query ($id: PrefixedID!) { docker { container(id:$id) { id names state status } } }',
    'start': 'mutation ($id: PrefixedID!) { docker { start(id:$id) { id names state status } } }',
    'stop': 'mutation ($id: PrefixedID!) { docker { stop(id:$id) { id names state status } } }',
}

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

class GraphQL:
    def __init__(self, endpoint: str, api_key: str, *, allow_writes: bool = False, opener=None):
        u = urlsplit(endpoint)
        if (u.scheme != 'https' or not u.hostname or u.username or u.password
                or u.query or u.fragment or u.path != '/graphql'
                or not isinstance(api_key, str) or len(api_key) < 12):
            raise Denied('Verified fixed HTTPS GraphQL endpoint required')
        self.endpoint, self.api_key = endpoint, api_key
        self.allow_writes = allow_writes is True
        self.opener = opener or build_opener(
            ProxyHandler({}), NoRedirect(), HTTPSHandler(context=ssl.create_default_context()))

    def execute(self, op: str, cid: str | None = None) -> dict:
        if op not in QUERIES:
            raise Denied('Only fixed Docker GraphQL operations supported')
        if op in ('start', 'stop') and not self.allow_writes:
            raise Denied('Reader credentials cannot invoke Docker mutations')
        if op != 'list' and (not isinstance(cid, str) or not FULL_ID.fullmatch(cid)):
            raise Denied('Full Docker ID required')
        payload = json.dumps({'query': QUERIES[op], 'variables':
            {} if op == 'list' else {'id': cid}}).encode()
        req = Request(self.endpoint, data=payload, method='POST',
            headers={'x-api-key': self.api_key, 'Content-Type': 'application/json',
                     'Accept': 'application/json'})
        try:
            with self.opener.open(req, timeout=10) as response:
                if response.status != 200:
                    raise Denied('Unexpected GraphQL HTTP status')
                raw = response.read(65537)
        except (HTTPError, URLError, OSError, TimeoutError) as exc:
            raise Denied('GraphQL unavailable; no automatic retry') from exc
        if len(raw) > 65536:
            raise Denied('GraphQL response too large')
        try:
            document = json.loads(raw)
        except (UnicodeError, ValueError) as exc:
            raise Denied('Invalid GraphQL document') from exc
        if (not isinstance(document, dict) or document.get('errors')
                or not isinstance(document.get('data'), dict)):
            raise Denied('GraphQL rejected request')
        return document['data']
