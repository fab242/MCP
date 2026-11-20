"""U3 executor: archive validation, atomic swap, rollback, bridge client, one-shot CLI.

Everything is synthetic and local: temp folders and a loopback HTTP server.
"""
import contextlib
import hashlib
import io
import json
import os
import stat
import tempfile
import threading
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from tools.ha_executor import __main__ as cli
from tools.ha_executor import core
from tools.ha_executor.client import BridgeClient, validate_base_url
from tools.ha_executor.core import ExecutorError, Pin

COMMIT = "6c54cbd1008615d7ffabbb20d5117c34f0bf46b2"
TOKEN = "t" * 64
FILES = {
    "manifest.json": json.dumps({"domain": "delivery", "version": "0.13.3"}).encode(),
    "__init__.py": b"NEW = 1\n",
    "providers/dhl/__init__.py": b"# dhl\n",
    "frontend/delivery-card.js": b"// card\n",
}


def make_zip(files=None, *, mutate=None):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_STORED) as archive:
        for name, data in (FILES if files is None else files).items():
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.external_attr = (stat.S_IFREG | 0o644) << 16
            if mutate:
                mutate(info)
            archive.writestr(info, data)
    return buffer.getvalue()


def pin_for(data, version="0.13.3"):
    return Pin("Delivery", version, COMMIT, "sha256:" + hashlib.sha256(data).hexdigest())


def candidate(pin, **changes):
    value = {"candidate_schema": 1, "project_id": "Delivery", "source_repository": "fab242/Delivery",
             "source_commit": pin.source_commit, "version": pin.version, "target": "ha_integration",
             "artifact": {"type": "release_asset", "asset_id": 7, "filename": "delivery-%s.zip" % pin.version,
                          "digest": pin.digest},
             "compatibility": {"min_ha_version": "2025.12.0"},
             "activation": {"restart_required": True, "reload_required": False},
             "rollback": {"supported": False, "requires_backup": True},
             "pending_checks": ["host_compatibility", "installation_approval"],
             "deployment_authorized": False}
    value.update(changes)
    return value


def put(path, text):
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


