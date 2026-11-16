"""Offline acceptance tests with synthetic packages and no live transports."""
import contextlib
import io
import json
import os
from pathlib import Path
import socket
import stat
import tempfile
import unittest
from dataclasses import asdict, replace
from unittest.mock import patch
import zipfile

from tools.ha_app_executor.core import Executor, ExecutorError, Pin, Policy, digest, normalized_config_digest, verify_archive, strict_json
from tools.ha_app_executor.state import StateStore
from tools.ha_app_executor.simulator import SimulatedSupervisor
from tools.ha_app_executor.__main__ import main


def package(changes=None, extra=()):
    config = {"name": "Synthetic", "slug": "sdui_ha", "version": "1.0.14", "description": "test",
              "url": "https://example.invalid", "arch": ["aarch64"], "startup": "services", "boot": "auto",
              "init": False, "hassio_api": True, "homeassistant_api": True, "ports": {"8099/tcp": 8109},
              "options": {}, "schema": {}}
    build = {"build_from": {"aarch64": "ghcr.io/example/python@sha256:" + "a" * 64}}
    files = {"config.yaml": json.dumps(config).encode(), "build.yaml": json.dumps(build).encode(),
             "Dockerfile": b'FROM scratch\nCOPY app /app/app\nCOPY bootstrap.py /app/bootstrap.py\n',
             "bootstrap.py": b'# synthetic\n', "app/__init__.py": b'', "app/main.py": b'# synthetic\n'}
    policy = Policy("aarch64", normalized_config_digest(config), digest(files["build.yaml"]), digest(files["Dockerfile"]))
    for name, value in (changes or {}).items():
        if value is None:
            files.pop(name, None)
        else:
            files[name] = value
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        for name, value in list(files.items()) + list(extra):
            archive.writestr(name, value)
    data = stream.getvalue()
    pin = Pin("1.0.14", "b" * 40, digest(data))
    candidate = {"candidate_schema": 1, "project_id": "sdui-ha", "source_repository": "fab242/SDUI",
                 "target": "ha_app", "version": pin.version, "source_commit": pin.source_commit,
                 "deployment_authorized": False, "artifact": {"type": "release_asset", "digest": pin.digest},
                 "compatibility": {"min_ha_version": "2026.1.0"}}
    return candidate, data, pin, policy


