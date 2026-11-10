# athena – lokaler End-to-End-Test

Datum: 2026-11-10 · Branch: `main` (d645ced) · Semester-Datei: `athena/semesters/ws26.yaml` (neu, nicht committet)

## Übersicht

| Schritt | Ergebnis | Beobachtung |
|---|---|---|
| 1. Vorbereitung | ⚠️ | `uv sync` ok, 84/84 Tests grün, ruff ok. Ohne exportierte `ATHENA_TEST_DATABASE_URL` werden 23 DB-Tests still übersprungen. Alle `ATHENA_*` in `.env` gesetzt (außer optional `ATHENA_HEALTHCHECK_URL`). |
| 2. Semester-Datei | ⚠️ | `ws26.yaml` aus `~/Documents/modules` erstellt, `sync-semesters` ohne Fehler (5 Module, 148 Items). TGI (2-Wochen-Rhythmus) und GKI (unregelmäßig) sind nicht abbildbar; TI braucht zwei Module (zwei ILIAS-Kurse). |
| 3. Ein Kurs (`os`) | ❌→✅ | Login (PFERD + TOTP) ok, 51 Dateien. **Bug:** mit relativem `ATHENA_DATA_DIR=data` landen Downloads in `data/data/ws26/os`, Indexer findet 0 Dateien. Mit absolutem Pfad ok: 42 Dateien extrahiert, 1 PDF ohne Text, Blatt 1+2 korrekt erkannt. |
| 4. Alle Kurse | ⚠️ | 5 Kurse in 15 min, keine Fehler, 409 Dateien. Blatt-Erkennung mit falsch-positiven (Übungsfolien) und falsch-negativen (`loesungXX.pdf`); 14 Scans ohne Text (eigene Abgaben). `due_at` passt für OS/RO zur YAML. |
| 5. Suche | ⚠️ | Stemming/Komposita gut (Prozess/Prozesse, kontextfreie/n). Probleme: zerlegte Umlaute (`f ¨ur`) auf ~1.130 Seiten, Duplikate dominieren Trefferlisten, Related-Work-Paper verdrängen Folien. |
| 6. Connector | ⚠️ | `/health` ok, `/mcp` ohne/mit falschem Token → 401, alle 5 Tools funktionieren über JSON-RPC. `claude -p` verbindet (`athena: connected`), CLI aber nicht eingeloggt → echte Claude-Antworten noch offen. `open_assignments` zeigt abgelaufene + alte DT-Blätter. |
| 7. Telegram | ⚠️ | Alle 8 Befehle beantwortet, keine Fehler im Log; `/abgabe os 1` korrekt gespeichert (Event `sheet_submitted`). **Bot-Token im Log** (F2) und `/offen` mit 16 Zeilen (F3) – Fixes lokal getestet, danach wieder verworfen. |
| 8. Docker-Stack | ✅ | Images bauen (BuildKit/buildx nötig), alle 4 Container starten, `/health` ok, `/mcp` ohne Token 401, `./data` für uid 1000 beschreibbar, mit (inzwischen verworfenem) F2-Fix 0 Token-Treffer in `docker compose logs`. Worker-Crawl lief an, Lauf vom Nutzer abgebrochen; Morgen-Nachricht und Intervall-Crawl nicht getestet. |

## Gefundene Fehler

### F1 – Relativer `ATHENA_DATA_DIR` verdoppelt den Pfad (hoch)
- **Repro:** `.env` wie `.env.example` (`ATHENA_DATA_DIR=data`), `uv run python -m athena crawl --module os`.
- **Ergebnis:** Dateien in `data/data/ws26/os/…`; Log `files indexed added=0`, Warnung
  `directory does not match a module … dir=data/ws26`.
- **Ursache:** `athena/src/athena/ilias/crawl.py:43` setzt `output_dir = data_dir / sem / mod`
  (relativ, enthält schon `data/`), `crawl.py:54` setzt zusätzlich `working_dir = data_dir`;
  PFERD löst `output_dir` relativ zu `working_dir` auf. In Docker unauffällig, weil
  `/data/files` absolut ist.
- **Fix:** existiert bereits auf `origin/fix/athena-relative-data-dir` (`data_dir.resolve()` +
  Regressionstest) – noch nicht gemergt.

### F2 – Telegram-Bot-Token landet im Log (hoch, Sicherheit)
- **Repro:** `uv run python -m athena bot` → Logzeilen
  `HTTP Request: POST https://api.telegram.org/bot<TOKEN>/getMe "HTTP/1.1 200 OK"`, bei Long
  Polling fortlaufend `getUpdates`.
