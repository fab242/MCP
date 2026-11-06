"""Offline security tests; no Docker, Unraid, Internet or persistent keys."""
import json
import threading
import time
import unittest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from tools.unraid_docker_only.secure import (
    AuthorizedWriter, Permit, UnconfiguredAnchor, parse_signed)
from tools.unraid_docker_only.operator import sign_permit
from tools.unraid_docker_only.transport import GraphQL, QUERIES
from tools.unraid_docker_only.authority_client import AuthorityClient
from tools.unraid_docker_only.core import Denied

CID = 'docker:' + 'a'*64
OTHER = 'docker:' + 'b'*64
REQUEST = 'd'*32

class FakeGraph:
    def __init__(self):
        self.calls = []
        self.name, self.cid, self.state = 'sandbox', CID, 'exited'
        self.fail_write = False

    def execute(self, op, cid):
        self.calls.append(op)
        if op in ('start', 'stop') and self.fail_write:
            raise RuntimeError('simulated timeout after acceptance')
        item = {'id': self.cid, 'names': ['/'+self.name],
                'state': self.state, 'status': 'offline'}
        if op == 'get':
            return {'docker': {'container': item}}
        self.state = 'running' if op == 'start' else 'exited'
        item['state'] = self.state
        return {'docker': {op: item}}

class DurableFakeAnchor:
    """Thread-safe FAKE only: not a production rollback-resistant implementation."""
    def __init__(self):
        self.used, self.lock = set(), threading.Lock()
        self.fail = False

    def consume_if_unused(self, aid, request, nonce):
        if self.fail:
            raise RuntimeError('offline anchor outage')
        with self.lock:
            key = (aid, request, nonce)
            if key in self.used:
                return False
            self.used.add(key)
            return True

