from __future__ import annotations

import csv
import io
import json
import sqlite3
from pathlib import Path

import geopandas as gpd
import pyogrio
import pytest
from pyproj import CRS, Transformer
from python_ags4 import AGS4

from geobridge.diff import diff_bundles, format_diff_markdown
from geobridge.exporters import (
    ExportBlockedError,
    ExportResult,
    check_export_gate,
    export_ags4,
    export_audit_report_json,
    export_audit_report_markdown,
    export_borehole_cards_html,
    export_dxf,
    export_geojson,
    export_gpkg,
    validate_ags4_text,
)
from geobridge.models import (
    RULESET_VERSION,
    SCHEMA_VERSION,
    AuditFinding,
    AuditLogEntry,
    Borehole,
    DatasetBundle,
    InSituTest,
    LithologyInterval,
    ProjectMeta,
    SampleRecord,
    Severity,
    WaterObservation,
)
from geobridge.qa.engine import QAEngine
from tests.fixtures.dirty_bundle import build_dirty_bundle


def _build_clean_bundle() -> DatasetBundle:
    project = ProjectMeta(
        project_id="proj-clean-001",
        name='Linia kolejowa nr 7 "Otwock"',
        crs_epsg=2180,
        depth_unit="m",
        author="Jan Kowalski",
        source_file="clean_boreholes.xlsx",
        source_sha256="a" * 64,
    )
    boreholes = [
        Borehole(
            hole_id="BH-01",
            x=520_120.5,  # Northing (PUWG 1992)
            y=638_410.2,  # Easting (PUWG 1992)
            z_collar=112.4,
            depth_total=10.0,
            crs_epsg=2180,
            status="COMPLETED",
            source_row_ref="BH:2",
        ),
        Borehole(
            hole_id="BH-02",
            x=521_000.75,
            y=639_250.125,
            z_collar=115.0,
            depth_total=6.5,
            crs_epsg=2180,
            status="OPEN",
            source_row_ref="BH:3",
        ),
    ]
    lithology = [
        LithologyInterval(
            hole_id="BH-01",
            depth_from=0.0,
            depth_to=2.5,
            lith_code="G",
            lith_description='Glina piaszczysta "twardoplastyczna", wilgotna',
            moisture_state="wilgotny",
            consistency="tpl",
            source_row_ref="GEOL:2",
        ),
        LithologyInterval(
            hole_id="BH-01",
            depth_from=2.5,
            depth_to=10.0,
            lith_code="Ps",
            lith_description="Piasek średni żółty",
            source_row_ref="GEOL:3",
        ),
        LithologyInterval(
            hole_id="BH-02",
            depth_from=0.0,
            depth_to=6.5,
            lith_code="Ż",
            lith_description="Żwir rzeczny",
            source_row_ref="GEOL:4",
        ),
    ]
    samples = [
        SampleRecord(
            hole_id="BH-01",
            sample_id="S-01",
            depth_from=1.0,
            depth_to=1.5,
            sample_type="NNS",
            notes='Próbka "nienaruszona"',
            source_row_ref="SAMP:2",
        ),
        SampleRecord(
            hole_id="BH-02",
            sample_id="S-02",
            depth_from=3.0,
            depth_to=3.4,
            sample_type="D",
            notes="Próbka okruchowa",
            source_row_ref="SAMP:3",
        ),
    ]
    return DatasetBundle(
        project=project,
        boreholes=boreholes,
        lithology=lithology,
        samples=samples,
    )


def _parse_ags4_groups(content: str) -> dict[str, dict[str, object]]:
    groups: dict[str, dict[str, object]] = {}
    current: dict[str, object] | None = None
    for row in csv.reader(io.StringIO(content, newline="")):
        if not row:
            current = None
            continue
        desc = row[0]
        if desc == "GROUP":
            current = {"headings": [], "units": [], "types": [], "rows": []}
            groups[row[1]] = current
        elif current is not None:
            if desc == "HEADING":
                current["headings"] = row[1:]
            elif desc == "UNIT":
                current["units"] = row[1:]
            elif desc == "TYPE":
                current["types"] = row[1:]
            elif desc == "DATA":
                headings = current["headings"]
                assert isinstance(headings, list)
                data_rows = current["rows"]
                assert isinstance(data_rows, list)
                data_rows.append(dict(zip(headings, row[1:], strict=True)))
    return groups


def test_dirty_bundle_blocks_ags4_and_gpkg_exports(tmp_path: Path) -> None:
    dirty = build_dirty_bundle()
    ags_out = tmp_path / "blocked.ags"
    gpkg_out = tmp_path / "blocked.gpkg"

    with pytest.raises(ExportBlockedError) as ags_exc:
        export_ags4(dirty, ags_out)
    assert ags_exc.value.report.passed_gate is False
    assert ags_exc.value.report.error_count > 0
    assert str(ags_exc.value.report.error_count) in str(ags_exc.value)
    assert "BH_MISSING_COORDS" in str(ags_exc.value)
    assert not ags_out.exists()

    with pytest.raises(ExportBlockedError) as gpkg_exc:
        export_gpkg(dirty, gpkg_out)
    assert gpkg_exc.value.report.passed_gate is False
    assert gpkg_exc.value.report.error_count > 0
    assert not gpkg_out.exists()


