"""The MCP side only sends narrow name/action/request IDs to its own authority.

No operator signature, replay journal or Unraid WRITE key enters this process.
"""
from __future__ import annotations
import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, ProxyHandler, HTTPRedirectHandler, build_opener
from .core import Denied, NAME

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

class AuthorityClient:
    def __init__(self, endpoint: str, bearer: str, *, opener=None):
        url = urlsplit(endpoint)
        if (url.scheme != 'http' or url.hostname != 'docker-authority'
                or url.port != 3900 or url.path != '/execute' or url.username
                or url.password or url.query or url.fragment):
            raise Denied('Fixed private authority endpoint required')
        if not isinstance(bearer, str) or len(bearer.encode()) < 32:
            raise Denied('Dedicated internal bearer required')
        self.endpoint, self.bearer = endpoint, bearer
        self.opener = opener or build_opener(ProxyHandler({}), NoRedirect())

    def execute(self, *, name: str, action: str, request_id: str) -> dict:
        if (not isinstance(name, str) or not NAME.fullmatch(name)
                or action not in ('start', 'stop') or not isinstance(request_id, str)
                or not re.fullmatch(r'[0-9a-f]{32}', request_id)):
            raise Denied('Invalid authority operation')
        req = Request(self.endpoint,
            data=json.dumps({'name': name, 'action': action,
                             'request_id': request_id}).encode(), method='POST',
            headers={'Authorization': 'Bearer ' + self.bearer,
                     'Content-Type': 'application/json'})
        try:
            with self.opener.open(req, timeout=10) as response:
                if response.status != 200:
                    raise Denied('Authority rejected operation')
                raw = response.read(8193)
        except (HTTPError, URLError, OSError, TimeoutError) as exc:
            raise Denied('Authority unavailable; no retry') from exc
        if len(raw) > 8192:
            raise Denied('Oversized authority response')
        try:
            result = json.loads(raw)
        except (ValueError, UnicodeError) as exc:
            raise Denied('Malformed authority response') from exc
        if not isinstance(result, dict):
            raise Denied('Malformed authority response')
        return result