def get(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def code_of(test, func, *args, **kwargs):
    with test.assertRaises(ExecutorError) as caught:
        func(*args, **kwargs)
    return caught.exception.code


class ConfigDir:
    """A fake /config with an installed older integration."""

    def __init__(self, test, installed=True):
        self.temp = tempfile.TemporaryDirectory()
        test.addCleanup(self.temp.cleanup)
        self.root = os.path.realpath(self.temp.name)
        os.mkdir(os.path.join(self.root, "custom_components"))
        with open(os.path.join(self.root, ".HA_VERSION"), "w") as handle:
            handle.write("2026.11.1\n")
        self.live = os.path.join(self.root, "custom_components", "delivery")
        if installed:
            os.makedirs(os.path.join(self.live, "__pycache__"))
            os.makedirs(os.path.join(self.live, "old"))
            for name, data in (("manifest.json", b'{"domain":"delivery","version":"0.13.2"}'),
                               ("__init__.py", b"OLD = 1\n"), ("old/gone.py", b"x\n"),
                               ("__pycache__/x.cpython-312.pyc", b"\0")):
                with open(os.path.join(self.live, name), "wb") as handle:
                    handle.write(data)

    def tree(self):
        return core.read_tree(self.live)

    def everything(self):
        """Every path below the config root, to prove nothing else was touched."""
        found = set()
        for folder, dirs, names in os.walk(self.root):
            for name in dirs + names:
                found.add(os.path.relpath(os.path.join(folder, name), self.root))
        return found


class PinTests(unittest.TestCase):
    def test_rejects_unknown_project_and_malformed_fields(self):
        good = ("Delivery", "0.13.3", COMMIT, "sha256:" + "a" * 64)
        Pin(*good)
        for index, bad in ((0, "delivery"), (0, "Other"), (1, "0.13"), (1, "v0.13.3"),
                           (2, COMMIT[:39]), (2, COMMIT.upper()), (3, "a" * 64),
                           (3, "sha256:" + "A" * 64), (3, None)):
            fields = list(good)
            fields[index] = bad
            self.assertEqual(code_of(self, Pin, *fields), "invalid_pin")


class SpotifyFlexTargetTests(unittest.TestCase):
    def test_target_is_fixed_and_separate_from_delivery(self):
        target = core.TARGETS["spotify-flex"]
        self.assertEqual((target.repository, target.kind, target.domain, target.relative),
                         ("fab242/spotify-flex", "ha_integration", "spotify_flex",
                          "custom_components/spotify_flex"))
        self.assertNotEqual(target.relative, core.TARGETS["Delivery"].relative)
        Pin("spotify-flex", "1.0.2", COMMIT, "sha256:" + "a" * 64)
        for bad in ("spotify_flex", "Spotify-Flex", "spotify-flex-flow-card", "ha-spotify-flex-app"):
            self.assertEqual(code_of(self, Pin, bad, "1.0.2", COMMIT, "sha256:" + "a" * 64),
                             "invalid_pin")

    def test_archive_must_carry_the_spotify_flex_domain_and_pinned_version(self):
        def archive(domain, version):
            return make_zip({"manifest.json": json.dumps({"domain": domain, "version": version}).encode(),
                             "__init__.py": b"# x\n"})
        data = archive("spotify_flex", "1.0.2")
        pin = Pin("spotify-flex", "1.0.2", COMMIT, "sha256:" + hashlib.sha256(data).hexdigest())
        self.assertIn("manifest.json", core.verify_archive(data, pin))
        for domain, version in (("delivery", "1.0.2"), ("spotify_flex", "1.0.1")):
            bad = archive(domain, version)
            bad_pin = Pin("spotify-flex", "1.0.2", COMMIT, "sha256:" + hashlib.sha256(bad).hexdigest())
            self.assertEqual(code_of(self, core.verify_archive, bad, bad_pin), "archive_manifest_mismatch")

    def test_candidate_for_other_repository_is_refused(self):
        data = make_zip({"manifest.json": json.dumps({"domain": "spotify_flex", "version": "1.0.2"}).encode()})
        pin = Pin("spotify-flex", "1.0.2", COMMIT, "sha256:" + hashlib.sha256(data).hexdigest())
        good = candidate(pin)
        good.update(project_id="spotify-flex", source_repository="fab242/spotify-flex")
        self.assertEqual(core.check_candidate(good, pin, "2026.11.1")["restart_required"],
                         good["activation"]["restart_required"])
        evil = dict(good, source_repository="fab242/Delivery")
        self.assertEqual(code_of(self, core.check_candidate, evil, pin, "2026.11.1"),
                         "candidate_pin_mismatch")


class CandidateTests(unittest.TestCase):
    def setUp(self):
        self.pin = pin_for(make_zip())

    def test_accepts_matching_candidate(self):
        self.assertEqual(core.check_candidate(candidate(self.pin), self.pin, "2026.11.1"),
                         {"restart_required": True})

    def test_every_identity_field_is_bound_to_the_pin(self):
        for key, value in (("project_id", "Other"), ("source_repository", "evil/Delivery"),
                           ("source_commit", "0" * 40), ("version", "0.13.4"),
                           ("target", "ha_app")):
            self.assertEqual(code_of(self, core.check_candidate, candidate(self.pin, **{key: value}),
                                     self.pin, "2026.11.1"), "candidate_pin_mismatch")
        other = dict(candidate(self.pin)["artifact"], digest="sha256:" + "0" * 64)
        self.assertEqual(code_of(self, core.check_candidate, candidate(self.pin, artifact=other),
                                 self.pin, "2026.11.1"), "candidate_pin_mismatch")

    def test_refuses_claimed_permission_and_old_host(self):
        self.assertEqual(code_of(self, core.check_candidate,
                                 candidate(self.pin, deployment_authorized=True), self.pin, "2026.11.1"),
                         "candidate_invalid")
        self.assertEqual(code_of(self, core.check_candidate, candidate(self.pin), self.pin, "2025.11.9"),
                         "host_incompatible")
        self.assertEqual(code_of(self, core.check_candidate, candidate(self.pin), self.pin, "garbage"),
                         "host_version_invalid")
        core.check_candidate(candidate(self.pin), self.pin, "2025.12.0")
        core.check_candidate(candidate(self.pin), self.pin, "2026.1.0b2")


class ArchiveTests(unittest.TestCase):
    def test_accepts_clean_archive(self):
        data = make_zip()
        self.assertEqual(core.verify_archive(data, pin_for(data)), FILES)

    def test_digest_is_checked_before_anything_else(self):
        data = make_zip()
        wrong = Pin("Delivery", "0.13.3", COMMIT, "sha256:" + "0" * 64)
        self.assertEqual(code_of(self, core.verify_archive, data, wrong), "archive_digest_mismatch")
        self.assertEqual(code_of(self, core.verify_archive, b"not a zip", pin_for(b"not a zip")),
                         "archive_unreadable")

    def test_unsafe_names_are_refused(self):
        for name in ("../evil.py", "/abs.py", "a/../../b.py", "a\\b.py", ".hidden", "a//b.py",
                     "__pycache__/x.py", "x.pyc", "run.sh", "key.pem", "a/b/c/d/e/f/g.py",
                     "sp ace.py", "c:evil.py", "trailing/", "ünïcode.py"):
            data = make_zip(dict(FILES, **{name: b"x"}))
            self.assertEqual(code_of(self, core.verify_archive, data, pin_for(data)),
                             "archive_entry_unsafe", name)

    def test_symlinks_encryption_and_odd_compression_are_refused(self):
        def symlink(info):
            if info.filename == "__init__.py":
                info.external_attr = (stat.S_IFLNK | 0o777) << 16

        data = make_zip(mutate=symlink)
        self.assertEqual(code_of(self, core.verify_archive, data, pin_for(data)),
                         "archive_entry_unsafe")
        clean = bytearray(make_zip())
        entry = clean.index(b"PK\x01\x02")  # first central directory record
        clean[entry + 8] |= 0x1              # general purpose flag: encrypted
        data = bytes(clean)
        self.assertEqual(code_of(self, core.verify_archive, data, pin_for(data)),
                         "archive_entry_unsafe")
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_BZIP2) as archive:
            for name, content in FILES.items():
                archive.writestr(name, content)
        data = buffer.getvalue()
        self.assertEqual(code_of(self, core.verify_archive, data, pin_for(data)),
                         "archive_entry_unsafe")

    def test_duplicates_and_file_folder_collisions_are_refused(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive, self.assertWarns(UserWarning):
            archive.writestr("manifest.json", FILES["manifest.json"])
            archive.writestr("manifest.json", b"{}")
        data = buffer.getvalue()
        self.assertEqual(code_of(self, core.verify_archive, data, pin_for(data)),
                         "archive_entry_duplicate")
        for extra in ({"Manifest.JSON": b"{}"}, {"providers": b"x"}):
            data = make_zip(dict(FILES, **extra))
            self.assertEqual(code_of(self, core.verify_archive, data, pin_for(data)),
                             "archive_entry_duplicate")

    def test_limits(self):
        data = make_zip(dict(FILES, **{"big.py": b"x" * (core.MAX_FILE_BYTES + 1)}))
        self.assertEqual(code_of(self, core.verify_archive, data, pin_for(data)),
                         "archive_entry_too_large")
        many = dict(FILES, **{"f%d.py" % i: b"" for i in range(core.MAX_FILES)})
        data = make_zip(many)
        self.assertEqual(code_of(self, core.verify_archive, data, pin_for(data)),
                         "archive_entry_count")
        with mock.patch.object(core, "MAX_ARCHIVE_BYTES", 10):
            data = make_zip()
            self.assertEqual(code_of(self, core.verify_archive, data, pin_for(data)),
                             "archive_size_invalid")

    def test_manifest_must_match_domain_and_pinned_version(self):
        for manifest in (b"{", b"[]", json.dumps({"domain": "other", "version": "0.13.3"}).encode(),
                         json.dumps({"domain": "delivery", "version": "0.13.4"}).encode()):
            data = make_zip(dict(FILES, **{"manifest.json": manifest}))
            self.assertIn(code_of(self, core.verify_archive, data, pin_for(data)),
                          ("archive_manifest_invalid", "archive_manifest_mismatch"))
        without = {k: v for k, v in FILES.items() if k != "manifest.json"}
        data = make_zip(without)
        self.assertEqual(code_of(self, core.verify_archive, data, pin_for(data)),
                         "archive_manifest_invalid")


class InstallTests(unittest.TestCase):
    def setUp(self):
        self.data = make_zip()
        self.pin = pin_for(self.data)
        self.files = core.verify_archive(self.data, self.pin)

    def test_install_replaces_folder_and_keeps_backup(self):
        config = ConfigDir(self)
        before = config.tree()
        outside = os.path.join(config.root, "configuration.yaml")
        put(outside, "keep: me\n")
        result = core.install(config.root, self.pin, self.files, clock=lambda: 0)
        self.assertEqual(result, {"result": "INSTALLED", "backup": "delivery-19700101T000000Z"})
        self.assertEqual(config.tree(), FILES)
        backup = os.path.join(config.root, ".mcp-update", "backup", result["backup"])
        self.assertEqual(core.read_tree(backup), before)
        self.assertFalse(os.path.exists(os.path.join(config.live, "old")))
        self.assertEqual(get(outside), "keep: me\n")
        allowed = ("custom_components", ".mcp-update", ".HA_VERSION", "configuration.yaml")
        self.assertTrue(all(p.split(os.sep)[0] in allowed for p in config.everything()))
        for folder, _dirs, names in os.walk(config.live):
            for name in names:
                self.assertEqual(stat.S_IMODE(os.stat(os.path.join(folder, name)).st_mode), 0o644)

    def test_second_install_is_a_no_op(self):
        config = ConfigDir(self)
        core.install(config.root, self.pin, self.files, clock=lambda: 0)
        snapshot = config.everything()
        self.assertEqual(core.install(config.root, self.pin, self.files, clock=lambda: 99),
                         {"result": "ALREADY_INSTALLED", "backup": None})
        self.assertEqual(config.everything(), snapshot)

    def test_first_install_without_previous_folder(self):
        config = ConfigDir(self, installed=False)
        self.assertEqual(core.install(config.root, self.pin, self.files),
                         {"result": "INSTALLED", "backup": None})
        self.assertEqual(config.tree(), FILES)
        self.assertEqual(code_of(self, core.rollback, config.root, "Delivery"), "no_backup")

    def test_failed_swap_restores_previous_folder(self):
        config = ConfigDir(self)
        before = config.tree()
        real = os.rename
        calls = []

        def flaky(source, destination):
            calls.append(destination)
            if len(calls) == 2:
                raise OSError("simulated")
            return real(source, destination)

        with mock.patch.object(core.os, "rename", flaky):
            self.assertEqual(code_of(self, core.install, config.root, self.pin, self.files),
                             "swap_failed")
        self.assertEqual(config.tree(), before)
        self.assertEqual(len(calls), 3)

    def test_symlinked_paths_are_refused(self):
        config = ConfigDir(self)
        elsewhere = tempfile.mkdtemp(dir=config.root)
        os.rename(config.live, os.path.join(elsewhere, "real"))
        os.symlink(os.path.join(elsewhere, "real"), config.live)
        self.assertEqual(code_of(self, core.install, config.root, self.pin, self.files), "path_unsafe")
        os.unlink(config.live)
        core._remove_tree(os.path.join(config.root, ".mcp-update"))
        os.symlink(elsewhere, os.path.join(config.root, ".mcp-update"))
        self.assertEqual(code_of(self, core.install, config.root, self.pin, self.files), "path_unsafe")
        self.assertEqual(code_of(self, core.install, "relative", self.pin, self.files), "path_unsafe")

    def test_symlink_inside_installed_folder_is_refused(self):
        config = ConfigDir(self)
        os.symlink("/etc/passwd", os.path.join(config.live, "link.py"))
        self.assertEqual(code_of(self, core.install, config.root, self.pin, self.files),
                         "installed_tree_unsafe")

    def test_rollback_restores_and_is_single_use(self):
        config = ConfigDir(self)
        before = config.tree()
        core.install(config.root, self.pin, self.files, clock=lambda: 0)
        result = core.rollback(config.root, "Delivery", clock=lambda: 60)
        self.assertEqual(result, {"result": "ROLLED_BACK", "restored": "delivery-19700101T000000Z"})
        self.assertEqual(config.tree(), before)
        replaced = os.path.join(config.root, ".mcp-update", "backup", "delivery-replaced-19700101T000100Z")
        self.assertEqual(core.read_tree(replaced), FILES)
        self.assertEqual(code_of(self, core.rollback, config.root, "Delivery"), "no_backup")
        self.assertEqual(code_of(self, core.rollback, config.root, "Other"), "invalid_pin")

    def test_rollback_ignores_tampered_state(self):
        config = ConfigDir(self)
        core.install(config.root, self.pin, self.files, clock=lambda: 0)
        state = os.path.join(config.root, ".mcp-update", "state", "Delivery.json")
        for value in ({"backup": "../../custom_components"}, {"backup": "delivery-x"}, []):
            put(state, json.dumps(value))
            self.assertIn(code_of(self, core.rollback, config.root, "Delivery"),
                          ("no_backup", "state_invalid"))
        self.assertEqual(config.tree(), FILES)

    def victim(self, config):
        folder = os.path.join(config.root, "victim")
        os.mkdir(folder)
        put(os.path.join(folder, "precious.txt"), "keep")
        return folder

    def test_symlinked_staging_is_refused_and_its_target_untouched(self):
        config = ConfigDir(self)
        victim = self.victim(config)
        os.makedirs(os.path.join(config.root, ".mcp-update", "staging"))
        os.symlink(victim, os.path.join(config.root, ".mcp-update", "staging", "delivery"))
        before = config.tree()
        self.assertEqual(code_of(self, core.install, config.root, self.pin, self.files), "path_unsafe")
        self.assertEqual(get(os.path.join(victim, "precious.txt")), "keep")
        self.assertEqual(config.tree(), before)

    def test_hostile_backup_entries_neither_break_install_nor_get_followed(self):
        config = ConfigDir(self)
        victim = self.victim(config)
        root = os.path.join(config.root, ".mcp-update", "backup")
        os.makedirs(root)
        os.symlink(victim, os.path.join(root, "delivery-19600101T000000Z"))
        put(os.path.join(root, "delivery-19600102T000000Z"), "a stray file")
        os.symlink(victim, os.path.join(root, "delivery-0"))
        for day in (3, 4, 5, 6):
            os.mkdir(os.path.join(root, "delivery-1960010%dT000000Z" % day))
        result = core.install(config.root, self.pin, self.files, clock=lambda: 0)
        self.assertEqual(result["result"], "INSTALLED")
        self.assertEqual(config.tree(), FILES)
        self.assertEqual(get(os.path.join(victim, "precious.txt")), "keep")
        self.assertTrue(os.path.islink(os.path.join(root, "delivery-19600101T000000Z")))
        self.assertIn(result["backup"], os.listdir(root))

    def test_failing_first_rename_keeps_the_earlier_rollback_point(self):
        config = ConfigDir(self)
        original = config.tree()
        core.install(config.root, self.pin, self.files, clock=lambda: 0)
        newer = make_zip(dict(FILES, **{"__init__.py": b"NEWER = 1\n"}))
        with mock.patch.object(core.os, "rename", side_effect=OSError("simulated")):
            self.assertEqual(code_of(self, core.install, config.root, pin_for(newer),
                                     core.verify_archive(newer, pin_for(newer)), clock=lambda: 60),
                             "swap_failed")
        self.assertEqual(config.tree(), FILES)
        self.assertEqual(core.rollback(config.root, "Delivery", clock=lambda: 120)["restored"],
                         "delivery-19700101T000000Z")
        self.assertEqual(config.tree(), original)

    def test_interruption_between_the_renames_is_recoverable(self):
        config = ConfigDir(self)
        original = config.tree()
        real = os.rename
        calls = []

        class PowerLoss(BaseException):
            pass

        def dying(source, destination):
            calls.append(destination)
            if len(calls) == 2:
                raise PowerLoss()
            return real(source, destination)

        with mock.patch.object(core.os, "rename", dying), self.assertRaises(PowerLoss):
            core.install(config.root, self.pin, self.files, clock=lambda: 0)
        self.assertFalse(os.path.exists(config.live))
        self.assertEqual(code_of(self, core.install, config.root, self.pin, self.files),
                         "interrupted_install_run_rollback")
        self.assertEqual(core.rollback(config.root, "Delivery", clock=lambda: 60)["result"], "ROLLED_BACK")
        self.assertEqual(config.tree(), original)
        self.assertEqual(core.install(config.root, self.pin, self.files, clock=lambda: 120)["result"],
                         "INSTALLED")

    def test_rollbacks_do_not_eat_the_backup_retention(self):
        config = ConfigDir(self)
        tick = iter(range(0, 100000, 60))
        for step in range(8):
            files = dict(FILES, **{"__init__.py": b"V = %d\n" % step})
            data = make_zip(files)
            core.install(config.root, pin_for(data), core.verify_archive(data, pin_for(data)),
                         clock=lambda: next(tick))
            if step < 5:
                core.rollback(config.root, "Delivery", clock=lambda: next(tick))
        names = os.listdir(os.path.join(config.root, ".mcp-update", "backup"))
        plain = [n for n in names if "replaced" not in n]
        self.assertEqual(len(plain), core.KEEP_BACKUPS)
        self.assertEqual(len(names) - len(plain), core.KEEP_BACKUPS)

    def test_rollback_without_any_state_creates_nothing(self):
        config = ConfigDir(self)
        before = config.everything()
        self.assertEqual(code_of(self, core.rollback, config.root, "Delivery"), "no_backup")
        self.assertEqual(config.everything(), before)

    def test_old_backups_are_pruned(self):
        config = ConfigDir(self)
        for step in range(core.KEEP_BACKUPS + 2):
            files = dict(FILES, **{"__init__.py": b"V = %d\n" % step})
            data = make_zip(files)
            core.install(config.root, pin_for(data), core.verify_archive(data, pin_for(data)),
                         clock=lambda step=step: step * 60)
        names = os.listdir(os.path.join(config.root, ".mcp-update", "backup"))
        self.assertEqual(len(names), core.KEEP_BACKUPS)
        self.assertIn("delivery-19700101T000400Z", names)


class Bridge:
    """Loopback stand-in for the bridge forwarder."""

    def __init__(self, test, routes):
        outer = self
        self.seen = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_GET(self):
                outer.seen.append((self.path, self.headers.get("Authorization")))
                status, body, headers = routes(self.path)
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        test.addCleanup(self.server.server_close)
        test.addCleanup(self.server.shutdown)
        self.server.daemon_threads = True
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]


