"""Private HA app repository for the executors (U8a, building block C)."""
import shutil
import tempfile
import unittest
from pathlib import Path

from tools import ha_apps_store as store

ROOT = Path(__file__).resolve().parents[1]
REPO_URL = "http://192.0.2.10:8767/ha-apps.git"


class StoreTests(unittest.TestCase):
    def test_tree_layout_and_build_contexts(self):
        files = store.tree(ROOT, REPO_URL)
        self.assertIn('url: "%s"' % REPO_URL, files["repository.yaml"].decode())
        for folder, (package, packages) in store.APPS.items():
            self.assertEqual(files[folder + "/Dockerfile"], (ROOT / package / "Dockerfile").read_bytes())
            self.assertEqual(files[folder + "/config.yaml"], (ROOT / package / "config.yaml").read_bytes())
            for source in packages:
                for path in (ROOT / source).glob("*.py"):
                    self.assertEqual(files["%s/%s/%s" % (folder, source, path.name)], path.read_bytes())
        self.assertFalse(any("__pycache__" in name or name.endswith(".pyc") for name in files))
        self.assertIn("mcp_app_executor/tools/ha_executor/jobs.py", files)
        self.assertNotIn("mcp_update_executor/tools/ha_app_executor/app.py", files)

    def test_deterministic_and_written_exactly(self):
        first, second = store.tree(ROOT, REPO_URL), store.tree(ROOT, REPO_URL)
        self.assertEqual(store.digest(first), store.digest(second))
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory) / "tree"
            (out / "stale").mkdir(parents=True)
            store.write(first, out)
            written = {p.relative_to(out).as_posix(): p.read_bytes() for p in out.rglob("*") if p.is_file()}
            self.assertEqual(first, written)

    def test_bridge_url_default_is_injected_only_when_valid(self):
        files = store.tree(ROOT, REPO_URL, "http://192.0.2.10:8766")
        for folder in store.APPS:
            text = files[folder + "/config.yaml"].decode()
            self.assertEqual(1, text.count('  bridge_url: "http://192.0.2.10:8766"\n'))
            self.assertIn('  bridge_url: "str"\n', text)
        for bad in ("https://x:1", "http://x", "http://x:1/path", 'http://x:1"\nprivileged: true'):
            with self.assertRaises(store.StoreError, msg=bad):
                store.tree(ROOT, REPO_URL, bad)
        for bad in ("ftp://x/y", "http://x:1/a b", 'http://x/y"\nname: z'):
            with self.assertRaises(store.StoreError, msg=bad):
                store.tree(ROOT, bad)

    def test_copy_set_mismatch_and_symlinks_are_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory)
            for folder, (package, packages) in store.APPS.items():
                shutil.copytree(ROOT / package, source / package, dirs_exist_ok=True)
                for name in packages:
                    shutil.copytree(ROOT / name, source / name, dirs_exist_ok=True,
                                    ignore=shutil.ignore_patterns("__pycache__"))
            store.tree(source, REPO_URL)
            docker = source / "deploy/ha-executor/Dockerfile"
            docker.write_text(docker.read_text() + "COPY tools /app/tools\n")
            with self.assertRaises(store.StoreError):
                store.tree(source, REPO_URL)
            shutil.copy(ROOT / "deploy/ha-executor/Dockerfile", docker)
            (source / "tools/ha_executor/evil.py").symlink_to("/etc/hostname")
            with self.assertRaises(store.StoreError):
                store.tree(source, REPO_URL)

    def test_cli(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(0, store.main(["--source", str(ROOT), "--out", directory + "/o", "--repo-url", REPO_URL]))
            self.assertTrue((Path(directory) / "o/repository.yaml").is_file())
            self.assertEqual(2, store.main(["--source", directory, "--out", directory + "/p", "--repo-url", REPO_URL]))


if __name__ == "__main__":
    unittest.main()
