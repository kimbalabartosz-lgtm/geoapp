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

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev,gis]"
```

Wersja podstawowa (bez opcjonalnego `[gis]` do testowania odczytu w `geopandas`):

```powershell
pip install -e .
```

## Przykładowe użycie CLI

```powershell
geobridge template-xlsx dane.xlsx
geobridge import-xlsx dane.xlsx --db projekt.sqlite --project-id proj-1 --crs 2180
geobridge audit proj-1 --db projekt.sqlite --report-md raport.md --report-json raport.json
geobridge propose-axis-swap proj-1 --db projekt.sqlite
geobridge changeset-approve <CHANGESET_ID> --db projekt.sqlite --actor JanKowalski
geobridge changeset-apply proj-1 --db projekt.sqlite --actor JanKowalski
geobridge export-ags4 proj-1 wyjscie.ags --db projekt.sqlite
geobridge export-gpkg proj-1 wyjscie.gpkg --db projekt.sqlite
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