class ClientTests(unittest.TestCase):
    def test_base_url_rules(self):
        self.assertEqual(validate_base_url("http://192.168.0.83:8766/"), "http://192.168.0.83:8766")
        for bad in ("https://h:1", "http://h", "http://u:p@h:1", "http://h:1/x", "http://h:1?q=1",
                    "http://h:99999", "ftp://h:1", "", None):
            self.assertEqual(code_of(self, validate_base_url, bad), "bridge_url_invalid", bad)
        self.assertEqual(code_of(self, BridgeClient, "http://h:1", "short"), "bridge_token_invalid")

    def test_fetches_candidate_and_artifact_with_bearer(self):
        data = make_zip()
        pin = pin_for(data)

        def routes(path):
            if path.endswith("/candidate"):
                return 200, json.dumps({"candidate": candidate(pin)}).encode(), {}
            return 200, data, {}

        bridge = Bridge(self, routes)
        client = BridgeClient(bridge.url, TOKEN)
        self.assertEqual(client.candidate("Delivery"), candidate(pin))
        self.assertEqual(client.artifact("Delivery", "0.13.3"), data)
        self.assertEqual(bridge.seen, [("/v1/projects/Delivery/candidate", "Bearer " + TOKEN),
                                       ("/v1/projects/Delivery/releases/0.13.3/artifact", "Bearer " + TOKEN)])
        self.assertEqual(code_of(self, client.artifact, "Delivery", "../x"), "invalid_pin")
        self.assertEqual(code_of(self, client.candidate, "a/b"), "invalid_pin")

    def test_garbage_from_the_bridge_gets_a_fixed_reason(self):
        import socket
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(2)
        self.addCleanup(listener.close)

        def serve():
            for _ in range(2):
                try:
                    connection, _address = listener.accept()
                except OSError:
                    return
                connection.recv(4096)
                connection.sendall(b"NOT HTTP AT ALL\r\n\r\n")
                connection.close()

        threading.Thread(target=serve, daemon=True).start()
        client = BridgeClient("http://127.0.0.1:%d" % listener.getsockname()[1], TOKEN)
        self.assertEqual(code_of(self, client.candidate, "Delivery"), "bridge_unavailable")
        deep = Bridge(self, lambda path: (200, b"[" * 50000, {}))
        self.assertEqual(code_of(self, BridgeClient(deep.url, TOKEN).candidate, "Delivery"),
                         "bridge_unavailable")
        for bad in ("http://h:0", "http://bad host:1", "http://h_x:1"):
            self.assertEqual(code_of(self, validate_base_url, bad), "bridge_url_invalid", bad)

    def test_errors_redirects_and_oversize(self):
        responses = {"/v1/projects/Delivery/candidate": (403, b"{}", {})}
        bridge = Bridge(self, lambda path: responses.get(path, (302, b"", {"Location": "http://127.0.0.1:1/"})))
        client = BridgeClient(bridge.url, TOKEN)
        self.assertEqual(code_of(self, client.candidate, "Delivery"), "bridge_forbidden")
        self.assertEqual(code_of(self, client.artifact, "Delivery", "0.13.3"), "bridge_unavailable")
        self.assertEqual(len(bridge.seen), 2)  # the redirect target was never contacted
        big = Bridge(self, lambda path: (200, b"x" * 2048, {}))
        with mock.patch("tools.ha_executor.client.MAX_ARCHIVE_BYTES", 1024):
            self.assertEqual(code_of(self, BridgeClient(big.url, TOKEN).artifact, "Delivery", "0.13.3"),
                             "bridge_response_too_large")
        self.assertEqual(code_of(self, BridgeClient(big.url, TOKEN).candidate, "Delivery"),
                         "bridge_unavailable")
        with mock.patch.dict(os.environ, {"http_proxy": "http://127.0.0.1:9"}):
            self.assertEqual(BridgeClient(big.url, TOKEN).artifact("Delivery", "0.13.3"), b"x" * 2048)


