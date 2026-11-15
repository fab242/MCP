# Unraid-Ausführer (U4a) – Einmal-Container für Unraid

**Nur Code und Offline-Tests. Nichts ist installiert oder gestartet; ein Merge installiert nichts.**
Live-Vorbereitung (U4b) und Pilotlauf (U4c) brauchen je eine eigene Unraid-Live-Freigabe.

## Zweck

Der Ausführer bringt genau einen vom Eigentümer gepinnten, signaturgeprüften Container-Release auf
Unraid und kann ihn zurücknehmen. Pilot: `flex-lyrics-aligner` → Container `flex-lyrics-aligner`,
Image `ghcr.io/fab242/flex-lyrics-aligner@sha256:…`.

```
Eigentümer (Unraid-Terminal: docker run --rm … Pin als Argumente)
   │
   ├─GET──▶ Bridge (Kandidat des signierten Releases, Sigstore bereits dort geprüft)
   │
   └─ Docker-Socket ─▶ pull per Digest → neuer Container (Name …-mcpnew, Konfiguration 1:1 vom alten)
                       → alter Container stoppen, Daten sichern, umbenennen (…-prev), neuer startet
                       → bis 300 s auf „healthy“ warten, sonst automatisch zurück
```

## Bestandteile

| Pfad | Inhalt |
|---|---|
| `tools/unraid_executor/core.py` | Pin, Kandidatenprüfung, Konfigurationsklon, Sicherung, Tausch, Rollback |
| `tools/unraid_executor/dockerapi.py` | Docker-Engine-API über den Unix-Socket: nur feste Aufrufe, Allowlists |
| `tools/unraid_executor/bridge.py` | Bridge-Client: ein fester GET-Pfad, kein Proxy, keine Redirects |
| `tools/unraid_executor/__main__.py` | Einmal-Lauf: Argumente lesen, handeln, eine JSON-Zeile ausgeben |
| `deploy/unraid-executor/Dockerfile` | gepinntes Basis-Image, kopiert nur `tools/unraid_executor` |

Alles nur Python-Standardbibliothek; das Dockerfile installiert nichts.

## Freigabe und Sicherheit

- **Freigabe = Pin des Eigentümers.** Projekt, Version, Commit und Image-Digest werden beim Start im
  eigenen Terminal getippt. Kein Port, keine Steuerung aus dem Chat, kein Dauerdienst.
- **Doppelter Pin.** Der Kandidat der Bridge (signaturgeprüft, mit Operator-Pin) muss in Projekt,
  Repository, Commit, Version, Zieltyp, Image und Digest dem Pin entsprechen und `deployment_authorized:
  false` tragen; die Mindestversion von Unraid wird gegen `/etc/unraid-version` geprüft.
- **Feste Ziele.** Die Projektliste steht im Code (`core.TARGETS`): je Projekt genau ein
  Containername und ein GHCR-Repository. Die Docker-Schicht kennt keine freie Anfrage: Containernamen
  müssen aus der festen Menge stammen (`<name>`, `-prev`, `-mcpnew`, `-replaced`), gezogen werden nur
  `repo@sha256:…` dieses Repositories, Löschen nie mit `force` und nie mit Volumes.
- **Konfiguration 1:1.** Der neue Container wird unter dem Namen `…-mcpnew` aus der Konfiguration des
  alten angelegt (Umgebung, Ports, Bind-Mounts, Neustartrichtlinie, Labels, …); nur das Image ändert
  sich. Was nur aus dem alten Image stammt, übernimmt das neue Image. Vor dem Stoppen wird verglichen
  (Host-Konfiguration, Mounts, Umgebung, Labels, Healthcheck); Abweichung → Abbruch ohne Ausfallzeit.
  Nicht unterstützt (Abbruch): anderer Netzwerkmodus als `bridge`, anonyme Volumes.
- **Alter Container bleibt.** Er wird gestoppt, in `…-prev` umbenannt und aufbewahrt. Jeder Fehler nach
  dem Stoppen (Sicherung, Umbenennen, Start, Gesundheitsprüfung) stellt ihn automatisch wieder her;
  zurückbenannt wird nur, was in diesem Lauf tatsächlich umbenannt wurde. Eine ältere `…-prev` (vorletzte
  Version) wird noch **vor** der Ausfallzeit entfernt; scheitert das, bricht der Lauf ohne Ausfall ab.