def test_extra_findings_error_blocks_clean_bundle_while_warn_allows(tmp_path: Path) -> None:
    clean = _build_clean_bundle()
    import_error = AuditFinding(
        severity=Severity.ERROR,
        code="IMPORT_TYPE_ERROR",
        hole_id="BH-01",
        table="boreholes",
        row_ref="BH:2",
        message="Niepoprawny typ wartości w kolumnie z_collar.",
    )
    import_warn = AuditFinding(
        severity=Severity.WARN,
        code="IMPORT_HEADER_NORMALIZED",
        hole_id="",
        table="project_meta",
        row_ref="HDR:1",
        message="Znormalizowano nazwę kolumny.",
    )

    with pytest.raises(ExportBlockedError) as exc_info:
        export_ags4(clean, tmp_path / "blocked_extra.ags", extra_findings=[import_error])
    assert exc_info.value.report.error_count == 1
    assert any(f.code == "IMPORT_TYPE_ERROR" for f in exc_info.value.report.findings)
    assert "IMPORT_TYPE_ERROR" in str(exc_info.value)

    with pytest.raises(ExportBlockedError):
        export_gpkg(clean, tmp_path / "blocked_extra.gpkg", extra_findings=[import_error])

    warn_result = export_ags4(
        clean,
        tmp_path / "warn_only.ags",
        extra_findings=[import_warn],
    )
    assert warn_result.report.passed_gate is True
    assert warn_result.report.warn_count == 1
    assert warn_result.report.findings[0].code == "IMPORT_HEADER_NORMALIZED"


def test_force_export_allows_dirty_bundle_and_preserves_report(tmp_path: Path) -> None:
    dirty = build_dirty_bundle()
    ags_path = tmp_path / "forced.ags"
    gpkg_path = tmp_path / "forced.gpkg"

    ags_res = export_ags4(dirty, ags_path, force=True)
    assert isinstance(ags_res, ExportResult)
    assert ags_res.output_path == ags_path
    assert ags_path.exists()
    assert ags_res.report.passed_gate is False
    assert ags_res.report.error_count > 0
    assert ags_res.row_counts["LOCA"] == len(dirty.boreholes)
    assert validate_ags4_text(ags_path.read_text(encoding="utf-8")) == []

    gpkg_res = export_gpkg(dirty, gpkg_path, force=True)
    assert gpkg_res.output_path == gpkg_path
    assert gpkg_path.exists()
    assert gpkg_res.report.passed_gate is False
    assert gpkg_res.report.error_count > 0
    assert gpkg_res.row_counts == {
        "boreholes": len(dirty.boreholes),
        "lithology_intervals": len(dirty.lithology),
        "sample_records": len(dirty.samples),
        "water_observations": len(dirty.water_observations),
        "insitu_tests": len(dirty.insitu_tests),
        "audit_findings": len(gpkg_res.report.findings),
    }

    # Borehole missing x (BH-02) has NULL geometry in GeoPackage
    with sqlite3.connect(gpkg_path) as conn:
        geom_rows = conn.execute(
            "SELECT hole_id, geom FROM boreholes ORDER BY fid"
        ).fetchall()
        srs_ids = {
            row[0]
            for row in conn.execute("SELECT srs_id FROM gpkg_spatial_ref_sys").fetchall()
        }
        findings_count = conn.execute("SELECT COUNT(*) FROM audit_findings").fetchone()[0]
        app_id = conn.execute("PRAGMA application_id;").fetchone()[0]

    assert app_id == 1196444487
    assert any(hole_id == "BH-02" and geom is None for hole_id, geom in geom_rows)
    assert {-1, 0, 4326, 2180, 2177}.issubset(srs_ids)
    assert findings_count == len(gpkg_res.report.findings)

    forced_gdf = gpd.read_file(gpkg_path, layer="boreholes")
    assert len(forced_gdf) == len(dirty.boreholes)
    bh02_geom = forced_gdf.loc[forced_gdf["hole_id"] == "BH-02", "geometry"].iloc[0]
    assert bh02_geom is None


def test_clean_bundle_exports_valid_ags4_and_coordinate_mapping(tmp_path: Path) -> None:
    clean = _build_clean_bundle()
    ags_path = tmp_path / "clean.ags"

    result = export_ags4(clean, ags_path)
    assert result.report.passed_gate is True
    assert result.row_counts["LOCA"] == 2
    assert result.row_counts["GEOL"] == 3
    assert result.row_counts["SAMP"] == 2

    raw_bytes = ags_path.read_bytes()
    assert b"\r\n" in raw_bytes
    content = raw_bytes.decode("utf-8")

    # Every non-empty line is CSV QUOTE_ALL formatted
    for line in content.splitlines():
        if line:
            assert line.startswith('"') and line.endswith('"')

    assert validate_ags4_text(content) == []

    groups = _parse_ags4_groups(content)
    assert {"TRAN", "PROJ", "ABBR", "TYPE", "UNIT", "LOCA", "GEOL", "SAMP"}.issubset(
        groups.keys()
    )

    proj_rows = groups["PROJ"]["rows"]
    assert isinstance(proj_rows, list)
    assert len(proj_rows) == 1
    assert proj_rows[0]["PROJ_ID"] == clean.project.project_id
    assert proj_rows[0]["PROJ_NAME"] == clean.project.name
    memo = proj_rows[0]["PROJ_MEMO"]
    assert "EPSG:2180" in memo
    assert SCHEMA_VERSION in memo
    assert clean.project.source_sha256 in memo

    loca_rows = groups["LOCA"]["rows"]
    assert isinstance(loca_rows, list)
    assert len(loca_rows) == 2
    by_id = {row["LOCA_ID"]: row for row in loca_rows}
    for bh in clean.boreholes:
        row = by_id[bh.hole_id]
        assert float(row["LOCA_NATN"]) == pytest.approx(bh.x)
        assert float(row["LOCA_NATE"]) == pytest.approx(bh.y)
        assert float(row["LOCA_GL"]) == pytest.approx(bh.z_collar)
        assert float(row["LOCA_FDEP"]) == pytest.approx(bh.depth_total)

    geol_rows = groups["GEOL"]["rows"]
    assert isinstance(geol_rows, list)
    assert geol_rows[0]["GEOL_DESC"] == 'Glina piaszczysta "twardoplastyczna", wilgotna'
    assert geol_rows[2]["GEOL_LEG"] == "Ż"


