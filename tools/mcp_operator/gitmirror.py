"""Minimal read-only Git mirror for the HA app repository (U8a, building block D).

Writes a bare repository with loose objects only (blob/tree/commit), one branch
``main`` and the files the Git "dumb HTTP" protocol needs (``info/refs``,
``objects/info/packs``). No git binary, no network. A new commit is created only
when the tree changes, with the previous commit as parent, so Home Assistant's
Supervisor can fast-forward.
"""
from __future__ import annotations

import hashlib
import os
import re
import time
import zlib
from pathlib import Path

_HEX40 = re.compile(r"[0-9a-f]{40}\Z")
_NAME = re.compile(r"[A-Za-z0-9_.-]{1,100}\Z")
AUTHOR = b"mcp-operator <mcp-operator@localhost>"


class MirrorError(RuntimeError):
    pass


def _object(kind: bytes, body: bytes) -> tuple[str, bytes]:
    data = kind + b" " + str(len(body)).encode() + b"\0" + body
    return hashlib.sha1(data).hexdigest(), data


class BareRepo:
    def __init__(self, path):
        self.path = Path(path)

    def init(self) -> None:
        for sub in ("objects/info", "refs/heads", "info"):
            (self.path / sub).mkdir(parents=True, exist_ok=True)
        head = self.path / "HEAD"
        if not head.exists():
            head.write_bytes(b"ref: refs/heads/main\n")
        (self.path / "objects/info/packs").write_bytes(b"")
        config = self.path / "config"
        if not config.exists():
            config.write_bytes(b"[core]\n\trepositoryformatversion = 0\n\tbare = true\n")

    def _store(self, kind: bytes, body: bytes) -> str:
        oid, data = _object(kind, body)
        target = self.path / "objects" / oid[:2] / oid[2:]
        if not target.exists():
            target.parent.mkdir(exist_ok=True)
            temporary = target.with_name(target.name + ".tmp")
            temporary.write_bytes(zlib.compress(data))
            os.replace(temporary, target)
        return oid

    def _tree(self, node: dict) -> str:
        entries = []
        for name, value in node.items():
            if not _NAME.fullmatch(name) or name in (".", "..", ".git"):
                raise MirrorError("invalid path component")
            if isinstance(value, dict):
                entries.append((name + "/", b"40000 " + name.encode(), self._tree(value)))
            else:
                entries.append((name, b"100644 " + name.encode(), self._store(b"blob", value)))
        body = b"".join(head + b"\0" + bytes.fromhex(oid) for _sort, head, oid in sorted(entries))
        return self._store(b"tree", body)

    def tree_id(self, files: dict) -> str:
        root: dict = {}
        for path, data in files.items():
            parts = path.split("/")
            node = root
            for part in parts[:-1]:
                node = node.setdefault(part, {})
                if not isinstance(node, dict):
                    raise MirrorError("file/folder collision")
            if parts[-1] in node:
                raise MirrorError("duplicate path")
            node[parts[-1]] = data
        return self._tree(root)

    def head(self):
        ref = self.path / "refs/heads/main"
        if not ref.exists():
            return None
        value = ref.read_text().strip()
        if not _HEX40.fullmatch(value):
            raise MirrorError("corrupt ref")
        return value

    def _commit_tree(self, commit: str) -> str:
        data = zlib.decompress((self.path / "objects" / commit[:2] / commit[2:]).read_bytes())
        header, body = data.split(b"\0", 1)
        if not header.startswith(b"commit ") or not body.startswith(b"tree "):
            raise MirrorError("corrupt commit")
        return body[5:45].decode()

    def publish(self, files: dict, message: str, *, clock=time.time) -> tuple[str, bool]:
        """Return (head commit, changed)."""
        self.init()
        tree = self.tree_id(files)
        parent = self.head()
        if parent is not None and self._commit_tree(parent) == tree:
            return parent, False
        stamp = b"%d +0000" % int(clock())
        lines = [b"tree " + tree.encode()]
        if parent:
            lines.append(b"parent " + parent.encode())
        lines += [b"author " + AUTHOR + b" " + stamp, b"committer " + AUTHOR + b" " + stamp]
        body = b"\n".join(lines) + b"\n\n" + message.encode("utf-8") + b"\n"
        commit = self._store(b"commit", body)
        temporary = self.path / "refs/heads/main.tmp"
        temporary.write_bytes(commit.encode() + b"\n")
        os.replace(temporary, self.path / "refs/heads/main")
        (self.path / "info/refs").write_bytes(commit.encode() + b"\trefs/heads/main\n")
        return commit, True


# --- read side for the smart HTTP protocol (U8c) ----------------------------------------

_TYPES = {b"commit": 1, b"tree": 2, b"blob": 3}


def read_object(repo_path, oid: str) -> tuple[bytes, bytes]:
    """(kind, body) of one loose object; the id is checked against the content."""
    if not _HEX40.fullmatch(oid):
        raise MirrorError("invalid object id")
    raw = zlib.decompress((Path(repo_path) / "objects" / oid[:2] / oid[2:]).read_bytes())
    if hashlib.sha1(raw).hexdigest() != oid:
        raise MirrorError("corrupt object")
    header, body = raw.split(b"\0", 1)
    kind, size = header.split(b" ", 1)
    if kind not in _TYPES or int(size) != len(body):
        raise MirrorError("corrupt object")
    return kind, body


def snapshot_objects(repo_path, commit: str) -> list:
    """The commit, its tree and everything below – exactly what a depth-1 clone needs."""
    kind, body = read_object(repo_path, commit)
    if kind != b"commit":
        raise MirrorError("not a commit")
    result, stack, seen = [(commit, kind, body)], [body[5:45].decode()], {commit}
    while stack:
        oid = stack.pop()
        if oid in seen:
            continue
        seen.add(oid)
        kind, data = read_object(repo_path, oid)
        result.append((oid, kind, data))
        if kind == b"tree":
            position = 0
            while position < len(data):
                space = data.index(b" ", position)
                nul = data.index(b"\0", space)
                stack.append(data[nul + 1:nul + 21].hex())
                position = nul + 21
    return result


def pack(objects) -> bytes:
    """Version-2 pack without deltas."""
    import struct
    out = [b"PACK", struct.pack(">II", 2, len(objects))]
    for _oid, kind, body in objects:
        size = len(body)
        byte = (_TYPES[kind] << 4) | (size & 0x0F)
        size >>= 4
        header = bytearray()
        while size:
            header.append(byte | 0x80)
            byte = size & 0x7F
            size >>= 7
        header.append(byte)
        out.append(bytes(header) + zlib.compress(body))
    data = b"".join(out)
    return data + hashlib.sha1(data).digest()