- **Vorbedingungen:** alter Container läuft und ist – falls er einen Healthcheck hat – `healthy`. Ohne
  Healthcheck gilt „läuft über ein Prüfintervall“ als gesund. Nach einem Stopp-Fehler wird der Zustand
  immer per `inspect` geprüft und der alte Container bei Bedarf wieder gestartet; die `pending`-Markierung
  fällt nur weg, wenn er nachweislich wieder läuft (sonst `install_failed_restart_failed`).
- **Netz:** nur das Standardnetz `bridge` ohne feste IP, MAC oder Aliasse; sonst Abbruch (`network_unsupported`).
- **Umgebung:** Variablen aus der Unraid-Vorlage (`<Config Type="Variable">`) werden immer übernommen,
  auch wenn ihr Wert dem Image-Standard entspricht; andere Image-Standards liefert das neue Image.
- **Sicherung.** Bei gestopptem alten Container: `/data` als tar (Symlinks als Links, Sonderdateien
  verboten, höchstens 1 GiB / 200 000 Einträge) mit SHA-256, danach gelesen und geprüft; dazu eine Kopie
  der Unraid-Vorlage. Ablage unter `/state/backup/<Projekt>/`, es bleiben die letzten drei.
- **Vorlage.** Nach erfolgreichem Start wird nur der Wert von `<Repository>` in der einen
  eingebundenen Vorlagendatei auf den Digest gesetzt (sonst springt ein Apply in der Oberfläche auf
  `:latest` zurück). Direkt vorher wird neu gelesen: hat der Eigentümer die Vorlage inzwischen geändert,
  bleibt sie unangetastet (`CHANGED_EXTERNALLY`); nach dem Schreiben wird zurückgelesen. Fehler hier
  machen den gelungenen Tausch nicht rückgängig (`template: FAILED`). Ein `rollback` stellt nur die
  Vorlage wieder her, die zum zurückgeholten Container gehört.
- **Image-Bezug:** Liegt `repo@sha256:…` schon lokal vor, wird nicht erneut gezogen. Für ein privates
  Paket zieht der Eigentümer vorher selbst (`docker pull repo@sha256:…`); der Ausführer hat keine
  Registry-Zugangsdaten.
- **Sperre.** Ein Sperrdatei-Lock verhindert parallele Läufe; ein abgebrochener Lauf (auch Strg+C oder
  SIGTERM) hinterlässt eine `pending`-Markierung, `install` verweigert dann
  (`interrupted_install_run_rollback`) – danach `rollback` ausführen.
- **Dateirechte:** Zustands- und Sicherungsordner 0700, Sicherungsdateien 0600.
- **Ausgabe:** genau eine JSON-Zeile mit festen Codes; Umgebungswerte (z. B. `ALIGNER_TOKEN`), Pfade und
  das Bridge-Token werden nie ausgegeben.
- **Grenze:** Der Docker-Socket ist root-äquivalent. Deshalb nur Einmal-Start durch den Eigentümer,
  kein Netzwerkzugang außer zur Bridge und zum Docker-Socket, keine Argumente außer dem Pin.

## Aktionen

| Aktion | Wirkung |
|---|---|
| `check` | Kandidat prüfen, laufenden Container mit dem Pin vergleichen (`IDENTICAL`/`DIFFERENT`); schreibt nichts |
| `install` | siehe oben; identischer Stand → `ALREADY_INSTALLED` |
| `rollback` | `…-prev` zurück, neuen Container entfernen, Vorlage wiederherstellen (nur wenn unverändert) |

Ergebnisse von `rollback`: `ROLLED_BACK`; `rollback_failed_unchanged` (Umbenennen gescheitert, alter Stand
läuft wieder); `rollback_unhealthy` (zurückgeholter Container wird nicht gesund – ein weiterer `rollback`
holt den neueren Container zurück: `ROLLBACK_UNDONE`; ein beiseitegelegter `…-replaced` wird dabei nie gelöscht, bei drei Containern bricht er mit `rollback_state_conflict` ab und der Eigentümer entscheidet). Scheitert das Schreiben der Vorlage und lässt sie sich nicht zurückschreiben, meldet `install` `template: FAILED_UNRESTORED`; ein späterer `rollback` stellt dann die Sicherung zwingend wieder her.