- **Ursache:** `httpx`-Logger auf INFO (Logging-Setup in `olymp_shared`/athena setzt kein Level
  für `httpx`). Betrifft auch `athena-bot` in Docker (`docker compose logs`) und Alerts aus dem Worker.
- **Fix (lokal getestet, wieder verworfen):** `shared/src/olymp_shared/logging.py` setzt den `httpx`-Logger
  auf mindestens WARNING; Test in `shared/tests/test_shared_config.py`. Im Docker-Stack verifiziert.
  Für einen PR noch offen: Branch anlegen. **Das Token stand bereits in lokalen Logs → in
  @BotFather rotieren**, falls Logs irgendwo gespeichert/geteilt wurden.

### F3 – Blätter ohne Frist bleiben für immer „offen“ (hoch, UX)
- **Repro:** `/offen` bzw. MCP `open_assignments` nach dem Crawl: 11× DT (SS26), 2× GKI, 1× TGI
  „Abgabe unbekannt“, auch am 01.03. und 29.03.2027.
- **Ursache:** `athena/src/athena/assignments.py:94` – `(Item.due_at.is_(None)) | (Item.due_at >= now)`.
  Module ohne Rhythmus (DT als Altmaterial, TGI, GKI) erzeugen Blätter ohne `due_at`.
- **Fix (lokal getestet, wieder verworfen; Wunsch des Nutzers):** `/offen` zeigt pro Modul nur noch das
  **nächste** offene Blatt – das mit der frühesten Frist, ohne bekannte Frist das neueste
  (`assignments.py` `open_overview`, Tests + `docs/athena/telegram.md` angepasst, 86/86 grün).
  Ergebnis am 10.11.: 5 statt 16 Zeilen. Rest-Rauschen: DT Blatt 11 / GKI 2 / TGI 1 „Abgabe unbekannt“
  – weiter verbesserbar mit Modul-Flag `track_sheets: false` (DT) und Abgabe-Erkennung über
  `Submission/`-Ordner (eigene Abgaben werden bereits gecrawlt).

### F4 – `open_assignments` (MCP) zeigt abgelaufene Blätter (mittel)
- **Repro:** `open_assignments` am 10.11. liefert OS Blatt 1 (Frist 09.11. 09:00) – `/offen` filtert
  es korrekt aus. Inkonsistent zwischen Bot und Connector.
- **Ursache:** Connector-Query `athena/src/athena/connector/server.py:250` filtert nur `submitted`,
  nicht `due_at >= now`. Entweder filtern oder Feld `overdue: true` mitgeben.

### F5 – Datums-Klausuren erscheinen als „00:00“ (niedrig)
- **Repro:** `exam.date: 2027-03-08` → `/offen`: „Klausur Mo 08.03. 00:00“; MCP liefert
  `starts_at 2027-03-07T23:00Z`.
- **Ursache:** Sync wandelt reines Datum in Mitternacht; `telegram_text.fmt_date` zeigt immer die Uhrzeit.
- **Fix:** bei Datum ohne Zeit `with_time=False` (z. B. Flag am Item oder `time == 00:00`).

### F6 – Zerlegte Umlaute in älteren LaTeX-PDFs (mittel, Suche)
- 1.130 Seiten in 92 Dateien enthalten `¨` als eigenes Zeichen (`f ¨ur`, `L ¨osung`, `ungl¨ucklich`);
  diese Wörter sind nicht findbar (betrifft v. a. TGI-/DT-/GKI-Altklausuren). Dazu Ligaturen (`auﬁg`).
- **Ursache:** `athena/src/athena/extract.py:29` (`_clean`) normalisiert nicht.
- **Fix:** in `_clean` `re.sub(r"\s?¨\s?([aouAOU])", combine)` + `unicodedata.normalize("NFKC")`,
  dann `athena extract --force`.

### F7 – Fehlermeldungen des Connectors sind nichtssagend (niedrig)
- `read_document` mit unbekannter `file_id` → nur „Error executing tool read_document“;
  `search_documents` mit unbekanntem `module` → leeres Ergebnis statt Hinweis auf gültige Module.

### F8 – `/abgabe` validiert zu wenig (niedrig)
- `parse_abgabe` akzeptiert `/abgabe os 0`, `/abgabe os 5 -3`, `/abgabe os 5 25/20`
  (`athena/src/athena/telegram_text.py:107`).

### F9 – Tests überspringen DB-Tests still (niedrig, Dev)
- `ATHENA_TEST_DATABASE_URL` wird nur aus der Umgebung gelesen, nicht aus `.env`; 23 Tests
  „skipped“ ohne Hinweis. Fix: in `conftest.py` aus `.env` laden oder in CI/`CLAUDE.md` `export` verlangen.

