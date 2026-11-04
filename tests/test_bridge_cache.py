import hashlib
import tempfile
import unittest
from pathlib import Path
from bridge.cache import VerifiedCache, CacheError


class TestCache(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.cache=VerifiedCache(self.tmp.name,maximum_bytes=100)
        self.data=b"abc"
        self.digest="sha256:"+hashlib.sha256(self.data).hexdigest()

    def test_cache_miss_and_hit(self):
        self.assertIsNone(self.cache.get(self.digest))
        self.cache.store(self.digest,self.data)
        self.assertEqual(self.data,self.cache.get(self.digest))

    def test_corrupted_data_rejected(self):
        self.cache.store(self.digest,self.data)
        (Path(self.tmp.name)/self.digest[7:]).write_bytes(b"altered")
        with self.assertRaises(CacheError):self.cache.get(self.digest)

    def test_bad_digest_rejected(self):
        with self.assertRaises(CacheError):self.cache.store("sha256:"+"f"*64,self.data)

    def test_quota_exhaustion_fails_closed(self):
        self.cache.maximum_bytes=2
        with self.assertRaises(CacheError):self.cache.store(self.digest,self.data)

    def test_path_traversal_rejected(self):
        with self.assertRaises(CacheError):self.cache.get("../../etc/passwd")