Abweichung vom Plan (U4a-Entwurf): **Daten werden nicht automatisch zurückgespielt.** Die Sicherung
ist verifiziert abgelegt; eine Wiederherstellung ist ein bewusster manueller Schritt (Container
stoppen, Prüfsumme mit `sha256sum -c` prüfen, dann `tar -C <Ziel> --strip-components=1 -xf …`, weil das
Archiv den Wurzelordner `data/` enthält). Das Löschen von Datenordnern
gehört nicht in dieses Werkzeug.

## Start (Vorschau für U4b/U4c, Pfade/Token erst dort festgelegt)

```
docker run --rm \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v /mnt/user/appdata/flex-lyrics-aligner:/target/data:ro \
  -v /mnt/user/appdata/mcp-unraid-executor:/state \
  -v /boot/config/plugins/dockerMan/templates-user/my-flex-lyrics-aligner.xml:/target/template.xml \
  -v /etc/unraid-version:/target/unraid-version:ro \
  -v <Token-Datei>:/run/secrets/bridge_token:ro \
  -e EXECUTOR_BRIDGE_URL=http://<Bridge-Adresse>:<Port> \
  <Executor-Image> install --project flex-lyrics-aligner --version X.Y.Z \
  --source-commit <40 Hex> --digest sha256:<64 Hex>
```

Erreichbarkeit der Bridge, Token-Eintrag in `clients.json`, Image-Bau und Pfade klärt U4b.

## Offene Risiken

- Die Neuanlage könnte eine Einstellung übersehen, die der Vergleich nicht kennt: abgemildert durch den
  Vergleich vor dem Stoppen, die Beibehaltung des alten Containers und den Auto-Rollback.
- Datenformat-Änderungen zwischen Versionen: Sicherung vorhanden, Rückspielen manuell.
- Schreibzugriff auf `/boot/config` (eine Vorlagendatei, mit Sicherung).
- Unraid-Oberfläche zeigt kurz einen zusätzlichen gestoppten Eintrag `…-prev`.
- Erste echte Läufe (U4c) sind der Test gegen die reale Docker-API; Offline-Tests nutzen Attrappen
  (insbesondere die Normalisierung der Host-Konfiguration durch die echte Engine). Ein Wegwerf-Container
  wurde nicht gebraucht: `install` vergleicht den Klon vor der Ausfallzeit und bricht sonst ohne Eingriff
  ab (siehe Befunde unten, genau das ist am 13.11.2026 passiert).
- Das Bridge-Token geht per HTTP: nur Loopback (`--network container:mcp-release-bridge`) oder LAN
  nach bewusster Entscheidung in U4b.
- Gleichzeitiges Starten des alten Containers über die Oberfläche während der Sicherung wird erkannt
  (erneute Prüfung nach der Sicherung → Abbruch, alter Container läuft).

## Befunde aus den ersten Live-Läufen (U4c, 13.11.2026)

Beide Abbrüche geschahen **vor** der Ausfallzeit; der laufende Container, die Vorlage und der
Zustandsordner blieben unverändert.

1. **`docker_unavailable` beim Anlegen des Klons.** Das erste Anlegen eines Containers aus einem frisch
   geladenen, großen Image (3,8 GB) dauerte länger als das Standardlimit von 60 s pro Docker-Aufruf; der
   Container entstand trotzdem und blieb als `…-mcpnew` (Status `Created`) zurück, weil das Anlegen
   außerhalb des Aufräum-Blocks lag. Korrektur: eigenes Limit fürs Anlegen (`create_timeout`, 600 s) und
   das Anlegen liegt im Aufräum-Block; scheitert das Aufräumen selbst, bleibt der ursprüngliche Fehlercode
   erhalten. Ein beim nächsten Lauf noch vorhandener `…-mcpnew` wurde auch vorher schon vor dem Anlegen
   entfernt.