## Grenzen des Semester-Modells
- **Nur Wochenrhythmus** (`semester.py:184`): TGI (alle 2 Wochen) und GKI (7 Notebooks, unregelmäßig)
  bekommen keine Fristen. Vorschlag: `every_weeks: 2` und/oder explizite Liste `dates: [{release, due}]`.
- **Ein ILIAS-Kurs pro Modul:** TI = DT-Kurs + RO-Kurs, gemeinsame Klausur → zwei Module, Klausur nur bei `ro`.
  Vorschlag: `ilias_ref` als Liste erlauben.
- Rhythmus erzeugt Blätter bis Semesterende (OS: 14) und legt Fristen auch in die Weihnachtspause
  (Blatt vom 21.12. → Frist 28.12.). Optional: `last_release` bzw. Fristverschiebung nach `no_lectures`.

## Blatt-Erkennung (`athena/src/athena/indexer.py:22`)

**Falsch erkannt (sind Übungs-*Folien*, keine Blätter):**
- `dt/Übung/Übungsmaterialien/Übung 1 - Zahlendarstellung.pdf` (+ `_anno`, Übung 1–6)
- `tgi/Übungen/Uebung_01-PMK_EA_Wortgrammatiken_nichtregulaere_Sprachen.pdf`

**Nicht zugeordnet (gehören zu einem Blatt):**
- `dt/Übung/Übungsblätter/loesung01.pdf` … `loesung09.pdf`, `…/Übungsblatt NN/loesungNN.pdf`
- `os/…/asst01-templates.tar.gz`, `asst01-anatomy.tar.gz`, `asst02-templates.tar.gz`

**Korrekt nicht zugeordnet:** OS `tutorial-NN-*`, DT/RO `tutorenNN(-www).pdf`, `Merkblatt-*`, Altklausur-`_loesung`.

**Vorschlag für Muster:**
1. Bare `übung|uebung|ü|ue` nur zählen, wenn kein Folien-Hinweis folgt (`Übung N - <Thema>`) –
   einfacher: diese Wörter aus `_SHEET_RE` entfernen und stattdessen den **Ordnernamen** prüfen
   (`Übungsblatt NN/…`, `Übungsblätter/…`). Die Pfade enthalten fast immer die Nummer.
2. `(?:loesung|lösung|solution)[\s_\-]*0*(\d{1,2})` → Lösung zu Blatt N (`is_solution`).
3. `asst` als Präfix ergänzen (`asst01-*.tar.gz`).
4. Doppelte Endung `.pdf.pdf` normalisieren (DT-Abgaben).

**Eigene Abgaben erkannt** (`…/Submission/Blatt01_Tut13_….pdf`, `tgi_blatt1_uivqn.pdf`): sinnvoll,
siehe V5.

## Dateien und Text

| Modul | Dateien | PDFs | PDFs ohne Text |
|---|---|---|---|
| dt | 185 | 182 | 12 (eigene handschriftliche Abgaben, je 2× wegen `.pdf.pdf`) |
| gki | 24 | 15 | 0 (`.ipynb`-Notebooks werden nicht extrahiert) |
| os | 51 | 34 | 1 (`Related Work/EuroSys06-Krieger-K42.pdf`, Scan) |
| ro | 81 | 78 | 0 |
| tgi | 68 | 67 | 1 (eigene Abgabe `tgi_blatt1_uivqn.pdf`) |

`extraction failed`: 0.

## Suche

| Anfrage | Bewertung |
|---|---|
| `Pumping-Lemma`, `Pumping Lemma --module tgi` | ✅ VL_04 S. 9 oben, Bindestrich egal |
| `Prozess`, `Prozesse --module os` | ⚠️ Stemming ok, aber nur Tutoriumsfolien – OS-VL ist englisch; 4 Treffer = 4 Animations-Seiten derselben Folie |
| `process scheduling` | ⚠️ richtig, aber `03_1_Scheduling` und `03_Scheduling` doppelt |
| `fork` | ❌ Top 5 alle aus dem Paper „A fork() in the road“; VL `02_Process` / `02_5_fork.c` fehlen |
| `page table` | ❌ 3 Treffer aus Intel SDM (1.772 Seiten) vor den Folien |
| `Seitentabelle` | ⚠️ nur DT/RO-Altklausuren (OS-Folien englisch) – erwartbar |
| `Mikroprogrammierung` | ✅ RO FS03 + Tutorienblatt |
| `gradient descent`, `logistische Regression` | ✅ Altklausuren + VL 03 |
| `KV-Diagramm` | ⚠️ Skript gut; `blatt07.pdf` doppelt (zwei Ordner) |
| `kontextfreie Grammatik`, `Turingmaschine` | ✅ Altklausuren, Plural/Flexion erkannt |
| `Übungsblatt 2 --module os` | ❌ 0 Treffer (Blatt heißt „Assignment 2“); `assignment 2` ✅ |

