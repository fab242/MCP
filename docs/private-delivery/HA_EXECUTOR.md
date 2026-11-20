# HA-Ausführer (U3a) – Einmal-App für Home Assistant

**Nur Code und Offline-Tests. Nichts ist installiert; ein Merge installiert nichts.**
Live-Vorbereitung (U3b) und Pilotlauf (U3c) brauchen je eine eigene HA-/Unraid-Live-Freigabe.

**Projekte:** `Delivery` (`custom_components/delivery`) und `spotify-flex` (`custom_components/spotify_flex`, ab App-Version 0.2.0). Jedes Projekt hat eigenen Ordner, eigene Zustandsdatei und eigene Sicherungen. Neue Projekte nur per geprüfter Code-Änderung in `core.TARGETS`.

## Zweck

Der Ausführer bringt genau ein vom Eigentümer gepinntes, signaturgeprüftes Release in einen fest
verdrahteten Integrationsordner. Pilot: `Delivery` → `custom_components/delivery`.

```
Eigentümer (HA-Oberfläche: Pin eintragen, App starten)
        │
HA-App mcp_update_executor ──GET──▶ Weiterleiter (Unraid, LAN-Port) ──▶ Bridge 127.0.0.1:8765
        │                                                        (Sigstore-Prüfung, Operator-Pin)
        ▼
/config/custom_components/delivery   (alt → /config/.mcp-update/backup/…)
```

## Bestandteile

| Pfad | Inhalt |
|---|---|
| `tools/ha_executor/core.py` | Pin, Kandidatenprüfung, ZIP-Prüfung, Ordnertausch, Rücknahme |
| `tools/ha_executor/client.py` | Bridge-Client: zwei feste GET-Pfade, kein Proxy, keine Redirects |
| `tools/ha_executor/__main__.py` | Einmal-Lauf: Optionen lesen, handeln, eine JSON-Zeile ausgeben |
| `tools/bridge_forwarder/` | schmaler Weiterleiter vor der Loopback-Bridge |
| `deploy/ha-executor/` | App-Paket (`config.yaml`, `Dockerfile`) |

Alles nur Python-Standardbibliothek. Das Dockerfile nutzt das per Digest gepinnte Basis-Image und
installiert nichts.

## Freigabe und Sicherheit

- **Freigabe = Pin des Eigentümers.** Projekt, Version, Commit und SHA-256 werden in den
  App-Optionen in der HA-Oberfläche eingetragen. Die App hat keinen eingehenden Port, keinen
  Supervisor- oder HA-API-Zugriff und ist aus dem Chat nicht steuerbar. Abweichung vom U0-Plan:
  Im Piloten ersetzt diese Eigentümer-Aktion die Gateway-Passphrase.
- **Doppelter Pin.** Die Bridge liefert nur den Kandidaten, den ihr eigener Operator-Pin erlaubt;
  die App verlangt, dass er in Projekt, Repository, Commit, Version, Zieltyp und Digest ihrem Pin
  entspricht.
- **Integrität hängt am SHA-256**, nicht am Transport. Das ZIP wird vollständig im Speicher
  geprüft, bevor etwas geschrieben wird: Digest, Anzahl und Größen, nur sichere relative Namen,
  keine Symlinks, keine Verschlüsselung, keine Duplikate (auch nicht in anderer Schreibweise),
  keine Bytecode-, Schlüssel- oder Skriptdateien, `manifest.json` mit passender Domain und Version.
- **Feste Ziele.** Die Projektliste steht im Code (`core.TARGETS`). Geschrieben wird nur unter
  `custom_components/<domain>` und `.mcp-update/`; Symlinks in diesen Pfaden führen zum Abbruch.
- **Tausch in zwei Umbenennungen** auf demselben Dateisystem. Scheitert die zweite, wird der alte
  Ordner zurückgestellt. Vor dem Tausch wird die neue Sicherung als `pending` vermerkt, der bisherige
  Rücknahmepunkt bleibt dabei erhalten. Bricht ein Lauf zwischen den Umbenennungen ab, verweigert
  der nächste `install` (`interrupted_install_run_rollback`); `rollback` stellt den alten Ordner zurück.
- **Löschen nur echter Ordner.** Staging und Sicherungen werden nur entfernt, wenn sie echte
  Verzeichnisse mit dem strengen Namensmuster sind; Symlinks werden nie verfolgt. Aufräumen ist
  nachrangig und lässt einen gelungenen Tausch nie scheitern. Es bleiben je die letzten drei
  Sicherungen und die letzten drei bei einer Rücknahme ersetzten Ordner.
- **Kein Neustart.** Den HA-Neustart löst der Eigentümer selbst aus; nach `INSTALLED` meldet die App
  immer `restart_required: true`.
- **Grenze:** Die Kandidatendaten kommen unverschlüsselt über das LAN. Ein Angreifer dort kann nicht
  ändern, was installiert wird (Digest-Pin), könnte aber die Mindestversion von HA fälschen. Die
  Signatur prüft die Bridge, nicht die App.
- **Ausgabe:** genau eine JSON-Zeile mit festen Codes; das Token erscheint nie.

## Aktionen

| `action` | Wirkung |
|---|---|
| `check` | lädt und prüft das Release, vergleicht bytegenau mit dem installierten Ordner, schreibt nichts |
| `install` | wie `check`, tauscht bei Abweichung den Ordner; identischer Stand → `ALREADY_INSTALLED` |
| `rollback` | stellt den beim letzten `install` gesicherten Ordner zurück (einmalig) |

## Weiterleiter

Läuft im Netz-Namespace der Bridge (gepinntes Python-Image, Quellstand read-only), leitet nur
`GET /v1/projects/<Projekt>/candidate` und `…/releases/<Version>/artifact` für die Projekte aus
`FORWARDER_PROJECTS` an `127.0.0.1:<Bridge-Port>` weiter. Ohne formal gültigen Bearer erreicht
nichts die Bridge; ob der Bearer gilt, entscheidet die Bridge (eigener Client-Eintrag nur für
`Delivery`).

Höchstens 16 offene Verbindungen und 4 gleichzeitige Weiterleitungen, Antworten bis 8 MiB.

**Restrisiko:** Ein Gerät im Heimnetz kann den Weiterleiter durch viele Verbindungen kurzzeitig
blockieren (kein Schaden an Daten). HTTP im Heimnetz. Token und privater Code sind dort mitlesbar; eine Manipulation
scheitert am Digest-Pin. Der Port wird nur an die LAN-Adresse von Unraid gebunden.

## Zusammenbau der App (U3b)

Der Build-Kontext einer lokalen HA-App ist ihr eigener Ordner. Für `/addons/local/mcp_update_executor/`
werden aus **einem** gemergten Commit kopiert: `deploy/ha-executor/config.yaml`,
`deploy/ha-executor/Dockerfile` und `tools/ha_executor/` (als `tools/ha_executor/`), jeweils mit
SHA-256-Vergleich.

## Tests

`python -m unittest tests.test_ha_executor tests.test_bridge_forwarder` (43 Tests, nur temporäre
Ordner und Loopback). Abgedeckt: bösartige Archive, falscher Digest, abweichender Kandidat,
Abbruch mitten im Tausch und zwischen den Umbenennungen, Symlinks (auch in Staging und
Sicherungen), manipulierte Zustandsdatei, Rücknahme, Redirects, Übergrößen, Verbindungsgrenze.
Ein unabhängiges Review (11.11.2026) ist eingearbeitet. Nicht belegt: echter Lauf in Home Assistant, Verhalten des Supervisors beim Bauen
und Einbinden, Weg über das LAN.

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