2. **`clone_mismatch` wegen `HostConfig.OomKillDisable`.** Im alten Container steht dort `null` (nie
   gesetzt), die Engine trägt beim Anlegen den Standard `false` ein. Alle anderen Felder, Mounts,
   Umgebungsvariablen, Labels und der Healthcheck stimmten überein (einmaliger Diagnoselauf, der nur
   Feldnamen ausgibt). Korrektur: Ist ein HostConfig-Feld im alten Container `null`, darf es im neuen
   nur einen „aus/leer“-Wert haben (`null`, `false`, `0`, `""`, leere Liste/Objekt); ein „wahrer“ Wert
   ist weiter `clone_mismatch`. Gesetzte Werte (auch `false`, `0`, leere Listen) bleiben exakt verglichen.
   Ob die Engine für weitere Felder abweichende Standardwerte einträgt (z. B. gefüllte Listen), zeigt erst
   der nächste Live-Lauf; der Diagnoselauf fand nur `OomKillDisable`.

Beobachtung zum Betrieb: Das Herunterladen von ~3,8 GB dauert mehrere Minuten, das Terminal bleibt bis zur
einzigen JSON-Ausgabezeile still. Das Fortschrittsprotokoll des Pulls blieb unter der Grenze von 64 MB.

## Compose-Dienste (U7j-3, Ablaufart `compose`)

**Nur Code und Offline-Tests. Nichts installiert.** Erstes Ziel: `haushaltsplan-dashboard`
(Compose-Projekt unter `/mnt/user/appdata/haushaltsplan-dashboard`, Datenbank `haushaltsplan` im
Container `postgresql16`). Der Release-Vertrag bleibt unverändert (`target: unraid_container`); die
Ablaufart steht nur im Ausführer (`Target.deploy = "compose"`).

Warum ein eigener Ablauf: Bei einem Compose-Dienst ist die Compose-Datei die Quelle der Wahrheit
(Projektnetz, Compose-Labels samt `config-hash`, relative Bind-Pfade, Geheimnis-Dateien). Ein Klon
über die API würde Compose aus dem Tritt bringen. Deshalb ändert der Ausführer genau eine Zeile und
lässt das gepinnte Compose-Programm neu erzeugen.

| Pfad | Inhalt |
|---|---|
| `tools/unraid_executor/compose.py` | Datei prüfen/tauschen, Labels, Compose-Aufruf, Sicherung, Gesundheit, Rückweg |
| `tools/unraid_executor/dockerapi.py` | zusätzlich `exec_output`/`exec_to_file`: nur Befehle aus der festen Tabelle |
| `deploy/unraid-executor/Dockerfile` | zusätzlich das Compose-Programm v5.1.2 per `ADD --checksum` (Prüfsumme aus `checksums.txt` des Releases) |

### Ablauf `install`
Vor der Ausfallzeit (jeder Fehler bricht ohne Änderung ab):
- Pin = signierter Bridge-Kandidat (wie oben, inkl. Mindestversion von Unraid).
- Container läuft und ist `healthy`; Labels `com.docker.compose.project`, `…service`,
  `…project.working_dir` stimmen; `…config_files` enthält nur erlaubte Dateien des Ordners, die erste
  ist `docker-compose.yml`. Diese Dateien werden in derselben Reihenfolge an Compose übergeben.
- `docker-compose.yml`: reguläre Datei (kein Symlink), ≤ 64 KiB, **genau eine** `image:`-Zeile mit
  `ghcr.io/fab242/haushaltsplan-dashboard@sha256:…`, kein `build:`; der Wert entspricht dem laufenden
  Image (`compose_drift` sonst).
- Neues Image liegt lokal (`image_not_local` sonst; privates Paket, der Eigentümer zieht vorher).
- Gesundheit vorher (`/api/health` per Exec: `status ok`, `postgresql`) und Schema-Nummer (Abfrage in
  der Datenbank per Exec).
- Sicherung: `pg_dump -Fc` der einen Datenbank (Datei beginnt mit `PGDMP`, ≥ 1 KiB, ≤ 1 GiB, SHA-256),
  tar von `data`, `config`, `secrets` (Grenzen wie oben, SHA-256), Kopie der Compose-Datei. Ablage
  unter `/state/backup/haushaltsplan-dashboard/`, es bleiben die letzten drei. Die Sicherung läuft bei
  laufendem Dienst (die Datenbank-Sicherung ist in sich konsistent).
