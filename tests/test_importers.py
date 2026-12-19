from __future__ import annotations

import hashlib
from pathlib import Path

import openpyxl

from geobridge.importers import (
    compute_sha256,
    export_template_xlsx,
    import_csv_dir,
    import_xlsx,
)
from geobridge.models import (
    Borehole,
    DatasetBundle,
    LithologyInterval,
    ProjectMeta,
    SampleRecord,
    Severity,
)


def test_compute_sha256_chunked_large_file(tmp_path: Path) -> None:
    payload = (b"GeoBridge-QA-PL-Zazolc-gesla-jazn-" * 5000) + b"\x00\xff"
    assert len(payload) > 130_000  # > 2 * 64 KiB chunk size
    file_path = tmp_path / "large.bin"
    file_path.write_bytes(payload)

    expected = hashlib.sha256(payload).hexdigest()
    assert compute_sha256(file_path) == expected


def test_roundtrip_export_and_import_xlsx_preserves_polish_sha_and_refs(tmp_path: Path) -> None:
    original = DatasetBundle(
        project=ProjectMeta(
            project_id="proj-pl-001",
            name="Obwodnica Łodzi — odcinek północny",
            crs_epsg=2180,
            depth_unit="m",
            author="Jan Kowalski",
        ),
        boreholes=[
            Borehole(
                hole_id="OTW-01/Ł",
                x=438_125.75,
                y=531_902.25,
                z_collar=184.6,
                depth_total=15.5,
                crs_epsg=2180,
                status="ZAKOŃCZONY",
            ),
            Borehole(
                hole_id="OTW-02/Ż",
                x=None,
                y=532_000.0,
                z_collar=None,
                depth_total=8.0,
                crs_epsg=None,
                status="W TRAKCIE",
            ),
        ],
        lithology=[
            LithologyInterval(
                hole_id="OTW-01/Ł",
                depth_from=0.0,
                depth_to=2.4,
                lith_code="Gp",
                lith_description="Glina piaszczysta żółtobrązowa z otoczakami",
                moisture_state="małowilgotna",
                consistency="twardoplastyczna",
            ),
            LithologyInterval(
                hole_id="OTW-01/Ł",
                depth_from=2.4,
                depth_to=15.5,
                lith_code="Ił",
                lith_description="Ił trzeciorzędowy z przewarstwieniami mułku (ąćęłńóśźż)",
                moisture_state="wilgotna",
                consistency="półzwarta",
            ),
        ],
        samples=[
            SampleRecord(
                hole_id="OTW-01/Ł",
                sample_id="PR-01/NNS",
                depth_from=3.0,
                depth_to=3.4,
                sample_type="NNS",
                notes="Próbka o strukturze nienaruszonej — badanie edometryczne",
            )
        ],
    )

    xlsx_path = tmp_path / "szablon_łódź.xlsx"
    returned_path = export_template_xlsx(original, xlsx_path)
    assert returned_path == xlsx_path
    assert xlsx_path.exists()

    expected_sha = compute_sha256(xlsx_path)
    result = import_xlsx(
        xlsx_path,
        project_name="Obwodnica Łodzi — odcinek północny",
        project_id="proj-pl-001",
        crs_epsg=2180,
        depth_unit="m",
        author="Jan Kowalski",
    )

    assert result.diagnostics == []
    bundle = result.bundle
    assert bundle.project.project_id == "proj-pl-001"
    assert bundle.project.name == "Obwodnica Łodzi — odcinek północny"
    assert bundle.project.source_file == "szablon_łódź.xlsx"
    assert bundle.project.source_sha256 == expected_sha
    assert bundle.project.author == "Jan Kowalski"

    assert len(bundle.boreholes) == 2
    assert bundle.boreholes[0].hole_id == "OTW-01/Ł"
    assert bundle.boreholes[0].x == 438_125.75
    assert bundle.boreholes[0].status == "ZAKOŃCZONY"
    assert bundle.boreholes[0].source_row_ref == "boreholes:2"
    assert bundle.boreholes[1].x is None
    assert bundle.boreholes[1].crs_epsg is None
    assert bundle.boreholes[1].source_row_ref == "boreholes:3"

    assert len(bundle.lithology) == 2
    assert bundle.lithology[0].lith_description == "Glina piaszczysta żółtobrązowa z otoczakami"
    assert bundle.lithology[0].moisture_state == "małowilgotna"
    assert bundle.lithology[0].consistency == "twardoplastyczna"
    assert bundle.lithology[0].source_row_ref == "lithology:2"
    assert bundle.lithology[1].lith_code == "Ił"
    assert "ąćęłńóśźż" in bundle.lithology[1].lith_description
    assert bundle.lithology[1].source_row_ref == "lithology:3"

    assert len(bundle.samples) == 1
    assert bundle.samples[0].sample_id == "PR-01/NNS"
    assert bundle.samples[0].notes == "Próbka o strukturze nienaruszonej — badanie edometryczne"
    assert bundle.samples[0].source_row_ref == "samples:2"


