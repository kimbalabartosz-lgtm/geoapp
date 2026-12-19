# geobridge-qa

Lokalny konwerter, walidator i audytor QA/QC danych wiertniczych i geotechnicznych (open-source, offline-first, licencja MIT).

Zaprojektowany z myślą o polskich układach odniesienia (**PUWG 1992 / `EPSG:2180`** oraz **PUWG 2000 strefy 5–8 / `EPSG:2176`–`EPSG:2179`**), z pełnym rozdziałem raportowania błędów od zatwierdzonych napraw (`ChangeSet` → `AuditLogEntry`) i bramką jakościową przed eksportem do **AGS4 v4.1** oraz **OGC GeoPackage (`.gpkg`)**.

## Kluczowe funkcje (`v0.1.0`)

- **Model kanoniczny (Pydantic v2)** — `ProjectMeta`, `Borehole`, `LithologyInterval`, `SampleRecord`, `AuditFinding`, `ChangeSet`, `AuditLogEntry`, `AuditRunMeta` z blokadą wartości `NaN`/`Inf`.
- **Magazyn roboczy SQLite (`WAL`, `PRAGMA foreign_keys = ON`)** — pojedynczy plik projektu wiążący `schema_version`, `ruleset_version` oraz `source_sha256`.
- **12 deterministycznych reguł QA/QC**:
  1. `BH_MISSING_COORDS` — braki współrzędnych lub rzędnej (`x`, `y`, `z_collar`).
  2. `CRS_OUT_OF_BOUNDS` — kontrola zakresów PUWG 1992 (`2180`) i PUWG 2000 (`2176–2179`), detekcja stopni zamiast metrów, podejrzenia zamiany osi X/Y oraz dopasowania do sąsiedniej strefy PUWG.
  3. `DEPTH_NEGATIVE_OR_ZERO` — ujemne/zerowe głębokości otworów, interwałów i próbek.
  4. `DEPTH_EXCEEDS_EOH` — interwały/próbki przekraczające `depth_total`.
  5. `INTERVAL_OVERLAP` — nakładanie interwałów litologicznych.
  6. `INTERVAL_GAP` — luki między warstwami, brak nadkładu od `0.0` oraz niepełny profil względem `depth_total` (ze skalowaniem jednostek `m`/`cm`).
  7. `DUPLICATE_HOLE_ID` — duplikaty ID otworów.
  8. `DUPLICATE_SAMPLE_ID` — duplikaty próbek w ramach otworu.
  9. `UNIT_MISMATCH_SUSPECT` — podejrzenie mieszania jednostek (`cm` vs `m`).
  10. `ORPHAN_CHILD_RECORD` — osierocone warstwy i próbki bez otworu nadrzędnego.
  11. `EMPTY_LITH_DESCRIPTION` — interwały bez kodu i opisu litologii.
  12. `ENCODING_OR_CTRL_CHARS` — znaki sterujące i uszkodzone kodowanie (mojibake).
- **Bezpieczny import (`.xlsx`, `.csv`)** — liczenie `SHA-256`, polskie i angielskie aliasy arkuszy/kolumn, przecinek dziesiętny, fallback kodowania `UTF-8 → CP1250` z jawnym raportowaniem diagnostyki (`ImportResult.diagnostics`).
- **Jawny przepływ naprawczy `ChangeSet`** — silnik QA nie poprawia danych automatycznie; propozycje zmian wymagają zatwierdzenia (`approved=True`) i zapisują ślad `old_value → new_value` w `audit_log`.
- **Eksportery z bramką QA** — `AGS4` v4.1 (zwalidowany względem `python-ags4`), natywny `OGC GeoPackage 1.3` (z automatyczną reprojekcją mieszanych EPSG do CRS projektu dla warstwy przestrzennej) oraz raporty audytowe JSON i Markdown.

## Instalacja

Wymagany Python `>=3.11`.

```powershell
git clone https://github.com/kimbalabartosz-lgtm/geoapp.git
cd geoapp
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e .
```

Instalacja pełnego środowiska deweloperskiego (testy, `mypy`, `python-ags4`, `geopandas`, `pyogrio`):

```powershell
pip install -e ".[dev,gis]"
```

## Instrukcja użycia CLI krok po kroku

### 1. Utwórz szablon Excela (lub przygotuj własny `.xlsx` / `.csv`)

```powershell
geobridge template-xlsx dane.xlsx
```

Uzupełnij arkusze `boreholes` (otwory), `lithology` (warstwy) oraz `samples` (próbki). Importer rozpoznaje polskie i angielskie nazwy arkuszy/kolumn (np. `otwory`, `litologia`, `probki`, `id_otworu`, `od`, `do`, `rzedna`) oraz przecinki dziesiętne (`12,5`).

### 2. Zaimportuj dane do bazy SQLite

```powershell
geobridge import-xlsx dane.xlsx --db projekt.sqlite --project-id moj-projekt --name "Obiekt testowy" --crs 2180 --depth-unit m --author "JanKowalski"
```

Dla katalogu z plikami CSV (`boreholes.csv`, `lithology.csv`, `samples.csv`):

```powershell
geobridge import-csv katalog_csv --db projekt.sqlite --project-id moj-projekt --crs 2180
```

Polecenie wylicza `SHA-256` danych źródłowych, rejestruje ewentualne błędy typów/kodowania jako ustalenia `IMPORT_*` oraz zapisuje wstępny raport QA w `projekt.sqlite`. Dodanie flagi `--strict` zwraca kod wyjścia `1`, jeśli wykryto błędy `ERROR`.