- `docker-compose … config -q` mit der geänderten Datei an Stelle der Hauptdatei (Probedatei im
  Zustandsordner, danach gelöscht).

Ausfallzeit:
- `pending` setzen, Zeile atomar ersetzen (Eigentümer und Rechte bleiben, zurückgelesen),
  `up -d --no-build --pull never --no-deps <Dienst>`.
- Bis 300 s: Docker `healthy`, laufendes Image = Pin, `/api/health` `status ok`, Version = Pin,
  `storage postgresql`, Schema ≥ vorher → `INSTALLED`.
- Fehler bei **unverändertem** Schema: alte Datei zurück, `up -d`, warten → `install_failed_rolled_back`
  (scheitert auch das: `install_failed_rollback_failed`, `pending` bleibt).
- Fehler bei **gestiegenem** Schema (oder Schema nicht lesbar): **kein** automatischer Rückweg
  (`install_failed_schema_migrated` / `install_failed_schema_unknown`), `pending` bleibt, der Eigentümer
  entscheidet.

### `check` und `rollback`
- `check` schreibt nichts, übt aber die Lesewege aus (Exec auf `/api/health`, Schema-Abfrage) und meldet
  `IDENTICAL`/`DIFFERENT`, Version, Schema und ob das Pin-Image lokal liegt. Vor dem ersten `install`
  deshalb immer `check`.
- `rollback` nimmt die Compose-Datei vor dem letzten `install` (Prüfsumme der Kopie muss stimmen) – nur,
  wenn die aktuelle Datei noch genau die vom Ausführer geschriebene (oder die alte) ist
  (`compose_changed_externally` sonst), das alte Image lokal liegt und das Schema nicht höher ist als vor
  dem `install` (`rollback_requires_db_restore` sonst). Danach `up -d` und dieselbe Gesundheitsprüfung
  mit der alten Version.

### Datenbank wiederherstellen (manuell, nur auf Anweisung des Eigentümers)
Dienst stoppen, `sha256sum -c db-<Zeit>.dump.sha256`, dann
`docker exec -i postgresql16 sh -c 'pg_restore -U "$POSTGRES_USER" -d haushaltsplan --clean --if-exists' < db-<Zeit>.dump`,
danach `rollback`. Der Ausführer spielt nie selbst zurück.

### Grenzen
- Exec nur für drei feste Paare: Dashboard `wget -qO- http://127.0.0.1:7777/api/health`,
  `postgresql16` `pg_dump` und `psql`-Abfrage von `haushaltsplan_state.schema_version`. Ausgaben sind
  gedeckelt; ausgewertet werden nur `status`, `version`, `storage` und die Schema-Nummer. Der Rollenname
  bleibt im Container (`$POSTGRES_USER`).
- Compose läuft mit fester Argumentliste, ohne Shell, Umgebung nur `DOCKER_HOST`, `PATH`, `HOME`;
  Ausgabe verworfen.
- Der Compose-Ordner wird beschreibbar unter **demselben Pfad** eingebunden (Compose löst relative Pfade
  wie der Host auf); er enthält `secrets`. Images werden nie gelöscht (der Rückweg braucht das alte).
- `ADD --checksum` braucht BuildKit (Standard bei aktuellem Docker); ohne passende Prüfsumme scheitert
  der Bau.

### Start (Vorschau U7j-4)
```
docker pull ghcr.io/fab242/haushaltsplan-dashboard@sha256:<64 Hex>   # Eigentümer, privates Paket
docker run --rm \
  -v /var/run/docker.sock:/var/run/docker.sock \
  -v /mnt/user/appdata/haushaltsplan-dashboard:/mnt/user/appdata/haushaltsplan-dashboard \
  -v /mnt/user/appdata/mcp-unraid-executor:/state \
  -v /etc/unraid-version:/target/unraid-version:ro \
  -v <Token-Datei>:/run/secrets/bridge_token:ro \
  --network container:mcp-release-bridge -e EXECUTOR_BRIDGE_URL=http://127.0.0.1:<Port> \
  <Executor-Image> check --project haushaltsplan-dashboard --version X.Y.Z \
  --source-commit <40 Hex> --digest sha256:<64 Hex>
```
Bridge-Policy, Token und Planer-Eintrag legt U7j-4 fest.
