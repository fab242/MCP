# MCP – Projektkontext

## Ziel
MCP-basierter Zugriff auf Home Assistant und Unraid. Welche MCP-Server, Ressourcen, Tools und Berechtigungen tatsächlich verfügbar sind, muss vor konkreten Arbeiten im jeweiligen verbundenen System überprüft werden.

## Ausgangslage
Das private Repository wurde am 04.11.2026 neu erstellt. Auf dem ursprünglichen `main` lag ausschließlich eine kurze `README.md` mit dem genannten Ziel. Diese Dokumentationsgrundlage wird zunächst auf einem separaten PR-Branch vorgeschlagen.

## Umfang
- Dokumentation von vorgesehenen und real verfügbaren MCP-Verbindungen.
- Sicherheits- und Berechtigungsgrenzen sowie Lese-/Schreibaktionen unterscheiden.
- Spätere Implementierungen, Tests und Integrationskonfigurationen nur nach gesondertem Auftrag und branchbasiertem PR.

## Nicht automatisch enthalten
Keine installierten MCP-Server, keine zugesicherte Verbindung zu Home Assistant oder Unraid, keine Remote-Befehle, Deployments, Update-Installation oder Aktivierung durch GitHub. Technische Architektur und konkrete Schnittstellen sind noch zu bestimmen.

## Erweiterung: Private Release Contract v1

Definition und Offline-Validierung von Paketmetadaten für HA- und Unraid-Kanäle. Der Vertrag ist keine eingerichtete Softwareverteilung. GitHub App, Release Bridge, HA UpdateEntity, Unraid GHCR-Authentifizierung, Releases und Installationen gehören ausdrücklich nicht zu diesem PR.

## Phase 2 – nur in einem PR vorgeschlagene Bridge

Eine rein lesende lokale Python-Bridge kann private GitHub-Release-Metadaten authentifizieren, Signaturen prüfen und verifizierte Release-Assets bereitstellen. Unraid-OCI-Images werden nur als Metadaten behandelt; keine Container-Aktivierung, kein GHCR-Login und keine HA-Installation. Rollout, GitHub-App-Einrichtung und signerbezogene positive Integrationstests sind gesonderte Schritte.