def test_import_xlsx_polish_aliases_and_comma_decimals(tmp_path: Path) -> None:
    xlsx_path = tmp_path / "dane_polskie.xlsx"
    wb = openpyxl.Workbook()
    try:
        ws_bh = wb.active
        ws_bh.title = "Otwory"
        ws_bh.append(["ID otworu", "Northing", "Easting", "Rzędna", "Głębokość końcowa [m]"])
        ws_bh.append(["BH-PL-1", "520120,5", "638410,25", "112,4", "12,5"])

        ws_lith = wb.create_sheet("Warstwy")
        ws_lith.append(
            ["Otwór", "Głębokość od", "Głębokość do", "Kod", "Opis litologii", "Wilgotność", "Stan"]
        )
        ws_lith.append(["BH-PL-1", "0,0", "12,5", "Ps", "Piasek średni", "wilgotny", "średnio zagęszczony"])

        ws_samp = wb.create_sheet("Próbki")
        ws_samp.append(["Loca ID", "Nr próbki", "Od", "Do", "Typ próbki", "Uwagi"])
        ws_samp.append(["BH-PL-1", "P-1", "4,5", "5,0", "NU", "Bez uwag"])

        wb.save(xlsx_path)
    finally:
        wb.close()

    result = import_xlsx(xlsx_path)
    assert result.diagnostics == []

    assert len(result.bundle.boreholes) == 1
    bh = result.bundle.boreholes[0]
    assert bh.hole_id == "BH-PL-1"
    assert bh.x == 520_120.5
    assert bh.y == 638_410.25
    assert bh.z_collar == 112.4
    assert bh.depth_total == 12.5
    assert bh.source_row_ref == "Otwory:2"

    assert len(result.bundle.lithology) == 1
    lith = result.bundle.lithology[0]
    assert lith.depth_from == 0.0
    assert lith.depth_to == 12.5
    assert lith.lith_code == "Ps"
    assert lith.lith_description == "Piasek średni"
    assert lith.moisture_state == "wilgotny"
    assert lith.consistency == "średnio zagęszczony"
    assert lith.source_row_ref == "Warstwy:2"

    assert len(result.bundle.samples) == 1
    samp = result.bundle.samples[0]
    assert samp.sample_id == "P-1"
    assert samp.depth_from == 4.5
    assert samp.depth_to == 5.0
    assert samp.sample_type == "NU"
    assert samp.notes == "Bez uwag"
    assert samp.source_row_ref == "Próbki:2"


