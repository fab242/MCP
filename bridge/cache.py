"""Bounded on-disk content-addressed cache with atomic writes."""
import hashlib
import os
import stat
import tempfile
import threading
from pathlib import Path


class CacheError(RuntimeError):
    pass


class VerifiedCache:
    def __init__(self, root, maximum_bytes=256 * 1024 * 1024):
        self.root = Path(root)
        self.maximum_bytes = maximum_bytes
        self._lock = threading.Lock()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not stat.S_ISDIR(self.root.lstat().st_mode):
            raise CacheError("Cache is not a directory")
        os.chmod(self.root, 0o700)

    @staticmethod
    def name(digest: str):
        import re
        if not re.fullmatch(r"sha256:[a-f0-9]{64}", digest):
            raise CacheError("Invalid content digest")
        return digest.split(":", 1)[1]

    def get(self, digest: str):
        path = self.root / self.name(digest)
        try:
            fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise CacheError("Cache not readable") from exc
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_size > 64 * 1024 * 1024:
                raise CacheError("Unsafe cache entry")
            with os.fdopen(fd, "rb", closefd=False) as stream:
                data = stream.read(64 * 1024 * 1024 + 1)
            if hashlib.sha256(data).hexdigest() != self.name(digest):
                raise CacheError("Cache digest mismatch")
            return data
        finally:
            os.close(fd)

    def store(self, digest: str, data: bytes):
        name = self.name(digest)
        if len(data) > 64 * 1024 * 1024 or hashlib.sha256(data).hexdigest() != name:
            raise CacheError("Artifact digest mismatch")
        with self._lock:
            path = self.root / name
            if path.exists():
                existing = self.get(digest)
                if existing != data:
                    raise CacheError("Existing cache entry conflict")
                return
            usage = sum(p.stat().st_size for p in self.root.iterdir()
                        if p.is_file() and not p.is_symlink())
            if usage + len(data) > self.maximum_bytes:
                raise CacheError("Cache quota exceeded; refuse unverified eviction")
            fd, temporary = tempfile.mkstemp(dir=self.root, prefix=".pending-")
            try:
                with os.fdopen(fd, "wb") as stream:
                    os.fchmod(stream.fileno(), 0o600)
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, path)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