**Verbesserungen:** Duplikate per `sha256`/gleichem Seitentext zusammenfassen; Treffer pro Datei
begrenzen; Related Work / sehr lange Dokumente abwerten; Umlaut-Fix (F6).

## Connector (MCP)

- ✅ Health, 401 ohne/mit falschem Token (auch `GET /mcp`), Server-Instructions vorhanden.
- ✅ `search_documents` liefert `path` + `page` → zitierbar; `read_document` begrenzt Seiten
  und gibt `note` mit Fortsetzung.
- ✅ `list_files` zeigt `exercise_sheet`-Nummer.
- ⚠️ F4, F7.
- ⏳ Echter Claude-Client: `claude -p … --mcp-config` verbindet (`athena: connected`), CLI aber
  „Not logged in“ → die 3 Fragen mit echtem Claude sind **nicht** getestet. Stellvertretend die
  passenden Tool-Aufrufe geprüft: OS Blatt 2 über `list_files`/`search_documents("assignment 2")` +
  `read_document` (Frist „Monday, November 16th, 2026 - 09:00“, S. 1); Pumping-Lemma → VL_04 S. 9–12.

## Telegram (Texte gegen echte DB gerendert)

- ✅ Wochentage/Daten korrekt (Di 10.11., Mo 16.11. 09:00 / 13:15), „heute“, „in 6 Tagen“, Erwartet-Liste.
- ✅ Klausuranmeldung OS „bis So 14.03. 23:59“; DST-Wechsel (29.03.) unauffällig.
- ❌ F2, F3; ⚠️ F5, F8. Lange Modulnamen (TI) machen die Liste unruhig – evtl. Kurzname/`id` nutzen.

## Umgebung (keine athena-Fehler)
- OrbStack-CLI nicht im `PATH`, `docker compose`/`buildx` fehlen als Plugins → OrbStack einmal öffnen,
  CLI-Tools installieren. Build ohne buildx scheitert an `RUN --mount` (BuildKit nötig).
- `docker-compose.yml` und `docker-compose.dev.yml` teilen Projektnamen `olymp` und Volume
  `olymp_postgres-data` – Dev- und Stack-DB sind dieselbe.
- `main.py` (untracked) im Repo-Root lässt `ruff format --check .` fehlschlagen.

## Vorschläge (priorisiert)
1. **F2** Token aus Logs (Sicherheit) – Fix per PR umsetzen; Token rotieren.
2. **F1** relativer Datenpfad – `fix/athena-relative-data-dir` mergen.
3. **F3** `/offen`: nur nächstes Blatt pro Modul (per PR); **F4** Connector filtert abgelaufene Blätter.
4. Blatt-Erkennung (Ordnername, `loesungNN`, `asst`).
5. **F6** Umlaut-/Ligatur-Normalisierung + Re-Extraktion.
6. Rhythmus `every_weeks` / explizite Termine; `ilias_ref` als Liste.
7. Suche: Duplikate zusammenfassen, Ranking.
8. F5, F7, F8, F9.

## Nicht getestet
- Echte Claude-Antworten über den Connector (CLI nicht eingeloggt), Tailscale Funnel / Claude-App.
- Vollständiger Worker-Zyklus im Container (abgebrochen), Morgen-Nachricht 07:30, Problem-Alerts
  bei ILIAS-Fehlern, Langzeitlauf.

## Aufgeräumt
- Docker-Stack gestoppt (`docker compose down`), lokale Bot-/Connector-Prozesse beendet,
  Wegwerf-Token und temporäre Docker-Konfiguration gelöscht.
- **Behalten:** `data/` (Downloads, gitignored), DB-Volume `olymp_postgres-data` (Crawl-Daten,
  `/abgabe os 1`), `athena/semesters/ws26.yaml` (neu). Lokale Fixes F2/F3 wurden verworfen (`git checkout`).

## Release-Einschätzung `athena-v0.1.0`
**Noch nicht bereit, aber nah dran.** Der Kern funktioniert gegen echte Dienste: ILIAS-Login mit
TOTP, Crawl aller Kurse, Textextraktion, Suche, Connector-Auth, Bot und Docker-Stack. Vor dem
Release müssen rein: **F2** (Token im Log), **F1** (Branch existiert), **F3** (`/offen`) – alle drei
sind lokal erprobt (Ansatz siehe F2/F3), müssen aber noch per PR umgesetzt werden. Danach ist v0.1.0 vertretbar; F4–F6 und die
Blatt-Erkennung passen gut in v0.1.1/v0.2.0. Einen echten Claude-Test (3 Fragen) vor dem Release
nachholen.