def test_validate_ags4_text_catches_structural_violations() -> None:
    assert validate_ags4_text("")

    missing_type = "\n".join(
        [
            '"GROUP","PROJ"',
            '"HEADING","PROJ_ID","PROJ_NAME"',
            '"UNIT","",""',
            '"DATA","p1","Test"',
        ]
    )
    errs_missing_type = validate_ags4_text(missing_type)
    assert any("TYPE" in err for err in errs_missing_type)

    col_mismatch = "\n".join(
        [
            '"GROUP","PROJ"',
            '"HEADING","PROJ_ID","PROJ_NAME"',
            '"UNIT",""',
            '"TYPE","ID","X"',
            '"DATA","p1","Test"',
            "",
            '"GROUP","LOCA"',
            '"HEADING","LOCA_ID"',
            '"UNIT",""',
            '"TYPE","ID"',
            '"DATA","BH-1","extra"',
        ]
    )
    errs_mismatch = validate_ags4_text(col_mismatch)
    assert len(errs_mismatch) >= 2

    empty_loca = "\n".join(
        [
            '"GROUP","PROJ"',
            '"HEADING","PROJ_ID","PROJ_NAME"',
            '"UNIT","",""',
            '"TYPE","ID","X"',
            '"DATA","p1","Test"',
            "",
            '"GROUP","LOCA"',
            '"HEADING","LOCA_ID"',
            '"UNIT",""',
            '"TYPE","ID"',
        ]
    )
    errs_empty_loca = validate_ags4_text(empty_loca)
    assert any("LOCA" in err for err in errs_empty_loca)


def test_clean_bundle_exports_valid_gpkg_readable_by_pyogrio_and_geopandas(
    tmp_path: Path,
) -> None:
    clean = _build_clean_bundle()
    gpkg_path = tmp_path / "clean.gpkg"

    result = export_gpkg(clean, gpkg_path)
    assert result.report.passed_gate is True
    assert gpkg_path.exists()

    layers = {name: geom_type for name, geom_type in pyogrio.list_layers(gpkg_path)}
    assert "boreholes" in layers
    assert "Point" in str(layers["boreholes"])
    assert "lithology_intervals" in layers
    assert "sample_records" in layers
    assert "audit_findings" in layers

    gdf = gpd.read_file(gpkg_path, layer="boreholes")
    assert gdf.crs is not None
    assert gdf.crs.to_epsg() == 2180
    assert len(gdf) == 2

    for bh in clean.boreholes:
        row = gdf.loc[gdf["hole_id"] == bh.hole_id].iloc[0]
        geom = row["geometry"]
        assert geom is not None
        assert geom.geom_type == "Point"
        # GIS planar coordinates: x = Easting (bh.y), y = Northing (bh.x)
        assert geom.x == pytest.approx(bh.y)
        assert geom.y == pytest.approx(bh.x)
        assert float(row["x"]) == pytest.approx(bh.x)
        assert float(row["y"]) == pytest.approx(bh.y)
        assert float(row["z_collar"]) == pytest.approx(bh.z_collar)
        assert float(row["depth_total"]) == pytest.approx(bh.depth_total)
        assert int(row["crs_epsg"]) == 2180

    lith_df = pyogrio.read_dataframe(gpkg_path, layer="lithology_intervals")
    assert len(lith_df) == 3
    assert set(lith_df["lith_code"]) == {"G", "Ps", "Ż"}

    samp_df = pyogrio.read_dataframe(gpkg_path, layer="sample_records")
    assert len(samp_df) == 2
    assert set(samp_df["sample_id"]) == {"S-01", "S-02"}

    findings_df = pyogrio.read_dataframe(gpkg_path, layer="audit_findings")
    assert len(findings_df) == 0

    with sqlite3.connect(gpkg_path) as conn:
        srs_rows = {
            r[0]: r[1]
            for r in conn.execute(
                "SELECT srs_id, definition FROM gpkg_spatial_ref_sys"
            ).fetchall()
        }
        assert {-1, 0, 4326, 2180}.issubset(srs_rows.keys())
        assert "PROJCS[" in srs_rows[2180]
        contents = dict(
            conn.execute("SELECT table_name, data_type FROM gpkg_contents").fetchall()
        )
        assert contents == {
            "boreholes": "features",
            "lithology_intervals": "attributes",
            "sample_records": "attributes",
            "water_observations": "attributes",
            "insitu_tests": "attributes",
            "audit_findings": "attributes",
        }


