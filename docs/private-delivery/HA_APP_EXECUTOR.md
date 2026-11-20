# HA-App-Ausführer: sdui-ha und Spotify Flex

## Status und Freigabegrenze

Dieser erste Codeumfang implementiert Paketprüfung, Ablaufsteuerung, Journal und
Supervisor-Simulation für `sdui-ha`. Er installiert keine echte App. Der Executor
akzeptiert ausschließlich die konkrete Klasse `SimulatedSupervisor`; es gibt
keinen HTTP-Transport, Supervisor-Token, Download, Container-Build oder Zugriff
auf `/addons/local`. Alle Resultate sind als `simulated: true` gekennzeichnet.
Branch/PR sind freigegeben; Merge, Veröffentlichung und Liveeinrichtung separat.

Festes Ziel: Projekt `sdui-ha`, Quelle `fab242/SDUI`, App `local_sdui_ha`.
Die Simulation startet mit synthetischer Version 1.0.13 und einem Nulldigest.
Das ist kein Herkunftsnachweis für die tatsächlich installierte Version 1.0.13.

## Paketvertrag des Prototyps

Ein Pin enthält `version` (drei numerische Komponenten), `source_commit`
(40 kleine Hexzeichen) und `digest` (`sha256:` plus 64 kleine Hexzeichen).
Das ZIP muss exakt den Digest erfüllen. Kandidat und Pin müssen hinsichtlich
Projekt, Repository, Ziel `ha_app`, Version, Commit und Release-Asset-Digest
übereinstimmen. `candidate_schema` ist 1, `deployment_authorized` bleibt false;
`compatibility.min_ha_version` wird gegen die simulierte Hostversion geprüft.
Diese Teilprüfung ersetzt weder den vollständigen Release Contract noch eine
Signatur-/Attestierungsprüfung. Ein Digest beweist allein keine vertrauenswürdige
Herkunft; Candidate und Pin müssen später aus einer verifizierten Quelle kommen.

Zulässig sind ausschließlich `config.yaml`, `build.yaml`, `Dockerfile`,
`bootstrap.py` und Python-Dateien unter `app/`. Die vier Rootdateien sowie
`app/__init__.py` und `app/main.py` sind Pflicht. Keine Verzeichniseinträge,
Links, Geräte, Verschlüsselung, Pfadwechsel, doppelten Namen (auch bei anderer
Großschreibung) oder Datei/Verzeichnis-Kollisionen. Größenlimits werden vom
bestehenden Integrationsausführer übernommen: 8 MiB ZIP, 400 Einträge,
2 MiB je Datei, 16 MiB insgesamt. Es wird ausschließlich im Speicher geprüft,
kein Paketcode ausgeführt und nichts entpackt.

**Bewusste Paketgrenze:** `config.yaml` und `build.yaml` müssen striktes JSON
enthalten (gültige YAML-Teilmenge). Doppelte Schlüssel und nicht endliche Zahlen
werden abgewiesen. Auch Zahlenüberläufe wie `1e999` werden nach der Umwandlung
auf Endlichkeit geprüft und abgewiesen. Bestehende YAML-Quelldateien sind nicht direkt als
Paket verwendbar. Eine spätere Paketierung muss geprüfte Konfiguration in dieses
Format überführen; der Prototyp führt keine automatische Konvertierung aus.

Die separat vertrauenswürdig bereitgestellte `Policy` bindet Architektur
(`amd64` oder `aarch64`), normalisierte Konfiguration ohne Versionsfeld sowie
bytegenaue Digests von Builddatei und Dockerfile. Sie darf nicht aus einem
ungeprüften Kandidaten abgeleitet werden. Optionen, Schema und Rechte können
somit nicht unbemerkt wechseln. Die Konfiguration hat eine feste Schlüsselliste,
Slug `sdui_ha`, Port 8099→8109 sowie die bestehenden App-API-Schalter. Die
Builddatei erlaubt nur passende Architekturzuordnungen mit GHCR-SHA256-Pins.
Ein freigegebener Dockerfile-Digest ist keine Prüfung seiner Buildsemantik oder
Reproduzierbarkeit; Dockerfile und Basisimages benötigen eigene Prüfung.

## Ablauf und Rücknahme

Python-API: `Executor.check`, `status`, `install` und `rollback`.
`check`/`status` schreiben nichts. Install verlangt `approved=True`; dies ist
im Prototyp ein API-Parameter, keine authentifizierte Freigabeinstanz.