class CliTests(unittest.TestCase):
    def setUp(self):
        self.data = make_zip()
        self.pin = pin_for(self.data)
        self.config = ConfigDir(self)

        def routes(path):
            if path.endswith("/candidate"):
                return 200, json.dumps({"candidate": candidate(self.pin)}).encode(), {}
            return 200, self.served, {}

        self.served = self.data
        self.bridge = Bridge(self, routes)

    def options(self, **changes):
        value = {"action": "install", "project": "Delivery", "version": "0.13.3",
                 "source_commit": COMMIT, "digest": self.pin.digest,
                 "bridge_url": self.bridge.url, "bridge_token": TOKEN}
        value.update(changes)
        return value

    def run_main(self, options):
        path = os.path.join(self.config.root, "options.json")
        put(path, json.dumps(options))
        output = io.StringIO()
        env = {"EXECUTOR_OPTIONS_FILE": path, "EXECUTOR_CONFIG_ROOT": self.config.root}
        with mock.patch.dict(os.environ, env), contextlib.redirect_stdout(output):
            code = cli.main()
        text = output.getvalue()
        self.assertNotIn(TOKEN, text)
        self.assertEqual(text.count("\n"), 1)
        return code, json.loads(text)

    def test_check_reports_difference_without_writing(self):
        before = self.config.tree()
        put(os.path.join(self.config.root, "options.json"), "{}")
        everything = self.config.everything()
        code, result = self.run_main(self.options(action="check"))
        self.assertEqual((code, result["result"]), (0, "DIFFERENT"))
        self.assertEqual(result["changed"], ["__init__.py", "manifest.json"])
        self.assertEqual(result["removed"], ["old/gone.py"])
        self.assertEqual(self.config.tree(), before)
        self.assertEqual(self.config.everything(), everything)
        self.assertNotIn(".mcp-update", everything)

    def test_install_then_check_then_rollback(self):
        before = self.config.tree()
        code, result = self.run_main(self.options())
        self.assertEqual((code, result["result"], result["restart_required"]), (0, "INSTALLED", True))
        self.assertEqual(self.config.tree(), FILES)
        code, result = self.run_main(self.options(action="check"))
        self.assertEqual(result["result"], "IDENTICAL")
        code, result = self.run_main(self.options())
        self.assertEqual((result["result"], result["restart_required"]), ("ALREADY_INSTALLED", False))
        code, result = self.run_main(self.options(action="rollback", version="", digest="",
                                                  source_commit="", bridge_url="", bridge_token=""))
        self.assertEqual((code, result["result"]), (0, "ROLLED_BACK"))
        self.assertEqual(self.config.tree(), before)

    def test_tampered_download_changes_nothing(self):
        before = self.config.everything()
        self.served = make_zip(dict(FILES, **{"__init__.py": b"EVIL = 1\n"}))
        code, result = self.run_main(self.options())
        self.assertEqual((code, result["result"], result["reason"]), (1, "FAILED", "archive_digest_mismatch"))
        self.assertEqual(self.config.everything() - {"options.json"}, before - {"options.json"})

    def test_pin_that_the_bridge_does_not_confirm_changes_nothing(self):
        before = self.config.tree()
        code, result = self.run_main(self.options(source_commit="0" * 40))
        self.assertEqual((code, result["reason"]), (1, "candidate_pin_mismatch"))
        code, result = self.run_main(self.options(project="Other", version="secret-in-wrong-field"))
        self.assertEqual((code, result["reason"]), (1, "invalid_pin"))
        self.assertEqual(set(result), {"executor_schema", "action", "result", "reason"})
        code, result = self.run_main(self.options(action="delete"))
        self.assertEqual((code, result["reason"]), (1, "options_invalid"))
        options = self.options()
        options["extra"] = "x"
        self.assertEqual(self.run_main(options)[1]["reason"], "options_invalid")
        self.assertEqual(self.config.tree(), before)

    def test_unexpected_errors_are_reported_without_details(self):
        with mock.patch.object(cli, "run", side_effect=RuntimeError("secret " + TOKEN)):
            code, result = self.run_main(self.options())
        self.assertEqual((code, result["reason"]), (1, "internal_error"))


