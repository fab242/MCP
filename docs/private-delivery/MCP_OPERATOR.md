# mcp-operator – Git als Steuerkanal auf Unraid (U8a, Baustein D)

Ersetzt die Unraid-Terminalblöcke für die `mcp-*`-Dienste. Läuft als eigener Container
`mcp-operator` aus **demselben Image wie die Bridge** (`mcp-release-bridge`, enthält auch den
Weiterleiter): `docker run --user 0 … python -m tools.mcp_operator`. So genügt eine
Veröffentlichung für Bridge, Weiterleiter und Betriebsdienst.

## Was er tut (alle 5 Minuten)
1. Kopf-Commit von `fab242/MCP` `main` über die GitHub-App lesen (`contents: read`, nur dieses
   Repository); bei Änderung die benötigten Dateien aus dem Tarball holen (Weiterleitung nur zu
   `codeload.github.com`, dorthin ohne Zugangsdaten; nur reguläre Dateien unter festen Pfaden).
2. Privates HA-App-Repository bauen (`tools/ha_apps_store.py`) und als Git-Repository nur lesend im
   LAN bereitstellen: `http://<unraid>:8767/ha-apps.git` (kein git-Programm, nur Standardbibliothek;
   Git-„dumb HTTP“, mit echtem `git clone`/`git pull` getestet).
3. `ops/unraid/state.json` mit neuer `apply_id` genau einmal übernehmen (Merge = Freigabe):
   - `clients_add`/`clients_remove`: Bridge-Clients additiv per Fingerabdruck (SHA-256 des Tokens);
     nicht genannte Einträge bleiben, Sicherung unter `/data/backups/`.
   - `containers`: nur `mcp-release-bridge`, `mcp-update-planner`, `mcp-bridge-forwarder`, nur Images
     `ghcr.io/fab242/…@sha256:…`. Neu erstellt wird mit der bisherigen Konfiguration, nur das Image
     ändert sich; Container im Netz-Namensraum der Bridge werden gegen die neue Bridge neu erstellt.
   - `restart`: ausdrückliche Neustarts; nach Client-Änderung startet die Bridge samt Abhängigen neu.
   - Fehler → alles aus diesem Lauf zurück (Client-Datei, Container), Grund im Status. Eine
     gescheiterte `apply_id` wird nicht wiederholt.
4. `/status` (JSON, keine Geheimnisse): letzter MCP-Commit, Spiegel-Commit, letzte Übernahme.

## Grenzen und Risiken
- Braucht den Docker-Socket (mächtig). Begrenzung: feste Container-Allowlist im Code, nur
  `ghcr.io/fab242`-Images mit Digest, keine Shell, keine anderen Container.
- Schreibrecht auf `fab242/MCP` wird damit zum Steuerkanal. Ausführer installieren trotzdem nur
  signierte Releases; Container nur mit gepinnten eigenen Images.
- Läuft als root im Container (`--user 0`; Docker-Socket, Besitzer/Rechte von `clients.json` bleiben erhalten). Die Bridge selbst läuft weiter als 10001.
- Kein Selbst-Update: Das Image von `mcp-operator` selbst ist nicht in der Allowlist.

## Einmalige Einrichtung (eigene Freigabe, Unraid-Terminal)
Bridge-Image mit Baustein A veröffentlichen, dann in **einem** Block: Bridge auf neues Image,
`[jobs]` in die Bridge-Policy, Weiterleiter aus dem Bridge-Image, `mcp-operator` starten mit
Mounts: Docker-Socket, GitHub-App-Schlüssel (nur lesen), `clients.json` (lesen/schreiben),
`/data`, optional Docker-Login-Datei (nur lesen) für private ghcr-Images. Der vollständige Block
wird zur Live-Freigabe bereitgestellt.
