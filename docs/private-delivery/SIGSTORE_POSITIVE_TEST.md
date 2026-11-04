# Real positive Sigstore verification – test-only

## Purpose

Prove that the exact `bridge.signatures.SigstoreVerifier.verify()` implementation
can **cryptographically accept** a genuine GitHub Actions signature, without
`unittest.mock` or fake return codes. This is not a production release-chain
or GitHub App integration test.

## Public reference input

See [fixture provenance](../../tests/fixtures/sigstore-positive/PROVENANCE.md).
Both binary wheel and Sigstore bundle are copied unchanged from a pinned
`sigstore-python` upstream commit. The public signing repo is
`trailofbits/rfc8785.py`, not `fab242/MCP`.

## Execute locally or with the existing pull_request CI

No new signing, tag, release, secret or GitHub App is required.
`sigstore==4.5.1` is already pinned by `requirements-bridge.lock`.

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-bridge.lock
.venv/bin/python -m unittest discover -s tests -p 'test_sigstore_positive.py' -v
.venv/bin/python -m unittest discover -s tests -p 'test_*.py' -v
```


The direct real CLI counterpart (with **offline** verification) is:

```sh
.venv/bin/python -m sigstore verify github --offline \
  --bundle tests/fixtures/sigstore-positive/bundle_v3_github.whl.sigstore \
  --cert-identity 'https://github.com/trailofbits/rfc8785.py/.github/workflows/release.yml@refs/tags/v0.1.2' \
  --repository trailofbits/rfc8785.py \
  --sha d8b4a6445f38c48b9137a8099706d9b8073146e4 \
  --ref refs/tags/v0.1.2 \
  --trigger release \
  tests/fixtures/sigstore-positive/bundle_v3_github.whl
```

## Acceptance

- Direct Sigstore verification **and** unmodified Bridge wrapper succeed (real exit code 0).
- Tampered artifact, wrong repo, workflow, SHA, ref/version and trigger **fail**.
- Empty/altered bundle **fail**.
- Pinned wheel SHA-256 matches the expected signed digest.
- Existing release-contract and bridge tests still pass.
- All verification cases run with `--offline`; no trust-root refresh is attempted.
  A locally trusted TUF root is still required; missing or obsolete roots must
  cause failure, **not** silent trust expansion.

## Critical limitation

This fixture signs a third-party Python wheel rather than a release-contract-v1
JSON manifest. Passing it demonstrates real crypto, verified GitHub signer claims,
and the Bridge wrapper. It does **not** prove that `ReleaseService` can discover
and deliver a signed private manifest or that the user's private signing workflow
exists. Those later end-to-end tests require a **separate explicit authorization**,
including any affected signing repository, tag, GitHub Release and GitHub App.

No production trust allowlist may include `trailofbits/rfc8785.py` as a private
release signer on the basis of these tests.