def test_audit_reports_json_and_markdown_include_traceability_fields(
    tmp_path: Path,
) -> None:
    dirty = build_dirty_bundle()
    report = check_export_gate(dirty, force=True, engine=QAEngine())
    audit_log = [
        AuditLogEntry(
            project_id=dirty.project.project_id,
            actor="reviewer",
            action="APPROVE_CHANGESET",
            table="boreholes",
            record_key="BH-02",
            field_name="x",
            old_value="",
            new_value="520200.0",
            reason="Uzupełniono z operatu | pomiar GNSS",
            source_sha256=dirty.project.source_sha256,
        )
    ]

    json_path = tmp_path / "audit_report.json"
    md_path = tmp_path / "audit_report.md"

    ret_json = export_audit_report_json(
        report,
        json_path,
        project=dirty.project,
        audit_log=audit_log,
    )
    ret_md = export_audit_report_markdown(
        report,
        md_path,
        project=dirty.project,
        audit_log=audit_log,
    )
    assert ret_json == json_path
    assert ret_md == md_path

    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["schema_version"] == SCHEMA_VERSION
    assert payload["ruleset_version"] == RULESET_VERSION
    assert payload["source_sha256"] == dirty.project.source_sha256
    assert payload["passed_gate"] is False
    assert payload["counts"]["error_count"] == report.error_count
    assert payload["counts"]["warn_count"] == report.warn_count
    assert payload["counts"]["info_count"] == report.info_count
    assert payload["counts"]["total"] == len(report.findings)
    assert len(payload["findings"]) == len(report.findings)
    assert len(payload["audit_log"]) == 1
    assert payload["audit_log"][0]["action"] == "APPROVE_CHANGESET"
    assert payload["project"]["project_id"] == dirty.project.project_id

    md_text = md_path.read_text(encoding="utf-8")
    assert SCHEMA_VERSION in md_text
    assert RULESET_VERSION in md_text
    assert dirty.project.source_sha256 in md_text
    assert "BLOCKED" in md_text
    assert str(report.error_count) in md_text
    assert "BH_MISSING_COORDS" in md_text
    assert "APPROVE_CHANGESET" in md_text
    assert r"Uzupełniono z operatu \| pomiar GNSS" in md_text


def test_exporters_handle_cm_units_overwrite_empty_children_and_clean_reports(
    tmp_path: Path,
) -> None:
    bundle = DatasetBundle(
        project=ProjectMeta(
            project_id="proj-cm-001",
            name="Projekt w centymetrach",
            crs_epsg=2180,
            depth_unit="cm",
            source_sha256="b" * 64,
        ),
        boreholes=[
            Borehole(
                hole_id="BH-CM-1",
                x=500_000.0,
                y=600_000.0,
                z_collar=105.5,
                depth_total=1250.0,
                status="COMPLETED",
            )
        ],
    )
    custom_engine = QAEngine(ruleset_version="custom-qa-2.0.0")
    ags_path = tmp_path / "cm.ags"
    gpkg_path = tmp_path / "cm.gpkg"

    ags_path.write_text("stale", encoding="utf-8")
    gpkg_path.write_bytes(b"stale")

    ags_res = export_ags4(bundle, ags_path, engine=custom_engine)
    gpkg_res = export_gpkg(bundle, gpkg_path, engine=custom_engine)

    assert ags_res.report.ruleset_version == "custom-qa-2.0.0"
    assert gpkg_res.report.ruleset_version == "custom-qa-2.0.0"

    ags_text = ags_path.read_text(encoding="utf-8")
    assert validate_ags4_text(ags_text) == []
    groups = _parse_ags4_groups(ags_text)
    unit_codes = {row["UNIT_UNIT"] for row in groups["UNIT"]["rows"]}  # type: ignore[index, attr-defined]
    assert {"m", "cm"}.issubset(unit_codes)
    assert "cm" in groups["LOCA"]["units"]  # type: ignore[operator]

    gdf = gpd.read_file(gpkg_path, layer="boreholes")
    assert len(gdf) == 1
    assert gdf.crs is not None and gdf.crs.to_epsg() == 2180

    clean_json = export_audit_report_json(ags_res.report, tmp_path / "clean.json")
    clean_md = export_audit_report_markdown(ags_res.report, tmp_path / "clean.md")
    json_data = json.loads(clean_json.read_text(encoding="utf-8"))
    assert json_data["passed_gate"] is True
    assert json_data["project"] is None
    assert json_data["findings"] == []
    assert json_data["audit_log"] == []
    assert "PASSED" in clean_md.read_text(encoding="utf-8")



