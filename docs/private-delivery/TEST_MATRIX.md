# Private Release Contract v1 – Testmatrix

## Offline-PR-Abnahme

| Prüfung | Erwartung |
|---|---|
| Gültige Beispiele für HA-Karte, HA-App und Unraid OCI | Akzeptiert |
| Ungültiger Zieltyp oder inkompatible Ziel-/Artefakt-Kombination | Abgelehnt |
| Fehlender/falscher Digest, ungültiger Git-Commit | Abgelehnt |
| Pfad-Traversal und OCI-Image mit relativen Segmenten | Abgelehnt |
| Fehlende Signatur-Referenz oder unbekannte Schema-Version | Abgelehnt |
| Doppelte JSON-Keys, fehlerhaftes JSON, zusätzliche Felder | Abgelehnt |
| CLI-Exitcodes gültig / ungültig | 0 / ungleich 0 |
| Netzwerk-Sperrtest | Validator bleibt vollständig offline |
| CI-Workflow | Nur pull_request und contents: read; keine Secrets oder Deployments |

## Spätere Pilot-Abnahmen (separate Freigaben erforderlich)

1. Unraid: Registry-Pull mit eingeschränktem Token, GUI-Update-Anzeige, Digest-Pinning, persistente Daten und geprüfter Rollback.
2. HA-App: lokale App-Quelle, App-Store-Refresh, Versionserkennung, Backup, Update und App-Start.
3. HA-Integration/Karte: kein HACS-Verwaltungskonflikt, echte Signaturprüfung, sichere Entpackung, korrekter Restart/Reload, Rollback.
4. Störungen: abgelaufenes Token, ungültige Signatur, fehlerhafter Digest, Offline-Verbindung, Paketabbruch und alte Cache-Daten.

**Offline-Tests beweisen keine Signaturgültigkeit, keine live geprüfte Plattformkompatibilität und keinen vorhandenen Aktualisieren-Button.**

## Phase 2 – Offline-Testgruppen

- GitHub-App-Tokens: Rechte-Scope, Ablauf, Fehler, erneute Verwendung.
- Release-Auswahl: stabile Tags, abgelehnte Tag-/SHA-Mismatches, ungültige Assets und unzulässige Repositories.
- Manifeste: weiterhin bestehendes Schema v1, signaturbezogene Pflichtfelder, unveränderte signierte Bytes.
- Sigstore: exakte CLI-Identität, SHA/Tag/Trigger, Fehler und Timeout; echter falscher Signed-Subject-Bundle wird abgelehnt.
- SHA-256-Cache: gültige Bytes, Beschädigung, Quota, Traversal und atomare Speicherung.
- API: Client-/Projekt-ACL, gesperrte Schreibmethoden, minimierte Gesundheitsantwort und keine Zugangsdaten.
- PR-CI: ausschließlich Tests, keine Release-/Deployment-Secrets, keine Installation.

**Offener externer Integrationstest:** Ein positiv kryptografisch verifiziertes Manifest aus einem noch gesondert zu autorisierenden GitHub-Actions-Release-Workflow ist im PR nicht verfügbar. Dies darf nicht mit gemocktem Signatur-Erfolg verwechselt werden.

## PR #4 – Unveränderter echter GitHub-Actions-Signaturnachweis

- Positive Prüfung des öffentlich signierten Wheel-Artefakts per realer `sigstore verify github --offline`-CLI.
- Positive Prüfung derselben Bytes und desselben Bundles durch `bridge.signatures.SigstoreVerifier.verify()`, ohne gemockten Erfolgsstatus.
- Unveränderte Herkunft und SHA-256 der Testdateien nachweisen.
- Ablehnung: manipulierte Bytes, falsches Repository, falscher Workflow, falscher Git-Commit, falscher Tag und falsches Auslöseereignis, fehlendes und beschädigtes Bundle.
- Bestehende Regressionstests der Phasen 1 und 2 weiterhin erfolgreich.
- Keine eigene Signierung, kein Release/Tag, keine GitHub-App-Einrichtung und keine produktiven Eingriffe.

**Abnahme:** GitHub Actions muss den echten positiven Test tatsächlich mit Exit-Code 0 abschließen. Das externe Testartefakt ist kein privates Release-Manifest; dessen vollständige End-to-End-Abnahme bleibt getrennt.

## PR #5 – manual private signing pilot (code-only tests)

- New offline tests verify v1 manifest generation from an approved synthetic draft, exact uploaded numeric asset ID/size/digest, Git tag and source commit.
- Fail closed for published draft, prerelease flag, duplicate JSON keys, missing GitHub server digest, wrong asset name/state, unexpected assets, truncated IDs or changed package bytes.
- Workflow static tests enforce only `workflow_dispatch`, fixed tag/repository, explicit public-transparency-log input and read-only GitHub permissions plus OIDC; no release-write, automatic signing or host deployment.
- The former 70 real/public-positive and regression tests must remain successful.
- Positive cryptographic verification of the **private fab242/MCP signer** remains a later live test requiring independent sign/asset/release approvals. Do not call mock-based tests a successful private cryptographic signature.

## PR #7 – OIDC/supply-chain hardening, acceptance matrix

- PR-only CI resolves the **two** fully hash-locked Python 3.12 Linux
  x86_64 wheel sets, verifies every on-disk wheel filename and SHA-256
  with a dependency-free checker, then installs all test packages from
  disk only and runs the full existing suite.
- Missing, extra, renamed, symlinked, modified, wrong-version, wrong
  package, source distribution, unpinned or un-hashed files must fail
  closed; a wrong Python ABI or runner platform must fail closed.
- Static tests verify only `workflow_dispatch`, single OIDC-capable
  signer job, first-stage approval and digest validation, no network
  `pip install` in OIDC, a real second external authorization check,
  byte-for-byte manifest comparison, independently OIDC-free verification,
  pinned external actions and no GitHub Release write permission.
- PR CI must preserve all **127 pre-existing tests**, including the
  genuine public Sigstore cryptographic positive/negative tests.
  Add wheelhouse and workflow security tests, compileall checks and
  real pinned-hash downloads; no mock-based private signer success claim.
- **No manual signing or key activation test** is authorized.
  `TRUSTED_APPROVER_ED25519_PUBLIC_KEY_SHA256` must still be `None`.
