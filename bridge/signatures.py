"""Real Sigstore CLI verification; no bypass or test trust in runtime."""
from __future__ import annotations
import subprocess
import sys
import tempfile
from pathlib import Path


class SignatureError(RuntimeError):
    pass


class SigstoreVerifier:
    def __init__(self, *, timeout=40):
        self.timeout = timeout

    def verify(self, manifest_bytes: bytes, bundle_bytes: bytes, *, policy, version: str, source_commit: str) -> None:
        if not manifest_bytes or not bundle_bytes or len(bundle_bytes) > 256 * 1024:
            raise SignatureError("Missing or oversized signed material")
        tag = "v" + version
        identity = f"https://github.com/{policy.repository}/{policy.workflow}@refs/tags/{tag}"
        with tempfile.TemporaryDirectory(prefix="bridge-sig-") as directory:
            path = Path(directory) / "manifest.json"
            bundle = Path(directory) / "bundle.sigstore.json"
            path.write_bytes(manifest_bytes)
            bundle.write_bytes(bundle_bytes)
            args = [sys.executable, "-m", "sigstore", "verify", "github",
                    "--offline", "--bundle", str(bundle),
                    "--cert-identity", identity,
                    "--repository", policy.repository,
                    "--sha", source_commit,
                    "--ref", "refs/tags/" + tag,
                    "--trigger", policy.event,
                    str(path)]
            try:
                proc = subprocess.run(args, stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    timeout=self.timeout, check=False)
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise SignatureError("Sigstore verification unavailable") from exc
            if proc.returncode != 0:
                raise SignatureError("Sigstore verification failed")
