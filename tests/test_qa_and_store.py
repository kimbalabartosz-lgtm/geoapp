from __future__ import annotations

from pathlib import Path

from geobridge.models import SCHEMA_VERSION, Borehole, DatasetBundle, ProjectMeta
from geobridge.qa.engine import QAEngine
from geobridge.storage.sqlite_store import SQLiteStore
from tests.fixtures.dirty_bundle import build_dirty_bundle


def test_dirty_bundle_triggers_all_12_rules() -> None:
    bundle = build_dirty_bundle()
    engine = QAEngine()
    report = engine.run(bundle)

    codes = {f.code for f in report.findings}
    expected_codes = {
        "BH_MISSING_COORDS",
        "CRS_OUT_OF_BOUNDS",
        "DEPTH_NEGATIVE_OR_ZERO",
        "DEPTH_EXCEEDS_EOH",
        "INTERVAL_OVERLAP",
        "INTERVAL_GAP",
        "DUPLICATE_HOLE_ID",
        "DUPLICATE_SAMPLE_ID",
        "UNIT_MISMATCH_SUSPECT",
        "ORPHAN_CHILD_RECORD",
        "EMPTY_LITH_DESCRIPTION",
        "ENCODING_OR_CTRL_CHARS",
    }
    assert expected_codes.issubset(codes)
    assert report.schema_version == SCHEMA_VERSION
    assert report.source_sha256 == bundle.project.source_sha256
    assert report.passed_gate is False
    assert report.error_count > 0


def test_epsg_2180_valid_and_axis_swap_detected() -> None:
    engine = QAEngine()
    ok_bundle = DatasetBundle(
        project=ProjectMeta(name="PUWG1992", crs_epsg=2180),
        boreholes=[
            Borehole(
                hole_id="BH-1992",
                x=520_000.0,
                y=640_000.0,
                z_collar=120.0,
                depth_total=15.0,
                status="OK",
            )
        ],
    )
    assert engine.run(ok_bundle).passed_gate is True

    # Punkt poza obszarem nakładania się zakresów X (120k-860k) i Y (140k-920k)
    swapped_bundle = DatasetBundle(
        project=ProjectMeta(name="PUWG1992-SWAP", crs_epsg=2180),
        boreholes=[
            Borehole(
                hole_id="BH-SWAP",
                x=890_000.0,
                y=520_000.0,
                z_collar=120.0,
                depth_total=15.0,
                status="OK",
            )
        ],
    )
    findings = engine.run(swapped_bundle).findings
    assert any(f.code == "CRS_OUT_OF_BOUNDS" and "zamianę osi" in f.message for f in findings)

    degrees_bundle = DatasetBundle(
        project=ProjectMeta(name="PUWG1992-DEG", crs_epsg=2180),
        boreholes=[
            Borehole(
                hole_id="BH-DEG",
                x=52.23,
                y=21.01,
                z_collar=100.0,
                depth_total=10.0,
                status="OK",
            )
        ],
    )
    deg_findings = engine.run(degrees_bundle).findings
    assert any(f.code == "CRS_OUT_OF_BOUNDS" and "stopnie" in f.message for f in deg_findings)


def test_epsg_2177_valid_and_axis_swap_detected() -> None:
    engine = QAEngine()
    ok_bundle = DatasetBundle(
        project=ProjectMeta(name="PUWG2000-S6", crs_epsg=2177),
        boreholes=[
            Borehole(
                hole_id="BH-2177",
                x=5_780_000.0,
                y=6_450_000.0,
                z_collar=98.0,
                depth_total=12.0,
                status="OK",
            )
        ],
    )
    assert engine.run(ok_bundle).passed_gate is True

    swapped_bundle = DatasetBundle(
        project=ProjectMeta(name="PUWG2000-S6-SWAP", crs_epsg=2177),
        boreholes=[
            Borehole(
                hole_id="BH-2177-SWAP",
                x=6_450_000.0,
                y=5_780_000.0,
                z_collar=98.0,
                depth_total=12.0,
                status="OK",
            )
        ],
    )
    findings = engine.run(swapped_bundle).findings
    assert any(f.code == "CRS_OUT_OF_BOUNDS" and "zamianę osi" in f.message for f in findings)


def test_sqlite_store_roundtrip_and_findings(tmp_path: Path) -> None:
    db_path = tmp_path / "geobridge.sqlite"
    store = SQLiteStore(db_path)

    bundle = build_dirty_bundle()
    store.save_bundle(bundle, actor="pytest")

    loaded = store.load_bundle(bundle.project.project_id)
    assert loaded.project.name == bundle.project.name
    assert len(loaded.boreholes) == len(bundle.boreholes)
    assert len(loaded.lithology) == len(bundle.lithology)
    assert len(loaded.samples) == len(bundle.samples)

    report = QAEngine().run(loaded)
    store.save_findings(
        project_id=loaded.project.project_id,
        run_id=report.run_id,
        ruleset_version=report.ruleset_version,
        findings=report.findings,
    )

    persisted_findings = store.list_findings(loaded.project.project_id, run_id=report.run_id)
    assert len(persisted_findings) == len(report.findings)

    audit_log = store.list_audit_log(loaded.project.project_id)
    assert any(entry.action == "IMPORT_BUNDLE" for entry in audit_log)