def test_ags4_export_passes_official_python_ags4_validator(tmp_path: Path) -> None:
    ascii_bundle = DatasetBundle(
        project=ProjectMeta(
            project_id="proj-ags4-ascii",
            name="Railway Line 7 Otwock",
            crs_epsg=2180,
            depth_unit="m",
            author="Jan Kowalski",
            source_file="clean_boreholes.xlsx",
            source_sha256="a" * 64,
        ),
        boreholes=[
            Borehole(
                hole_id="BH-01",
                x=520_120.5,
                y=638_410.2,
                z_collar=112.4,
                depth_total=10.0,
                crs_epsg=2180,
                status="COMPLETED",
                source_row_ref="BH:2",
            )
        ],
        lithology=[
            LithologyInterval(
                hole_id="BH-01",
                depth_from=0.0,
                depth_to=10.0,
                lith_code="G",
                lith_description="Sandy clay, stiff",
                source_row_ref="GEOL:2",
            )
        ],
        samples=[
            SampleRecord(
                hole_id="BH-01",
                sample_id="S-01",
                depth_from=1.0,
                depth_to=1.5,
                sample_type="D",
                notes="Disturbed sample",
                source_row_ref="SAMP:2",
            )
        ],
    )
    ags_ascii = tmp_path / "official_ascii.ags"
    export_ags4(ascii_bundle, ags_ascii)

    check_ascii = AGS4.check_file(str(ags_ascii), standard_AGS4_dictionary="4.1")
    non_meta_ascii = {k for k in check_ascii if k not in {"Metadata", "Summary of data"}}
    assert non_meta_ascii == set(), f"Niespodziewane błędy AGS4: {check_ascii}"

    # Wariant z polskimi znakami UTF-8 przechodzi wszystkie reguły strukturalne i słownikowe
    # (zgłaszając jedynie regułę ASCII Rule 1 dla znaków spoza 0-127)
    clean_pl = _build_clean_bundle()
    ags_pl = tmp_path / "official_pl.ags"
    export_ags4(clean_pl, ags_pl)
    check_pl = AGS4.check_file(str(ags_pl), standard_AGS4_dictionary="4.1")
    structural_errors = {
        k
        for k in check_pl
        if k
        not in {
            "Metadata",
            "Summary of data",
            "General",
            "AGS Format Rule 1",
            "FYI (Related to Rule 1)",
        }
    }
    assert structural_errors == set(), f"Błędy strukturalne/słownikowe AGS4: {check_pl}"


def test_gpkg_reprojects_mixed_borehole_crs_to_project_crs(tmp_path: Path) -> None:
    # Otwór BH-2177 w PUWG 2000 strefa 6 (EPSG:2177) wewnątrz projektu EPSG:2180
    bundle = DatasetBundle(
        project=ProjectMeta(
            project_id="proj-mixed-crs",
            name="Projekt wielostrefowy",
            crs_epsg=2180,
            depth_unit="m",
        ),
        boreholes=[
            Borehole(
                hole_id="BH-2180",
                x=486_786.39,
                y=637_231.09,
                z_collar=110.0,
                depth_total=5.0,
                crs_epsg=2180,
                status="COMPLETED",
            ),
            Borehole(
                hole_id="BH-2177",
                x=5_780_000.0,
                y=6_450_000.0,
                z_collar=112.0,
                depth_total=6.0,
                crs_epsg=2177,
                status="COMPLETED",
            ),
        ],
    )
    gpkg_path = tmp_path / "mixed.gpkg"
    export_gpkg(bundle, gpkg_path)

    gdf = gpd.read_file(gpkg_path, layer="boreholes")
    assert gdf.crs is not None and gdf.crs.to_epsg() == 2180
    assert len(gdf) == 2

    transformer = Transformer.from_crs(CRS.from_epsg(2177), CRS.from_epsg(2180), always_xy=True)
    expected_e, expected_n = transformer.transform(6_450_000.0, 5_780_000.0)

    row_2177 = gdf.loc[gdf["hole_id"] == "BH-2177"].iloc[0]
    assert row_2177["geometry"].x == pytest.approx(expected_e, abs=0.05)
    assert row_2177["geometry"].y == pytest.approx(expected_n, abs=0.05)
    # Atrybuty zachowują oryginalne współrzędne i oryginalny EPSG otworu
    assert float(row_2177["x"]) == pytest.approx(5_780_000.0)
    assert float(row_2177["y"]) == pytest.approx(6_450_000.0)
    assert int(row_2177["crs_epsg"]) == 2177


def _build_rich_clean_bundle() -> DatasetBundle:
    base = _build_clean_bundle()
    return base.model_copy(
        update={
            "water_observations": [
                WaterObservation(
                    hole_id="BH-01",
                    depth_water=3.2,
                    observation_type="STABILIZED",
                    observed_at="2026-05-10",
                    notes="Zwierciadło napięte",
                    source_row_ref="WTR:2",
                ),
                WaterObservation(
                    hole_id="BH-02",
                    depth_water=1.8,
                    observation_type="STRUCK",
                    observed_at="2026-05-11",
                    notes="Sączenie",
                    source_row_ref="WTR:3",
                ),
            ],
            "insitu_tests": [
                InSituTest(
                    hole_id="BH-01",
                    test_type="CPT",
                    depth_from=1.0,
                    depth_to=8.5,
                    value_summary="qc=8.5 MPa",
                    notes="Stożek elektryczny",
                    source_row_ref="TST:2",
                ),
                InSituTest(
                    hole_id="BH-02",
                    test_type="SPT",
                    depth_from=2.0,
                    depth_to=2.45,
                    value_summary="N30=18",
                    notes="Sonda cylindryczna",
                    source_row_ref="TST:3",
                ),
            ],
        }
    )