class PackageTests(unittest.TestCase):
    ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    def read(self, *parts):
        with open(os.path.join(self.ROOT, *parts), encoding="utf-8") as handle:
            return handle.read()

    def test_dockerfile_is_pinned_and_installs_nothing(self):
        text = self.read("deploy", "ha-executor", "Dockerfile")
        lines = [l for l in text.splitlines() if l and not l.startswith("#")]
        self.assertRegex(lines[0], r"^FROM python:3\.12-slim-bookworm@sha256:[0-9a-f]{64}$")
        self.assertEqual(sum(l.startswith("FROM") for l in lines), 1)
        self.assertFalse(any(l.startswith(("RUN", "ADD")) for l in lines))
        self.assertEqual([l for l in lines if l.startswith("COPY")],
                         ["COPY tools/ha_executor /app/tools/ha_executor"])
        for word in ("pip", "curl", "wget", "apt"):
            self.assertNotIn(word, "\n".join(lines))

    def test_app_config_has_no_api_access_and_one_mount(self):
        text = self.read("deploy", "ha-executor", "config.yaml")
        for line in ("startup: once", "boot: manual", "host_network: false", "hassio_api: false",
                     "homeassistant_api: false", '  project: "list(Delivery|spotify-flex)"',
                     '  action: "list(auto|check|install|rollback)"', '  action: "auto"', '  bridge_token: "password"'):
            self.assertIn(line + "\n", text)
        self.assertEqual(text.count("- type:"), 1)
        self.assertIn("  - type: homeassistant_config\n    read_only: false\n    path: /config\n", text)
        for word in ("privileged", "ports:", "docker_api", "full_access", "ingress", "auth_api"):
            self.assertNotIn(word, text)
        self.assertEqual(set(core.TARGETS), {"Delivery", "spotify-flex"})

    def test_executor_imports_standard_library_only(self):
        import ast
        import sys
        folder = os.path.join(self.ROOT, "tools", "ha_executor")
        for name in os.listdir(folder):
            if not name.endswith(".py"):
                continue
            for node in ast.walk(ast.parse(self.read("tools", "ha_executor", name))):
                modules = ([a.name for a in node.names] if isinstance(node, ast.Import) else
                           [node.module] if isinstance(node, ast.ImportFrom) and node.level == 0 else [])
                for module in modules:
                    self.assertIn(module.split(".")[0], sys.stdlib_module_names, (name, module))
                if isinstance(node, ast.Attribute):
                    self.assertNotIn(node.attr, ("system", "popen", "extractall", "extract"), name)


if __name__ == "__main__":
    unittest.main()