1. Kandidat, Pin, Paket und Policy prüfen.
2. Privates Journal exklusiv sperren; Operation und bisheriges Ziel festhalten.
3. Sicherung simulieren und deren Kennung bestätigen.
4. Quellbereitstellung simulieren.
5. Update simulieren.
6. Version, Paketdigest und Gesundheit gegen das Ziel prüfen.

Jeder Schritt schreibt zuerst seine Absicht atomar ins Journal und fragt dann
seinen stabilen Operationsschlüssel beim Simulator ab. Nur bestätigte Abwesenheit
erlaubt einen neuen Auftrag. `pending` oder `unknown` führt zu `PENDING`, niemals
zu blindem Wiederholen. Fehler stoppen den Ablauf. Wiederholte bestätigte
Installation ergibt `ALREADY_INSTALLED`, sofern der Zielzustand noch passt.

Rücknahme verlangt ausdrücklich `approved=True`, passende Operationskennung und
bestätigte Sicherung. Ein ungeklärter laufender Auftrag blockiert sie. Der
Simulator stellt den vorherigen App- und Quellzustand wieder her; der Executor
prüft den vorherigen Appzustand. Es gibt keine automatische Rücknahme.
Auch eine wiederholte Rücknahme prüft den aktuellen Appzustand erneut gegen
den gesicherten vorherigen Zustand. Abweichungen in Version, Digest oder
Gesundheit führen zu `rolled_back_state_drift`, ohne einen neuen Restore-Auftrag
zu senden oder das Journal zu verändern.

Das Journal liegt in einem bereits vorhandenen, eigenen absoluten Verzeichnis
mit Modus 0700, ohne Symlink-Komponenten. Es enthält keine Zugangsdaten.
Dateisperre, begrenztes Schema, atomarer Austausch und fsync schützen den
simulierten Ablauf. Die Umgebung muss selbst vertrauenswürdig sein; dies ist
keine Produktionshärtung gegen einen Angreifer mit demselben Benutzerkonto.

**Wiederaufnahmegrenze:** Der Simulator hält Aufträge und Sicherungen nur im
Speicher. Wiederaufnahme funktioniert mit derselben Simulatorinstanz, auch nach
einem simulierten Antwortverlust. Ein neues Backend wird anhand seiner Kennung
abgewiesen. Kein behaupteter Wiederanlauf nach echtem Prozess-/Hostneustart.
Pro Journal gibt es genau eine Transaktion; weitere Versionen benötigen eine
neue isolierte Simulation. Eine produktive Transaktionshistorie fehlt noch.

## Offline ausführen

Ab Repositorywurzel, ohne zusätzliche Python-Pakete:

```sh
python -m unittest discover -s tests -p 'test_ha_app_executor.py' -v
python -m tools.ha_app_executor --simulate INPUT.json
```

Die Eingabedatei enthält exakt `pin`, `policy`, `candidate` und `archive`
(lokaler ZIP-Pfad, relativ zum Arbeitsverzeichnis oder absolut). Die Feldformen
stehen oben; vollständige synthetische Fixtures liefert `package()` im Testmodul.
Die CLI simuliert einen vollständigen Installationsdurchlauf in einem temporären
Journal, entfernt dieses anschließend und gibt bereinigtes JSON aus. Sie ist
kein dauerhaft laufender Dienst. Rücknahme und Fehlerfortsetzung werden über die
Python-API getestet. Bestehende Fehlerklasse und Archivlimits werden geteilt;
der vorhandene BridgeClient wird noch nicht angebunden.

Die Tests blockieren Socket-Verbindungen und prüfen Paketmanipulationen,
Freigaben, Parallelzugriff, beschädigte Journale, Antwortverlust nach jedem
Schritt, Abbruch nach jedem Journalschreiben, ungeklärte Aufträge, fehlgeschlagene
Prüfung und explizite Rücknahme. Die vorhandene CI findet das neue Testmodul.

## Vor einer späteren Liveumsetzung

- Verifizierten Release-Contract-/Bridge-Eingang und echte Freigabebindung ergänzen.
- Reale Supervisor-Auftragsabfrage, Sicherungsinhalt, Healthcheck und Wiederanlauf
  nach Prozess-/Hostverlust belegen; Simulator-Schlüssel sind keine Zusicherung
  der Supervisor-API.
- App-Paketierung, Basisimages, Dockerfile und Zielarchitektur praktisch prüfen.
- Supervisor-Manager-Rechte ausdrücklich dokumentieren: sie sind breiter als
  `sdui-ha`. Eine feste Zielprüfung im Code begrenzt nicht die Tokenbefugnisse.
  Dasselbe gilt für Zugriff auf lokale Apps. Dieser PR erteilt keine solchen Rechte.
