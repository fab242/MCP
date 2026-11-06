"""Docker-only signed write policy, with mandatory external replay-resistant anchor.

Not a deployable authority: a real independent consume anchor and operator
approval channel must be supplied. The included disabled anchor cannot write.
"""
from __future__ import annotations
from dataclasses import dataclass
import json
import re
import time
from typing import Protocol
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from .core import Denied, allowed_targets, verified

NONCE = re.compile(r'[0-9a-f]{64}\Z')
REQUEST = re.compile(r'[0-9a-f]{32}\Z')
DOMAIN = b'unraid-docker-only-permit/v1\x00'

@dataclass(frozen=True)
class Permit:
    authority_id: str
    request_id: str
    name: str
    cid: str
    action: str
    issued_at: int
    expires_at: int
    nonce: str
    version: int = 1

    def canonical(self) -> bytes:
        return DOMAIN + json.dumps(self.__dict__, sort_keys=True,
            separators=(',', ':'), ensure_ascii=True).encode('ascii')

    def validate(self, authority_id: str, now: int) -> None:
        if type(self.version) is not int or self.version != 1:
            raise Denied('Permit version denied')
        if not isinstance(self.authority_id, str) or self.authority_id != authority_id or not authority_id:
            raise Denied('Wrong signing domain')
        if not isinstance(self.request_id, str) or not REQUEST.fullmatch(self.request_id):
            raise Denied('Invalid request identifier')
        if not isinstance(self.nonce, str) or not NONCE.fullmatch(self.nonce):
            raise Denied('Invalid nonce')
        if not isinstance(self.name, str) or not isinstance(self.cid, str) or self.action not in ('start','stop'):
            raise Denied('Invalid permit target')
        if type(self.issued_at) is not int or type(self.expires_at) is not int:
            raise Denied('Invalid time format')
        if not self.issued_at <= now < self.expires_at <= self.issued_at + 120:
            raise Denied('Permit expired or out of bound')

def parse_signed(raw: bytes) -> tuple[Permit, bytes]:
    if not isinstance(raw, bytes) or len(raw) > 4096:
        raise Denied('Invalid envelope size')
    try:
        envelope = json.loads(raw)
        if not isinstance(envelope, dict) or set(envelope) != {'permit','signature'}:
            raise Denied('Unexpected envelope keys')
        attributes = envelope['permit']
        if not isinstance(attributes, dict) or set(attributes) != set(Permit.__dataclass_fields__):
            raise Denied('Unexpected permit fields')
        permit = Permit(**attributes)
        signature = bytes.fromhex(envelope['signature'])
        if len(signature) != 64:
            raise Denied('Invalid signature length')
        return permit, signature
    except (ValueError, TypeError, KeyError) as exc:
        raise Denied('Malformed signed permit') from exc

class TrustedConsumeAnchor(Protocol):
    """INDEPENDENT of MCP, authority and Unraid's restore/rollback domain."""
    def consume_if_unused(self, authority_id: str, request_id: str, nonce: str) -> bool: ...

class UnconfiguredAnchor:
    def consume_if_unused(self, authority_id: str, request_id: str, nonce: str) -> bool:
        raise Denied('Independent consume anchor absent; all writes disabled')

class AuthorizedWriter:
    def __init__(self, *, authority_id: str, targets: dict[str, str],
                 public_key: Ed25519PublicKey, anchor: TrustedConsumeAnchor,
                 graphql, clock=time.time):
        if not authority_id or not isinstance(public_key, Ed25519PublicKey):
            raise Denied('Invalid write authority identity')
        self.authority_id = authority_id
        self.targets = allowed_targets({'containers': targets})
        self.key, self.anchor = public_key, anchor
        self.graphql, self.clock = graphql, clock

    def execute(self, *, name: str, action: str, request_id: str, signed: bytes) -> dict:
        if type(name) is not str or name not in self.targets or action not in ('start','stop'):
            raise Denied('Write target is not allowlisted')
        cid = self.targets[name]
        permit, signature = parse_signed(signed)
        permit.validate(self.authority_id, int(self.clock()))
        if (permit.name, permit.cid, permit.action, permit.request_id) != (name, cid, action, request_id):
            raise Denied('Permit not bound to this request')
        try:
            self.key.verify(signature, permit.canonical())
        except InvalidSignature as exc:
            raise Denied('Invalid operator signature') from exc
        snapshot = self.graphql.execute('get', cid)
        docker = snapshot.get('docker')
        container = verified(docker.get('container') if isinstance(docker, dict) else None, name, cid)
        state = container['state'].lower()
        if (action == 'start' and state not in ('exited', 'stopped', 'created')) or (
                action == 'stop' and state != 'running'):
            raise Denied('Incompatible container state')
        try:
            consumed = self.anchor.consume_if_unused(self.authority_id, request_id, permit.nonce)
        except Exception as exc:
            raise Denied('Anchor unavailable; no mutation') from exc
        if consumed is not True:
            raise Denied('Already consumed or anchor refused')
        # Any failure AFTER consumption is indeterminate. Never auto-retry.
        try:
            response = self.graphql.execute(action, cid)
        except Exception as exc:
            raise Denied('Mutation outcome unknown; no automatic retry') from exc
        docker = response.get('docker')
        return verified(docker.get(action) if isinstance(docker, dict) else None, name, cid)
