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

## 04.11.2026 – Private Sigstore pilot staging (PR #5 proposal)

- Keep the experimental signer entirely within fab242/MCP; no other repositories change.
- Only `workflow_dispatch` may invoke signing; the job additionally requires the exact reviewed tag, repository and explicit `I_AUTHORIZE_PUBLIC_SIGSTORE_LOG` text, even after separate user approval.
- GitHub job has `contents: read` and `id-token: write`, but **no GitHub write permission**; it may only read an existing approved draft. The signed outputs are retained as a private, short-lived Actions artifact, not attached to a release.
- Release Contract v1 requires the GitHub uploaded asset ID. Thus an approved draft and uploaded test asset must exist **before** signing; the generator checks GitHub's server SHA-256, size, exact asset ID and ref/commit before writing bytes.
- The pilot fixture is not installable and must not become an approved Home Assistant update. No production signer allowlist expansion is implied by the prototype.
- Private repository/workflow identities may enter Sigstore's **public** transparency log. Separate express disclosure and signing authorization is mandatory.

**Decision status:** Code proposal only. No independent signing, tag, publication or deployment approval.

## 04.11.2026 – PR #6: standardmäßig gesperrte externe Signierfreigabe

- Vor einem eigenen Sigstore-Signierlauf muss eine von einer **anderen
  externen Schlüsselidentität** signierte Ed25519-Freigabe geprüft werden.
  Das Signer-Schlüsselpaar wird **nicht** im Repository oder im GitHub
  Runner erstellt oder gespeichert.
- Der vertrauenswürdige öffentliche Ed25519-Schlüsselfingerprint ist im
  Code **noch nicht gesetzt**. Eine spätere Aktivierung benötigt einen
  gesonderten überprüften PR und eigenen Merge. GitHub-Workflow-Eingaben
  können den Vertrauensanker nicht setzen.
- Trennung von `authorize` (read-only ohne OIDC) und `sign-pilot`
  (OIDC nur nach erfolgreicher Freigabe), mit erneuter vollständiger
  Freigabeprüfung unmittelbar vor der Signatur.
- Genehmigung bindet Repository, Workflow, Tag, Commit, Release-/Asset-ID,
  SHA-256-Digest, ausformulierte öffentliche Logzustimmung und
  maximal 15 Minuten Gültigkeitsdauer.
- Einmalige Nutzung eines Freigabenachweises wird mangels externem
  Zustand **noch nicht technisch erzwungen**. GitHub-Tag-/Workflow-Regeln
  und Beschränkung von Bypass-Rechten sind deshalb separat einzurichten
  und zu prüfen.
- Ein Code-Merge aktiviert weder einen Genehmigungsschlüssel noch eine
  GitHub-Environment-Sperre; alle produktiven Freigabegrenzen bleiben.

## 05.11.2026 – PR #7: Hash-locked OIDC signing isolation (code-only)

- Divide manual private Sigstore pilot into three jobs:
  unprivileged `authorize` (+ manifest/wheelhouse preparation),
  minimal OIDC `sign-pilot`, independently unprivileged
  `verify-and-store`. No automatic dispatch.
- Hash-pin **all** transitive Python wheels for the reviewed Python 3.12
  Ubuntu 24.04 x86_64 GitHub runner; two distinct, complete lock files
  for bridge/tests and pilot signing. No sdist, foreign wheel, package
  index or unverified fallback in privileged job.
- Fail-closed wheelhouse verification uses only Python standard library
  before package installation, checks exact filenames and file contents.
  Both signer and verifier compare received artifacts against fresh
  authorization, GitHub draft/tag metadata and signed manifest bytes.
- Pinned GitHub actions and short-lived private Actions artifacts do
  not imply an approved GitHub Release or transparent public signing.
- Ed25519 approver trust pin stays **unset**. A future activation
  requires separate authorization; so do GitHub reference protections,
  public Rekor disclosure, signer runs, Releases and installations.

