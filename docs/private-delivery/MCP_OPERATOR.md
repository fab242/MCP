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
   LAN bereitstellen: `http://<unraid>:8767/ha-apps.git` (kein git-Programm, nur Standardbibliothek).
   Seit U8c spricht der Server das **smarte** Protokoll (`git-upload-pack`, nur Lesen), weil der
   HA-Supervisor mit `--depth=1` klont; getestet mit genau dessen Befehlszeile plus `fetch --depth=1`
   und `reset --hard`. Kein `git-receive-pack`.
3. `ops/unraid/state.json` mit neuer `apply_id` genau einmal übernehmen (Merge = Freigabe):
   - `clients_add`/`clients_remove`: Bridge-Clients additiv per Fingerabdruck (SHA-256 des Tokens);
     nicht genannte Einträge bleiben, Sicherung unter `/data/backups/`.
   - `containers`: nur `mcp-release-bridge`, `mcp-update-planner`, `mcp-bridge-forwarder`, nur Images
     `ghcr.io/fab242/…@sha256:…`. Neu erstellt wird mit der bisherigen Konfiguration, nur das Image
     ändert sich; Container im Netz-Namensraum der Bridge werden gegen die neue Bridge neu erstellt.
   - `projects_add` (optional, U8e): neues Projekt `{project, repository, workflow, event, max_asset_bytes}`
     wird an die Bridge-Policy angehängt (Datei aus `BRIDGE_POLICY_FILE` der Bridge, im selben geschützten
     Ordner wie `clients.json`) und in `FORWARDER_PROJECTS` des Weiterleiters ergänzt (Weiterleiter wird mit
     sonst gleicher Konfiguration neu erstellt). Nur hinzufügen: ein vorhandenes Projekt mit anderen Werten
     wird abgelehnt, nie überschrieben. Die neue Policy wird vorher mit dem Lader der Bridge geprüft,
     Sicherung unter `/data/backups/policy-<apply_id>.toml`. Planer-Einträge bleiben unberührt.
   - `restart`: ausdrückliche Neustarts; nach Client- oder Policy-Änderung startet die Bridge samt Abhängigen neu.
   - Fehler → alles aus diesem Lauf zurück (Client-Datei, Container), Grund im Status. Eine
     gescheiterte `apply_id` wird nicht wiederholt.
4. `/status` (JSON, keine Geheimnisse): letzter MCP-Commit, Spiegel-Commit, letzte Übernahme.

## Grenzen und Risiken
- Braucht den Docker-Socket (mächtig). Begrenzung: feste Container-Allowlist im Code, nur
  `ghcr.io/fab242`-Images mit Digest, keine Shell, keine anderen Container.
- Schreibrecht auf `fab242/MCP` wird damit zum Steuerkanal. Ausführer installieren trotzdem nur
  signierte Releases; Container nur mit gepinnten eigenen Images.
- Läuft als root im Container (`--user 0`; Docker-Socket, Besitzer/Rechte von `clients.json` bleiben erhalten). Die Bridge selbst läuft weiter als 10001.
- **Selbst-Update (U8c):** Nennt `ops/unraid/state.json` unter `containers` ein neues Image für
  `mcp-operator` (nur `ghcr.io/fab242/mcp-release-bridge@sha256:…`), startet der Betriebsdienst nach allen
  anderen Schritten den Einmal-Helfer `mcp-operator-update` aus dem neuen Image
  (`python -m tools.mcp_operator replace-self --image …`, nur Docker-Socket, kein Netz). Der Helfer
  wartet, bis die Übernahme verbucht ist, erstellt `mcp-operator` mit gleicher Konfiguration und neuem
  Image neu, behält den alten als `mcp-operator-prev` und rollt bei Fehlern zurück.

## Einmalige Einrichtung: `bootstrap` (U8b)
Ein einziger Einmal-Container aus dem **neuen** Bridge-Image übernimmt die Umstellung
(`tools/mcp_operator/bootstrap.py`):

1. Vorprüfung ohne Änderung: Bridge, Weiterleiter, Planer laufen; `mcp-operator` existiert nicht;
   neues Image liegt lokal vor; Dateipfade der Bridge werden aus ihren eigenen Mounts abgeleitet und
   müssen direkt im Geheimnis-Ordner liegen.
2. `[jobs]` an die Bridge-Policy anhängen (Sicherung `*.bak-u8b-<zeit>`, Besitzer/Rechte bleiben).
3. Bridge mit neuem Image neu erstellen (sonst 1:1), Weiterleiter aus dem Bridge-Image (ohne
   Quell-Bind, `python -m tools.bridge_forwarder`, gleiche Härtung und Env), Planer gegen die neue Bridge.
4. Prüfung: Weiterleiter beantwortet `GET /v1/projects/Delivery/job` ohne Token mit 401 (der alte
   kannte die Route nicht → 404).
5. `mcp-operator` anlegen und starten (root, nur `CHOWN`/`DAC_OVERRIDE`/`FOWNER`, read-only Root-FS,
   tmpfs `/tmp`, no-new-privileges, pids 64, 256 MiB, Port nur auf der LAN-Adresse der Bridge `:8767`,
   Mounts: Docker-Socket, Geheimnis-Ordner als `/secure`, `/data`, optional Docker-Login ro);
   warten, bis `/ha-apps.git/info/refs` antwortet.
6. Jeder Fehler → alter Stand zurück (Container unter alten Namen, alte Policy). Bei Erfolg bleiben die
   alten Container gestoppt als `*-prev` (Rückweg) und es wird eine JSON-Zeile ohne Geheimnisse ausgegeben.

Aufruf (Unraid-Terminal, nach `docker pull` des neuen Images; Werte stehen in der Live-Anleitung):

```
docker run --rm --network bridge \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v /mnt/disk1/secure/mcp-release-bridge:/mnt/disk1/secure/mcp-release-bridge \
  -v /mnt/user/appdata/mcp-operator:/mnt/user/appdata/mcp-operator \
  -v /root/.docker:/root/.docker:ro \
  --user 0 ghcr.io/fab242/mcp-release-bridge@sha256:<neu> \
  python -m tools.mcp_operator bootstrap --image ghcr.io/fab242/mcp-release-bridge@sha256:<neu>
```
