# Provenance – public test-only Sigstore fixture

These two unmodified files are copied solely to test **real cryptographic verification**
through the private MCP bridge. They confer no trust on any private release.

- Upstream project: https://github.com/sigstore/sigstore-python
- Pinned upstream Git commit: `a593c043d94f8fa30f4988c8db13d72652038fda`
- Original artifact path: `test/assets/bundle_v3_github.whl` (9,172 bytes)
- Original artifact Git blob: `00225acb8a344bb16015f9c172c21f3faa557f19`
- Original bundle path: `test/assets/bundle_v3_github.whl.sigstore` (10,040 bytes)
- Original bundle Git blob: `4ac2ecef5ce13381596e607f73a81fff79a5b4bf`
- Expected artifact SHA-256: `c4e92e9ecc828bef2aa7dba1de8ac983511f7532a0df11c770d39099a25cf201`
- Original source fixture license: Apache-2.0 (`sigstore-python/LICENSE`);
  included here as unmodified upstream test material with origin preserved.
- Certificate OIDC issuer: `https://token.actions.githubusercontent.com`
- Signing identity: `https://github.com/trailofbits/rfc8785.py/.github/workflows/release.yml@refs/tags/v0.1.2`
- Trigger: `release`
- Source repository: `trailofbits/rfc8785.py`
- Signed source commit: `d8b4a6445f38c48b9137a8099706d9b8073146e4`
- Live Git tag check: `refs/tags/v0.1.2` resolves to the same commit.

The copied Git blobs were checked byte-for-byte against the pinned upstream Git
blob SHA values at the moment they were imported. SHA-256 and real Sigstore verification
are then independently asserted in `tests/test_sigstore_positive.py`.

**Do not install this wheel.** It is not an MCP component, not a trusted signer for
private projects, and not a source of production release authorization.
