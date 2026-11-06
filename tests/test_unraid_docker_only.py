"""Offline fake-GraphQL security tests. No Docker, Unraid or network."""
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from tools.unraid_docker_only.core import (
    ApprovalStore, Denied, DockerOnly, UnraidGraphQL, DOCUMENTS,
    allowed_targets, verified,
)
from tools.unraid_docker_only.approval_cli import issue

CID = 'docker:' + 'a' * 64
OTHER = 'docker:' + 'b' * 64

class FakeGraphQL:
    def __init__(self):
        self.cid, self.name, self.state = CID, 'sandbox', 'exited'
        self.calls = []
        self.fail = False

    def execute(self, kind, cid=None):
        self.calls.append((kind, cid))
        if self.fail and kind in ('start', 'stop'):
            raise Denied('Simulated failure')
        item = {'id': self.cid, 'names': ['/' + self.name],
                'state': self.state, 'status': 'simulated'}
        if kind == 'list':
            return {'docker': {'containers': [item, {
                'id': OTHER, 'names': ['/private'], 'state': 'running', 'status': 'hidden'}]}}
        if cid != self.cid:
            return {'docker': {'container': None}}
        if kind == 'start':
            self.state = 'running'
        if kind == 'stop':
            self.state = 'exited'
        return {'docker': {('container' if kind == 'get' else kind): item | {'state': self.state}}}

class DockerOnlyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.signer = Ed25519PrivateKey.generate()
        self.key_file = root / 'operator.pem'
        self.key_file.write_bytes(self.signer.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption()))
        os.chmod(self.key_file, 0o600)
        self.targets = root / 'allowlist.json'
        self.targets.write_text(json.dumps({'containers': {'sandbox': CID}}))
        self.db_file = root / 'approvals.db'
        self.store = ApprovalStore(self.db_file, self.signer.public_key())
        self.api = FakeGraphQL()
        self.svc = DockerOnly(self.api, {'sandbox': CID}, self.store)

    def tearDown(self):
        self.temp.cleanup()

    def approve(self, action='start', ttl=60, now=None, name='sandbox'):
        issue(self.targets, self.db_file, self.key_file, name, action, ttl, now)

    def test_fixed_documents_docker_only(self):
        self.assertEqual(set(DOCUMENTS), {'list', 'get', 'start', 'stop'})
        for query in DOCUMENTS.values():
            self.assertIn('docker {', query)
            for bad in ('array {', 'vm {', 'parity', 'removeContainer', 'updateContainer'):
                self.assertNotIn(bad, query)

    def test_list_excludes_other_containers(self):
        self.assertEqual([c['name'] for c in self.svc.docker_list_allowed()], ['sandbox'])
        self.assertNotIn('private', repr(self.svc.docker_list_allowed()))

    def test_get_only_exact_allowlist_name(self):
        self.assertEqual(self.svc.docker_get_status('sandbox')['id'], CID)
        with self.assertRaises(Denied):
            self.svc.docker_get_status('private')

    def test_write_without_approval_denied_before_mutation(self):
        with self.assertRaises(Denied):
            self.svc.docker_start_allowed('sandbox')
        self.assertEqual(self.api.calls, [('get', CID)])

    def test_operator_start_and_stop_each_once(self):
        self.approve()
        self.assertEqual(self.svc.docker_start_allowed('sandbox')['state'], 'running')
        self.approve('stop')
        self.assertEqual(self.svc.docker_stop_allowed('sandbox')['state'], 'exited')
        with self.assertRaises(Denied):
            self.svc.docker_start_allowed('sandbox')
        self.assertEqual([k for k, _ in self.api.calls].count('start'), 1)

    def test_wrong_action_cannot_be_substituted(self):
        self.approve('stop')
        with self.assertRaises(Denied):
            self.svc.docker_start_allowed('sandbox')
        self.assertNotIn('start', [k for k, _ in self.api.calls])

    def test_renamed_and_replaced_container_rejected(self):
        self.approve()
        self.api.name = 'renamed'
        with self.assertRaises(Denied):
            self.svc.docker_start_allowed('sandbox')
        self.api.name, self.api.cid = 'sandbox', OTHER
        with self.assertRaises(Denied):
            self.svc.docker_start_allowed('sandbox')
        self.assertNotIn('start', [k for k, _ in self.api.calls])

    def test_extra_alias_rejected(self):
        with self.assertRaises(Denied):
            verified({'id': CID, 'names': ['/sandbox', '/alias']}, 'sandbox', CID)

    def test_expired_or_future_approval_rejected(self):
        self.approve(now=100, ttl=1)
        self.assertFalse(self.store.consume('sandbox', CID, 'start', now=101))
        self.assertFalse(self.store.consume('sandbox', CID, 'start', now=0))

    def test_signed_permit_tampering_denied(self):
        self.approve()
        with self.store._open() as db:
            db.execute("UPDATE approvals SET action='stop'")
        self.assertFalse(self.store.consume('sandbox', CID, 'stop'))

    def test_random_or_unsigned_permit_denied(self):
        with self.store._open() as db:
            db.execute('INSERT INTO approvals(name,cid,action,issued,expires,nonce,signature) VALUES(?,?,?,?,?,?,?)',
                       ('sandbox', CID, 'start', 100, 200, '0' * 64, b'fake'))
        self.assertFalse(self.store.consume('sandbox', CID, 'start', now=101))

    def test_replay_denied(self):
        self.approve()
        self.assertTrue(self.store.consume('sandbox', CID, 'start'))
        self.assertFalse(self.store.consume('sandbox', CID, 'start'))

    def test_concurrent_consumption_only_one_wins(self):
        self.approve()
        results = []
        def run():
            results.append(self.store.consume('sandbox', CID, 'start'))
        workers = [threading.Thread(target=run) for _ in range(8)]
        for worker in workers: worker.start()
        for worker in workers: worker.join()
        self.assertEqual(results.count(True), 1)

    def test_network_failure_consumes_permit(self):
        self.approve()
        self.api.fail = True
        with self.assertRaises(Denied):
            self.svc.docker_start_allowed('sandbox')
        self.api.fail = False
        with self.assertRaises(Denied):
            self.svc.docker_start_allowed('sandbox')
        self.assertEqual([k for k, _ in self.api.calls].count('start'), 1)

    def test_reject_invalid_allowlists(self):
        for bad in ({}, {'containers': {}}, {'containers': {'tunnel-client': CID}},
                    {'containers': {'a': CID, 'b': CID}},
                    {'containers': {'short': 'a' * 12}},
                    {'containers': {'bad*': CID}}):
            with self.subTest(bad=bad), self.assertRaises(Denied):
                allowed_targets(bad)

    def test_unlisted_operator_approval_denied(self):
        with self.assertRaises(Denied):
            self.approve(name='private')

    def test_operator_private_key_mode_checked(self):
        os.chmod(self.key_file, 0o644)
        with self.assertRaises(Denied):
            self.approve()

    def test_https_only_no_arbitrary_graphql(self):
        for url in ('http://unraid.local', 'https://user:pass@unraid.local',
                    'https://unraid.local/graphql?operation=x', 'file:///etc/passwd',
                    'https://unraid.local/evil'):
            with self.subTest(url=url), self.assertRaises(Denied):
                UnraidGraphQL(url, 'x' * 20)
        gql = UnraidGraphQL('https://unraid.local', 'x' * 20)
        self.assertEqual(gql.url, 'https://unraid.local/graphql')
        with self.assertRaises(Denied):
            gql.execute('array')
        with self.assertRaises(Denied):
            gql.execute('start', 'array:root')

    def test_adapter_exact_four_tools_no_approval_issuer(self):
        from tools.unraid_docker_only import server
        text = Path(server.__file__).read_text()
        self.assertEqual(text.count('@mcp.tool()'), 4)
        self.assertNotIn('approval_cli', text)
        self.assertIn('stateless_http=True', text)
        self.assertIn("scope['type'] == 'http'", text)

if __name__ == '__main__':
    unittest.main()