- Echte Sicherung und Rücknahme von App, Daten und lokalen Quellen erproben;
  Quellbereitstellung allein beweist keinen aktualisierten Container.
- Separat freigegebenen Pilot erst nach Review, Tests und konkretem Rücknahmeplan.

## Supervisor-Transport und dauerhaftes Auftragsjournal

Der nächste Codeumfang ergänzt `supervisor.py` mit `SupervisorClient`,
`SupervisorJournal` und `JournaledSupervisor`. Der bisherige Simulationsausführer
bleibt als eigenständiger Offline-Einstieg erhalten. Diese neue Schicht ist über
die Python-API benutzbar; sie ist noch kein vollständiger Live-Updateausführer.

Der Client verbindet sich ausschließlich mit `http://supervisor:80`, verwendet
Bearer-Authentifizierung, begrenzte Antworten und bereinigte Fehlermeldungen.
Er folgt keinen Redirects, verwendet keinen Proxy und wiederholt keine Anfrage.
`app_info()` gibt nur ausgewählte Zustandsfelder zurück; App-Optionen können
Passwörter enthalten und werden verworfen. Der Aufrufer stellt den Token zur
Laufzeit bereit. Tokens gehören weder in Auftragsdaten noch ins Journal.

`JournaledSupervisor.start(action, pin, backup_id=..., approved=True)` startet
`backup`, `update` oder `restore`. Ohne ausdrückliches `approved=True` wird keine
Anfrage gesendet. `resume()` fragt einen bekannten Job ab, `status()` liest nur
das lokale Journal. Jeder private Journalordner enthält eine einzelne Operation.
Ein erneuter Aufruf mit anderen Parametern wird abgewiesen. Die Auswahl und
Aufbewahrung mehrerer Operationsverzeichnisse liegt beim späteren Coordinator.
Ein API-Boolean ersetzt weiterhin keine authentifizierte Benutzerfreigabe.

Alle Operationen derselben Ausführerinstanz verwenden zusätzlich den festen
privaten Zustandspfad `/data/sdui-ha-target`. Der Betreiber muss dieses Verzeichnis
vor der späteren Nutzung mit Modus 0700 anlegen. Es enthält eine gemeinsame
Dateisperre und die dauerhafte Bindung von Ziel, Operationskennung und absolutem
Journalpfad. Der Pfad ist kein frei wählbarer API-Parameter. Die Sperrreihenfolge
ist immer Ziel vor Einzeljournal. Alle Prozesse der Instanz müssen denselben
persistenten `/data`-Datenträger verwenden. Mehrere getrennte Installationen oder
externe Supervisor-Werkzeuge sind dadurch nicht gegenseitig gesperrt.

Vor dem ersten Journalschreiben wird die Zielbindung dauerhaft gespeichert.
`PENDING`, `INTENT` und `UNKNOWN` sperren weitere Journalverzeichnisse. Erst nach
gespeichertem `JOB_SUCCEEDED` oder `JOB_FAILED` wird die Bindung freigegeben.
Ein Abbruch bei dieser Freigabe ist durch erneutes `resume()` des zugehörigen
Journals behebbar. Fehlt nach einem Abbruch das zugehörige Journal, bleibt das
Ziel gesperrt. Alte nicht abgeschlossene Journale ohne Zielbindung werden mit
`target_binding_missing` zurückgewiesen. Für solche Fälle ist eine ausdrücklich
geprüfte Recovery erforderlich; dieser Umfang bietet keinen automatischen Reset.
Vor einer Migration bestehender Journale muss der Betreiber alle offenen
Operationen erfassen und klären.


Vor einem POST wird `INTENT` dauerhaft gespeichert. Nach Erhalt einer gültigen
Jobkennung folgt `PENDING`. Ein Antwortverlust, eine ungültige Antwort oder ein
Neustart mit gespeichertem `INTENT` ohne Jobkennung ergibt `UNKNOWN`. Das gilt
auch dann, wenn der Absturz möglicherweise vor dem POST passiert ist. Der
Vorgang wird nie automatisch erneut abgesendet. Bekannte Jobs werden nach einem
Neustart wieder gelesen. Fehlende Jobs (einschließlich HTTP 404), ungültige
Jobdaten und Lesefehler bleiben ungeklärt. Ein später wieder erreichbarer Job
kann erneut abgefragt werden. Alle Unterjobs müssen abgeschlossen sein; Fehler
in Unterjobs verhindern einen Erfolg. Terminale Ergebnisse heißen ausdrücklich
`JOB_SUCCEEDED` oder `JOB_FAILED`, nicht `INSTALLED` oder `ROLLED_BACK`.