def _parse_dxf_pairs(content: str) -> list[tuple[int, str]]:
    lines = content.splitlines()
    assert len(lines) % 2 == 0
    return [(int(lines[i]), lines[i + 1]) for i in range(0, len(lines), 2)]


def test_gpkg_includes_water_observations_and_insitu_tests_attribute_layers(
    tmp_path: Path,
) -> None:
    bundle = _build_rich_clean_bundle()
    gpkg_path = tmp_path / "rich.gpkg"

    result = export_gpkg(bundle, gpkg_path)
    assert result.report.passed_gate is True
    assert result.row_counts["water_observations"] == 2
    assert result.row_counts["insitu_tests"] == 2

    layers = {name: geom_type for name, geom_type in pyogrio.list_layers(gpkg_path)}
    assert "water_observations" in layers
    assert "insitu_tests" in layers

    water_df = pyogrio.read_dataframe(gpkg_path, layer="water_observations")
    assert len(water_df) == 2
    assert set(water_df["observation_type"]) == {"STABILIZED", "STRUCK"}
    assert set(water_df["hole_id"]) == {"BH-01", "BH-02"}

    insitu_df = pyogrio.read_dataframe(gpkg_path, layer="insitu_tests")
    assert len(insitu_df) == 2
    assert set(insitu_df["test_type"]) == {"CPT", "SPT"}
    assert set(insitu_df["value_summary"]) == {"qc=8.5 MPa", "N30=18"}

    with sqlite3.connect(gpkg_path) as conn:
        contents = dict(
            conn.execute("SELECT table_name, data_type FROM gpkg_contents").fetchall()
        )
    assert contents["water_observations"] == "attributes"
    assert contents["insitu_tests"] == "attributes"


def test_geojson_export_reprojects_to_wgs84_and_enforces_gate(tmp_path: Path) -> None:
    dirty = build_dirty_bundle()
    blocked_path = tmp_path / "blocked.geojson"
    with pytest.raises(ExportBlockedError):
        export_geojson(dirty, blocked_path)
    assert not blocked_path.exists()

    forced_path = tmp_path / "forced.geojson"
    forced_res = export_geojson(dirty, forced_path, force=True)
    assert forced_res.report.passed_gate is False
    forced_data = json.loads(forced_path.read_text(encoding="utf-8"))
    assert forced_data["metadata"]["passed_gate"] is False
    bh02_feat = next(
        feat for feat in forced_data["features"] if feat["properties"]["hole_id"] == "BH-02"
    )
    assert bh02_feat["geometry"] is None

    rich = _build_rich_clean_bundle()
    # Dodaj otwór w EPSG:2177 (PUWG 2000 strefa 6) by sprawdzić obsługę osi i CRS per otwór
    rich_mixed = rich.model_copy(
        update={
            "boreholes": [
                *rich.boreholes,
                Borehole(
                    hole_id="BH-2177",
                    x=5_780_000.0,
                    y=6_450_000.0,
                    z_collar=110.0,
                    depth_total=5.0,
                    crs_epsg=2177,
                    status="COMPLETED",
                ),
                Borehole(
                    hole_id="BH-UTM",
                    x=500_000.0,
                    y=5_780_000.0,
                    z_collar=105.0,
                    depth_total=5.0,
                    crs_epsg=32634,
                    status="COMPLETED",
                ),
            ]
        }
    )
    clean_path = tmp_path / "clean.geojson"
    clean_res = export_geojson(rich_mixed, clean_path)
    assert clean_res.report.passed_gate is True
    assert clean_res.row_counts["features"] == 4

    payload = json.loads(clean_path.read_text(encoding="utf-8"))
    assert payload["type"] == "FeatureCollection"
    meta = payload["metadata"]
    assert meta["project_id"] == rich_mixed.project.project_id
    assert meta["name"] == rich_mixed.project.name
    assert meta["schema_version"] == SCHEMA_VERSION
    assert meta["ruleset_version"] == RULESET_VERSION
    assert meta["source_sha256"] == rich_mixed.project.source_sha256
    assert meta["passed_gate"] is True

    by_id = {feat["properties"]["hole_id"]: feat for feat in payload["features"]}
    bh01_props = by_id["BH-01"]["properties"]
    assert bh01_props["x"] == pytest.approx(520_120.5)
    assert bh01_props["y"] == pytest.approx(638_410.2)
    assert bh01_props["z_collar"] == pytest.approx(112.4)
    assert bh01_props["depth_total"] == pytest.approx(10.0)
    assert bh01_props["crs_epsg"] == 2180
    assert bh01_props["status"] == "COMPLETED"
    assert bh01_props["lithology_count"] == 2
    assert bh01_props["sample_count"] == 1
    assert bh01_props["water_count"] == 1
    assert bh01_props["insitu_count"] == 1
    assert "G" in bh01_props["lithology_summary"]
    assert "Ps" in bh01_props["lithology_summary"]

    wgs84 = CRS.from_epsg(4326)
    tr_2180 = Transformer.from_crs(CRS.from_epsg(2180), wgs84, always_xy=True)
    exp_lon_01, exp_lat_01 = tr_2180.transform(638_410.2, 520_120.5)
    coords_01 = by_id["BH-01"]["geometry"]["coordinates"]
    assert coords_01[0] == pytest.approx(exp_lon_01, abs=1e-6)
    assert coords_01[1] == pytest.approx(exp_lat_01, abs=1e-6)

    tr_2177 = Transformer.from_crs(CRS.from_epsg(2177), wgs84, always_xy=True)
    exp_lon_77, exp_lat_77 = tr_2177.transform(6_450_000.0, 5_780_000.0)
    coords_77 = by_id["BH-2177"]["geometry"]["coordinates"]
    assert coords_77[0] == pytest.approx(exp_lon_77, abs=1e-6)
    assert coords_77[1] == pytest.approx(exp_lat_77, abs=1e-6)

    tr_utm = Transformer.from_crs(CRS.from_epsg(32634), wgs84, always_xy=True)
    exp_lon_utm, exp_lat_utm = tr_utm.transform(500_000.0, 5_780_000.0)
    coords_utm = by_id["BH-UTM"]["geometry"]["coordinates"]
    assert coords_utm[0] == pytest.approx(exp_lon_utm, abs=1e-6)
    assert coords_utm[1] == pytest.approx(exp_lat_utm, abs=1e-6)

    gdf = gpd.read_file(clean_path)
    assert gdf.crs is not None and gdf.crs.to_epsg() == 4326
    assert len(gdf) == 4
    row_01 = gdf.loc[gdf["hole_id"] == "BH-01"].iloc[0]
    assert row_01["geometry"].x == pytest.approx(exp_lon_01, abs=1e-6)
    assert row_01["geometry"].y == pytest.approx(exp_lat_01, abs=1e-6)


