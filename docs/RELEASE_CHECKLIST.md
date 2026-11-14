# Release-Checkliste (signierte Releases, Owner-Schritte)

**Geltungsbereich und Stand:** Abgeleitet aus `docs/RELEASE.md` des Repos `fab242/flex-lyrics-aligner`
(main `6b601c6`, Zielart Unraid-Container, OCI-Image). Delivery (HA-Integration, ZIP) hat dieselbe
Struktur, aber eigene Workflow-Eingaben und ein eigenes Ruleset-Verhalten; vor dem ersten Einsatz dort
`docs/RELEASE.md` von Delivery gegenlesen und diese Liste anpassen. Diese Datei ersetzt keine Freigabe:
jeder Schritt mit Wirkung nach außen bleibt eine eigene, ausdrückliche Entscheidung des Eigentümers.

Ziel: weniger Kopierfehler und weniger Einzelbefehle, **ohne** eine Kontrolle zu entfernen. Bleiben müssen
die externe Ed25519-Freigabe (Schlüssel und Passphrase nur beim Eigentümer), das Tag-Ruleset, die getrennte
Zustimmung zu öffentlichem Push und öffentlichem Rekor-Eintrag und der gepinnte Kandidat in der Bridge.

## Einmalig vorbereiten
| Was | Wo | Befehl / Prüfung |
|---|---|---|
| Werkzeuge vorhanden | Terminal, in dem signiert wird | `command -v python3 git openssl; python3 --version; openssl version` – nötig: Python ≥ 3.9 (Helfer und Aligner-`release_tools` mit 3.9 geprüft), git, OpenSSL ≥ 3.0 |
| Öffentlichen Schlüssel ablegen | neben dem Schlüssel, Rechte 600 | `openssl pkey -in <approver.pem> -pubout -out <approver.pub.pem>` (fragt die Passphrase) |
| Fingerprint vergleichen | selbes Terminal | `python3 -c "import hashlib,subprocess;d=subprocess.run(['openssl','pkey','-pubin','-in','<approver.pub.pem>','-outform','DER'],capture_output=True,check=True).stdout;print(len(d),d[:12].hex(),hashlib.sha256(d[12:]).hexdigest())"` muss `44 302a300506032b6570032100 <Fingerprint>` ausgeben, Fingerprint = `TRUSTED_APPROVER_ED25519_PUBLIC_KEY_SHA256` in `release_tools/lib.py` des Projekt-Repos. Nicht `… \| tail -c 32 \| sha256sum` verwenden: im Unraid-Terminal lieferte das einen leeren Hash (`e3b0c442…b855`) |
| Repo-Zugang | GitHub (Browser) | Fein-PAT nur lesen (Contents: read), nur die Release-Repos und `MCP`, mit Ablaufdatum; nur im Passwortmanager. git ohne Credential-Helper nutzen (`git -c credential.helper= …`), Token bei der Abfrage als Password einfügen. Ein 403 „Write access … not granted“ heißt: Repo fehlt im Token |
| Helfer bereitstellen | Signier-Terminal | `tools/release_approve.py` aus einem MCP-Checkout auf dem gemergten Commit kopieren (Rechte 600) und den SHA-256 mit dem Wert aus dem PR vergleichen (`sha256sum -c`). Die Datei braucht nur die Standardbibliothek und läuft allein (`python3 release_approve.py …`) |

### Einrichtung auf Unraid (Ist-Stand, 13.11.2026)
| Pfad (alle `drwx------ root`) | Inhalt |
|---|---|
| `/mnt/disk1/secure/delivery-release-approver/` | `approver-ed25519.pem` (verschlüsselt), `approver.pub.pem` |
| `/mnt/disk1/secure/release-approve/` | `release_approve.py`, `release_approve.py.sha256`, `work/` (je Lauf ein Unterordner, danach löschen) |
| `/mnt/disk1/secure/release-checkouts/` | git-Klone je Projekt (`flex-lyrics-aligner/`, `MCP/`; Delivery beim ersten Delivery-Release) |