## 08./09.11.2026 – GHCR-Gate v2 für den read-only Publish (PR #31–#35)

- `GITHUB_TOKEN` darf keine Abwesenheit eines Pakets belegen: Es sieht nur repo-zugängliche Pakete, und die Listen-Endpunkte sind für App-Tokens nicht freigegeben. HTTP 404 bleibt `NOT_VISIBLE`, nie „absent“.
- Vollständigkeit des privaten Namensraums wird **lokal** mit einem Classic PAT (`read:packages`) geprüft und als signierter Nachweis (Ed25519, Schema v1) übergeben; gebunden an einen separaten read-only Challenge-Lauf, Quell-SHA, Modus und Stufe, gültig 5 Minuten.
- Statt eines verteilten Replay-Speichers: Single-Consumer-Regel (genau ein Publish-Lauf seit dem Challenge-Lauf) plus Push nur im ersten Laufversuch; der SQLite-Ledger verhindert doppelte Ausstellung auf der Ausstellerseite.
- Eigener Ausstellerschlüssel, getrennt vom Sigstore-Approver; Public Key mit Fingerprint als zweiter Schreibweise gepinnt.
- Bestätigungstext, Concurrency, SHA-Bindung, gepinnte Actions und Attestierungsprüfung bleiben; Gate-Abhängigkeit `cryptography` nur aus Wheels mit Hash-Pins (`requirements-ghcr-gate.lock`).

**Status:** umgesetzt und gemergt; erste private Veröffentlichung am 09.11.2026 erfolgreich (siehe STATUS.md).

## 09.11.2026 – Anbindung von claude.ai ohne Client-Software

- Vorgabe: keine Software auf dem Client. claude.ai-Custom-Connectors verbinden sich aus der Anthropic-Cloud; statische Request-Header sind Beta und hier nicht verfügbar, Anthropic-MCP-Tunnels nur für Enterprise. Daher OAuth 2.1 (DCR, PKCE S256) vor dem unveränderten read-only MCP.
- Eigenes, kleines Einzelnutzer-Gateway statt Fremd-Proxy: nur Standardbibliothek, Passphrase (scrypt) mit Sperre, Redirect fest auf `https://claude.ai/api/mcp/auth_callback`, zustandslose signierte Client-IDs und Access-Tokens, rotierende Refresh-Tokens nur als Hash gespeichert, feste Upstream-Adresse.
- Kein neues Image/GHCR-Paket: Ausführung im bereits gepinnten Python-Basisimage mit read-only gemountetem, per Commit-SHA und SHA-256 geprüftem Quellstand (wie beim lokalen Aussteller). Das Gate und die Image-Prüfungen bleiben unverändert.
- Öffentliche Erreichbarkeit nur über Tailscale Funnel auf dem Sidecar; Unraid öffnet keine Ports.

**Status:** PR; Merge, Installation, Funnel und Connector jeweils mit eigener Freigabe.

## 09.11.2026 – Einheitlicher Update-Weg Git → HA/Unraid (Vorschlag, U0)

- Eine Quelle: nur signierte GitHub-Releases (Release Contract v1, P1); Merge, Commit oder `:latest` sind nie Installationskandidaten.
- Ein Planer für ChatGPT und Claude: P1/P2 als lesende MCP-Werkzeuge hinter dem OAuth-Gateway, ohne Client-Software.
- Eine Freigabe: Installation per Passphrase des Eigentümers, plattformunabhängig.
- Pull statt Push: zwei schmale Ausführer (HA, Unraid); keine HA-/Unraid-Zugangsdaten in GitHub-Secrets als Zielbild.
- Unraid-Ausführer getrennt vom read-only MCP (Docker-Zugriff ist root-äquivalent).

**Status:** Vorschlag; U2–U5 jeweils mit eigener Freigabe.

## U3 – HA-Ausführer als Einmal-App (11.11.2026)

**Status:** PR; Merge, Live-Vorbereitung und Pilot jeweils mit eigener Freigabe.

