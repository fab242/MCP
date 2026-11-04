# MCP

Zugriff über MCP auf Home Assistant, Unraid und künftig ausdrücklich dokumentierte weitere Systeme.

Dieses **private Fach-Repository** verwaltet die MCP-bezogene Projektdokumentation und ggf. nach gesonderter Freigabe später implementierte Konfigurationen oder Code. **Es ist noch keine funktionsfähige MCP-Verbindung oder Serverinstallation aus diesem Repository nachgewiesen.** Das vorhandene Initial-README beschreibt lediglich das Projektziel.

## Projektdateien
- [Projektziel und Grenzen](PROJECT.md)
- [Aktueller Projektstand](STATUS.md)
- [Entscheidungen](DECISIONS.md)
- [Offene nächste Schritte](NEXT_STEPS.md)
- [ChatGPT-/Agentenregeln](AGENTS.md) und [Claude-Hinweise](CLAUDE.md)

## Zusammenarbeit mit ChatGPT und Claude
Die zentrale Zuordnung und die einheitliche Projekt-Startanweisung werden in `fab242/ai-project-sync/projects/MCP/` gepflegt. Maßgeblich sind die dortigen `PROJECT_BOOTSTRAP.txt`, `AI_PROJECT_RULES.md` und `shared/COMMON_AI_RULES.md`, jeweils vom aktuellen, autorisiert abgerufenen Zentral-`main`.

Vor Code- oder Konfigurationsänderungen realen Stand und Schnittstellen lesen. Nur auf einem eigenen Branch mit PR arbeiten; Merge separat freigeben. Home Assistant, Unraid und andere produktive Dienste nie allein aufgrund von GitHub-Dateien ändern. Werkzeuge zur Installation, zum Update oder zur Verwaltung nur mit erforderlicher separater Live-Freigabe verwenden.

**Keine Zugangsdaten, Schlüssel, Tokens, vollständigen Logs mit sensiblen Informationen oder private Netzwerkdetails einchecken.** GitHub ist keine Installations- oder automatische Synchronisierungsplattform.

## Privater Release-Vertrag v1 (nur Offline-Prüfung)

Ein erster, nicht deployender Vertragsentwurf für versionierte private Pakete ist in [Architektur](docs/private-delivery/ARCHITECTURE.md), [Installationskanälen](docs/private-delivery/INSTALL_CHANNELS.md), [Sicherheitsgrenzen](docs/private-delivery/SECURITY.md) und [Testmatrix](docs/private-delivery/TEST_MATRIX.md) beschrieben.

Das [JSON-Schema](schemas/release-manifest-v1.schema.json), die [Beispielmanifeste](tests/fixtures/valid/) und der [Offline-Validator](tools/validate_release_manifest.py) testen ausschließlich Metadaten. Sie authentifizieren sich nicht bei GitHub und verifizieren keine digitalen Signaturen. **Ein gültiges Schema ist keine Installationsfreigabe.**

Tests: python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt && .venv/bin/python -m unittest discover -s tests -p 'test_*.py' -v

## Private Release Bridge v1 – Pull-Request-Prototyp

Die [lesende Bridge-API](docs/private-delivery/BRIDGE_API.md) und das [Runbook](docs/private-delivery/BRIDGE_RUNBOOK.md) beschreiben einen lokalen, standardmäßig deaktivierten Prototyp. Keine GitHub-App, kein Secret, kein Host-Dienst und kein HA-/Unraid-Installer wird installiert.

Der Bridge-Code prüft GitHub-Releases gegen den Release-Vertrag, Git-Tag-/SHA-Bindung und `sigstore verify github --offline`; heruntergeladene Binärpakete müssen den signierten Digest erfüllen. Die Sigstore-Test-Fixur stammt aus einem anderen signierten Artefakt und muss daher zwingend abgewiesen werden. Ein positiver End-to-End-Test mit einem neu genehmigten signierten GitHub-Release steht aus.

Entwicklungstests: `python3 -m venv .venv && .venv/bin/python -m pip install -r requirements-bridge.lock && .venv/bin/python -m unittest discover -s tests -p 'test_*.py' -v`.

## Realer Sigstore-Positivtest – PR #4

Der [echte Signaturtest](docs/private-delivery/SIGSTORE_POSITIVE_TEST.md) überprüft den vorhandenen Bridge-Verifizierer mit einem unveränderten, extern signierten GitHub-Actions-Testartefakt. Er ist ein **rein kryptografischer Offline-Test**: Er verleiht der fremden Signiereridentität keine Freigabe für private MCP-Releases und veröffentlicht oder installiert nichts. Herkunft: [Test-Provenance](tests/fixtures/sigstore-positive/PROVENANCE.md).

## Code-only private Sigstore signing pilot (PR #5)

The [manually gated signing pilot](docs/private-delivery/PRIVATE_SIGSTORE_PILOT.md) supplies an offline Release Contract v1 draft-manifest generator, real signature verification command and guard tests. It **does not sign, create tags, upload to or publish GitHub Releases**, and it is not an HA/Unraid installer. A separate authorization is mandatory before any actual GitHub Actions OIDC signing event or public Sigstore transparency log entry.
