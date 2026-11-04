# MCP – Status

## Nachgewiesener Anfangsstand (04.11.2026)
- Privates Fach-Repository: `fab242/MCP`.
- Ursprüngliches `main`: Initial-Commit mit einer kurzen `README.md`.
- Dokumentationsbasis wird in einem separaten Pull Request vorgeschlagen.
- Welche MCP-Server und verbundenen Berechtigungen real vorliegen, ist in diesem Repository noch **nicht dokumentiert oder verifiziert**.

## Prüfkriterien für weiteres Onboarding
- Zentrale Projektregistrierung auf `main` bestätigt (separater PR).
- Projektdokumentation auf Fach-`main` bestätigt (separater PR).
- ChatGPT-/Claude-Projektanweisung einmalig manuell hinterlegt und aktiven Regelabruf geprüft.

## Sicherheit
Keine produktiven Änderungen, Installationen oder Geheimnisse als Bestandteil dieses dokumentarischen Onboardings.

## Private Release Contract v1 – PR-Vorschlag

- Schema, Beispielmanifeste und lokaler Validator werden in einem separaten PR geprüft; erst nach eigenständiger Merge-Freigabe Teil von main.
- Produktive Release Bridge, HA-Updater, GHCR-Registry-Anmeldung und Unraid-Updateprüfung werden nicht eingerichtet.
- Die lokalen Offline-Tests sind nicht mit einem produktiven End-to-End-Test gleichzusetzen. Den CI-Status des PR separat prüfen.

## Nachweis 04.11.2026 – Phase 1 gemergt; Phase 2 als PR-Vorschlag

- PR #2 ist bereits in main enthalten. Release Contract v1 und GitHub-PR-CI liegen vor; ihre bisherigen Tests liefen erfolgreich.
- Der Phase-2-Code wird **nur** auf einem neuen Branch zur PR-Prüfung vorgeschlagen; weder GitHub-App-Zugang noch Bridge-Service ist eingerichtet.
- Tests der Bridge dürfen ausschließlich offline mit Testdaten laufen. Eine echte positive Sigstore-Integration mit einer autorisierten GitHub-Release-Signatur sowie HA-/Unraid-Live-Tests stehen aus und sind **nicht** als bestanden gemeldet.

## Aktueller Stand 04.11.2026 – nach Merge von PR #3 / PR #4 zum Test vorgeschlagen

- Die vorherigen Abschnitte dokumentieren historische Plan-/PR-Stände. Tatsächlich sind PR #2 (Release Contract v1) und PR #3 (Read-only Bridge v1) auf `main` gemergt und ihre damaligen PR-CI-Läufe erfolgreich.
- PR #4 ergänzt nur den **echten kryptografischen Positiv-/Negativtest** mit öffentlich signiertem Testartefakt. Das erfolgreiche reale Testergebnis muss erst in diesem PR verifiziert werden; es wird nicht vorausgesetzt.
- Kein installierter Bridge-Dienst, keine aktive GitHub App, kein eigener privater Release-Signer und keine installierten HA-/Unraid-Updatekanäle aus diesem Code nachgewiesen.

## Current verified code state – private Sigstore pilot proposal (04.11.2026)

- PR #2 (release contract), PR #3 (read-only bridge) and PR #4 (real public Sigstore positive/negative verification) are merged into main; the PR #4 CI run passed 70 tests.
- This PR #5 proposes *code only*: manually dispatched signer (no automatic trigger), offline draft manifest builder/verifier and synthetic fixture with guard tests.
- No sign run, public Rekor/Fulcio log event, tag, GitHub Release, private GitHub App/secret, installed Bridge, HA or Unraid update is authorized or known to have occurred from this PR.
- Actual private-identity signing, its public log side-effects and complete private Release Bridge E2E verification **remain outstanding**.