- Der HA-Ausführer ist eine lokale HA-App ohne eingehenden Port und ohne API-Zugriff, die genau einmal läuft.
- Installationsfreigabe im Piloten: Pin des Eigentümers in den App-Optionen (HA-Oberfläche) statt Gateway-Passphrase.
- Asset-Weg: über die Bridge und einen schmalen LAN-Weiterleiter; Integrität über den SHA-256-Pin, nicht über den Transport.
- Delivery wird aus der HACS-Verwaltung gelöst (P2 lehnt `existing_manager: hacs` ab; HACS sieht private Releases nicht).
- Kein automatischer HA-Neustart durch den Ausführer.

## U3b/U3c – Live-Pilot Delivery und Lehren (12.11.2026)

**Status:** umgesetzt (U3b, U3c) mit je eigener Freigabe; Zwischenfall bei U3c behoben.

- App-Optionen am zuverlässigsten per YAML-Editor setzen; das Bridge-Token (Passwortfeld) tippt der Eigentümer selbst, nie im Chat.
- Weiterleiter läuft im Netz-Namespace der Bridge und ist nur an der LAN-Adresse des Unraid-Hosts veröffentlicht (HTTP, Bearer-Pflicht, zwei Lese-Routen, ein Projekt); Integrität über den SHA-256-Pin, nicht über den Transport. Restrisiko HTTP im LAN akzeptiert.
- **Lehre HACS:** „Entfernen“ in HACS löscht bei einer Integration auch die Konfigurationseinträge, nicht nur den Ordner. Vor jedem Wechsel weg von HACS: Einträge sichern oder HACS-Verwaltung ohne Löschen lösen (eigener Plan). Außerdem erzeugt `install` ohne vorhandenen Ordner keine Sicherung (`backup: null`); vorher eigene Kopie anlegen.
- **Einzelne Einträge aus verschlüsselten HA-Backups zurückholen:** `securetar` (Venv in `/tmp` des Terminal-Containers), Schlüssel nur unsichtbar eingeben; Core vorher stoppen, die aktuelle Datei sichern, nur die fehlenden Einträge mit Original-IDs anhängen (Entitäten, Geräte und Verläufe hängen an diesen IDs), Core starten; läuft im Hintergrund (`nohup setsid`), weil das Web-Terminal beim Stoppen abbricht. Danach `/tmp`-Auszug löschen (enthält Zugangsdaten). Tokens, die nach dem Backup rotiert wurden, müssen neu angemeldet werden.
- **Planer-Eingabe:** `ha_observation.manager` ist das **geplante** Verwaltungssystem (Integration: `native_ha`), `existing_manager` der Ist-Zustand (`none` oder `native_ha`); `manager: none` führt zu `ha_manager_conflict`.
- Zählungen in `core.config_entries` per HA-API prüfen; die Datei wird kompakt neu geschrieben, ein `grep` auf `"domain": "delivery"` kann dann 0 liefern.

## Aligner-Container: Speicherlimit und Neustart-Regel (13.11.2026)

**Status:** auf Unraid umgesetzt (Live-Freigabe 13.11.2026); Sicherung der alten Vorlage unter `/mnt/disk1/secure/u4d-limit-20261113T152542/`.