def test_import_xlsx_missing_sheets_and_missing_required_columns(tmp_path: Path) -> None:
    # Przypadek 1: brak wymaganego arkusza boreholes oraz brak opcjonalnych arkuszy
    no_bh_path = tmp_path / "brak_otworow.xlsx"
    wb = openpyxl.Workbook()
    try:
        ws = wb.active
        ws.title = "InnyArkusz"
        ws.append(["kolumna"])
        wb.save(no_bh_path)
    finally:
        wb.close()

    res_missing_sheets = import_xlsx(no_bh_path)
    sheet_diags = {d.table: d for d in res_missing_sheets.diagnostics if d.code == "IMPORT_MISSING_SHEET"}
    assert set(sheet_diags.keys()) == {"boreholes", "lithology_intervals", "sample_records"}
    assert sheet_diags["boreholes"].severity == Severity.ERROR
    assert sheet_diags["lithology_intervals"].severity == Severity.WARN
    assert sheet_diags["sample_records"].severity == Severity.WARN

    # Przypadek 2: brakujące wymagane kolumny w każdym z 3 arkuszy
    bad_cols_path = tmp_path / "brak_kolumn.xlsx"
    wb2 = openpyxl.Workbook()
    try:
        ws_bh = wb2.active
        ws_bh.title = "boreholes"
        ws_bh.append(["x", "y"])  # brak hole_id
        ws_bh.append([500000.0, 600000.0])

        ws_lith = wb2.create_sheet("lithology")
        ws_lith.append(["hole_id", "depth_from"])  # brak depth_to
        ws_lith.append(["BH-1", 0.0])

        ws_samp = wb2.create_sheet("samples")
        ws_samp.append(["hole_id", "depth_from", "depth_to"])  # brak sample_id
        ws_samp.append(["BH-1", 1.0, 2.0])

        wb2.save(bad_cols_path)
    finally:
        wb2.close()

    res_missing_cols = import_xlsx(bad_cols_path)
    col_errors = [d for d in res_missing_cols.diagnostics if d.code == "IMPORT_MISSING_COLUMN"]
    assert len(col_errors) == 3
    assert all(d.severity == Severity.ERROR for d in col_errors)
    assert {(d.table, next(c for c in ("hole_id", "depth_to", "sample_id") if c in d.message)) for d in col_errors} == {
        ("boreholes", "hole_id"),
        ("lithology_intervals", "depth_to"),
        ("sample_records", "sample_id"),
    }
    assert res_missing_cols.bundle.boreholes == []
    assert res_missing_cols.bundle.lithology == []
    assert res_missing_cols.bundle.samples == []


def test_import_xlsx_malformed_numbers_and_row_diagnostics(tmp_path: Path) -> None:
    xlsx_path = tmp_path / "bledy_typow.xlsx"
    wb = openpyxl.Workbook()
    try:
        ws_bh = wb.active
        ws_bh.title = "boreholes"
        ws_bh.append(["hole_id", "x", "y", "z_collar", "depth_total", "crs_epsg"])
        ws_bh.append(["BH-1", "nie_liczba", "640000,5", "110.0", "NaN", 999])
        ws_bh.append([None, 520000.0, 640000.0, 100.0, 10.0, 2180])  # brak hole_id -> pominięty
        ws_bh.append([None, None, None, None, None, None])  # całkowicie pusty wiersz -> ciche pominięcie

        ws_lith = wb.create_sheet("lithology")
        ws_lith.append(["hole_id", "depth_from", "depth_to", "lith_description"])
        ws_lith.append(["BH-1", "abc", "2,0", "Błędna głębokość"])  # pominięty
        ws_lith.append(["BH-1", "0,0", "inf", "Nieskończoność"])  # pominięty
        ws_lith.append(["BH-1", "2,0", "5,0", "Poprawna warstwa"])  # zachowany

        ws_samp = wb.create_sheet("samples")
        ws_samp.append(["hole_id", "sample_id", "depth_from", "depth_to"])
        ws_samp.append(["BH-1", "", "1,0", "1,5"])  # brak sample_id -> pominięty
        ws_samp.append(["BH-1", "S-2", "1,5", "2,0"])  # zachowany

        wb.save(xlsx_path)
    finally:
        wb.close()

    result = import_xlsx(xlsx_path)
    type_errors = [d for d in result.diagnostics if d.code == "IMPORT_TYPE_ERROR"]
    assert all(d.severity == Severity.ERROR for d in type_errors)

    # BH-1 zachowany z None dla błędnych pól (x, depth_total, crs_epsg) oraz poprawnym y i z_collar
    assert len(result.bundle.boreholes) == 1
    bh1 = result.bundle.boreholes[0]
    assert bh1.hole_id == "BH-1"
    assert bh1.x is None
    assert bh1.y == 640_000.5
    assert bh1.z_collar == 110.0
    assert bh1.depth_total is None
    assert bh1.crs_epsg is None
    assert bh1.source_row_ref == "boreholes:2"

    # Wiersz z brakującym hole_id (boreholes:3) pominięty z diagnostyką
    assert any(d.table == "boreholes" and d.row_ref == "boreholes:3" for d in type_errors)
    # Brak diagnostyki dla całkowicie pustego wiersza boreholes:4
    assert not any(d.row_ref == "boreholes:4" for d in result.diagnostics)

    # Błędne wiersze litologii i próbek pominięte, poprawne zachowane z dokładnym row_ref
    assert len(result.bundle.lithology) == 1
    assert result.bundle.lithology[0].source_row_ref == "lithology:4"
    assert result.bundle.lithology[0].depth_from == 2.0
    assert any(d.table == "lithology_intervals" and d.row_ref == "lithology:2" and d.hole_id == "BH-1" for d in type_errors)
    assert any(d.table == "lithology_intervals" and d.row_ref == "lithology:3" and d.hole_id == "BH-1" for d in type_errors)

    assert len(result.bundle.samples) == 1
    assert result.bundle.samples[0].sample_id == "S-2"
    assert result.bundle.samples[0].source_row_ref == "samples:3"
    assert any(d.table == "sample_records" and d.row_ref == "samples:2" and d.hole_id == "BH-1" for d in type_errors)


