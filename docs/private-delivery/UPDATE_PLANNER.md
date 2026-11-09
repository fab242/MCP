# Update-Planer (U2b-2) – nur lesend, kein Installationsrecht

**Nicht installiert, kein Image, kein Deployment.** Dieser Stand ist reiner Code mit Offline-Tests.

Der Planer ist ein MCP-Server (`python -m tools.update_planner.server`, Port 3000, Pfad `/mcp`) mit genau drei Werkzeugen. Er beantwortet pro Projekt: Gibt es ein signiertes Release, passt es zum Owner-Pin, und wie steht es zum Live-Stand? Jede Antwort enthält `deployment_authorized: false`, `evidence_authenticated: false` und `live_checks_complete: false`.

## Werkzeuge

| Werkzeug | Eingabe | Ausgabe |
|---|---|---|
| `update_projects` | keine | feste Projektliste (kein Netzwerkzugriff) |
| `update_check` | `project`; optional `ha_observation` (nur HA-Ziele) | Status, Release, Pin, P2-Review, Drift, Gründe |
| `update_overview` | keine | Kurzstatus aller Projekte |

## Status

`UNKNOWN_PROJECT`, `INVALID_INPUT`, `UNAVAILABLE`, `NO_SIGNED_RELEASE`, `SIGNED_RELEASE_AVAILABLE` (ohne Pin), danach das Ergebnis von P2: `REJECTED`, `PENDING`, `READY_FOR_LIVE_REVIEW`. Das Letzte ist keine Freigabe.

## Datenquellen

- **Bridge** (intern, Bearer des Planers): `GET /releases` für die Entdeckung, `GET /candidate` für den Kandidaten zum Owner-Pin. Der Pin liegt in der Bridge-Config, nicht im Planer. Der Planer verlangt, dass der Kandidat identisch unter den gelisteten Releases vorkommt (`bridge_inconsistent` sonst).
- **Read-only Unraid-MCP** (intern, vorhandener Bearer): `unraid_list_containers`. Drift: `MATCH`, `DIFFERS`, `TAG_ONLY`, `IMAGE_MISMATCH`, `NOT_FOUND`, `UNAVAILABLE`. Ein Digest-Vergleich geht nur bei Containern, die per `@sha256:` gestartet wurden. Ohne Registry-Zugang bleibt P2 bei Unraid immer `PENDING` (`registry_digest_unchecked`).
- **HA-Beobachtung** kommt vom Aufrufer (KI) und gilt als **nicht authentifiziert**: `installed_version`, `host_version`, `manager`, `existing_manager`, `backup_verified`, `rollback_verified`.

## Konfiguration (Umgebungsvariablen)

`PLANNER_PROJECTS_FILE` (Beispiel: `config/update-planner-projects.example.toml`), `PLANNER_BRIDGE_URL` (`http://host:port`), `PLANNER_BRIDGE_TOKEN`, `PLANNER_UNRAID_MCP_URL` (`http://host:3000/mcp`), `PLANNER_UNRAID_MCP_TOKEN` (mindestens 32 Bytes), `PLANNER_MCP_TOKEN` (eingehend, mindestens 32 Bytes).

## Grenzen

Kein HA-Token, kein Docker-Socket, keine GitHub-Schreibrechte, keine Proxys, keine Redirects, begrenzte Antwortgrößen, feste Pfade, ausschließlich Lese-Anfragen. Das Gateway (U2c), die Container-Images (U2b-3, U2b-4) und die GitHub App (U2d) sind getrennte, noch offene Schritte.