class Tests(unittest.TestCase):
    def setUp(self):
        self.key = Ed25519PrivateKey.generate()
        self.gql = FakeGraph()
        self.anchor = DurableFakeAnchor()
        self.now = 12345
        self.writer = AuthorizedWriter(authority_id='unraid-unit', targets={'sandbox': CID},
            public_key=self.key.public_key(), anchor=self.anchor,
            graphql=self.gql, clock=lambda: self.now)

    def signed(self, **kw):
        fields = dict(authority_id='unraid-unit', request_id=REQUEST, name='sandbox',
            cid=CID, action='start', issued_at=self.now-1,
            expires_at=self.now+60, nonce='e'*64, version=1)
        fields.update(kw)
        return sign_permit(Permit(**fields), self.key, self.now)

    def invoke(self, signed=None, name='sandbox', action='start', request_id=REQUEST):
        return self.writer.execute(name=name, action=action, request_id=request_id,
            signed=self.signed() if signed is None else signed)

    def test_start_allowed_once(self):
        self.assertEqual(self.invoke()['state'], 'running')
        self.assertEqual(self.gql.calls.count('start'), 1)

    def test_replay_rejected(self):
        self.invoke()
        self.gql.state = 'exited'
        with self.assertRaises(Denied): self.invoke()
        self.assertEqual(self.gql.calls.count('start'), 1)

    def test_rollback_of_local_state_cannot_reset_external_anchor(self):
        self.invoke()
        self.gql.state = 'exited'
        restarted = AuthorizedWriter(authority_id='unraid-unit', targets={'sandbox': CID},
            public_key=self.key.public_key(), anchor=self.anchor,
            graphql=self.gql, clock=lambda: self.now)
        with self.assertRaises(Denied):
            restarted.execute(name='sandbox', action='start', request_id=REQUEST, signed=self.signed())
        self.assertEqual(self.gql.calls.count('start'), 1)

    def test_anchor_outage_denies_write(self):
        self.anchor.fail = True
        with self.assertRaises(Denied): self.invoke()
        self.assertNotIn('start', self.gql.calls)

    def test_default_anchor_denies(self):
        self.writer.anchor = UnconfiguredAnchor()
        with self.assertRaises(Denied): self.invoke()
        self.assertNotIn('start', self.gql.calls)

    def test_wrong_container_denied(self):
        with self.assertRaises(Denied): self.invoke(name='other')
        self.assertEqual(self.gql.calls, [])

    def test_wrong_operation_denied(self):
        with self.assertRaises(Denied): self.invoke(action='stop')
        self.assertEqual(self.gql.calls, [])

    def test_wrong_request_denied(self):
        with self.assertRaises(Denied): self.invoke(request_id='f'*32)
        self.assertEqual(self.gql.calls, [])

    def test_wrong_authority_denied(self):
        with self.assertRaises(Denied): self.invoke(signed=self.signed(authority_id='other'))
        self.assertEqual(self.gql.calls, [])

    def test_expiry_denied(self):
        self.now += 61
        with self.assertRaises(Denied): self.invoke(signed=self.signed(issued_at=1, expires_at=2))
        self.assertEqual(self.gql.calls, [])

    def test_modified_signature_denied(self):
        envelope = json.loads(self.signed())
        envelope['signature'] = 'f'*128
        with self.assertRaises(Denied): self.invoke(signed=json.dumps(envelope).encode())
        self.assertEqual(self.gql.calls, [])

    def test_replaced_container_denied(self):
        self.gql.cid = OTHER
        with self.assertRaises(Denied): self.invoke()
        self.assertNotIn('start', self.gql.calls)

    def test_renamed_container_denied(self):
        self.gql.name = 'renamed'
        with self.assertRaises(Denied): self.invoke()
        self.assertNotIn('start', self.gql.calls)

    def test_unknown_outcome_consumes(self):
        self.gql.fail_write = True
        with self.assertRaises(Denied): self.invoke()
        self.gql.fail_write = False
        with self.assertRaises(Denied): self.invoke()
        self.assertEqual(self.gql.calls.count('start'), 1)

    def test_concurrent_race_at_most_one_mutation(self):
        successes = []
        workers = [threading.Thread(target=lambda: successes.append(
            self._try_execute())) for _ in range(8)]
        for worker in workers: worker.start()
        for worker in workers: worker.join()
        self.assertEqual(sum(successes), 1)
        self.assertEqual(self.gql.calls.count('start'), 1)

    def _try_execute(self):
        try:
            self.invoke()
            return True
        except Denied:
            return False

    def test_no_dynamic_queries(self):
        self.assertEqual(set(QUERIES), {'list','get','start','stop'})
        for bad in ('array:', 'vm:', 'removeContainer', 'updateContainers'):
            self.assertFalse(any(bad in x for x in QUERIES.values()))

    def test_graphql_rejects_http_or_arbitrary_ops(self):
        with self.assertRaises(Denied): GraphQL('http://unraid.local/graphql', 'k'*16)
        with self.assertRaises(Denied): GraphQL('https://unraid.local/other', 'k'*16)
        with self.assertRaises(Denied): GraphQL('https://unraid.local/graphql', 'k'*16).execute('array')

    def test_default_graphql_client_disallows_docker_writes(self):
        reader = GraphQL('https://unraid.example.invalid/graphql', 'r'*32)
        with self.assertRaises(Denied):
            reader.execute('start', CID)
        with self.assertRaises(Denied):
            reader.execute('stop', CID)

    def test_authority_only_fixed_internal_endpoint(self):
        for url in ('https://docker-authority:3900/execute',
                    'http://evil:3900/execute',
                    'http://docker-authority:3900/other'):
            with self.subTest(url=url), self.assertRaises(Denied):
                AuthorityClient(url, 't'*32)
        AuthorityClient('http://docker-authority:3900/execute', 't'*32)

    def test_mcp_server_source_no_write_credentials(self):
        from tools.unraid_docker_only import server
        from pathlib import Path
        source = Path(server.__file__).read_text()
        self.assertNotIn('UNRAID_WRITE_API_KEY', source)
        self.assertNotIn('AUTHORITY_DB', source)
        self.assertEqual(source.count('@mcp.tool()'), 4)
        self.assertIn('MCPServer', source)
        self.assertIn('stateless_http=True', source)

if __name__ == '__main__':
    unittest.main()
