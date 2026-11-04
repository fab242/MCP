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