**Jeder Terminal-Block beginnt mit** `export GIT_PAGER=cat PAGER=cat; umask 077`:
- Ohne `umask 077` legt die Unraid-Shell neue Dateien für alle schreibbar an (`drwxrwxrwx`); falls passiert: `chmod -R go-rwx <ordner>` (git bleibt sauber).
- Ohne Pager-Abschaltung öffnet git `less` (auch bei leerer Ausgabe); eingefügte Folgezeilen landen dann als Tastendrücke im Pager. Mit `q` verlassen und den Block erneut ausführen.

Kein Container mountet diese Ordner. *Tools → New Permissions* bzw. *Docker Safe New Perms* setzen Rechte zurück; vor jedem Lauf `ls -ld` prüfen.

## Ablauf je Release
| # | Schritt | Ort | Hinweis / Prüfung |
|---|---|---|---|
| 1 | Version im Code stimmt (`aligner/__init__.py` bzw. `manifest.json`), Änderungen gemergt | GitHub | Tag muss `v<VERSION>` heißen und zur Version passen |
| 2 | Leichtgewichtiges Tag `v<VERSION>` auf den freigegebenen Commit setzen (Verfahren T1, U7b) | Unraid-Terminal | `git tag v<VERSION> <SHA>`, dann Push über den Deploy-Key des Projekts (`GIT_SSH_COMMAND` mit `/mnt/disk1/secure/release-tag-keys/<repo>_ed25519` und `known_hosts`; Passphrase wird abgefragt). Tag-Erstellung ist für Agenten und Nutzerkonten gesperrt; nur der Deploy-Key ist im Ruleset `refs/tags/v*` ausgenommen. Prüfung: `git cat-file -t refs/tags/v<VERSION>` muss `commit` ausgeben; die Push-Meldung „Bypassed rule violations … creations being restricted“ ist erwartet. Ein Hilfs-Workflow oder das Umschalten des Rulesets entfällt.
| 3 | Kandidat starten: Actions → `release-candidate.yml`, **Ref = der Tag** (Reiter „Tags“) | Browser | Eingabe `push_ack` = `AUTHORIZE_PUBLIC_ALIGNER_CANDIDATE_<voller 40-stelliger SHA>` (separate Zustimmung). Warten, bis `logic`, `push`, `e2e`, `report` grün sind; Digest aus dem `report`-Job notieren |
| 4 | Sauberen Checkout auf genau diesen Commit anlegen | Signier-Terminal | `git -c credential.helper= fetch --tags origin`, `git checkout -q --detach <SHA>`, `git status --porcelain` muss leer sein, `git cat-file -t refs/tags/v<VERSION>` = `commit` |
| 5 | **Freigabe erzeugen und signieren** (15-Minuten-Fenster beginnt hier) | Signier-Terminal | `python3 <pfad>/release_approve.py --repo-dir <checkout> --tag v<VERSION> --commit <SHA> --digest sha256:<…> [--release-id <DRAFT_ID> --asset-id <ASSET_ID>] --key <approver.pem> --pub <approver.pub.pem> --work-dir <arbeitsordner>` (Unraid: Pfade siehe oben; im MCP-Checkout alternativ `python3 -m tools.release_approve …`). Das Programm prüft Checkout, Tag, gepinnten Fingerprint, verlangt die erneute Eingabe des Tags, lässt `openssl` nach der Passphrase fragen, prüft die Signatur lokal und gibt drei öffentliche Werte aus. **ZIP-Releases** (z. B. spotify-flex): `--release-id` und `--asset-id` des Draft-Releases und des hochgeladenen ZIP-Assets sind Pflicht und werden mitsigniert; bei Container-Releases (Aligner) beide weglassen |
| 6 | Release-Lauf: Actions → `release.yml`, **Ref = der Tag** | Browser | Fünf Eingaben: `image_digest`, `public_log_ack` = `I_AUTHORIZE_PUBLIC_SIGSTORE_LOG` (nur nach separater Zustimmung, unumkehrbarer öffentlicher Rekor-Eintrag), `approval_payload_b64`, `approval_signature_b64`, `approval_public_key_b64`. Felder nach dem Einfügen zurücklesen, bevor abgeschickt wird. Erst nach Schritt 5 und innerhalb der 15 Minuten |
| 6a | Arbeitsordner leeren | Signier-Terminal | nach dem Start des Laufs: `rm -rf <arbeitsordner>/release-approve-*` (enthält nur öffentliche Werte) |
| 7 | Prüfen und veröffentlichen | Browser | Lauf grün (`authorize`, `sign`, `verify`); Artefakt `…-signed-verified` laden; Release auf dem Tag anlegen, `release-manifest.json` und `release-manifest.sigstore.json` anhängen |
| 8 | Bridge-Kandidat eintragen | Unraid-Terminal | Sicherung von `bridge-policy.toml`, Block mit Version, Quellcommit, Digest ergänzen, mit `load_settings` prüfen, Neustart in der Reihenfolge Bridge → Planer → Weiterleiter; `update_check` muss Pin und Release als identisch zeigen |
| 9 | Installieren (eigene Live-Freigabe) | Unraid-Terminal | Ausführer `check`, dann `install` mit Version, Quellcommit und Digest als Argumenten; danach `check` = `IDENTICAL`, Gesundheit und Planer-Drift prüfen; Rollback ist über `rollback` möglich |

