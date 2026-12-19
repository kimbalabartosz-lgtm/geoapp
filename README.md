# geobridge-qa

[![CI](https://github.com/kimbalabartosz-lgtm/geoapp/actions/workflows/ci.yml/badge.svg)](https://github.com/kimbalabartosz-lgtm/geoapp/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)

Lokalny konwerter, walidator i audytor QA/QC danych wiertniczych i geotechnicznych (open-source, offline-first, licencja MIT).

Zaprojektowany z myślą o polskich układach odniesienia (**PUWG 1992 / `EPSG:2180`** oraz **PUWG 2000 strefy 5–8 / `EPSG:2176`–`EPSG:2179`**), z pełnym rozdziałem raportowania błędów od zatwierdzonych napraw (`ChangeSet` → `AuditLogEntry`) i bramką jakościową przed eksportem do **AGS4 v4.1**, **OGC GeoPackage (`.gpkg`)**, **GeoJSON**, **DXF R12** oraz kart otworów **HTML/SVG**.

## Kluczowe funkcje (`v0.1.0`)

- **Model kanoniczny (Pydantic v2)** — `ProjectMeta`, `Borehole`, `LithologyInterval`, `SampleRecord`, `WaterObservation`, `InSituTest`, `AuditFinding`, `ChangeSet`, `AuditLogEntry`, `AuditRunMeta` z blokadą wartości `NaN`/`Inf`.
- **Magazyn roboczy SQLite (`WAL`, `PRAGMA foreign_keys = ON`)** — pojedynczy plik projektu wiążący `schema_version`, `ruleset_version` oraz `source_sha256`.
- **Deterministyczne reguły QA/QC (15 reguł domyślnych + opcjonalny słownik gruntów)**:
  1. `BH_MISSING_COORDS` — braki współrzędnych lub rzędnej (`x`, `y`, `z_collar`).
  2. `CRS_OUT_OF_BOUNDS` — kontrola zakresów PUWG 1992 (`2180`) i PUWG 2000 (`2176–2179`), detekcja stopni zamiast metrów, podejrzenia zamiany osi X/Y oraz dopasowania do sąsiedniej strefy PUWG.
  3. `CRS_CLUSTER_AXIS_SWAP_SUSPECT` — klastrowa detekcja zamiany osi X/Y w części wspólnej `EPSG:2180` względem mediany pozostałych otworów projektu.
  4. `ELEVATION_OUT_OF_RANGE` — ostrzeżenie dla podejrzanych rzędnych `z_collar` poza typowym zakresem `-5..2500 m n.p.m.`.
  5. `DEPTH_NEGATIVE_OR_ZERO` — ujemne/zerowe głębokości otworów, interwałów, próbek, obserwacji wody i badań polowych.
  6. `DEPTH_EXCEEDS_EOH` — interwały, próbki, woda i sondowania przekraczające `depth_total`.
  7. `INTERVAL_OVERLAP` — nakładanie interwałów litologicznych.
  8. `INTERVAL_GAP` — luki między warstwami, brak nadkładu od `0.0` oraz niepełny profil względem `depth_total` (ze skalowaniem jednostek `m`/`cm`).
  9. `SAMPLE_OUTSIDE_LITHOLOGY` — ostrzeżenie dla próbek poza opisanym profilem litologicznym.
  10. `DUPLICATE_HOLE_ID` — duplikaty ID otworów.
  11. `DUPLICATE_SAMPLE_ID` — duplikaty próbek w ramach otworu.
  12. `UNIT_MISMATCH_SUSPECT` — podejrzenie mieszania jednostek (`cm` vs `m`).
  13. `ORPHAN_CHILD_RECORD` — osierocone warstwy, próbki, obserwacje wody i sondowania bez otworu nadrzędnego.
  14. `EMPTY_LITH_DESCRIPTION` — interwały bez kodu i opisu litologii.
  15. `ENCODING_OR_CTRL_CHARS` — znaki sterujące i uszkodzone kodowanie (mojibake).
  - Opcjonalnie (`--check-lith-codes` / `EXTENDED_RULES`): `LITH_CODE_UNRECOGNIZED` (symbolika wg PN-B-02480 / ISO 14688 jako `INFO`).
- **Importery wieloformatowe** — `.xlsx` (z automatycznym wykrywaniem przesuniętego wiersza nagłówkowego), katalogi `.csv` (`, `/`;`, fallback `UTF-8 → CP1250`), `.ags` (`AGS4` bez zależności zewnętrznych) oraz opcjonalny `.mdb`/`.accdb` (`[mdb]` / `pyodbc` + ODBC).
- **Jawny przepływ naprawczy `ChangeSet`** — generatory propozycji (`propose-axis-swap`, `propose-unit-fix`, `propose-eoh-sync`), ręczne poprawki `changeset-create`, zatwierdzenie (`changeset-approve`) i aplikacja (`changeset-apply`) z zapisem `old_value → new_value` w `audit_log`.
- **Eksportery z bramką QA i porównanie rewizji** — `AGS4` v4.1 (zwalidowany przez `python-ags4`), `OGC GeoPackage 1.3` (z reprojekcją mieszanych EPSG), `GeoJSON` (WGS84), `DXF R12` (CAD), samodzielne karty otworów `HTML/SVG`, raporty `JSON`/`Markdown` oraz `geobridge diff`.

## Instalacja

Wymagany Python `>=3.11`.

```powershell
git clone https://github.com/kimbalabartosz-lgtm/geoapp.git
cd geoapp
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e .
```

Dodatkowe opcje:
- `pip install -e ".[dev,gis]"` — testy (`pytest`), `mypy`, `ruff`, `python-ags4`, `geopandas`, `pyogrio`
- `pip install -e ".[mdb]"` — obsługa Microsoft Access `.mdb`/`.accdb` przez `pyodbc` (wymaga sterownika Access ODBC w systemie)

## Demo w 30 sekund (`examples/`)

Repozytorium zawiera gotowe pliki demo w katalogu [examples/](file:///c:/Users/Tymek/Desktop/geoapka/examples/README.md):

```powershell
# 1. Brudny zestaw (demonstracja wykrywania błędów i propozycji ChangeSet)
geobridge import-xlsx examples/dirty_boreholes.xlsx --db demo.sqlite --project-id demo-dirty
geobridge audit demo-dirty --db demo.sqlite --report-md demo_raport.md
geobridge propose-axis-swap demo-dirty --db demo.sqlite
geobridge propose-unit-fix demo-dirty --db demo.sqlite
geobridge propose-eoh-sync demo-dirty --db demo.sqlite
geobridge changesets demo-dirty --db demo.sqlite

# 2. Czysty zestaw CSV (pełny eksport do AGS4, GPKG, GeoJSON, DXF i kart HTML/SVG)
geobridge import-csv examples/clean_csv --db demo.sqlite --project-id demo-clean --strict
geobridge export-ags4 demo-clean out.ags --db demo.sqlite
geobridge export-gpkg demo-clean out.gpkg --db demo.sqlite
geobridge export-geojson demo-clean out.geojson --db demo.sqlite
geobridge export-dxf demo-clean out.dxf --db demo.sqlite
geobridge export-cards demo-clean karty_otworow.html --db demo.sqlite
```

## Instrukcja użycia CLI krok po kroku

### 1. Utwórz szablon lub przygotuj dane

```powershell
geobridge template-xlsx dane.xlsx
```

Importer obsługuje polskie i angielskie nazwy arkuszy/kolumn (`otwory`/`boreholes`, `litologia`/`lithology`, `probki`/`samples`, `woda`/`water`, `sondowania`/`insitu`), przecinki dziesiętne (`12,5`) oraz nagłówki przesunięte o kilka wierszy pod tytułem arkusza.

### 2. Zaimportuj dane do bazy SQLite

```powershell
geobridge import-xlsx dane.xlsx --db projekt.sqlite --project-id moj-projekt --name "Obiekt testowy" --crs 2180 --depth-unit m --author "JanKowalski"
# albo:
geobridge import-csv katalog_csv --db projekt.sqlite --project-id moj-projekt --crs 2180
geobridge import-ags4 plik.ags --db projekt.sqlite --project-id moj-projekt
geobridge import-mdb baza.mdb --db projekt.sqlite --project-id moj-projekt
```

### 3. Uruchom audyt QA/QC, porównaj rewizje i zarządzaj projektami

```powershell
geobridge audit moj-projekt --db projekt.sqlite --check-lith-codes --report-md raport.md --report-json raport.json
geobridge diff moj-projekt nowszy_plik.xlsx --db projekt.sqlite --report-md diff.md
geobridge runs moj-projekt --db projekt.sqlite
geobridge projects --db projekt.sqlite
geobridge delete-project stary-projekt --db projekt.sqlite --yes
```

### 4. Napraw błędy przez `ChangeSet`

```powershell
geobridge propose-axis-swap moj-projekt --db projekt.sqlite
geobridge changeset-approve <CHANGESET_ID> --db projekt.sqlite --actor "JanKowalski"
geobridge changeset-apply moj-projekt --db projekt.sqlite --actor "JanKowalski"
geobridge audit-log moj-projekt --db projekt.sqlite
```

### 5. Wyeksportuj dane po przejściu bramki QA

```powershell
geobridge export-ags4 moj-projekt wyjscie.ags --db projekt.sqlite
geobridge export-gpkg moj-projekt wyjscie.gpkg --db projekt.sqlite
geobridge export-geojson moj-projekt wyjscie.geojson --db projekt.sqlite
geobridge export-dxf moj-projekt wyjscie.dxf --db projekt.sqlite
geobridge export-cards moj-projekt karty.html --db projekt.sqlite
geobridge export-report moj-projekt raport.md --db projekt.sqlite --format md
```

Bramka QA blokuje eksport przy obecności dowolnych błędów `ERROR` (w tym błędów typów `IMPORT_*`). Flaga `--force` pozwala awaryjnie wymusić zapis mimo błędów (niezalecane).

## Konwencja współrzędnych PUWG

- Dla układów **PUWG 1992 (`EPSG:2180`)** oraz **PUWG 2000 strefy 5–8 (`EPSG:2176`–`2179`)**:
  - `x` oznacza **Northing** (`120k–860k` w `2180`, `5.4M–6.1M` w `2000`),
  - `y` oznacza **Easting** (`140k–920k` w `2180`, `5.35M–8.65M` w `2000`).
- Przy eksporcie do **GeoPackage (`.gpkg`)**, **GeoJSON** i **DXF** geometria jest zapisywana w kolejności GIS `(Easting, Northing)`.

## Użycie jako biblioteka w Pythonie

```python
from pathlib import Path
from geobridge import (
    QAEngine,
    SQLiteStore,
    diff_bundles,
    export_ags4,
    export_borehole_cards_html,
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
export_borehole_cards_html(imp.bundle, Path("karty.html"), extra_findings=imp.diagnostics)
```

## Zakres, znane ograniczenia i wyłączenie odpowiedzialności

- **Część wspólna osi w PUWG 1992 (`EPSG:2180`)**: pojedynczy punkt w centralnej części kraju o zamienionych osiach nie jest wykrywany samym prostokątem granicznym (natomiast przy >= 3 otworach w projekcie wykrywa go reguła klastrowa `CRS_CLUSTER_AXIS_SWAP_SUSPECT`).
- **Sterownik `.mdb`**: odczyt baz Microsoft Access wymaga biblioteki `pyodbc` (`pip install -e ".[mdb]"`) oraz systemowego sterownika Access ODBC.
- **Odpowiedzialność zawodowa**: `geobridge-qa` wspiera kontrolę jakości i spójności danych, ale nie zastępuje weryfikacji merytorycznej przez uprawnionego geologa lub geotechnika. Użycie flagi `--force` oraz zatwierdzanie `ChangeSet` odbywa się na odpowiedzialność użytkownika.

## Testy i jakość kodu

```powershell
ruff check src tests
mypy
pytest -v
```