def test_import_csv_dir_semicolon_and_cp1250_fallback(tmp_path: Path) -> None:
    csv_dir = tmp_path / "projekt_csv"
    csv_dir.mkdir()

    otwory_text = (
        "id_otworu;northing;easting;rzedna;glebokosc_koncowa\n"
        "ŁÓDŹ-1;438100,5;531950,25;180,2;10,0\n"
    )
    litologia_text = (
        "id_otworu;od;do;kod;opis_litologii\n"
        "ŁÓDŹ-1;0,0;4,5;Ił;Ił pylasty żółty — warstwa nośna\n"
    )
    probki_text = (
        "id_otworu;nr_probki;od;do;typ_probki;uwagi\n"
        "ŁÓDŹ-1;PR-1;2,0;2,4;NNS;Próbka nienaruszona\n"
    )

    # Zapis w cp1250 dla otwory.csv i litologia.csv oraz utf-8-sig dla probki.csv
    (csv_dir / "otwory.csv").write_bytes(otwory_text.encode("cp1250"))
    (csv_dir / "litologia.csv").write_bytes(litologia_text.encode("cp1250"))
    (csv_dir / "probki.csv").write_bytes(probki_text.encode("utf-8-sig"))

    result = import_csv_dir(csv_dir, project_name="Projekt CP1250", author="Geolog")

    fallback_warns = [d for d in result.diagnostics if d.code == "IMPORT_ENCODING_FALLBACK"]
    assert len(fallback_warns) == 2
    assert all(d.severity == Severity.WARN for d in fallback_warns)
    assert {d.row_ref for d in fallback_warns} == {"otwory.csv", "litologia.csv"}
    assert not any(d.severity == Severity.ERROR for d in result.diagnostics)

    assert len(result.bundle.boreholes) == 1
    bh = result.bundle.boreholes[0]
    assert bh.hole_id == "ŁÓDŹ-1"
    assert bh.x == 438_100.5
    assert bh.y == 531_950.25
    assert bh.z_collar == 180.2
    assert bh.depth_total == 10.0
    assert bh.source_row_ref == "otwory.csv:2"

    assert len(result.bundle.lithology) == 1
    assert result.bundle.lithology[0].lith_description == "Ił pylasty żółty — warstwa nośna"
    assert result.bundle.lithology[0].depth_to == 4.5
    assert result.bundle.lithology[0].source_row_ref == "litologia.csv:2"

    assert len(result.bundle.samples) == 1
    assert result.bundle.samples[0].sample_id == "PR-1"
    assert result.bundle.samples[0].notes == "Próbka nienaruszona"
    assert result.bundle.samples[0].source_row_ref == "probki.csv:2"

    # Deterministyczny SHA-256 i reakcja na zmianę pliku
    sha_first = result.bundle.project.source_sha256
    assert len(sha_first) == 64
    result_repeat = import_csv_dir(csv_dir, project_name="Projekt CP1250", author="Geolog")
    assert result_repeat.bundle.project.source_sha256 == sha_first

    (csv_dir / "probki.csv").write_bytes((probki_text + "ŁÓDŹ-1;PR-2;3,0;3,5;NW;Dodatkowa\n").encode("utf-8"))
    result_modified = import_csv_dir(csv_dir)
    assert result_modified.bundle.project.source_sha256 != sha_first
    assert len(result_modified.bundle.samples) == 2