- **Anlass:** Am 13.11.2026 um 00:15 lief der Server (15 GB RAM, kein Swap) in einen globalen Speichermangel; der Kernel beendete den Aligner-Prozess bei 5,37 GiB (er wuchs noch). Mit `Restart=no` blieb der Aligner bis 09:33 aus. Der übrige Server brauchte zu dem Zeitpunkt rund 9 GB, im Normalbetrieb rund 5,8 GB plus etwa 2 GB RAM-Dateisystem.
- **Entscheidung:** `--memory=5g --memory-swap=5g --restart=on-failure:3` als ExtraParams in der Unraid-Vorlage, Container per Unraid neu angelegt (Image unverändert auf Digest). Ein Limit über 5,5 GB (zunächst 7 GB erwogen) hätte den Vorfall nicht verhindert. Mit 5 GiB scheitert ein so großer Auftrag weiter, beendet dann aber nur den Aligner und nicht zufällig einen anderen Dienst; danach startet er höchstens dreimal neu (keine Dauerschleife wie bei `unless-stopped`).
- Docker meldet `MemorySwap=-1` statt 5 GiB; ohne Swap auf dem Server ist das wirkungslos. Wird später Swap eingerichtet, Wert neu prüfen.
- **Folgen für den Unraid-Ausführer:** Limit und Neustart-Regel werden beim nächsten `install` 1:1 geklont und vor der Ausfallzeit verglichen. Die Vorlage entspricht nicht mehr dem vom Ausführer geschriebenen Hash; ein `rollback` stellt sie deshalb nicht selbst zurück (nur den Container), wie vorgesehen.
- Ursache des hohen Bedarfs einzelner Aufträge bleibt ein eigenes Thema im Repo `flex-lyrics-aligner`.

## U4c – erste Live-Läufe des Unraid-Ausführers, Befunde und Korrektur (13.11.2026)

