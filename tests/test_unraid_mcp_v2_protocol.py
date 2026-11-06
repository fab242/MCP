"""True SDK v2 / ASGI HTTP integration tests on isolated PR CI runner.

No Unraid, OpenAI, Docker or external API is called. Python 3.12 wheels are
installed from the committed SHA256 lock before executing this module.
"""
from __future__ import annotations
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

try:
    from starlette.testclient import TestClient
    from mcp.server.mcpserver import MCPServer
except ImportError:  # Legacy offline CI uses a separate wheelhouse without SDK v2.
    TestClient = None
from tools.unraid_docker_only import server
from tools.unraid_docker_only.core import Denied

CID = 'docker:' + 'a' * 64
HOST = 'docker-only-mcp:3000'
TOKEN = 'm' * 40

class FakeReader:
    def execute(self, operation, cid=None):
        item = {'id': CID, 'names': ['/sandbox'], 'state': 'exited', 'status': 'offline'}
        if operation == 'list':
            return {'docker': {'containers': [item]}}
        if operation == 'get' and cid == CID:
            return {'docker': {'container': item}}
        raise AssertionError('MCP reader must never write')

class BlockedWriter:
    def execute(self, *, name, action, request_id):
        raise Denied('No independently signed permit')

@unittest.skipUnless(TestClient is not None, 'SDK v2 tests run in separate SHA256-locked CI job')
class McpHttpTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        path = Path(self.temp.name) / 'allowlist.json'
        path.write_text(json.dumps({'containers': {'sandbox': CID}}), encoding='utf-8')
        env = {
            'UNRAID_URL': 'https://unraid.example.invalid/graphql',
            'UNRAID_READ_API_KEY': 'r' * 40,
            'DOCKER_ONLY_ALLOWLIST': str(path),
            'DOCKER_ONLY_MCP_TOKEN': TOKEN,
            'AUTHORITY_URL': 'http://docker-authority:3900/execute',
            'AUTHORITY_INTERNAL_TOKEN': 'a' * 40,
        }
        with mock.patch.dict(os.environ, env), \
            mock.patch.object(server, 'GraphQL', return_value=FakeReader()), \
            mock.patch.object(server, 'AuthorityClient', return_value=BlockedWriter()):
            self.app = server.build_application()
        self.headers = {
            'Authorization': 'Bearer ' + TOKEN,
            'Host': HOST,
            'Content-Type': 'application/json',
            'Accept': 'application/json, text/event-stream',
            'MCP-Protocol-Version': '2025-11-25',
        }

    def test_missing_bearer_returns_401(self):
        with TestClient(self.app) as client:
            response = client.post('/mcp', json={}, headers={'Host': HOST})
            self.assertEqual(response.status_code, 401)

    def test_wrong_bearer_returns_401(self):
        with TestClient(self.app) as client:
            response = client.post('/mcp', json={}, headers={
                **self.headers, 'Authorization': 'Bearer ' + 'f' * 40})
            self.assertEqual(response.status_code, 401)

    def test_host_rebinding_rejected(self):
        with TestClient(self.app) as client:
            response = client.post('/mcp', json={}, headers={
                **self.headers, 'Host': 'evil.invalid'})
            self.assertEqual(response.status_code, 421)

    def test_initialize_and_tools_list(self):
        initial = {'jsonrpc':'2.0', 'id':1, 'method':'initialize',
            'params': {'protocolVersion':'2025-11-25',
                       'capabilities':{},
                       'clientInfo': {'name':'offline-ci','version':'1.0'}}}
        with TestClient(self.app) as client:
            init = client.post('/mcp', json=initial, headers=self.headers)
            self.assertEqual(init.status_code, 200, init.text[:500])
            self.assertIn('result', init.json(), init.text[:500])
            announced = client.post('/mcp', json={
                'jsonrpc':'2.0', 'method':'notifications/initialized'
            }, headers=self.headers)
            self.assertIn(announced.status_code, (200, 202, 204))
            result = client.post('/mcp', json={
                'jsonrpc':'2.0', 'id':2, 'method':'tools/list', 'params':{}
            }, headers=self.headers)
            self.assertEqual(result.status_code, 200, result.text[:500])
            names = sorted(t['name'] for t in result.json()['result']['tools'])
            self.assertEqual(names, [
                'docker_get_status', 'docker_list_allowed',
                'docker_start_allowed', 'docker_stop_allowed'])

    def test_no_fifth_signing_tool_in_source(self):
        from pathlib import Path
        s = Path(server.__file__).read_text(encoding='utf-8')
        self.assertEqual(s.count('@mcp.tool()'), 4)
        self.assertNotIn('UNRAID_WRITE_API_KEY', s)
        self.assertNotIn('AUTHORITY_PUBLIC_KEY', s)

if __name__ == '__main__':
    unittest.main()