def test_dxf_export_structure_and_gate_blocking(tmp_path: Path) -> None:
    dirty = build_dirty_bundle()
    blocked_dxf = tmp_path / "blocked.dxf"
    with pytest.raises(ExportBlockedError):
        export_dxf(dirty, blocked_dxf)
    assert not blocked_dxf.exists()

    forced_dxf = tmp_path / "forced.dxf"
    forced_res = export_dxf(dirty, forced_dxf, force=True)
    assert forced_res.row_counts["boreholes_skipped"] == 1
    assert forced_res.row_counts["points"] == len(dirty.boreholes) - 1

    clean = _build_clean_bundle()
    mixed = clean.model_copy(
        update={
            "boreholes": [
                *clean.boreholes,
                Borehole(
                    hole_id="BH-2177",
                    x=5_780_000.0,
                    y=6_450_000.0,
                    z_collar=110.0,
                    depth_total=5.0,
                    crs_epsg=2177,
                    status="COMPLETED",
                ),
            ]
        }
    )
    dxf_path = tmp_path / "clean.dxf"
    res = export_dxf(mixed, dxf_path)
    assert res.report.passed_gate is True
    assert res.row_counts == {"points": 3, "labels": 3, "boreholes_skipped": 0}

    content = dxf_path.read_text(encoding="utf-8")
    for token in (
        "AC1009",
        "HEADER",
        "$INSUNITS",
        "TABLES",
        "LAYER",
        "BOREHOLES",
        "LABELS",
        "ENTITIES",
        "POINT",
        "TEXT",
        "EOF",
    ):
        assert token in content

    pairs = _parse_dxf_pairs(content)
    assert pairs[-1] == (0, "EOF")

    point_records: list[dict[int, str]] = []
    text_records: list[dict[int, str]] = []
    idx = 0
    while idx < len(pairs):
        code, val = pairs[idx]
        if code == 0 and val in {"POINT", "TEXT"}:
            rec: dict[int, str] = {}
            idx += 1
            while idx < len(pairs) and pairs[idx][0] != 0:
                rec[pairs[idx][0]] = pairs[idx][1]
                idx += 1
            if val == "POINT":
                point_records.append(rec)
            else:
                text_records.append(rec)
        else:
            idx += 1

    assert len(point_records) == 3
    assert len(text_records) == 3
    assert all(rec[8] == "BOREHOLES" for rec in point_records)
    assert all(rec[8] == "LABELS" for rec in text_records)

    # BH-01: Easting=638410.2, Northing=520120.5, Z=112.4
    assert float(point_records[0][10]) == pytest.approx(638_410.2)
    assert float(point_records[0][20]) == pytest.approx(520_120.5)
    assert float(point_records[0][30]) == pytest.approx(112.4)
    assert text_records[0][1] == "BH-01 (Z=112.4, EOH=10.0)"

    # BH-2177: reprojected Easting/Northing w EPSG:2180, Z=110.0
    tr = Transformer.from_crs(CRS.from_epsg(2177), CRS.from_epsg(2180), always_xy=True)
    exp_e, exp_n = tr.transform(6_450_000.0, 5_780_000.0)
    assert float(point_records[2][10]) == pytest.approx(exp_e, abs=0.05)
    assert float(point_records[2][20]) == pytest.approx(exp_n, abs=0.05)
    assert float(point_records[2][30]) == pytest.approx(110.0)
    assert text_records[2][1] == "BH-2177 (Z=110.0, EOH=5.0)"

    # Wariant z_collar=None przy force=True zapisuje Z=0.0
    no_z_bundle = clean.model_copy(
        update={
            "boreholes": [
                Borehole(
                    hole_id="BH-NOZ",
                    x=520_120.5,
                    y=638_410.2,
                    z_collar=None,
                    depth_total=5.0,
                    crs_epsg=2180,
                    status="OPEN",
                )
            ]
        }
    )
    no_z_dxf = tmp_path / "no_z.dxf"
    export_dxf(no_z_bundle, no_z_dxf, force=True)
    no_z_pairs = _parse_dxf_pairs(no_z_dxf.read_text(encoding="utf-8"))
    z_idx = no_z_pairs.index((0, "POINT"))
    assert (30, "0.0") in no_z_pairs[z_idx : z_idx + 7]
    assert (1, "BH-NOZ (Z=None, EOH=5.0)") in no_z_pairs


