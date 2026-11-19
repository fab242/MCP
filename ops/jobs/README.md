# Freigegebene Ausführer-Aufträge (U8a, Baustein A)

Eine Datei `<projekt>.json` pro Projekt (z. B. `sdui-ha.json`) auf `main` ist der
freigegebene Auftrag für den zuständigen Ausführer. **Der Merge des PR, der die Datei
anlegt oder ändert, ist die Freigabe** (Klick-Freigabe nach `shared/COMMON_AI_RULES.md`).

Die Bridge liest die Datei über die GitHub-App (nur lesen) und liefert sie unter
`GET /v1/projects/<projekt>/job` aus. Für `check` und `install` löst sie dazu den
Kandidaten über den signierten Release-Weg auf; ein Auftrag kann daher höchstens auf
ein anderes **signiertes** Release desselben Projekts zeigen. Hat der Betreiber noch
einen TOML-Pin, muss der Auftrag dazu passen (sonst `409 job_pin_conflict`).

Ausführer führen einen Auftrag mit derselben `job_id` höchstens einmal aus
(`check` und `status` dürfen wiederholt laufen). Für einen neuen Lauf eine neue
`job_id` vergeben.

| Feld | Inhalt |
|---|---|
| `job_schema` | `1` |
| `job_id` | 8–64 Zeichen `a-z0-9-`, eindeutig je Auftrag |
| `project_id` | muss dem Dateinamen entsprechen |
| `action` | `check`, `install`, `rollback`, `resolve`, `abandon`, `status` |
| `version`, `source_commit`, `digest` | Pin des signierten Releases |
| `target`, `artifact_name` | wie im Release-Manifest |
| `operation_id` | bei `rollback`/`resolve`/`abandon` 32 Hex-Zeichen (App-Ausführer: Pflicht; Integrations-Rollback: leer), sonst leer |

Keine Geheimnisse in diese Dateien schreiben. Beispiel: `sdui-ha.json.example`.