**Status:** Korrektur gemergt (PR #55, `main` `6a98cd3`); Pilot am 13.11.2026 erfolgreich abgeschlossen (`install`, `rollback`, `install`).

- Zwei Abbrüche vor der Ausfallzeit, beide ohne Auswirkung auf den laufenden Container, die Vorlage und den Zustand: (1) Anlegen des Klons überschritt das 60-s-Limit, `…-mcpnew` blieb zurück; (2) `clone_mismatch`, weil Docker beim Anlegen für ein nie gesetztes `HostConfig.OomKillDisable` (`null`) den Standard `false` einträgt.
- **Entscheidung:** Ist ein HostConfig-Feld im alten Container `null`, darf es im neuen nur einen „aus/leer“-Wert haben (`null`, `false`, `0`, `""`, leer); ein wahrer Wert bleibt `clone_mismatch`. Gesetzte Werte bleiben exakt verglichen (Gegenprobe im Test, auch `false`). Die Prüfung bleibt damit fail-closed für alles, was der Eigentümer tatsächlich eingestellt hat und für unerwartete Standardwerte der Engine. Aus dem unabhängigen Review übernommen: Schranke für den neuen Wert, ursprünglicher Fehlercode bleibt beim Scheitern des Aufräumens.
- **Entscheidung:** Fürs Anlegen gilt ein eigenes Limit (600 s), und das Anlegen liegt im Aufräum-Block, damit ein halb angelegter Container nicht zurückbleibt.
- **Ergebnis des Pilots:** Der Weg Git → Unraid per Ausführer ist für den Aligner nachgewiesen. Der Rollback geschieht über den behaltenen alten Container (`…-prev`); die Unraid-Vorlage wird dabei nur zurückgeschrieben, wenn sie noch dem vom Ausführer geschriebenen Stand entspricht. Daten werden weiter nicht automatisch zurückgespielt (Sicherung mit Prüfsumme vorhanden). Die Eingabe langer Befehle am Unraid-Terminal wurde bei etwa 1.800 Zeichen abgeschnitten; der Ausführer wies die unvollständigen Pins vor jeder Aktion ab (`invalid_pin`). Künftig Befehle in kurzen Teilen mit Variablen geben.
- Die Diagnose lief als einmaliges Skript aus dem Chat (legt `…-mcpnew` an, vergleicht, entfernt ihn; gibt nur Feldnamen aus) und wird nicht ins Repository übernommen.
- Nebenbefund (kein Fehler des Ausführers): Der Aligner-Container war durch den Kernel (globaler Speichermangel auf dem Server, Container ohne Speicherlimit, `Restart=no`) beendet worden und wurde mit Freigabe gestartet. Ob ein Speicherlimit oder eine Neustart-Regel gesetzt wird, ist eine eigene Entscheidung; der Ausführer übernimmt beides 1:1.

## U4a – Unraid-Ausführer als Einmal-Container (12.11.2026)

**Status:** PR (R3); Merge, Live-Vorbereitung (U4b) und Pilot (U4c) jeweils mit eigener Freigabe.

- Aufbau wie der HA-Ausführer: Python-Standardbibliothek, Einmal-Lauf per `docker run --rm` im Terminal des Eigentümers; der Pin (Version, Commit, Digest) ist die Installationsfreigabe, zusätzlich muss der signaturgeprüfte Kandidat der Bridge ihm entsprechen.
- Docker-Socket nur über feste Aufrufe mit Allowlists (vier Containernamen, ein GHCR-Repository, nur Digest-Referenzen, nie `force`, nie Volumes löschen).
- Neuer Container wird aus der Konfiguration des alten angelegt (nur Image getauscht) und vor dem Stoppen verglichen; nicht unterstützt: anderer Netzwerkmodus als `bridge`, anonyme Volumes.
- **Rollback über den behaltenen alten Container** (`…-prev`, gestoppt); jeder Fehler nach dem Stoppen führt automatisch zurück. Nachteil: ein zusätzlicher gestoppter Eintrag in der Unraid-Oberfläche. Eine ältere `…-prev` wird vor der Ausfallzeit entfernt (es gibt immer nur einen Rücknahmepunkt).
- Unabhängiges Review (Opus) eingearbeitet: u. a. kein stiller Downgrade bei Teilfehlern, Stopp-Fehler mit Zustandsprüfung, Vorlage nur zum passenden Container, lokales Image ohne erneuten Pull (privates Paket: Eigentümer zieht vorher), Template-Variablen immer übernehmen, nur Standardnetz, rückgängig machbarer Rollback.
- Unraid-Vorlage: nur die eine eingebundene Datei, nur `<Repository>` auf den Digest, mit Sicherung.
- **Abweichung vom Entwurf:** Daten werden nicht automatisch zurückgespielt (Sicherung mit SHA-256 ja, Wiederherstellung manuell), damit das Werkzeug nie Datenordner löscht.
- Ein Merge installiert nichts; Bridge-Erreichbarkeit, Token-Eintrag, Image-Bau und Pfade klärt U4b.

## U7j-4 – Pilot Compose-Ausführer haushaltsplan-dashboard (15.11.2026)
**Entscheidung/Ergebnis:** Der Unraid-Ausführer deployt Compose-Dienste über die Ablaufart `compose` (Compose-Datei als Quelle der Wahrheit, genau eine `image:`-Zeile, Digest per signiertem Pin). Der Live-Pilot mit Wartungsrelease v1.4.22 bestand: `install`, `rollback` (Compose-Datei bytegleich), `install`; Schema blieb 12, damit der automatische Rückweg möglich war.

- Der Ausführer hat keinen Registry-Zugang; der Eigentümer zieht den Digest vor jedem Lauf (Classic-PAT `read:packages`, 90 Tage). Ein eigener Pull-Zugang des Ausführers bleibt eine spätere, getrennte Entscheidung.
- Rollback von Daten bleibt manuell (Sicherungen mit SHA-256 liegen im Zustandsordner): bei geändertem Schema meldet der Ausführer `install_failed_schema_migrated`/`_unknown` und überlässt dem Eigentümer die Entscheidung.
- Client-Berechtigungen nach Mindestrecht: Projekt nur beim Planer-Client und beim Ausführer-Client, nicht bei der HA-App.
- Lehren: Fetch für das private Repo braucht im Checkout den Deploy-Key (nicht nur der Push); Artefakt-Download im Browser mit Standard-`fetch` ohne `credentials:'include'`; Zip-Anhänge der Actions-Artefakte haben Data Descriptors (Central Directory lesen).

**Status:** umgesetzt und live belegt; keine Datenschutz-relevanten Inhalte in der Dokumentation.

## U7k-6/U7k-8 – sdui-ha: Basisimage-Pin im Dockerfile und Aktion `resolve` (18.11.2026)

- **Basisimage-Pin:** Der Supervisor prüft `build_from` per regulärem Ausdruck ohne `@`; ein Digest-Pin in `build.yaml` fällt still auf `ghcr.io/home-assistant/base:latest` zurück. Entscheidung: Pins je Architektur als Stufen im Dockerfile (`ARG BUILD_ARCH`, `FROM <pin> AS base-<arch>`, `FROM base-${BUILD_ARCH}`); `build.yaml` bleibt Quelle der Pins für Paketvertrag und Policy, der Paketbau prüft Gleichheit. Auf dem Yellow (aarch64) belegt.
- **`resolve`:** Der Supervisor entfernt beendete Update-Jobs sofort; der Ausführer bleibt dabei vorsichtig (`UNKNOWN`, kein Wiederholen). Statt das automatisch zu deuten, entscheidet der Eigentümer per `resolve` (Operations-ID als Freigabe). Voraussetzung: bestätigte Job-ID, Job nicht mehr in `/jobs/info`; Belege am Ziel entscheiden Erfolg oder Fehlschlag; es wird nichts an den Supervisor gesendet. Eine spätere automatische Auswertung im `install` bleibt offen und braucht ein eigenes Review.

## U7m – spotify-flex-flow-card: Übergangsweg über GitHub Actions (19.11.2026)

- **Entscheidung:** Die Flow-Card wird vorerst über den manuellen Workflow `private-ha-deploy.yml` im Karten-Repo ausgeliefert (nur `workflow_dispatch` auf `main`, Environment `ha-production` mit Branch-Regel `main`, unveränderliche Release-Dateien unter `/local/spotify-flex-flow-card/releases/<sha>.js`, Rollback über das Eingabefeld `revision`). Das ist eine **Übergangslösung**; das Ziel aus U5, die Auslieferung über Bridge und Ausführer abzulösen, bleibt bestehen.
- **Tailscale-Föderation:** GitHub sendet den OIDC-Subject inzwischen mit IDs (`repo:<owner>@<owner-id>/<repo>@<repo-id>:environment:<env>`). Die Trust credential muss genau diese Form enthalten; die Form ohne IDs wird beim Token-Tausch mit 403 abgelehnt. Scope nur „Auth Keys (Write)“ mit einem Tag (`tag:ha-card-deploy`), nicht „All“.
- **Status:** live belegt (Erstdeployment, Rollback, Rückkehr).

## U7l – Lehre: keine schreibenden HA-MCP-Aufrufe zur Zustandsabfrage (19.11.2026)

- Ein schreibender HA-MCP-Aufruf mit ungültiger Aktion gab in seiner Fehlermeldung alle App-Optionen einschließlich Token im Klartext aus. Folge: erneute Rotation des betroffenen Bridge-Tokens.
- **Entscheidung:** App-Zustände nur über lesende Werkzeuge prüfen; Optionen von Apps mit Geheimnissen nie über Schreib- oder Diagnoseaufrufe abfragen, deren Ausgabe Optionen enthalten kann.

## U8g – App-Ausführer schließt `update_unknown` selbst ab (20.11.2026)

- **Anlass:** Beim Spotify-Flex-Update entfernt der Supervisor den beendeten Update-Job nach dem langen Neubau; jedes `install` endete mit `UNKNOWN`/`update_unknown` und brauchte einen manuellen `resolve`-Auftrag.
- **Entscheidung:** Der Ausführer (Version 0.3.1) wertet diesen Fall selbst als Erfolg, aber nur bei eindeutigem Beleg: Job-ID bestätigt und nicht mehr gelistet, installierte Version = Pin, App `started`, Live-Ordner = Paket (Verzeichnis-Digest). Im Zweifel bleibt es bei `UNKNOWN` und dem manuellen `resolve` (Operations-ID als Freigabe). Nie automatisch `JOB_FAILED`.
- **Status:** Code, 35 Ausführer-Tests und Doku (`docs/private-delivery/HA_APP_EXECUTOR.md`) gemergt (PR #98), Ausführer 0.3.1 in HA installiert. Der Praxisbeweis am echten Update steht noch aus.

## U8 – Lehre: Terminal-Blöcke (20.11.2026)

- Befehlsblöcke für interaktive Terminals werden ohne `set -e` geschrieben (beendet sonst die Shell mit Fehlerstatus), und jeder Block nennt das Terminal (HA oder Unraid). Ein versehentlich im HA-Terminal ausgeführtes `docker image prune -f` löschte nur ungenutzte Basis-Images (122 MB, harmlos).

## OpenCode – genau ein fester Loopback-Redirect (20.11.2026)

- **Anlass:** OpenCode registriert sich dynamisch und leitet nach der Anmeldung auf einen lokalen Loopback-Callback um. claude.ai nutzt dagegen eine feste Cloud-URL; ein pauschales „alle Loopback-Ports“ hätte den Redirect-Schutz aufgeweicht.
- **Entscheidung:** Der Gateway akzeptiert nur, wenn `OAUTH_OPENCODE_REDIRECT_URI` ausdrücklich gesetzt ist, und dann genau diese eine URI (`http://127.0.0.1:<Port>/callback` oder `http://localhost:<Port>/callback`, Port 1024–65535, ohne Query/Fragment). Ohne die Variable bleiben Registrierung und Authorize unverändert; die Passphrase-Freigabe je Ressource bleibt der eigentliche Genehmigungsschritt.
- **Status:** Quellcode, Offline-Tests und Doku gemergt (PR #100, `f37cb38`, main `9d36dc5`). Der Gateway läuft seit 20.11.2026 (19:49 lokal) mit genau diesem Quellstand und gesetzter `OAUTH_OPENCODE_REDIRECT_URI`; Rückweg (`gateway.env.bak-opencode-20261120`, `src-5213ae9`, gestoppter `mcp-oauth-gateway-prev`) ist gesichert. Ein erfolgreicher OpenCode-Login ist am 20.11.2026 (20:14 lokal) über `/mcps` für **beide** Ressourcen belegt (Token-Ausgabe im Gateway-Log, je ein Refresh-Eintrag für `/mcp` und `/planner/mcp` in `state/oauth.sqlite3`); die Passphrase-Freigabe je Ressource bleibt der genehmigende Schritt.

## Update-Planer – `update_overview` parallelisiert (21.11.2026)

- **Anlass:** `update_overview` scheiterte über den OAuth-Gateway mit `502`, weil der Planer alle Projekte sequenziell über die Bridge abfragte (~42 s für fünf Projekte) und der Gateway Upstream-Aufrufe nach 30 s abbricht (`UPSTREAM_TIMEOUT`).
- **Entscheidung:** Der Planer wertet die Projekte in `overview()` **parallel** aus (Standardbibliothek `concurrent.futures.ThreadPoolExecutor`, höchstens 8 Worker) statt sequenziell; die Reihenfolge der Ergebniszeilen bleibt deterministisch. Die Unraid-Containerliste wird **einmal vorab** geholt (`_containers_snapshot`), damit die nebenläufigen Bewertungen nicht auf dem geteilten Drift-Cache konkurrieren; `check()` behält sein bisheriges Lazy-Verhalten. Kein Eingriff am Gateway-Timeout nötig, der Fix nützt allen Connectoren (claude.ai, ChatGPT, OpenCode).
- **Status:** Code und Offline-Tests gemergt (PR #104, main `3a45358`). Der laufende Planer auf Unraid nutzt noch das Image vom 10.11.2026 (`sha256:d10c7b2b…`); das Live-Update (GHCR-Veröffentlichung `mcp-update-planner` aus `main` + `ops/unraid/state.json`) ist offen und braucht je eigene Freigabe.