**Browser-Schritte bei ZIP-Releases (Draft, Artefakt, Veröffentlichung):**
- Release anlegen und ändern ist für Agenten über die API gesperrt (HTTP 403); Draft, Uploads und Veröffentlichung macht der Eigentümer im Browser. Der Draft ist für die API erst nach dem Speichern sichtbar.
- Draft anlegen: Releases → „Draft a new release“, vorhandenen Tag wählen, ZIP hochladen, „Save draft“. Danach Release-ID und ZIP-Asset-ID lesen; sie gehen als `--release-id`/`--asset-id` in Schritt 5.
- Die Bearbeiten-Adresse des Drafts (`…/releases/edit/untagged-<id>`) ändert sich nach jedem Speichern; die aktuelle Adresse immer aus der Releases-Seite nehmen.
- Nach grünem Lauf: Artefakt `…-signed-verified` laden (Agenten erreichen den Speicherhost nicht), entpacken, `release-manifest.json` und `release-manifest.sigstore.json` im Draft hochladen, speichern, erst dann veröffentlichen. Danach per API Assets und Digests gegenprüfen.

Nur **Schritt 5 bis 6** stehen unter Zeitdruck (höchstens 15 Minuten zwischen Signatur und Start des Laufs). Alles
andere kann ohne Eile erledigt werden. Schritt 5 kann beliebig oft wiederholt werden; jede Freigabe hat eine neue
Einmalzahl und gilt nur für diesen Tag, Commit und Digest.

## Typische Fehlerbilder
- **Jobs übersprungen:** Eingabe nicht zeichengenau (verstecktes Zeichen beim Einfügen), oder der Workflow wurde auf `main` statt auf dem Tag gestartet (Reiter „Tags“ wählen).
- **`DENIED … not the approved commit`:** Checkout steht auf einem anderen Commit; Schritt 4 wiederholen.
- **`DENIED … fingerprint pinned`:** falsche Schlüsseldatei oder falsches Projekt; nicht weitermachen.
- **Freigabe abgelaufen:** Schritt 5 erneut starten, dann Schritt 6 sofort.
- **Probelauf ohne Signatur:** Schritt 5 mit zusätzlichem `--dry-run` starten. Das Programm führt alle Prüfungen aus (Checkout, Tag, gepinnter Fingerprint, Payload) und endet mit „DRY RUN OK“, ohne Tag-Abfrage, Passphrase, Signatur oder Ausgabewerte. Ohne `--dry-run` erzeugt das Eintippen des Tags plus Passphrase eine echte, 15 Minuten gültige Freigabe (nicht benutzen, ablaufen lassen).
- **Digest ändert sich zwischen Kandidat und Release-Lauf:** abbrechen; der Workflow prüft das ohnehin und verweigert.

## Was das Hilfsprogramm bewusst nicht tut
Es lädt nichts hoch, startet keinen Workflow, veröffentlicht nichts, liest den privaten Schlüssel nie selbst und
kennt die Passphrase nicht (nur `openssl` fragt danach). Es hat keine Option, die Bestätigung zu überspringen.
Seine Ausgabe enthält nur öffentliche Werte; die Ergebnisdatei liegt in einem Ordner mit Rechten 700.