### 3. Uruchom audyt QA/QC i wygeneruj raport

```powershell
geobridge audit moj-projekt --db projekt.sqlite --report-md raport.md --report-json raport.json
```

Dodatkowe opcje:
- `--gap-tolerance 0.05` — zmiana tolerancji przerw między warstwami (domyślnie `0.05 m`),
- `--json` — wynik audytu w formacie JSON na stdout.

### 4. Napraw błędy przez `ChangeSet` (z pełnym śladem audytowym)

Silnik QA nie modyfikuje danych automatycznie. Każda zmiana wymaga zatwierdzenia:

```powershell
# 1. Wygeneruj niezatwierdzone propozycje zamiany osi X/Y (jeśli wykryto zamianę osi)
geobridge propose-axis-swap moj-projekt --db projekt.sqlite

# 2. Zatwierdź wybrane changeset_id (zwrócone w tabeli powyżej)
geobridge changeset-approve <CHANGESET_ID> --db projekt.sqlite --actor "JanKowalski"

# 3. Zastosuj zatwierdzone zmiany w bazie SQLite
geobridge changeset-apply moj-projekt --db projekt.sqlite --actor "JanKowalski"
```

Ręczna rejestracja poprawki dowolnego pola i podgląd historii zmian:

```powershell
geobridge changeset-create moj-projekt --db projekt.sqlite --table boreholes --record-key "BH:2" --field z_collar --old-value "112.0" --new-value "114.5" --reason "Korekta wg niwelacji geodezyjnej"
geobridge audit-log moj-projekt --db projekt.sqlite
geobridge projects --db projekt.sqlite
```

### 5. Wyeksportuj dane po przejściu bramki QA

```powershell
# Eksport do AGS4 v4.1 (oprogramowanie geotechniczne)
geobridge export-ags4 moj-projekt wyjscie.ags --db projekt.sqlite

# Eksport do OGC GeoPackage (QGIS / GIS)
geobridge export-gpkg moj-projekt wyjscie.gpkg --db projekt.sqlite

# Samodzielny eksport raportu audytowego (md lub json)
geobridge export-report moj-projekt raport.md --db projekt.sqlite --format md
```

Bramka QA blokuje eksport przy obecności dowolnych błędów `ERROR` (w tym błędów typów `IMPORT_*`). Flaga `--force` pozwala awaryjnie wymusić zapis mimo błędów (niezalecane).

## Konwencja współrzędnych PUWG

- Dla układów **PUWG 1992 (`EPSG:2180`)** oraz **PUWG 2000 strefy 5–8 (`EPSG:2176`–`2179`)**:
  - `x` oznacza **Northing** (`120k–860k` w `2180`, `5.4M–6.1M` w `2000`),
  - `y` oznacza **Easting** (`140k–920k` w `2180`, `5.35M–8.65M` w `2000`).
- Przy eksporcie do **GeoPackage (`.gpkg`)** geometria punktowa jest zapisywana w kolejności GIS `(Easting, Northing)`, aby warstwy otwierały się poprawnie m.in. w QGIS.

## Użycie jako biblioteka w Pythonie

```python
from pathlib import Path
from geobridge import (
    QAEngine,
    SQLiteStore,
    export_ags4,
    export_gpkg,
    import_xlsx,
)

# 1. Import i audyt
imp = import_xlsx(Path("dane.xlsx"), project_id="proj-1", crs_epsg=2180)
report = QAEngine().run(imp.bundle)
print("Passed gate:", report.passed_gate, "Errors:", report.error_count)

# 2. Zapis do SQLite
store = SQLiteStore("projekt.sqlite")
store.save_bundle(imp.bundle, actor="skrypt")
store.save_report(report)

# 3. Eksport (rzuci ExportBlockedError przy błędach ERROR)
export_ags4(imp.bundle, Path("wyjscie.ags"), extra_findings=imp.diagnostics)
export_gpkg(imp.bundle, Path("wyjscie.gpkg"), extra_findings=imp.diagnostics)
```

## Zakres, znane ograniczenia i wyłączenie odpowiedzialności

- **Format wejściowy (`v0.1.0`)**: importer `.xlsx`/`.csv` zakłada układ tabelaryczny (1 tabela na arkusz/plik CSV, nagłówki w pierwszym wierszu). Import z archiwalnych baz `.mdb` (GeoStar) oraz parser plików `.ags` nie są jeszcze częścią tej wersji.
- **Część wspólna osi w PUWG 1992 (`EPSG:2180`)**: zakresy współrzędnych dla Polski w `EPSG:2180` (`X: 120k–860k`, `Y: 140k–920k`) nakładają się w centralnej części kraju, więc pojedynczy punkt o zamienionych osiach w tym obszarze nie zostanie wykryty wyłącznie kontrolą zakresu prostokątnego (w strefach PUWG 2000 `2176–2179` zakresy X i Y są rozłączne).
- **Odpowiedzialność zawodowa**: `geobridge-qa` wspiera kontrolę jakości i spójności danych, ale nie zastępuje weryfikacji merytorycznej przez uprawnionego geologa lub geotechnika. Użycie flagi `--force` oraz zatwierdzanie `ChangeSet` odbywa się na odpowiedzialność użytkownika.

## Testy

```powershell
pytest -v
mypy
```
