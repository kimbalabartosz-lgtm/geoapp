from __future__ import annotations

import hashlib
import sqlite3
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import openpyxl
import pytest

from geobridge.exporters.ags4 import export_ags4
from geobridge.importers import (
    compute_sha256,
    export_template_xlsx,
    import_ags4,
    import_csv_dir,
    import_mdb,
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


def test_import_xlsx_multi_row_header_offset_and_trailing_empty_rows(tmp_path: Path) -> None:
    xlsx_path = tmp_path / "header_offset.xlsx"
    wb = openpyxl.Workbook()
    try:
        ws_bh = wb.active
        ws_bh.title = "boreholes"
        ws_bh.append(["Raport geologiczny — Załącznik 1"])
        ws_bh.append([None, None, None, None])
        ws_bh.append(["Data sporządzenia: 2026-05-01", "Autor: Jan"])
        ws_bh.append(["hole_id", "x", "y", "z_collar", "depth_total"])
        ws_bh.append(["BH-1", 450000.0, 550000.0, 120.5, 10.0])
        ws_bh.append([None, None, None, None, None])
        ws_bh.append(["   ", "", None, None, None])

        ws_lith = wb.create_sheet("lithology")
        ws_lith.append(["Tabela litologii"])
        ws_lith.append(["hole_id", "depth_from", "depth_to", "lith_code"])
        ws_lith.append(["BH-1", 0.0, 4.0, "Ps"])
        ws_lith.append([None, None, None, None])

        ws_samp = wb.create_sheet("samples")
        ws_samp.append(["hole_id", "sample_id", "depth_from", "depth_to"])
        ws_samp.append(["BH-1", "S-1", 1.0, 1.5])

        wb.save(xlsx_path)
    finally:
        wb.close()

    result = import_xlsx(xlsx_path)
    offset_diags = [d for d in result.diagnostics if d.code == "IMPORT_HEADER_OFFSET"]
    assert len(offset_diags) == 2
    assert all(d.severity == Severity.INFO for d in offset_diags)
    assert {(d.table, d.row_ref) for d in offset_diags} == {
        ("boreholes", "boreholes:4"),
        ("lithology_intervals", "lithology:2"),
    }
    assert not any(d.severity in {Severity.ERROR, Severity.WARN} for d in result.diagnostics)

    assert len(result.bundle.boreholes) == 1
    assert result.bundle.boreholes[0].hole_id == "BH-1"
    assert result.bundle.boreholes[0].source_row_ref == "boreholes:5"
    assert len(result.bundle.lithology) == 1
    assert result.bundle.lithology[0].source_row_ref == "lithology:3"
    assert len(result.bundle.samples) == 1
    assert result.bundle.samples[0].source_row_ref == "samples:2"

    # Gdy nagłówek jest poza pierwszymi 10 niepustymi wierszami, brak dopasowania -> IMPORT_MISSING_COLUMN
    too_deep_xlsx = tmp_path / "too_deep_header.xlsx"
    wb2 = openpyxl.Workbook()
    try:
        ws = wb2.active
        ws.title = "boreholes"
        for i in range(1, 12):
            ws.append([f"Linia tytułowa {i}"])
        ws.append(["hole_id", "x", "y"])
        ws.append(["BH-9", 450000.0, 550000.0])
        wb2.save(too_deep_xlsx)
    finally:
        wb2.close()

    res_too_deep = import_xlsx(too_deep_xlsx)
    assert res_too_deep.bundle.boreholes == []
    assert any(
        d.code == "IMPORT_MISSING_COLUMN" and d.table == "boreholes"
        for d in res_too_deep.diagnostics
    )
    assert not any(d.code == "IMPORT_HEADER_OFFSET" for d in res_too_deep.diagnostics)


def test_import_and_export_optional_water_and_insitu_sheets(tmp_path: Path) -> None:
    xlsx_path = tmp_path / "z_woda_i_sondowaniami.xlsx"
    wb = openpyxl.Workbook()
    try:
        ws_bh = wb.active
        ws_bh.title = "otwory"
        ws_bh.append(["hole_id", "x", "y", "depth_total"])
        ws_bh.append(["BH-1", 438125.0, 531902.0, 15.0])

        ws_lith = wb.create_sheet("litologia")
        ws_lith.append(["hole_id", "depth_from", "depth_to", "lith_code"])
        ws_lith.append(["BH-1", 0.0, 15.0, "Ps"])

        ws_samp = wb.create_sheet("probki")
        ws_samp.append(["hole_id", "sample_id", "depth_from", "depth_to"])
        ws_samp.append(["BH-1", "P-1", 2.0, 2.5])

        ws_water = wb.create_sheet("woda")
        ws_water.append(["hole_id", "zwierciadlo", "typ", "data", "uwagi"])
        ws_water.append(["BH-1", "3,2", "nawiercone", date(2026, 5, 10), "Napór subartezyjski"])
        ws_water.append(["BH-1", "2,8", "ustabilizowane", "2026-05-10 14:00", ""])
        ws_water.append(["BH-1", "4,1", "pomiar okresowy", "", "Poziom po odpompowaniu"])

        ws_insitu = wb.create_sheet("sondowania")
        ws_insitu.append(["hole_id", "rodzaj", "od", "do", "wynik", "uwagi"])
        ws_insitu.append(["BH-1", "cpt", "0,5", "12,0", "qc=8.4 MPa", "Sondowanie statyczne"])
        ws_insitu.append(["BH-1", "SPT", "4,0", "4,45", "N30=18", ""])
        ws_insitu.append(["BH-1", "dpl", "1,0", "3,0", "N10=12", ""])
        ws_insitu.append(["BH-1", "FVT", "5,0", "5,5", "cu=45 kPa", "Ścinarka obrotowa"])

        wb.save(xlsx_path)
    finally:
        wb.close()

    res = import_xlsx(xlsx_path, project_name="Woda i InSitu", project_id="proj-opt-1")
    assert res.diagnostics == []
    assert len(res.bundle.water_observations) == 3
    w0, w1, w2 = res.bundle.water_observations
    assert w0.depth_water == 3.2
    assert w0.observation_type == "STRUCK"
    assert w0.observed_at == "2026-05-10"
    assert w0.notes == "Napór subartezyjski"
    assert w0.source_row_ref == "woda:2"
    assert w1.observation_type == "STABILIZED"
    assert w1.observed_at == "2026-05-10 14:00"
    assert w2.observation_type == "OTHER"

    assert len(res.bundle.insitu_tests) == 4
    t0, t1, t2, t3 = res.bundle.insitu_tests
    assert t0.test_type == "CPT"
    assert t0.depth_from == 0.5
    assert t0.depth_to == 12.0
    assert t0.value_summary == "qc=8.4 MPa"
    assert t0.source_row_ref == "sondowania:2"
    assert t1.test_type == "SPT"
    assert t2.test_type == "DPL"
    assert t3.test_type == "OTHER"

    # Round-trip przez export_template_xlsx z niepustymi tabelami opcjonalnymi
    roundtrip_path = tmp_path / "template_5_sheets.xlsx"
    export_template_xlsx(res.bundle, roundtrip_path)

    wb_check = openpyxl.load_workbook(roundtrip_path, read_only=True)
    try:
        assert wb_check.sheetnames == [
            "boreholes",
            "lithology",
            "samples",
            "water_observations",
            "insitu_tests",
        ]
    finally:
        wb_check.close()

    res_roundtrip = import_xlsx(roundtrip_path)
    assert res_roundtrip.diagnostics == []
    assert len(res_roundtrip.bundle.water_observations) == 3
    assert [w.observation_type for w in res_roundtrip.bundle.water_observations] == [
        "STRUCK",
        "STABILIZED",
        "OTHER",
    ]
    assert len(res_roundtrip.bundle.insitu_tests) == 4
    assert [t.test_type for t in res_roundtrip.bundle.insitu_tests] == ["CPT", "SPT", "DPL", "OTHER"]

    # Szablon bez water/insitu nadal tworzy wyłącznie 3 arkusze
    minimal_bundle = DatasetBundle(
        project=ProjectMeta(project_id="min-1", name="Minimalny"),
        boreholes=[Borehole(hole_id="BH-1", x=438125.0, y=531902.0)],
    )
    minimal_path = tmp_path / "template_3_sheets.xlsx"
    export_template_xlsx(minimal_bundle, minimal_path)
    wb_min = openpyxl.load_workbook(minimal_path, read_only=True)
    try:
        assert wb_min.sheetnames == ["boreholes", "lithology", "samples"]
    finally:
        wb_min.close()


def test_import_ags4_roundtrip_with_export_ags4(tmp_path: Path) -> None:
    original = DatasetBundle(
        project=ProjectMeta(
            project_id="proj-ags-1",
            name="Linia kolejowa E20 — odcinek zachodni",
            crs_epsg=2180,
            depth_unit="m",
            author="Anna Nowak",
        ),
        boreholes=[
            Borehole(
                hole_id="OTW-01",
                x=438_125.75,
                y=531_902.25,
                z_collar=112.40,
                depth_total=12.0,
                crs_epsg=2180,
                status="COMPLETED",
            ),
        ],
        lithology=[
            LithologyInterval(
                hole_id="OTW-01",
                depth_from=0.0,
                depth_to=3.5,
                lith_code="Ps",
                lith_description="Piasek średni żółty",
                moisture_state="wilgotny",
                consistency="średnio zagęszczony",
            ),
            LithologyInterval(
                hole_id="OTW-01",
                depth_from=3.5,
                depth_to=12.0,
                lith_code="Gp",
                lith_description="Glina piaszczysta",
                moisture_state="małowilgotna",
                consistency="twardoplastyczna",
            ),
        ],
        samples=[
            SampleRecord(
                hole_id="OTW-01",
                sample_id="PR-01",
                depth_from=4.0,
                depth_to=4.5,
                sample_type="NNS",
                notes="Badanie trójosiowe",
            ),
        ],
    )

    ags_path = tmp_path / "eksport.ags"
    export_ags4(original, ags_path)

    imported = import_ags4(ags_path)
    assert imported.diagnostics == []
    bundle = imported.bundle

    assert bundle.project.project_id == "proj-ags-1"
    assert bundle.project.name == "Linia kolejowa E20 — odcinek zachodni"
    assert bundle.project.author == "Anna Nowak"
    assert bundle.project.crs_epsg == 2180
    assert bundle.project.depth_unit == "m"
    assert bundle.project.source_file == "eksport.ags"
    assert bundle.project.source_sha256 == compute_sha256(ags_path)

    assert len(bundle.boreholes) == 1
    bh = bundle.boreholes[0]
    assert bh.hole_id == "OTW-01"
    assert bh.x == 438_125.75
    assert bh.y == 531_902.25
    assert bh.z_collar == 112.40
    assert bh.depth_total == 12.0
    assert bh.crs_epsg == 2180
    assert bh.status == "COMPLETED"
    assert bh.source_row_ref.startswith("AGS4:LOCA:")

    assert len(bundle.lithology) == 2
    assert bundle.lithology[0].lith_code == "Ps"
    assert bundle.lithology[0].lith_description == "Piasek średni żółty"
    assert bundle.lithology[0].moisture_state == "wilgotny"
    assert bundle.lithology[0].consistency == "średnio zagęszczony"
    assert bundle.lithology[0].source_row_ref.startswith("AGS4:GEOL:")

    assert len(bundle.samples) == 1
    samp = bundle.samples[0]
    assert samp.sample_id == "PR-01"
    assert samp.depth_from == 4.0
    assert samp.depth_to == 4.5
    assert samp.sample_type == "NNS"
    assert samp.notes == "Badanie trójosiowe"
    assert samp.source_row_ref.startswith("AGS4:SAMP:")


def test_import_ags4_custom_features_and_error_diagnostics(tmp_path: Path) -> None:
    # Własny plik AGS4: numeryczny PROJ_LOC, GEOL_GEOL fallback, SAMP_ID i puste SAMP_BASE, błędne liczby
    custom_ags = tmp_path / "custom_diag.ags"
    custom_ags.write_bytes(
        (
            '"GROUP","PROJ"\r\n'
            '"HEADING","PROJ_ID","PROJ_NAME","PROJ_LOC","PROJ_ENG","PROJ_MEMO"\r\n'
            '"UNIT","","","","",""\r\n'
            '"TYPE","ID","X","X","X","X"\r\n'
            '"DATA","P-2177","Projekt 2000","2177","Marek Kowalski","Notatka"\r\n'
            "\r\n"
            '"GROUP","LOCA"\r\n'
            '"HEADING","LOCA_ID","LOCA_NATN","LOCA_NATE","LOCA_GL","LOCA_FDEP","LOCA_GREF","LOCA_STAT"\r\n'
            '"UNIT","","m","m","m","m","",""\r\n'
            '"TYPE","ID","2DP","2DP","2DP","2DP","PA","PA"\r\n'
            '"DATA","BH-A","bad_num","641000.0","105.0","10.0","EPSG:2177","OPEN"\r\n'
            "\r\n"
            '"GROUP","GEOL"\r\n'
            '"HEADING","LOCA_ID","GEOL_TOP","GEOL_BASE","GEOL_GEOL","GEOL_DESC","GEOL_REM"\r\n'
            '"UNIT","","m","m","","",""\r\n'
            '"TYPE","ID","2DP","2DP","X","X","X"\r\n'
            '"DATA","BH-A","0.0","3.0","G","Glina",""\r\n'
            '"DATA","BH-A","oops","5.0","Ps","Piasek",""\r\n'
            "\r\n"
            '"GROUP","SAMP"\r\n'
            '"HEADING","LOCA_ID","SAMP_ID","SAMP_TOP","SAMP_BASE","SAMP_TYPE","SAMP_REM"\r\n'
            '"UNIT","","","m","m","",""\r\n'
            '"TYPE","ID","ID","2DP","2DP","PA","X"\r\n'
            '"DATA","BH-A","SAMP-ONLY-ID","2.5","","D","Próbka punktowa"\r\n'
        ).encode()
    )

    res = import_ags4(custom_ags)
    assert res.bundle.project.project_id == "P-2177"
    assert res.bundle.project.crs_epsg == 2177
    assert res.bundle.project.author == "Marek Kowalski"

    assert len(res.bundle.boreholes) == 1
    bh = res.bundle.boreholes[0]
    assert bh.x is None
    assert bh.y == 641_000.0
    assert bh.crs_epsg == 2177
    assert bh.status == "OPEN"
    assert bh.source_row_ref == "AGS4:LOCA:11"

    assert len(res.bundle.lithology) == 1
    assert res.bundle.lithology[0].lith_code == "G"
    assert res.bundle.lithology[0].source_row_ref == "AGS4:GEOL:17"

    assert len(res.bundle.samples) == 1
    samp = res.bundle.samples[0]
    assert samp.sample_id == "SAMP-ONLY-ID"
    assert samp.depth_from == 2.5
    assert samp.depth_to == 2.5
    assert samp.source_row_ref == "AGS4:SAMP:24"

    type_errs = [d for d in res.diagnostics if d.code == "IMPORT_TYPE_ERROR"]
    assert len(type_errs) == 2
    assert any(d.row_ref == "AGS4:LOCA:11" and d.table == "boreholes" for d in type_errs)
    assert any(d.row_ref == "AGS4:GEOL:18" and d.table == "lithology_intervals" for d in type_errs)

    # Brakująca grupa LOCA
    no_loca = tmp_path / "no_loca.ags"
    no_loca.write_bytes(
        b'"GROUP","PROJ"\r\n'
        b'"HEADING","PROJ_ID","PROJ_NAME"\r\n'
        b'"UNIT","",""\r\n'
        b'"TYPE","ID","X"\r\n'
        b'"DATA","P-1","Bez LOCA"\r\n'
    )
    res_no_loca = import_ags4(no_loca)
    assert any(
        d.severity == Severity.ERROR and d.table == "boreholes" and "LOCA" in d.message
        for d in res_no_loca.diagnostics
    )

    # Błąd struktury AGS4 (DATA bez HEADING/UNIT/TYPE i niepoprawny deskryptor)
    malformed = tmp_path / "malformed.ags"
    malformed.write_bytes(
        b'"GROUP","LOCA"\r\n'
        b'"DATA","BH-1"\r\n'
        b'"UNKNOWN","X"\r\n'
    )
    res_malformed = import_ags4(malformed)
    read_errs = [d for d in res_malformed.diagnostics if d.code == "IMPORT_READ_ERROR"]
    assert len(read_errs) >= 2
    assert all(d.severity == Severity.ERROR for d in read_errs)

    # Błąd składni CSV (uszkodzone cudzysłowy powodujące csv.Error) -> IMPORT_READ_ERROR
    bad_csv_ags = tmp_path / "bad_quote.ags"
    bad_csv_ags.write_bytes(
        b'"GROUP","LOCA"\r\n'
        b'"HEADING","LOCA_ID"\r\n'
        b'"UNIT",""\r\n'
        b'"TYPE","ID"\r\n'
        b'"DATA","BH"1"\r\n'
    )
    res_bad_csv = import_ags4(bad_csv_ags)
    assert any(d.code == "IMPORT_READ_ERROR" for d in res_bad_csv.diagnostics)


def test_import_mdb_sqlite_mock_and_pyodbc_error_handling(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mdb_path = tmp_path / "baza_geotech.mdb"
    mdb_path.write_bytes(b"mock-access-mdb-content")

    def sqlite_factory(_path: Path) -> sqlite3.Connection:
        conn = sqlite3.connect(":memory:")
        conn.execute(
            "CREATE TABLE otwory (id_otworu TEXT, x REAL, y REAL, rzedna REAL, glebokosc REAL)"
        )
        conn.execute("INSERT INTO otwory VALUES ('OTW-MDB-1', 438100.0, 531900.0, 125.5, 14.0)")
        conn.execute(
            "CREATE TABLE warstwy (hole_id TEXT, od REAL, do REAL, kod TEXT, opis TEXT)"
        )
        conn.execute("INSERT INTO warstwy VALUES ('OTW-MDB-1', 0.0, 14.0, 'Gp', 'Glina piaszczysta')")
        conn.execute(
            "CREATE TABLE probki (hole_id TEXT, nr_probki TEXT, od REAL, do REAL, typ TEXT)"
        )
        conn.execute("INSERT INTO probki VALUES ('OTW-MDB-1', 'PR-MDB-1', 3.0, 3.4, 'NNS')")
        conn.execute(
            "CREATE TABLE water (hole_id TEXT, depth_water REAL, observation_type TEXT)"
        )
        conn.execute("INSERT INTO water VALUES ('OTW-MDB-1', 4.2, 'nawiercone')")
        conn.execute(
            "CREATE TABLE insitu (hole_id TEXT, test_type TEXT, depth_from REAL, depth_to REAL, value_summary TEXT)"
        )
        conn.execute("INSERT INTO insitu VALUES ('OTW-MDB-1', 'CPT', 1.0, 10.0, 'qc=6.2 MPa')")
        conn.commit()
        return conn

    res = import_mdb(
        mdb_path,
        project_name="Projekt MDB",
        author="Inżynier",
        connection_factory=sqlite_factory,
    )
    assert res.diagnostics == []
    assert res.bundle.project.name == "Projekt MDB"
    assert res.bundle.project.source_file == "baza_geotech.mdb"
    assert res.bundle.project.source_sha256 == compute_sha256(mdb_path)
    assert len(res.bundle.boreholes) == 1
    assert res.bundle.boreholes[0].hole_id == "OTW-MDB-1"
    assert res.bundle.boreholes[0].source_row_ref == "otwory:2"
    assert len(res.bundle.lithology) == 1
    assert res.bundle.lithology[0].lith_code == "Gp"
    assert len(res.bundle.samples) == 1
    assert res.bundle.samples[0].sample_id == "PR-MDB-1"
    assert len(res.bundle.water_observations) == 1
    assert res.bundle.water_observations[0].observation_type == "STRUCK"
    assert len(res.bundle.insitu_tests) == 1
    assert res.bundle.insitu_tests[0].test_type == "CPT"

    # Weryfikacja ścieżki cursor.tables() (symulacja kursora pyodbc)
    class _PyodbcLikeCursor:
        def __init__(self, inner: sqlite3.Cursor) -> None:
            self._inner = inner

        def tables(self) -> list[Any]:
            return [
                SimpleNamespace(table_name="MSysObjects", table_type="SYSTEM TABLE"),
                SimpleNamespace(table_name="otwory", table_type="TABLE"),
            ]

        def execute(self, sql: str) -> Any:
            return self._inner.execute(sql)

        @property
        def description(self) -> Any:
            return self._inner.description

        def fetchall(self) -> list[Any]:
            return self._inner.fetchall()

        def close(self) -> None:
            self._inner.close()

    class _PyodbcLikeConn:
        def __init__(self, inner: sqlite3.Connection) -> None:
            self._inner = inner

        def cursor(self) -> _PyodbcLikeCursor:
            return _PyodbcLikeCursor(self._inner.cursor())

        def close(self) -> None:
            self._inner.close()

    res_tables = import_mdb(
        mdb_path,
        connection_factory=lambda p: _PyodbcLikeConn(sqlite_factory(p)),
    )
    assert len(res_tables.bundle.boreholes) == 1
    assert res_tables.bundle.boreholes[0].hole_id == "OTW-MDB-1"

    # Brak pyodbc -> jasny RuntimeError po polsku z instrukcją pip install "geobridge-qa[mdb]"
    monkeypatch.setitem(sys.modules, "pyodbc", None)
    with pytest.raises(RuntimeError) as exc_info:
        import_mdb(mdb_path)
    msg = str(exc_info.value)
    assert 'pip install "geobridge-qa[mdb]"' in msg
    assert "ODBC" in msg

    # Błąd sterownika ODBC podczas connect() -> również RuntimeError po polsku
    fake_pyodbc = SimpleNamespace(
        connect=lambda _conn_str: (_ for _ in ()).throw(OSError("IM002 Driver not found"))
    )
    monkeypatch.setitem(sys.modules, "pyodbc", fake_pyodbc)
    with pytest.raises(RuntimeError) as driver_exc:
        import_mdb(mdb_path)
    assert "Microsoft Access Driver" in str(driver_exc.value)
    assert 'pip install "geobridge-qa[mdb]"' in str(driver_exc.value)


def test_import_csv_dir_header_offset_and_optional_water_insitu(tmp_path: Path) -> None:
    csv_dir = tmp_path / "csv_optional"
    csv_dir.mkdir()

    (csv_dir / "otwory.csv").write_text(
        "Raport CSV, odcinek testowy\n"
        "id_otworu;x;y;glebokosc\n"
        "BH-CSV-1;440000,0;540000,0;10,0\n\n",
        encoding="utf-8",
    )
    (csv_dir / "woda.csv").write_text(
        "hole_id;depth;typ;czas\n"
        "BH-CSV-1;2,5;struck;2026-06-01\n",
        encoding="utf-8",
    )
    (csv_dir / "cpt.csv").write_text(
        "hole_id;typ;od;do;wartosc\n"
        "BH-CSV-1;CPT;0,5;8,0;qc=10 MPa\n",
        encoding="utf-8",
    )

    res = import_csv_dir(csv_dir)
    assert any(
        d.code == "IMPORT_HEADER_OFFSET" and d.severity == Severity.INFO and d.row_ref == "otwory.csv:2"
        for d in res.diagnostics
    )
    assert len(res.bundle.boreholes) == 1
    assert res.bundle.boreholes[0].source_row_ref == "otwory.csv:3"
    assert len(res.bundle.water_observations) == 1
    assert res.bundle.water_observations[0].observation_type == "STRUCK"
    assert res.bundle.water_observations[0].depth_water == 2.5
    assert len(res.bundle.insitu_tests) == 1
    assert res.bundle.insitu_tests[0].test_type == "CPT"
    assert res.bundle.insitu_tests[0].value_summary == "qc=10 MPa"