Vor einem Update müssen lokale App, lokaler Build, ausgeschaltete automatische
Updates und angebotene Zielversion passen. Eine explizite Sicherungskennung
ist für Update und Restore Pflicht. Ihre Metadaten müssen die Ziel-App mit der
passenden bisherigen beziehungsweise wiederherzustellenden Version enthalten.
Backup und Restore beschränken den Request auf `local_sdui_ha`, leere Ordnerliste
und `homeassistant: false`. Backup-Metadaten beweisen noch keine Wiederherstellbarkeit.
Die Auflösung einer neuen Sicherungskennung aus Job und Backup-Inventar sowie
Bindung an den gesamten Updatevorgang sind Aufgaben des späteren Coordinators.

### Rechte und verbleibender Integrationsplan

Die offizielle Dokumentation sieht für diesen eigenen Ausführer
`hassio_api: true` und `hassio_role: manager` vor. Manager darf viele weitere
Systembereiche verwalten. Eine feste Zielprüfung in diesem Client verkleinert
nicht die Berechtigungen des Tokens. Eine spätere Paketkonfiguration soll
`homeassistant_api: false` verwenden und zusätzliche Host-/Docker-Rechte vermeiden.
Für die Quellbereitstellung wäre ein schreibbarer `local_apps`-Mount erforderlich,
der ebenfalls breiter als das SDUI-Unterverzeichnis ist. Solche Rechte und Mounts
werden mit diesem Codeumfang nicht eingerichtet.

Der geplante Gesamtprozess lautet:

1. Installierte Supervisor-Version und tatsächlich unterstützte API prüfen.
2. Verifizierten Kandidaten, Quellcommit, Paketdigest, unabhängige Policy und
   konkrete Freigabe an eine dauerhafte Transaktion binden.
3. Vorherige Quellen separat mit Digest sichern, passende App-Sicherung erzeugen
   und ihren Inhalt kontrollieren. Den alten Container-/Datenstand für eine echte
   Rücknahme belegen. Die Herkunft von 1.0.13 bleibt historisch ungeklärt.
4. Geprüfte Quellen innerhalb des festen lokalen App-Verzeichnisses bereitstellen.
   Der Verzeichnistausch braucht ein eigenes wiederaufnehmbares Journal. Danach
   Store neu laden und angebotene Version kontrollieren. Store-Reload betrifft
   auch andere Repository-Metadaten und ist eine spätere Liveaktion.
5. Update aufrufen, Jobkennung sichern und Job sowie Unterjobs verfolgen.
6. Nach Jobabschluss Appzustand, Version, funktionalen Healthcheck und Herkunft
   des tatsächlich gestarteten Codes prüfen. Die Info-API liefert keinen
   verlässlichen ZIP-Digest des laufenden Containers. Dafür ist ein separat
   geprüfter Build-/Laufzeitnachweis erforderlich.
7. Rücknahme gesondert freigeben, alte lokale Quellen wiederherstellen und die
   passende App-Sicherung zurückspielen. Beide Teilvorgänge müssen unabhängig
   protokolliert und abschließend geprüft werden. Bei ungeklärtem Auftrag stoppen.

Die Update-API aktualisiert auf die angebotene Version und ignoriert eine Version
im URL-Pfad. Die vorgelagerte Versionsprüfung allein verhindert keine konkurrierende
Quelländerung durch andere Werkzeuge. Vor Livebetrieb sind daher alleinige
Zuständigkeit für das Zielverzeichnis und zusätzliche Nachprüfungen zu belegen.
Die Dokumentation garantiert weder frei wählbare Idempotenzschlüssel noch eine
über Supervisor-Neustarts erhaltene Jobhistorie. Daher gibt es keine automatische
Wiederholung eines ungeklärten Schreibaufrufs und keine manuelle Journal-Löschung
als vorgesehenen Recovery-Weg.

Die Tests verwenden einen In-Memory-HTTP-Doppelgänger an der HTTPConnection-Grenze
und sperren Socket-Verbindungen. Sie prüfen Anfragepfade/-körper, Datenbegrenzung,
Redirect-Ablehnung, Antwortverlust, Journalfehler, neue Clientinstanzen,
Unterjobfehler, Freigaben und parallele Zugriffe. Ein echter HTTP-Server oder
installierter Supervisor wurde damit noch nicht geprüft.

Offizielle Referenzen, für den Plan am 16.11.2026 gelesen:

- [Supervisor-Authentifizierung und Rollen](https://contributors.home-assistant.io/apps/supervisor-api/)
- [App-Informationen](https://contributors.home-assistant.io/apps/supervisor-api/apps/)
- [Store und Updates](https://contributors.home-assistant.io/apps/supervisor-api/store/)
- [Backups und Teilwiederherstellung](https://contributors.home-assistant.io/apps/supervisor-api/backups/)
- [Supervisor-Jobs](https://contributors.home-assistant.io/apps/supervisor-api/supervisor/#jobs)
- [App-Konfiguration und Mounts](https://contributors.home-assistant.io/apps/reference/configuration/)

## Coordinator (U7k-3a): dauerhafte Install-/Rücknahme-Transaktion

`tools/ha_app_executor/coordinator.py` und `source_swap.py` verbinden die
bisherigen Bausteine zu einer Transaktion für das feste Ziel `local_sdui_ha`
(Ordner `/addons/local/sdui_ha`). Dieser Umfang ist weiterhin **nur Code**:
kein App-Paket, keine CLI-Anbindung, kein Bridge-Client, keine Liveeinrichtung
(folgt in U7k-3b, U7k-4b und dem Pilot U7k-5 mit eigenen Freigaben).

**Eingang.** Kandidat und Pin müssen aus der signaturprüfenden Release-Bridge
und der Eigentümerfreigabe stammen; der Coordinator prüft Kandidat gegen Pin,
Hostversion (`/core/info`) gegen `min_ha_version` und das ZIP mit
`verify_archive` gegen die **im Code gepinnte Policy** `POLICY` (aarch64,
Werte aus dem geprüften Release `v1.0.14`; Änderungen nur per PR). Die
Policy wurde gegen das echte Release-ZIP 1.0.14 (22 Dateien) geprüft.

**Vorbedingungen (nur lesen).** App lokal gebaut, `auto_update: false`,
Zustand `started`, angebotene Version gleich installierter Version (kein
offenes Update), Zielversion ungleich installierter Version und im **ganzen**
gemounteten App-Baum (`/addons`, auch versteckte Ordner, Tiefe ≤ 4) genau ein
Ordner mit Slug `sdui_ha`, nämlich `local/sdui_ha` (sonst `slug_ambiguous`). Eine aktive, nicht abgeschlossene Operation blockiert jede
andere (`operation_active`).

**Ablauf `install`** (Journal `/data/ops/<id>/tx`, jeder Schritt vor der Aktion):

1. `PREPARED`: bisherige Version und Inhaltsdigest des Live-Ordners festhalten.
2. App-Teilsicherung über `JournaledSupervisor`; die Sicherungskennung kommt
   ausschließlich aus der `reference` des erfolgreichen Jobs und wird im
   Backup-Inventar gegen App und bisherige Version geprüft (`BACKED_UP`).
3. Bisherigen Quellordner als Tar nach `/data/ops/<id>/prev-src.tar`
   (`SOURCE_SAVED`). Nötig, weil die automatischen Vollsicherungen den Ordner
   `addons/local` nicht enthalten (lesender HA-Befund 17.11.2026).
4. Quelltausch mit eigenem Journal: Paket nach `.sdui_ha.new-<id>`, Live-Ordner
   nach `.sdui_ha.old-<id>`, neuer Ordner nach `sdui_ha`, danach wird
   `.sdui_ha.old-<id>` gelöscht (`RETIRED`), aber nur wenn sein Inhalt exakt dem
   festgehaltenen Digest des alten Stands entspricht, der vorher gegen das Tar
   geprüft wurde (sonst bleibt er, Stopp mit `displaced_unexpected`). Grund:
   Supervisor sucht App-Konfigurationen im ganzen lokalen App-Baum, auch in
   versteckten Ordnern; ein verbliebener alter Ordner wäre eine zweite App mit
   Slug `sdui_ha`. Nach einem Absturz entscheidet Journal plus Dateisystem; jede
   andere Lage ergibt `swap_state_unknown` (`SWAPPED`). Restrisiko: ein
   selbstständiges Store-Neuladen des Supervisors genau im Sekundenfenster
   zwischen Bereitstellung und Löschen; die Prüfung der angebotenen Version fängt
   eine falsche Auswahl ab.
5. `POST /store/reload` (betrifft alle Repositories) und Prüfung der angebotenen
   Version (`RELOADED`); Abweichung → `STOPPED offered_version_mismatch`.
6. Update über `JournaledSupervisor` mit der Sicherungskennung (`UPDATED`).
7. Prüfung: Version = Pin, Zustand `started`, Ordnerinhalt = Paketinhalt
   (`INSTALLED`); sonst `VERIFY_FAILED`.

Ungeklärte Jobs (`PENDING`, `UNKNOWN`, `JOB_FAILED`) stoppen den Ablauf mit
Grund im Journal; ein erneuter Aufruf setzt fort, sendet aber nie einen
Schreibaufruf erneut. Es gibt keine automatische Rücknahme.

**Ablauf `rollback`** (gesonderte Freigabe, `operation_id` Pflicht, erst ab
`SWAPPED`): Quellen aus dem geprüften Tar über `.sdui_ha.back-<id>` zurücktauschen (Inhalt muss dem
festgehaltenen Digest entsprechen; der verdrängte Paketordner `.sdui_ha.rej-<id>`
wird anschließend gelöscht),
Store neu laden, App-Sicherung per Teilwiederherstellung zurückspielen, Version,
Zustand und Ordnerinhalt prüfen (`ROLLED_BACK`). **Bevor irgendetwas geändert
wird**, verlangt die Rücknahme einen geklärten Update-Job (nie gesendet oder
`JOB_SUCCEEDED`/`JOB_FAILED`, sonst `update_unresolved`), einen Live-Ordner mit
genau dem Paketinhalt dieser Operation und nach dem Update die Zielversion
(sonst `operation_superseded`, z. B. bei einer späteren Operation oder fremder
Änderung). Wurde nie ein Update gesendet (Stopp bei `offered_version_mismatch`),
entfällt die Teilwiederherstellung, damit keine App-Daten seit der Sicherung
verloren gehen. Die Wiederherstellungs-Journalbindung trägt Commit und Digest
der Transaktion; geprüft wird nur, dass die Sicherung die bisherige Version enthält.

**`abandon`** (gesonderte Freigabe): gibt eine aktive Operation frei, die vor dem
Quelltausch gestoppt ist (z. B. fehlgeschlagene Sicherung oder `source_changed`),
nur wenn der Sicherungsjob geklärt und das Tausch-Journal leer ist. Es wird nichts
gelöscht; die Sicherung bleibt in HA.

**`resolve`** (gesonderte Freigabe, Operations-ID als Option, U7k-8): Der
Supervisor entfernt beendete Update-Jobs; nach einem schnellen Build (Pilot
18.11.2026: ca. 13 s) liefert `GET /jobs/<id>` 404 und die Installation stoppt
mit `UNKNOWN`/`update_unknown` in Phase `RELOADED`, obwohl das Update gelaufen
ist. `resolve` beendet genau diesen Fall, ohne etwas an den Supervisor zu senden:
Voraussetzung ist eine bestätigte Job-ID (POST beantwortet) und dass `/jobs/info`
den Job (auch als Kindjob) nicht mehr führt (`update_running` sonst). Belege am
Ziel entscheiden: Version = Pin, `started` und Live-Ordner = Paketinhalt →
`JOB_SUCCEEDED`, danach die normale Prüfung bis `INSTALLED`; weiterhin die
bisherige Version → `JOB_FAILED`, danach ist `rollback` möglich; alles andere →
`resolve_refused` ohne Änderung. Ohne Job-ID (verlorene POST-Antwort) →
`resolve_job_unconfirmed`. Das ist eine Eigentümerentscheidung auf Zustandsbeleg,
kein Jobnachweis.

**Selbst abschließen (U8g, Version 0.3.1):** Der eindeutige Erfolgsfall wird jetzt
schon im `install` selbst erledigt. Endet der Update-Job mit `UNKNOWN`, prüft der
Ausführer im selben Lauf: Job-ID bestätigt, Job nicht mehr in `/jobs/info`, dann
bis zu 60 × 5 s auf `started` warten, danach Version = Pin, `started` und
Live-Ordner = Paketinhalt (dieselbe Prüffunktion wie `resolve`), zum Schluss noch
einmal „nicht gelistet“. Nur wenn alles zutrifft, gilt der Job als `JOB_SUCCEEDED`
und die Installation läuft bis `INSTALLED` weiter (Lauf endet `AUTO_DONE`, keine
`error`-Anzeige in HA). Es wird nichts erneut eingereicht. **Kein automatisches
`JOB_FAILED`:** steht noch die alte Version da, fehlt die Job-ID, ist der Job noch
gelistet oder passen Version/Ordner nicht, bleibt es bei `UNKNOWN`/`update_unknown`
und `resolve` (danach ggf. `rollback`) entscheidet wie bisher. Anlass: sdui-ha
(18.11.) und Spotify Flex (20.11.) endeten bei jeder Installation so.

Das Tar der alten Quellen wird nach dem Schreiben erneut gelesen und gegen den
festgehaltenen Inhaltsdigest geprüft (`source_archive_mismatch`). 

**Grenzen.** Kein Nachweis des tatsächlich laufenden Containerinhalts (nur
Version, Zustand, Ordnerinhalt). Was eine Teilsicherung einer lokalen App
genau zurückholt (Daten, Optionen, Image), ist im Pilot zu belegen. Der
Coordinator räumt Operationsverzeichnisse und Tar unter `/data/ops` nicht auf;
das ist eine eigene, freizugebende Aufgabe.

Tests: `tests/test_ha_app_coordinator.py` (HTTP-Doppelgänger an der
HTTPConnection-Grenze, temporäres `/addons/local` und `/data`, Sockets
gesperrt): Rundlauf install → rollback, Rücknahme bei ungeklärtem Update ohne jede Änderung abgewiesen, überholte Operation, `abandon` vor/nach dem Tausch, fehlende Freigabe, doppelter Slug,
`auto_update`/offenes Update, manipuliertes ZIP, ausstehende Sicherung ohne
erneutes Absenden, verlorene Update-Antwort (blockiert auch die Rücknahme),
parallele Operation, falsche angebotene Version mit anschließender Rücknahme,
Absturz nach jedem Transaktions-Schreibvorgang, Absturz zwischen den
Umbenennungen und vor dem Journaleintrag, unerwartete Ordnerlage, Symlinks;
`resolve`: verschwundener erfolgreicher Update-Job → `INSTALLED` und Rücknahme,
verschwundener erfolgloser Job → `JOB_FAILED` und Rücknahme, Job noch gelistet,
abweichende Belege, fehlende Freigabe/Operation/Job-ID, nicht anwendbare Phasen.

## App-Paket `mcp_app_executor` (U7k-3b)

`deploy/ha-app-executor/` (config.yaml, Dockerfile) und Einstieg
`python -m tools.ha_app_executor.app`. Der Simulator-Einstieg `__main__` bleibt
unverändert. Ein Merge installiert nichts; die Einrichtung auf dem Yellow ist ein
eigener, freizugebender Schritt (Quellstand per Commit und Prüfsummen, wie beim
Delivery-Ausführer).

- `startup: once`, `boot: manual`, `init: false`, kein Host-Netz, kein Ingress,
  `homeassistant_api: false`, `auth_api: false`, `hassio_api: true` mit
  `hassio_role: manager` (nötig für Sicherung, Store und Update; breiter als
  sdui-ha), einziges Mapping `addons` (rw) unter `/addons`; `/data` für Journale.
- Optionen: `action` (`check | install | rollback | abandon | resolve | status`), Pin
  (`version`, `source_commit`, `digest`), `operation_id`, `bridge_url`,
  `bridge_token` (Typ `password`). Pin bzw. Operations-ID in den Optionen ist
  die Freigabe des Eigentümers für genau diesen Lauf.
- `check`/`install` holen Kandidat und Artefakt ausschließlich über den
  Bridge-Weiterleiter (`/v1/projects/sdui-ha/...`); die Signatur prüft die
  Bridge, Digest, Paketvertrag und Policy prüft der Ausführer.
  `rollback`/`abandon`/`resolve`/`status` brauchen die Bridge nicht.
- Der Supervisor-Token kommt aus `SUPERVISOR_TOKEN`. Ausgabe ist eine JSON-Zeile
  mit festen Feldern; Tokens und App-Optionen werden nie ausgegeben oder
  gespeichert. Exit-Code 0 bei Endzustand, 2 bei ungeklärtem Zwischenstand
  (`PENDING`, `UNKNOWN`), 1 bei Stopp oder Fehler (`STOPPED`, `JOB_FAILED`, `VERIFY_FAILED`, `FAILED`).
- Basisimage per Digest gepinnt, nur Standardbibliothek, kein `RUN`; Tests
  prüfen Rechte, COPY-Liste und Import-Abschluss (`tests/test_ha_app_executor_package.py`).

- Mount: Der Typ `addons` wird wie beim SSH-Terminal unter `/addons` eingebunden;
  dort liegt der Live-Ordner als `/addons/local/sdui_ha` (Befund U7k-0). Der
  Coordinator durchsucht den ganzen eingebundenen Baum (ohne Tiefenbegrenzung,
  symbolische Ordnerverweise führen zu `addons_tree_unsafe`). Ein Test bindet den
  Mount-Pfad an `ADDONS_LOCAL`.
- Die Optionen bleiben nach einem Lauf gesetzt. Wiederholungen sind ohne Wirkung:
  `install` verweigert bei bereits installierter Zielversion, eine abgeschlossene
  Rücknahme oder `abandon` tut nichts mehr. Die Manager-Rolle kann Optionen
  anderer Apps lesen; der Ausführer fragt sie nicht ab und gibt sie nie aus.
  `bridge_url` ist LAN-HTTP (wie beim Delivery-Ausführer).

Offen: eigener Bridge-Client mit Token nur für `sdui-ha` und Weiterleiter-Route
(U7k-4b), Einrichtung der App und Pilot (U7k-5).

## Automatikmodus (U8a, Baustein B)

Standardaktion ist `auto`. Der Ausführer holt den freigegebenen Auftrag über den Weiterleiter
(`GET /v1/projects/<projekt>/job`, Quelle `ops/jobs/<projekt>.json` in `fab242/MCP`; **der Merge ist
die Freigabe**) und führt ihn aus. Die Optionen ändern sich pro Lauf nicht mehr; gestartet wird die
App per HA-Werkzeug (`ha_manage_app` → `start`), das Ergebnis steht als eine JSON-Zeile im Protokoll.

- Ein Auftrag mit Seiteneffekt (`install`, `rollback`, `resolve`, `abandon`) läuft je `job_id`
  höchstens einmal (`/data/jobs_done.json`); `check`/`status` dürfen wiederholt laufen. Ein `PENDING`
  wird nicht verbucht, der nächste Start setzt dieselbe Transaktion fort.
- `bridge_token` leer: Der Ausführer erzeugt einmalig ein eigenes Token in `/data/bridge_token` (0600)
  und gibt nur dessen SHA-256 als `bridge_client_sha256` aus. Genau dieser Wert gehört in die
  Client-Liste der Bridge – kein Geheimnis verlässt Home Assistant.
- Die manuellen Aktionen bleiben als Rückfallebene unverändert.

## Ziele (U8e, Version 0.3.0)

Der Ausführer bedient feste Ziele aus `tools/ha_app_executor/targets.py`; ein Lauf wechselt mit
`targets.use(name)` alle Ziel-Einstellungen (Projekt, Repo, Slug, Live-Ordner, Suchwurzel,
Paketvertrag, Policy, Journalverzeichnisse, Sicherungsname, Wartezeit) und stellt sie danach zurück.

| | `sdui-ha` | `ha-spotify-flex-app` |
|---|---|---|
| Quelle | `fab242/SDUI` | `fab242/ha-spotify-flex-app` |
| Supervisor-Slug | `local_sdui_ha` | `local_spotify_flex` |
| Live-Ordner | `/addons/local/sdui_ha` | `/addons/spotify_flex` |
| Suchwurzel für doppelte Slugs | `/addons` | `/addons` |
| Paket | `config.yaml`, `build.yaml`, `Dockerfile`, `bootstrap.py`, `app/**/*.py` | ganzer App-Ordner, max. 8 Pfadteile, ohne `__pycache__`/`*.bak*`; Pflicht: `config.yaml`, `build.yaml`, `Dockerfile`, `rootfs/etc/s6-overlay/s6-rc.d/init-flex/up-script`, `rootfs/opt/flex/flex/server.py` |
| Journale | `/data/ops`, `/data/sdui-ha-target` (unverändert) | `/data/ops-ha-spotify-flex-app`, `/data/ha-spotify-flex-app-target` |
| Wartezeit Update | 60 min | 120 min (Build OwnTone/go-librespot); verschwundener Job: Selbstabschluss (0.3.1), sonst `resolve` |
| Policy | sdui-ha 1.0.15 | Spotify Flex 1.17.6 (Prüfkopie `tests/fixtures/spotify_flex_1_17_6/`) |

Die Policy pinnt `config.yaml` (ohne Version), `build.yaml` und `Dockerfile` byte- bzw. inhaltsgenau.
Ändert ein Release eine dieser Dateien (z. B. neue Option), braucht der Ausführer vorher eine neue Policy (PR).

- **Automatik:** `auto` geht alle Ziele in fester Reihenfolge durch; Projekte, die die Bridge für diesen
  Client ablehnt, werden übersprungen. Ausgabe: `result` (`AUTO_DONE`, `NO_JOB`, `PENDING`, `FAILED`) und
  `jobs` mit je einem Eintrag (`project`, `result`, `job_id`, …) pro Ziel mit Auftrag. Lehnt die Bridge alle
  Ziele ab, lautet das Ergebnis `FAILED`/`bridge_forbidden` mit `bridge_client_sha256` (zum Freischalten).
- **Manuell:** neue Option `target` (Standard `sdui-ha`) wählt das Ziel für `check`/`install`/`rollback`/…
- Nach Installation oder Rücknahme von Spotify Flex ist ein HA-Neustart nötig (die App kopiert ihre
  Integration); das ist nicht Teil des Ausführers und braucht eine eigene Freigabe.