def test_import_csv_dir_encoding_error_and_missing_boreholes(tmp_path: Path) -> None:
    csv_dir = tmp_path / "broken_csv"
    csv_dir.mkdir()

    # Bajty niepoprawne zarówno w UTF-8, jak i w CP1250 (0x81 jest niezdefiniowane w cp1250)
    (csv_dir / "boreholes.csv").write_bytes(b"hole_id,x,y\nBH-1,\x81\x90,500000\n")

    result = import_csv_dir(csv_dir)
    enc_errors = [d for d in result.diagnostics if d.code == "IMPORT_ENCODING_ERROR"]
    assert len(enc_errors) == 1
    assert enc_errors[0].severity == Severity.ERROR
    assert enc_errors[0].table == "boreholes"
    assert enc_errors[0].row_ref == "boreholes.csv"
    assert not any(
        d.code == "IMPORT_MISSING_SHEET" and d.table == "boreholes" for d in result.diagnostics
    )

    empty_dir = tmp_path / "empty_csv"
    empty_dir.mkdir()
    res_empty = import_csv_dir(empty_dir)
    assert any(
        d.code == "IMPORT_MISSING_SHEET" and d.severity == Severity.ERROR and d.table == "boreholes"
        for d in res_empty.diagnostics
    )


def test_import_xlsx_corrupted_file_and_duplicate_column_diagnostics(tmp_path: Path) -> None:
    bad_xlsx = tmp_path / "corrupt.xlsx"
    bad_xlsx.write_bytes(b"not-a-valid-zip-or-xlsx-file")
    res_bad = import_xlsx(bad_xlsx)
    assert any(
        d.code == "IMPORT_READ_ERROR" and d.severity == Severity.ERROR and d.table == "project_meta"
        for d in res_bad.diagnostics
    )

    dup_xlsx = tmp_path / "dup_cols.xlsx"
    wb = openpyxl.Workbook()
    try:
        ws_bh = wb.active
        ws_bh.title = "boreholes"
        ws_bh.append(["hole_id", "id_otworu", "x", "y"])
        ws_bh.append(["BH-1", "IGNORED", 520000.0, 640000.0])

        ws_lith = wb.create_sheet("lithology")
        ws_lith.append(["hole_id", "depth_from", "depth_to"])

        ws_samp = wb.create_sheet("samples")
        ws_samp.append(["hole_id", "sample_id", "depth_from", "depth_to"])

        wb.save(dup_xlsx)
    finally:
        wb.close()

    res_dup = import_xlsx(dup_xlsx)
    assert len(res_dup.bundle.boreholes) == 1
    assert res_dup.bundle.boreholes[0].hole_id == "BH-1"
    assert any(
        d.code == "IMPORT_DUPLICATE_COLUMN" and d.severity == Severity.WARN
        for d in res_dup.diagnostics
    )