class AppExecutorTests(unittest.TestCase):
    def setUp(self):
        self.network = patch.object(socket.socket, "connect", side_effect=AssertionError("network forbidden"))
        self.network.start()
        self.addCleanup(self.network.stop)
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name).resolve()
        self.candidate, self.archive, self.pin, self.policy = package()
        self.supervisor = SimulatedSupervisor()
        self.store = StateStore(self.root)
        self.executor = Executor(self.store, self.supervisor, self.policy)

    def install(self):
        return self.executor.install(self.candidate, self.archive, self.pin, approved=True)

    def test_check_and_status_are_read_only(self):
        self.assertEqual(self.executor.status()["result"], "IDLE")
        self.assertEqual(self.executor.check(self.candidate, self.archive, self.pin)["result"], "DIFFERENT")
        self.assertEqual(list(self.root.iterdir()), [])
        self.assertEqual(self.supervisor.calls, [])

    def test_install_replay_and_rollback(self):
        previous = self.supervisor.info()
        self.assertEqual(self.install()["result"], "INSTALLED")
        self.assertEqual(self.install()["result"], "ALREADY_INSTALLED")
        self.assertEqual(self.supervisor.calls, ["backup", "stage", "update", "verify"])
        operation = self.store.read()["operation_id"]
        with self.assertRaisesRegex(ExecutorError, "rollback_approval_required"):
            self.executor.rollback(operation)
        self.assertEqual(self.executor.rollback(operation, approved=True)["result"], "ROLLED_BACK")
        self.assertEqual(self.supervisor.info(), previous)
        self.assertEqual(self.supervisor.source_digest, previous["digest"])
        self.assertEqual(self.executor.rollback(operation, approved=True)["result"], "ALREADY_ROLLED_BACK")

    def test_approval_required(self):
        with self.assertRaisesRegex(ExecutorError, "approval_required"):
            self.executor.install(self.candidate, self.archive, self.pin)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_repeated_rollback_rejects_drift_without_replaying_restore(self):
        self.install()
        operation = self.store.read()["operation_id"]
        self.executor.rollback(operation, approved=True)
        previous = self.supervisor.info()
        journal = (self.root / "state.json").read_bytes()
        calls = list(self.supervisor.calls)
        for key, value in (("healthy", False), ("version", "9.9.9"),
                           ("digest", "sha256:" + "f" * 64)):
            with self.subTest(field=key):
                self.supervisor.current = dict(previous, **{key: value})
                with self.assertRaisesRegex(ExecutorError, "rolled_back_state_drift"):
                    self.executor.rollback(operation, approved=True)
                self.assertEqual(self.supervisor.calls, calls)
                self.assertEqual((self.root / "state.json").read_bytes(), journal)
        self.supervisor.current = previous
        self.assertEqual(self.executor.rollback(operation, approved=True)["result"], "ALREADY_ROLLED_BACK")

    def test_json_rejects_nonfinite_numbers_including_overflow(self):
        for number in (b'1e999', b'-1e999', b'NaN', b'Infinity', b'-Infinity'):
            for document in (number, b'{"nested":[' + number + b']}'):
                with self.subTest(document=document), self.assertRaisesRegex(ExecutorError, "document_invalid"):
                    strict_json(document)
        self.assertEqual(strict_json(b'{"values":[1.25,-2.5e2,1e308,0,1]}'),
                         {"values": [1.25, -250.0, 1e308, 0, 1]})

    def test_package_rejects_numeric_overflow_before_policy_comparison(self):
        with zipfile.ZipFile(io.BytesIO(self.archive)) as archive:
            config = json.loads(archive.read("config.yaml"))
        config["options"] = {"number": "OVERFLOW"}
        content = json.dumps(config).encode().replace(b'"OVERFLOW"', b'1e999')
        _, data, pin, policy = package({"config.yaml": content})
        with self.assertRaisesRegex(ExecutorError, "document_invalid"):
            verify_archive(data, pin, policy)

    def test_response_loss_after_each_effect_is_reconciled(self):
        for step in ("backup", "stage", "update", "verify"):
            with self.subTest(step=step), tempfile.TemporaryDirectory() as folder:
                supervisor = SimulatedSupervisor()
                supervisor.crash_after = step
                store = StateStore(Path(folder).resolve())
                engine = Executor(store, supervisor, self.policy)
                with self.assertRaises(TimeoutError):
                    engine.install(self.candidate, self.archive, self.pin, approved=True)
                engine = Executor(store, supervisor, self.policy)
                self.assertEqual(engine.install(self.candidate, self.archive, self.pin, approved=True)["result"], "INSTALLED")
                self.assertEqual(supervisor.calls, ["backup", "stage", "update", "verify"])

    def test_pending_update_replay_and_rollback_guard(self):
        self.supervisor.pending_step = "update"
        self.assertEqual(self.install()["result"], "PENDING")
        state = self.store.read()
        self.assertEqual(self.install()["result"], "PENDING")
        with self.assertRaisesRegex(ExecutorError, "operation_pending"):
            self.executor.rollback(state["operation_id"], approved=True)
        self.supervisor.complete(state["operation_id"] + ":update")
        self.assertEqual(self.install()["result"], "INSTALLED")
        self.assertEqual(self.supervisor.calls.count("update"), 1)

    def test_unknown_job_is_not_replayed(self):
        self.supervisor.pending_step = "update"
        self.install()
        key = self.store.read()["operation_id"] + ":update"
        self.supervisor.jobs[key]["outcome"] = "unknown"
        self.assertEqual(self.install()["result"], "PENDING")
        self.assertEqual(self.supervisor.calls.count("update"), 1)

    def test_backup_failure_stops_before_stage(self):
        self.supervisor.failing_step = "backup"
        self.assertEqual(self.install()["result"], "FAILED")
        self.assertEqual(self.supervisor.calls, ["backup"])

    def test_health_failure_retains_recovery(self):
        self.supervisor.unhealthy_update = True
        self.assertEqual(self.install()["result"], "FAILED")
        state = self.store.read()
        self.assertIsNotNone(state["backup_id"])
        self.assertEqual(self.executor.rollback(state["operation_id"], approved=True)["result"], "ROLLED_BACK")

    def test_source_identity_alone_is_not_installed(self):
        self.supervisor.source_digest = self.pin.digest
        self.assertEqual(self.executor.check(self.candidate, self.archive, self.pin)["result"], "DIFFERENT")

    def test_changed_pin_and_policy_are_rejected(self):
        self.supervisor.pending_step = "update"
        self.install()
        candidate = dict(self.candidate, source_commit="c" * 40)
        pin = replace(self.pin, source_commit="c" * 40)
        with self.assertRaisesRegex(ExecutorError, "operation_conflict"):
            self.executor.install(candidate, self.archive, pin, approved=True)

    def test_parallel_lock_is_rejected(self):
        with self.store.lock():
            with self.assertRaisesRegex(ExecutorError, "operation_busy"):
                with StateStore(self.root).lock():
                    pass

    def test_corrupt_and_symlink_state_are_rejected(self):
        (self.root / "state.json").write_text('{"schema": 1}')
        with self.assertRaises(ExecutorError):
            self.executor.status()
        (self.root / "state.json").unlink()
        (self.root / "state.json").symlink_to(self.root / "missing")
        with self.assertRaises(ExecutorError):
            self.executor.status()

    def test_rollback_response_loss(self):
        self.install()
        operation = self.store.read()["operation_id"]
        self.supervisor.crash_after = "restore"
        with self.assertRaises(TimeoutError):
            self.executor.rollback(operation, approved=True)
        self.assertEqual(self.executor.rollback(operation, approved=True)["result"], "ROLLED_BACK")
        self.assertEqual(self.supervisor.calls.count("restore"), 1)

    def test_invalid_candidate_fields(self):
        for key, value in (("project_id", "Delivery"), ("source_repository", "other/repo"),
                           ("target", "ha_integration"), ("deployment_authorized", True), ("candidate_schema", True)):
            with self.subTest(key=key), self.assertRaises(ExecutorError):
                self.executor.check(dict(self.candidate, **{key: value}), self.archive, self.pin)
        self.assertEqual(self.supervisor.calls, [])

    def test_digest_and_host_mismatch(self):
        with self.assertRaisesRegex(ExecutorError, "archive_digest_mismatch"):
            verify_archive(self.archive + b'x', self.pin, self.policy)
        self.supervisor.host_version = "2025.1.0"
        with self.assertRaisesRegex(ExecutorError, "host_incompatible"):
            self.install()

    def test_unsafe_archives(self):
        names = ("../escape.py", "/app/test.py", "app/../../test.py", "app/secret.key", "app/__pycache__/x.py", "app/a.py/x.py")
        for name in names:
            extra = [(name, b'x')]
            if name == "app/a.py/x.py":
                extra.append(("app/a.py", b'x'))
            with self.subTest(name=name):
                _, data, pin, policy = package(extra=extra)
                with self.assertRaises(ExecutorError):
                    verify_archive(data, pin, policy)
        info = zipfile.ZipInfo("app/link.py")
        info.create_system = 3
        info.external_attr = (stat.S_IFLNK | 0o777) << 16
        _, data, pin, policy = package(extra=[(info, b'/outside')])
        with self.assertRaisesRegex(ExecutorError, "archive_entry_unsafe"):
            verify_archive(data, pin, policy)

    def test_duplicate_and_missing_files(self):
        import warnings
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            _, data, pin, policy = package(extra=[("app/main.py", b'other')])
        with self.assertRaisesRegex(ExecutorError, "archive_entry_duplicate"):
            verify_archive(data, pin, policy)
        _, data, pin, policy = package({"bootstrap.py": None})
        with self.assertRaisesRegex(ExecutorError, "archive_incomplete"):
            verify_archive(data, pin, policy)

    def test_configuration_and_build_tampering(self):
        with zipfile.ZipFile(io.BytesIO(self.archive)) as archive:
            config = json.loads(archive.read("config.yaml"))
        for change in ({"privileged": ["SYS_ADMIN"]}, {"version": "9.9.9"}, {"options": {"unexpected": "value"}}):
            _, data, pin, policy = package({"config.yaml": json.dumps(dict(config, **change)).encode()})
            with self.subTest(change=change), self.assertRaises(ExecutorError):
                verify_archive(data, pin, policy)
        for content in (b'{}', b'{"build_from":{"aarch64":"ghcr.io/example/python:latest"}}'):
            _, data, pin, policy = package({"build.yaml": content})
            with self.assertRaises(ExecutorError):
                verify_archive(data, pin, policy)

    def test_duplicate_json_and_yaml_are_rejected(self):
        for content in (b'{"version":"1.0.14","version":"1.0.13"}', b'version: 1.0.14\n'):
            _, data, pin, policy = package({"config.yaml": content})
            with self.assertRaises(ExecutorError):
                verify_archive(data, pin, policy)

    def test_new_simulator_cannot_replay_old_journal(self):
        self.supervisor.pending_step = "update"
        self.install()
        other = SimulatedSupervisor()
        engine = Executor(self.store, other, self.policy)
        with self.assertRaisesRegex(ExecutorError, "simulation_backend_changed"):
            engine.install(self.candidate, self.archive, self.pin, approved=True)
        self.assertEqual(other.calls, [])

    def test_crash_at_every_journal_write(self):
        # Initial prepare, then intent and confirmation for each step, then terminal result.
        for crash_number in range(1, 11):
            with self.subTest(write=crash_number), tempfile.TemporaryDirectory() as folder:
                supervisor = SimulatedSupervisor()
                store = StateStore(Path(folder).resolve())
                engine = Executor(store, supervisor, self.policy)
                original_write = store.write
                calls = []
                def interrupted_write(value):
                    original_write(value)
                    calls.append(value["phase"])
                    if len(calls) == crash_number:
                        raise TimeoutError("simulated process interruption")
                with patch.object(store, "write", side_effect=interrupted_write):
                    with self.assertRaises(TimeoutError):
                        engine.install(self.candidate, self.archive, self.pin, approved=True)
                result = Executor(store, supervisor, self.policy).install(
                    self.candidate, self.archive, self.pin, approved=True)
                self.assertIn(result["result"], ("INSTALLED", "ALREADY_INSTALLED"))
                self.assertEqual(supervisor.calls, ["backup", "stage", "update", "verify"])

    def test_production_adapter_refused(self):
        with self.assertRaisesRegex(ExecutorError, "production_transport_unavailable"):
            Executor(self.store, object(), self.policy)

    def test_cli_normal_entrypoint_and_secret_redaction(self):
        archive_path = self.root / "package.zip"
        archive_path.write_bytes(self.archive)
        options = {"pin": asdict(self.pin), "policy": asdict(self.policy),
                   "candidate": self.candidate, "archive": str(archive_path)}
        input_path = self.root / "input.json"
        input_path.write_text(json.dumps(options))
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(main(["--simulate", str(input_path)]), 0)
        result = json.loads(output.getvalue())
        self.assertTrue(result["simulated"])
        self.assertFalse(result["deployment_authorized"])
        options["bridge_token"] = "SECRET_SENTINEL"
        input_path.write_text(json.dumps(options))
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(main(["--simulate", str(input_path)]), 1)
        self.assertNotIn("SECRET_SENTINEL", output.getvalue())


if __name__ == "__main__":
    unittest.main()