def test_borehole_cards_html_renders_svg_markers_and_qa_banner(tmp_path: Path) -> None:
    dirty = build_dirty_bundle()
    blocked_html = tmp_path / "blocked.html"
    with pytest.raises(ExportBlockedError):
        export_borehole_cards_html(dirty, blocked_html)
    assert not blocked_html.exists()

    forced_html = tmp_path / "forced.html"
    forced_res = export_borehole_cards_html(dirty, forced_html, force=True)
    assert forced_res.report.passed_gate is False
    forced_markup = forced_html.read_text(encoding="utf-8")
    assert "BLOCKED (FORCED)" in forced_markup
    assert "BH-02" in forced_markup

    rich = _build_rich_clean_bundle()
    html_path = tmp_path / "cards.html"
    res = export_borehole_cards_html(rich, html_path)
    assert res.report.passed_gate is True
    assert res.row_counts["boreholes"] == 2

    markup = html_path.read_text(encoding="utf-8")
    assert "<!DOCTYPE html>" in markup
    assert "<style>" in markup
    assert markup.count("<svg") == 2
    assert "BH-01" in markup
    assert "BH-02" in markup
    assert SCHEMA_VERSION in markup
    assert RULESET_VERSION in markup
    assert rich.project.source_sha256 in markup
    # Warstwy, woda, próbki i badania in-situ
    assert "Glina piaszczysta" in markup
    assert "<polygon" in markup
    assert "#0284c7" in markup
    assert "ZW 3.2 m (STABILIZED)" in markup
    assert "S-01 (NNS)" in markup
    assert "CPT: qc=8.5 MPa" in markup
    assert "SPT: N30=18" in markup
    # Escaping cudzysłowów w nazwie projektu i opisach
    assert "&quot;Otwock&quot;" in markup


def test_diff_bundles_and_format_markdown() -> None:
    old_bundle = _build_rich_clean_bundle()
    identical = diff_bundles(old_bundle, old_bundle.model_copy(deep=True))
    assert identical.has_changes is False
    assert identical.added_boreholes == []
    assert identical.removed_boreholes == []
    assert identical.modified_boreholes == []
    assert identical.lithology_count_delta == 0
    assert identical.sample_count_delta == 0
    assert identical.water_count_delta == 0
    assert identical.insitu_count_delta == 0
    assert "NO_CHANGES" in format_diff_markdown(identical)

    new_bundle = old_bundle.model_copy(
        update={
            "project": old_bundle.project.model_copy(
                update={"project_id": "proj-clean-002", "source_sha256": "b" * 64}
            ),
            "boreholes": [
                old_bundle.boreholes[0].model_copy(
                    update={"z_collar": 113.1, "status": "ARCHIVED"}
                ),
                Borehole(
                    hole_id="BH-03",
                    x=522_000.0,
                    y=640_000.0,
                    z_collar=116.5,
                    depth_total=12.0,
                    crs_epsg=2180,
                    status="COMPLETED",
                ),
            ],
            "lithology": [*old_bundle.lithology, old_bundle.lithology[0]],
            "samples": old_bundle.samples[:1],
            "water_observations": [],
            "insitu_tests": [
                *old_bundle.insitu_tests,
                InSituTest(
                    hole_id="BH-03",
                    test_type="DPL",
                    depth_from=0.5,
                    depth_to=4.0,
                    value_summary="N10=12",
                ),
            ],
        }
    )

    diff = diff_bundles(old_bundle, new_bundle)
    assert diff.has_changes is True
    assert diff.old_project_id == "proj-clean-001"
    assert diff.new_project_id == "proj-clean-002"
    assert diff.old_sha256 == "a" * 64
    assert diff.new_sha256 == "b" * 64
    assert diff.added_boreholes == ["BH-03"]
    assert diff.removed_boreholes == ["BH-02"]
    assert len(diff.modified_boreholes) == 1
    bh01_change = diff.modified_boreholes[0]
    assert bh01_change.hole_id == "BH-01"
    assert bh01_change.changed_fields == {
        "z_collar": (112.4, 113.1),
        "status": ("COMPLETED", "ARCHIVED"),
    }
    assert diff.lithology_count_delta == 1
    assert diff.sample_count_delta == -1
    assert diff.water_count_delta == -2
    assert diff.insitu_count_delta == 1

    md = format_diff_markdown(diff)
    assert "CHANGES_DETECTED" in md
    assert "BH-03" in md
    assert "BH-02" in md
    assert "BH-01" in md
    assert "z_collar" in md
    assert "112.4" in md and "113.1" in md
    assert "+1" in md and "-1" in md and "-2" in md
