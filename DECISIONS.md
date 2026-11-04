# MCP – Entscheidungen

## 04.11.2026 – GitHub-Projektgrundlage
**Vorgeschlagene Entscheidung:** MCP wird als eigenes privates Fachprojekt mit zentraler ChatGPT-/Claude-Registrierung und Dokumentation im Ziel-Repository geführt.

**Begründung:** Klare Trennung zwischen gemeinsamem KI-Regelregister und fachlicher MCP-Integration. Versionsverwaltung und PRs bedeuten kein Deployment.

**Status:** Dokumentation im PR vorgeschlagen; wird erst nach getrennter Mergefreigabe wirksam.

## Technische Entscheidungen – offen
- Auswahl und Herkunft konkreter MCP-Server für Home Assistant und Unraid.
- Benötigte Lese- und Schreibfähigkeiten sowie minimale Berechtigungen.
- Authentifizierung, Geheimnisverwaltung, Transport, Installation, Tests und Updates.
- Umgang mit produktiven Aktionen und Wiederherstellung.

Keine Architekturentscheidung ohne überprüfbare technische Grundlage behaupten.

## 04.11.2026 – Private Release Contract v1 (PR-Vorschlag)

- Versionierter Metadatenvertrag mit schema_version 1 und festen Zieltypen.
- HA-Pakete als authentifizierte Release-Assets; Unraid-Container als private OCI-Images mit Digest-Pinning.
- Der Validator bestätigt nur formale Schema-Gültigkeit, nicht kryptografische Authentizität, Produktkompatibilität oder Installationsfreigabe.
- Keine automatischen Releases, Deployments oder produktive Zugriffe durch CI.

**Status:** Vorgeschlagen und gesondert zur PR-Prüfung; weitere technische Entscheidungen und jeder Merge bleiben offen.

## 04.11.2026 – Private Release Bridge v1 (PR-Vorschlag)

- GitHub App mit ausgewählten Repositories und `Contents: read`; kurzlebige Installationstokens werden nie an Clients weitergegeben.
- Authentifizierte, an Projekt-ACLs gebundene GET-API; Dienst bindet ohne weitere Host-Freigabe ausschließlich an 127.0.0.1.
- Signaturprüfung der **originalen Manifest-Bytes** über Sigstore und streng an GitHub-Workflow, SHA, Repository und Tag gebundene Identität. Fehlender gültiger Nachweis blockiert die Veröffentlichung im API-Katalog.
- Nur Release-Assets werden nach tatsächlicher SHA-256-Prüfung ausgeliefert; private GHCR-Images bleiben Verantwortung von Unraid und bedürfen separater Digest-/Signaturprüfung.
- Keine Geheimnisse im Repo; keine Schreib- oder Deployment-Endpunkte.

**Status:** Code und Offline-Tests als PR-Vorschlag. Positiver Nachweis mit einem wirklich genehmigten signierten Release ist vor produktiver Nutzung verpflichtend.

## 04.11.2026 – Echter Sigstore-Positivtest ohne Signierung (PR #4)

- Verwende ausschließlich ein vorhandenes, öffentlich signiertes GitHub-Actions-Testpaar aus fest gepinntem `sigstore/sigstore-python`-Commit.
- Prüfe echte Kryptografie sowohl direkt via CLI als auch über den **unveränderten** `SigstoreVerifier`. Eine erfolgreiche Mock-Antwort ist kein kryptografischer Nachweis.
- Kopiere Original-Dateibytes und notiere Herkunft, Apache-2.0-Quelle, Git-Blob-IDs, erwarteten Paket-Digest und konkrete Signiererclaims.
- Erlaube die Drittidentität **nur im Testszenario**, nicht in produktiver Repository- oder Client-Allowlist.
- Trenne kryptografischen Positivtest strikt vom späteren eigenen Release-Manifest-, GitHub-App- und Installations-End-to-End-Test.

**Status:** Umsetzung und Offline-Tests per PR #4 vorgeschlagen; vor Merge weitere gesonderte Freigabe.
