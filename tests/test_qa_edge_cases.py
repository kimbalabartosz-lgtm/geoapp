from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal

import pytest
from pydantic import ValidationError

from geobridge.models import (
    AuditFinding,
    AuditLogEntry,
    Borehole,
    ChangeSet,
    DatasetBundle,
    LithologyInterval,
    ProjectMeta,
    SampleRecord,
    Severity,
)
from geobridge.qa.engine import QAEngine, QARunReport
from geobridge.qa.rules import QAOptions
from geobridge.storage.sqlite_store import SQLiteStore


def _make_borehole(
    hole_id: str = "BH-1",
    *,
    x: float | None = 520_000.0,
    y: float | None = 640_000.0,
    z_collar: float | None = 120.0,
    depth_total: float | None = 10.0,
    crs_epsg: int | None = None,
    status: str = "OK",
    source_row_ref: str = "bh:1",
) -> Borehole:
    return Borehole(
        hole_id=hole_id,
        x=x,
        y=y,
        z_collar=z_collar,
        depth_total=depth_total,
        crs_epsg=crs_epsg,
        status=status,
        source_row_ref=source_row_ref,
    )


def _make_bundle(
    *,
    project_id: str | None = None,
    name: str = "Test Project",
    crs_epsg: int = 2180,
    depth_unit: Literal["m", "cm"] = "m",
    author: str = "tester",
    source_sha256: str = "a" * 64,
    boreholes: list[Borehole] | None = None,
    lithology: list[LithologyInterval] | None = None,
    samples: list[SampleRecord] | None = None,
) -> DatasetBundle:
    if project_id is None:
        project = ProjectMeta(
            name=name,
            crs_epsg=crs_epsg,
            depth_unit=depth_unit,
            author=author,
            source_sha256=source_sha256,
        )
    else:
        project = ProjectMeta(
            project_id=project_id,
            name=name,
            crs_epsg=crs_epsg,
            depth_unit=depth_unit,
            author=author,
            source_sha256=source_sha256,
        )
    return DatasetBundle(
        project=project,
        boreholes=[_make_borehole()] if boreholes is None else boreholes,
        lithology=[] if lithology is None else lithology,
        samples=[] if samples is None else samples,
    )


# ---------------------------------------------------------------------------
# 1. Models validation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("field_name", ["x", "y", "z_collar", "depth_total"])
@pytest.mark.parametrize("bad_value", [float("nan"), float("inf"), float("-inf")])
def test_borehole_rejects_non_finite_floats(field_name: str, bad_value: float) -> None:
    payload: dict[str, object] = {"hole_id": "BH-1", field_name: bad_value}
    with pytest.raises(ValidationError):
        Borehole.model_validate(payload)


def test_borehole_allows_none_optional_floats() -> None:
    bh = Borehole(hole_id="BH-1", x=None, y=None, z_collar=None, depth_total=None)
    assert bh.x is None
    assert bh.y is None
    assert bh.z_collar is None
    assert bh.depth_total is None


@pytest.mark.parametrize("field_name", ["depth_from", "depth_to"])
@pytest.mark.parametrize("bad_value", [float("nan"), float("inf"), float("-inf")])
def test_lithology_interval_rejects_non_finite_depths(
    field_name: str, bad_value: float
) -> None:
    payload: dict[str, object] = {
        "hole_id": "BH-1",
        "depth_from": 0.0,
        "depth_to": 5.0,
        field_name: bad_value,
    }
    with pytest.raises(ValidationError):
        LithologyInterval.model_validate(payload)


@pytest.mark.parametrize("field_name", ["depth_from", "depth_to"])
@pytest.mark.parametrize("bad_value", [float("nan"), float("inf"), float("-inf")])
def test_sample_record_rejects_non_finite_depths(
    field_name: str, bad_value: float
) -> None:
    payload: dict[str, object] = {
        "hole_id": "BH-1",
        "sample_id": "S-1",
        "depth_from": 1.0,
        "depth_to": 2.0,
        field_name: bad_value,
    }
    with pytest.raises(ValidationError):
        SampleRecord.model_validate(payload)


def test_models_strip_whitespace_and_reject_empty_identifiers() -> None:
    meta = ProjectMeta(name="  Projekt Wisła  ")
    bh = Borehole(hole_id="  BH-01  ")
    sample = SampleRecord(
        hole_id="  BH-01  ",
        sample_id="  S-01  ",
        depth_from=1.0,
        depth_to=1.5,
    )
    assert meta.name == "Projekt Wisła"
    assert bh.hole_id == "BH-01"
    assert sample.hole_id == "BH-01"
    assert sample.sample_id == "S-01"

    for empty_val in ("", "   ", "\t\n "):
        with pytest.raises(ValidationError):
            ProjectMeta(name=empty_val)
        with pytest.raises(ValidationError):
            Borehole(hole_id=empty_val)
        with pytest.raises(ValidationError):
            SampleRecord(
                hole_id="BH-01",
                sample_id=empty_val,
                depth_from=1.0,
                depth_to=1.5,
            )


# ---------------------------------------------------------------------------
# 2. Polish CRS bounds & axis swap edge cases
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("epsg", "x", "y"),
    [
        (2180, 520_000.0, 640_000.0),
        (2176, 5_800_000.0, 5_500_000.0),
        (2177, 5_780_000.0, 6_450_000.0),
        (2178, 5_780_000.0, 7_450_000.0),
        (2179, 5_780_000.0, 8_450_000.0),
    ],
)
def test_all_supported_polish_crs_valid_points_pass_gate(
    epsg: int, x: float, y: float
) -> None:
    bundle = _make_bundle(
        crs_epsg=epsg,
        boreholes=[_make_borehole(x=x, y=y)],
    )
    report = QAEngine().run(bundle)
    assert report.passed_gate is True
    assert report.findings == []


@pytest.mark.parametrize(
    ("epsg", "x", "y"),
    [
        # EPSG:2180 X in [120k, 860k], Y in [140k, 920k] -> non-overlapping margins
        (2180, 890_000.0, 520_000.0),
        (2180, 500_000.0, 130_000.0),
        # EPSG:2176 X in [5.4M, 6.1M], Y in [5.35M, 5.65M] -> swapped valid (5.8M, 5.5M)
        (2176, 5_500_000.0, 5_800_000.0),
        (2177, 6_450_000.0, 5_780_000.0),
        (2178, 7_450_000.0, 5_780_000.0),
        (2179, 8_450_000.0, 5_780_000.0),
    ],
)
def test_polish_crs_axis_swap_detected(epsg: int, x: float, y: float) -> None:
    bundle = _make_bundle(
        crs_epsg=epsg,
        boreholes=[_make_borehole(x=x, y=y)],
    )
    report = QAEngine().run(bundle)
    assert report.passed_gate is False
    crs_findings = [f for f in report.findings if f.code == "CRS_OUT_OF_BOUNDS"]
    assert len(crs_findings) == 1
    assert crs_findings[0].severity == Severity.ERROR
    assert "zamianę osi" in crs_findings[0].message


@pytest.mark.parametrize(
    ("project_epsg", "actual_epsg", "x", "y"),
    [
        (2180, 2177, 5_780_000.0, 6_450_000.0),
        (2177, 2180, 520_000.0, 640_000.0),
        (2176, 2179, 5_780_000.0, 8_450_000.0),
    ],
)
def test_cross_zone_mismatch_mentions_matching_epsg(
    project_epsg: int, actual_epsg: int, x: float, y: float
) -> None:
    bundle = _make_bundle(
        crs_epsg=project_epsg,
        boreholes=[_make_borehole(x=x, y=y)],
    )
    report = QAEngine().run(bundle)
    crs_findings = [f for f in report.findings if f.code == "CRS_OUT_OF_BOUNDS"]
    assert len(crs_findings) == 1
    assert f"EPSG:{project_epsg}" in crs_findings[0].message
    assert f"EPSG:{actual_epsg}" in crs_findings[0].message


@pytest.mark.parametrize(
    ("epsg", "x", "y"),
    [
        (2180, 52.2297, 21.0122),
        (2177, 19.9449, 50.0647),
        (2176, -180.0, 180.0),
        (2179, 0.0, 0.0),
    ],
)
def test_degrees_detected_as_crs_out_of_bounds(
    epsg: int, x: float, y: float
) -> None:
    bundle = _make_bundle(
        crs_epsg=epsg,
        boreholes=[_make_borehole(x=x, y=y)],
    )
    report = QAEngine().run(bundle)
    assert report.passed_gate is False
    crs_findings = [f for f in report.findings if f.code == "CRS_OUT_OF_BOUNDS"]
    assert len(crs_findings) == 1
    assert "stopnie" in crs_findings[0].message


def test_borehole_crs_epsg_override_respected_over_project() -> None:
    engine = QAEngine()

    valid_override = _make_bundle(
        crs_epsg=2180,
        boreholes=[
            _make_borehole(
                hole_id="BH-2177",
                x=5_780_000.0,
                y=6_450_000.0,
                crs_epsg=2177,
            )
        ],
    )
    ok_report = engine.run(valid_override)
    assert ok_report.passed_gate is True
    assert ok_report.findings == []

    mismatch_override = _make_bundle(
        crs_epsg=2180,
        boreholes=[
            _make_borehole(
                hole_id="BH-MISMATCH",
                x=520_000.0,
                y=640_000.0,
                crs_epsg=2177,
            )
        ],
    )
    err_report = engine.run(mismatch_override)
    assert err_report.passed_gate is False
    crs_findings = [f for f in err_report.findings if f.code == "CRS_OUT_OF_BOUNDS"]
    assert len(crs_findings) == 1
    assert "EPSG:2177" in crs_findings[0].message
    assert "EPSG:2180" in crs_findings[0].message


# ---------------------------------------------------------------------------
# 3. Depth & interval edge cases
# ---------------------------------------------------------------------------


def test_depth_unit_cm_scales_gap_tolerance() -> None:
    engine = QAEngine()

    # Default gap_tolerance_m=0.05 -> 5.0 cm in depth_unit="cm"; 4 cm gap passes
    ok_bundle = _make_bundle(
        depth_unit="cm",
        boreholes=[_make_borehole(depth_total=200.0)],
        lithology=[
            LithologyInterval(
                hole_id="BH-1",
                depth_from=0.0,
                depth_to=100.0,
                lith_code="Pd",
                source_row_ref="l:1",
            ),
            LithologyInterval(
                hole_id="BH-1",
                depth_from=104.0,
                depth_to=200.0,
                lith_code="Gl",
                source_row_ref="l:2",
            ),
        ],
    )
    ok_report = engine.run(ok_bundle)
    assert ok_report.passed_gate is True
    assert ok_report.findings == []

    # 10 cm gap exceeds 5.0 cm tolerance -> INTERVAL_GAP warning
    warn_bundle = _make_bundle(
        depth_unit="cm",
        boreholes=[_make_borehole(depth_total=200.0)],
        lithology=[
            LithologyInterval(
                hole_id="BH-1",
                depth_from=0.0,
                depth_to=100.0,
                lith_code="Pd",
                source_row_ref="l:1",
            ),
            LithologyInterval(
                hole_id="BH-1",
                depth_from=110.0,
                depth_to=200.0,
                lith_code="Gl",
                source_row_ref="l:2",
            ),
        ],
    )
    warn_report = engine.run(warn_bundle)
    assert warn_report.passed_gate is True
    gap_findings = [f for f in warn_report.findings if f.code == "INTERVAL_GAP"]
    assert len(gap_findings) == 1
    assert gap_findings[0].severity == Severity.WARN
    assert "cm" in gap_findings[0].message

    # Trailing 4 cm gap passes, trailing 10 cm gap warns
    trailing_ok = _make_bundle(
        depth_unit="cm",
        boreholes=[_make_borehole(depth_total=200.0)],
        lithology=[
            LithologyInterval(hole_id="BH-1", depth_from=0.0, depth_to=196.0, lith_code="Pd")
        ],
    )
    assert engine.run(trailing_ok).findings == []

    trailing_warn = _make_bundle(
        depth_unit="cm",
        boreholes=[_make_borehole(depth_total=200.0)],
        lithology=[
            LithologyInterval(hole_id="BH-1", depth_from=0.0, depth_to=190.0, lith_code="Pd")
        ],
    )
    trailing_findings = engine.run(trailing_warn).findings
    assert [f.code for f in trailing_findings] == ["INTERVAL_GAP"]
    assert "cm" in trailing_findings[0].message


def test_depth_unit_cm_scales_depth_epsilon() -> None:
    # Default depth_epsilon_m=1e-6 -> 1e-4 cm in depth_unit="cm"
    default_engine = QAEngine()
    within_default_eps = _make_bundle(
        depth_unit="cm",
        boreholes=[_make_borehole(depth_total=100.0)],
        lithology=[
            LithologyInterval(
                hole_id="BH-1",
                depth_from=0.0,
                depth_to=100.00005,
                lith_code="Pd",
            )
        ],
    )
    assert default_engine.run(within_default_eps).findings == []

    beyond_default_eps = _make_bundle(
        depth_unit="cm",
        boreholes=[_make_borehole(depth_total=100.0)],
        lithology=[
            LithologyInterval(
                hole_id="BH-1",
                depth_from=0.0,
                depth_to=100.0002,
                lith_code="Pd",
            )
        ],
    )
    assert [f.code for f in default_engine.run(beyond_default_eps).findings] == [
        "DEPTH_EXCEEDS_EOH"
    ]

    # Explicit depth_epsilon_m=0.01 -> 1.0 cm in depth_unit="cm"
    custom_engine = QAEngine(options=QAOptions(depth_epsilon_m=0.01))
    within_custom_eps = _make_bundle(
        depth_unit="cm",
        boreholes=[_make_borehole(depth_total=200.0)],
        lithology=[
            LithologyInterval(
                hole_id="BH-1",
                depth_from=0.0,
                depth_to=100.0,
                lith_code="Pd",
            ),
            LithologyInterval(
                hole_id="BH-1",
                depth_from=99.5,
                depth_to=200.5,
                lith_code="Gl",
            ),
        ],
        samples=[
            SampleRecord(
                hole_id="BH-1",
                sample_id="S-1",
                depth_from=199.0,
                depth_to=200.5,
            )
        ],
    )
    assert custom_engine.run(within_custom_eps).findings == []

    beyond_custom_eps = _make_bundle(
        depth_unit="cm",
        boreholes=[_make_borehole(depth_total=200.0)],
        lithology=[
            LithologyInterval(
                hole_id="BH-1",
                depth_from=0.0,
                depth_to=100.0,
                lith_code="Pd",
            ),
            LithologyInterval(
                hole_id="BH-1",
                depth_from=98.5,
                depth_to=201.5,
                lith_code="Gl",
            ),
            LithologyInterval(
                hole_id="BH-1",
                depth_from=190.0,
                depth_to=190.5,
                lith_code="Il",
            ),
        ],
    )
    codes = {f.code for f in custom_engine.run(beyond_custom_eps).findings}
    assert {"INTERVAL_OVERLAP", "DEPTH_EXCEEDS_EOH", "DEPTH_NEGATIVE_OR_ZERO"}.issubset(
        codes
    )


@pytest.mark.parametrize("reverse_order", [False, True])
def test_nested_intervals_report_overlap_without_false_gap(
    reverse_order: bool,
) -> None:
    intervals = [
        LithologyInterval(
            hole_id="BH-1",
            depth_from=0.0,
            depth_to=10.0,
            lith_code="Pd",
            source_row_ref="r:1",
        ),
        LithologyInterval(
            hole_id="BH-1",
            depth_from=2.0,
            depth_to=3.0,
            lith_code="Nm",
            source_row_ref="r:2",
        ),
        LithologyInterval(
            hole_id="BH-1",
            depth_from=10.0,
            depth_to=12.0,
            lith_code="Gl",
            source_row_ref="r:3",
        ),
    ]
    if reverse_order:
        intervals = list(reversed(intervals))
    bundle = _make_bundle(
        boreholes=[_make_borehole(depth_total=12.0)],
        lithology=intervals,
    )
    report = QAEngine().run(bundle)
    assert report.passed_gate is False
    codes = [f.code for f in report.findings]
    assert codes == ["INTERVAL_OVERLAP"]
    assert "INTERVAL_GAP" not in codes


def test_trailing_gap_warns_interval_gap() -> None:
    engine = QAEngine()

    bundle = _make_bundle(
        boreholes=[_make_borehole(depth_total=10.0)],
        lithology=[
            LithologyInterval(
                hole_id="BH-1",
                depth_from=0.0,
                depth_to=6.0,
                lith_code="Pd",
                source_row_ref="r:1",
            )
        ],
    )
    report = engine.run(bundle)
    assert report.passed_gate is True
    assert report.error_count == 0
    assert report.warn_count == 1
    assert len(report.findings) == 1
    finding = report.findings[0]
    assert finding.code == "INTERVAL_GAP"
    assert finding.severity == Severity.WARN
    assert "6.0" in finding.message
    assert "10.0" in finding.message

    within_tol = _make_bundle(
        boreholes=[_make_borehole(depth_total=6.04)],
        lithology=[
            LithologyInterval(
                hole_id="BH-1",
                depth_from=0.0,
                depth_to=6.0,
                lith_code="Pd",
            )
        ],
    )
    assert engine.run(within_tol).findings == []


@pytest.mark.parametrize("bad_depth", [0.0, -0.001, -15.0])
def test_negative_or_zero_borehole_depth_total(bad_depth: float) -> None:
    bundle = _make_bundle(boreholes=[_make_borehole(depth_total=bad_depth)])
    report = QAEngine().run(bundle)
    assert report.passed_gate is False
    findings = [
        f
        for f in report.findings
        if f.code == "DEPTH_NEGATIVE_OR_ZERO" and f.table == "boreholes"
    ]
    assert len(findings) == 1


def test_none_borehole_depth_total_does_not_trigger_negative_or_zero() -> None:
    bundle = _make_bundle(boreholes=[_make_borehole(depth_total=None)])
    report = QAEngine().run(bundle)
    assert report.passed_gate is True
    assert report.findings == []


def test_sample_depth_edge_cases() -> None:
    engine = QAEngine()

    # Point samples (depth_from == depth_to >= 0) are valid
    point_bundle = _make_bundle(
        boreholes=[_make_borehole(depth_total=10.0)],
        samples=[
            SampleRecord(hole_id="BH-1", sample_id="S-0", depth_from=0.0, depth_to=0.0),
            SampleRecord(hole_id="BH-1", sample_id="S-5", depth_from=5.0, depth_to=5.0),
        ],
    )
    point_report = engine.run(point_bundle)
    assert point_report.passed_gate is True
    assert point_report.findings == []

    # Reversed sample -> DEPTH_NEGATIVE_OR_ZERO
    reversed_bundle = _make_bundle(
        boreholes=[_make_borehole(depth_total=10.0)],
        samples=[
            SampleRecord(hole_id="BH-1", sample_id="S-REV", depth_from=6.0, depth_to=4.0),
            SampleRecord(hole_id="BH-1", sample_id="S-NEG", depth_from=-0.5, depth_to=1.0),
        ],
    )
    rev_findings = [
        f
        for f in engine.run(reversed_bundle).findings
        if f.code == "DEPTH_NEGATIVE_OR_ZERO" and f.table == "sample_records"
    ]
    assert len(rev_findings) == 2

    # Sample > depth_total -> DEPTH_EXCEEDS_EOH
    exceed_bundle = _make_bundle(
        boreholes=[_make_borehole(depth_total=10.0)],
        samples=[
            SampleRecord(hole_id="BH-1", sample_id="S-OVER", depth_from=9.5, depth_to=10.5),
            SampleRecord(hole_id="BH-1", sample_id="S-PT-OVER", depth_from=10.5, depth_to=10.5),
        ],
    )
    exceed_findings = [
        f
        for f in engine.run(exceed_bundle).findings
        if f.code == "DEPTH_EXCEEDS_EOH" and f.table == "sample_records"
    ]
    assert len(exceed_findings) == 2


# ---------------------------------------------------------------------------
# 4. Text & encoding edge cases
# ---------------------------------------------------------------------------


def test_valid_polish_utf8_diacritics_pass_encoding_rule_cleanly() -> None:
    polish = "ąćęłńóśźżĄĆĘŁŃÓŚŹŻ"
    bundle = _make_bundle(
        name=f"Projekt {polish}",
        author=f"Jan {polish}\tKowalski",
        boreholes=[
            _make_borehole(
                hole_id=f"OTW-{polish}",
                status=f"Zakończony\n{polish}",
            )
        ],
        lithology=[
            LithologyInterval(
                hole_id=f"OTW-{polish}",
                depth_from=0.0,
                depth_to=10.0,
                lith_code=f"Gp-{polish}",
                lith_description=f"Glina piaszczysta\r\n{polish}",
                moisture_state=f"Wilgotna {polish}",
                consistency=f"Twardoplastyczna {polish}",
            )
        ],
        samples=[
            SampleRecord(
                hole_id=f"OTW-{polish}",
                sample_id=f"PR-{polish}",
                depth_from=2.0,
                depth_to=2.5,
                sample_type=f"NNS {polish}",
                notes=f"Uwagi\t{polish}",
            )
        ],
    )
    report = QAEngine().run(bundle)
    assert report.passed_gate is True
    assert not any(f.code == "ENCODING_OR_CTRL_CHARS" for f in report.findings)
    assert report.findings == []


@pytest.mark.parametrize("bad_token", ["Ã", "Å", "\ufffd", "\x00", "\x07", "\x1f"])
def test_mojibake_and_control_chars_detected_across_all_tables(bad_token: str) -> None:
    # Embed token inside text so Pydantic str_strip_whitespace does not strip \x1f
    val = f"prefix_{bad_token}_suffix"
    bundle = _make_bundle(
        name=val,
        boreholes=[_make_borehole(hole_id="BH-1", status=val)],
        lithology=[
            LithologyInterval(
                hole_id="BH-1",
                depth_from=0.0,
                depth_to=10.0,
                lith_code="Pd",
                lith_description=val,
            )
        ],
        samples=[
            SampleRecord(
                hole_id="BH-1",
                sample_id="S-1",
                depth_from=2.0,
                depth_to=2.5,
                notes=val,
            )
        ],
    )
    report = QAEngine().run(bundle)
    assert report.passed_gate is False
    enc_findings = [f for f in report.findings if f.code == "ENCODING_OR_CTRL_CHARS"]
    tables = {f.table for f in enc_findings}
    assert tables == {
        "project_meta",
        "boreholes",
        "lithology_intervals",
        "sample_records",
    }
    assert all(f.severity == Severity.ERROR for f in enc_findings)


def test_encoding_rule_checks_remaining_text_fields() -> None:
    bad = "bad\x00text"
    bundle = _make_bundle(
        author=bad,
        boreholes=[_make_borehole(hole_id=f"BH-{bad}")],
        lithology=[
            LithologyInterval(
                hole_id=f"BH-{bad}",
                depth_from=0.0,
                depth_to=10.0,
                lith_code=bad,
                moisture_state=bad,
                consistency=bad,
            )
        ],
        samples=[
            SampleRecord(
                hole_id=f"BH-{bad}",
                sample_id=f"S-{bad}",
                depth_from=1.0,
                depth_to=2.0,
                sample_type=bad,
            )
        ],
    )
    enc_findings = [
        f for f in QAEngine().run(bundle).findings if f.code == "ENCODING_OR_CTRL_CHARS"
    ]
    assert len(enc_findings) == 7
    assert {f.table for f in enc_findings} == {
        "project_meta",
        "boreholes",
        "lithology_intervals",
        "sample_records",
    }


# ---------------------------------------------------------------------------
# 5. SQLiteStore lifecycle & integrity
# ---------------------------------------------------------------------------


def test_save_report_and_list_runs_preserves_metadata_and_findings(
    tmp_path: Path,
) -> None:
    store = SQLiteStore(tmp_path / "geobridge.sqlite")
    sha = "deadbeef" * 8
    project = ProjectMeta(
        project_id="proj-report",
        name="Report Test",
        source_sha256=sha,
        schema_version="1.2.3",
    )
    store.save_bundle(DatasetBundle(project=project, boreholes=[_make_borehole()]))

    findings = [
        AuditFinding(
            severity=Severity.ERROR,
            code="CRS_OUT_OF_BOUNDS",
            hole_id="BH-1",
            table="boreholes",
            row_ref="bh:1",
            message="Err msg",
            suggested_fix="Fix err",
            requires_human_approval=True,
        ),
        AuditFinding(
            severity=Severity.WARN,
            code="INTERVAL_GAP",
            hole_id="BH-1",
            table="lithology_intervals",
            row_ref="l:1",
            message="Warn msg",
            suggested_fix="Fix warn",
            requires_human_approval=False,
        ),
        AuditFinding(
            severity=Severity.INFO,
            code="QA_INFO",
            hole_id="",
            table="project_meta",
            row_ref="proj-report",
            message="Info msg",
            suggested_fix="",
            requires_human_approval=False,
        ),
    ]
    t0 = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
    report1 = QARunReport(
        run_id="run-1",
        project_id="proj-report",
        ruleset_version="qa-rules-2.0.0",
        source_sha256=sha,
        schema_version="1.2.3",
        findings=findings,
        created_at=t0,
    )
    store.save_report(report1)

    report2 = QARunReport(
        run_id="run-2",
        project_id="proj-report",
        ruleset_version="qa-rules-2.1.0",
        source_sha256=sha,
        schema_version="1.2.3",
        findings=[findings[2]],
        created_at=t0 + timedelta(minutes=5),
    )
    store.save_report(report2)

    # Re-saving run-1 replaces its findings without creating duplicates
    store.save_report(report1)

    runs = store.list_runs("proj-report")
    assert [r.run_id for r in runs] == ["run-2", "run-1"]

    meta1 = runs[1]
    assert meta1.schema_version == "1.2.3"
    assert meta1.ruleset_version == "qa-rules-2.0.0"
    assert meta1.source_sha256 == sha
    assert meta1.error_count == 1
    assert meta1.warn_count == 1
    assert meta1.info_count == 1
    assert meta1.passed_gate is False

    meta2 = runs[0]
    assert meta2.error_count == 0
    assert meta2.warn_count == 0
    assert meta2.info_count == 1
    assert meta2.passed_gate is True

    persisted_1 = store.list_findings("proj-report", run_id="run-1")
    assert persisted_1 == findings
    persisted_2 = store.list_findings("proj-report", run_id="run-2")
    assert persisted_2 == [findings[2]]


def test_list_projects_and_delete_project_cascades_cleanly(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "geobridge.sqlite")
    t0 = datetime(2026, 2, 1, 10, 0, tzinfo=timezone.utc)

    for pid, offset_min in (("proj-old", 0), ("proj-new", 10)):
        proj = ProjectMeta(
            project_id=pid,
            name=f"Name {pid}",
            created_at=t0 + timedelta(minutes=offset_min),
            source_sha256=pid * 8,
        )
        bundle = DatasetBundle(
            project=proj,
            boreholes=[_make_borehole(hole_id="BH-1")],
            lithology=[
                LithologyInterval(
                    hole_id="BH-1",
                    depth_from=0.0,
                    depth_to=10.0,
                    lith_code="Pd",
                )
            ],
            samples=[
                SampleRecord(
                    hole_id="BH-1",
                    sample_id="S-1",
                    depth_from=1.0,
                    depth_to=1.5,
                )
            ],
        )
        store.save_bundle(bundle, actor="pytest")
        store.save_report(
            QARunReport(
                run_id=f"run-{pid}",
                project_id=pid,
                ruleset_version="qa-rules-1.0.0",
                source_sha256=proj.source_sha256,
                findings=[
                    AuditFinding(
                        severity=Severity.WARN,
                        code="TEST_WARN",
                        hole_id="BH-1",
                        table="boreholes",
                        message="Warn",
                    )
                ],
            )
        )
        store.save_changesets(
            [
                ChangeSet(
                    changeset_id=f"cs-{pid}",
                    project_id=pid,
                    table="boreholes",
                    record_key="BH-1",
                    field_name="status",
                    old_value="UNKNOWN",
                    new_value="OK",
                    reason="test",
                )
            ]
        )
        store.approve_changeset(f"cs-{pid}", actor="reviewer")

    projects = store.list_projects()
    assert [p.project_id for p in projects] == ["proj-new", "proj-old"]

    assert store.delete_project("proj-old") is True
    assert store.delete_project("proj-old") is False
    assert store.delete_project("non-existent") is False

    assert [p.project_id for p in store.list_projects()] == ["proj-new"]
    with pytest.raises(KeyError):
        store.load_bundle("proj-old")
    assert store.list_runs("proj-old") == []
    assert store.list_findings("proj-old") == []
    assert store.list_changesets("proj-old") == []
    assert store.list_audit_log("proj-old") == []

    all_tables = (
        "project_meta",
        "boreholes",
        "lithology_intervals",
        "sample_records",
        "audit_runs",
        "audit_findings",
        "changesets",
        "audit_log",
    )
    with store._connect() as conn:
        for table in all_tables:
            cnt_old = conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE project_id = ?", ("proj-old",)
            ).fetchone()[0]
            cnt_new = conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE project_id = ?", ("proj-new",)
            ).fetchone()[0]
            assert cnt_old == 0, f"Orphaned rows left in {table}"
            assert cnt_new >= 1, f"Unrelated project lost rows in {table}"


def test_pragma_foreign_keys_enforced_on_orphaned_inserts(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "geobridge.sqlite")
    missing_pid = "missing-project-id"

    with store._connect() as conn:
        fk_enabled = conn.execute("PRAGMA foreign_keys;").fetchone()[0]
        assert fk_enabled == 1

        orphaned_statements: list[tuple[str, tuple[object, ...]]] = [
            (
                "INSERT INTO boreholes (project_id, hole_id, status, source_row_ref) "
                "VALUES (?, 'BH-1', 'OK', '')",
                (missing_pid,),
            ),
            (
                "INSERT INTO lithology_intervals "
                "(project_id, hole_id, depth_from, depth_to, lith_code, lith_description, "
                "moisture_state, consistency, source_row_ref) "
                "VALUES (?, 'BH-1', 0.0, 1.0, 'Pd', '', '', '', '')",
                (missing_pid,),
            ),
            (
                "INSERT INTO sample_records "
                "(project_id, hole_id, sample_id, depth_from, depth_to, sample_type, notes, source_row_ref) "
                "VALUES (?, 'BH-1', 'S-1', 0.0, 0.5, '', '', '')",
                (missing_pid,),
            ),
            (
                "INSERT INTO audit_runs "
                "(run_id, project_id, ruleset_version, schema_version, source_sha256, "
                "error_count, warn_count, info_count, passed_gate, created_at) "
                "VALUES ('r1', ?, '1.0', '1.0', '', 0, 0, 0, 1, '2026-01-01T00:00:00+00:00')",
                (missing_pid,),
            ),
            (
                "INSERT INTO audit_findings "
                "(project_id, run_id, ruleset_version, severity, code, hole_id, table_name, "
                "row_ref, message, suggested_fix, requires_human_approval) "
                "VALUES (?, 'r1', '1.0', 'ERROR', 'CODE', 'BH-1', 'boreholes', '', 'msg', '', 1)",
                (missing_pid,),
            ),
            (
                "INSERT INTO changesets "
                "(changeset_id, project_id, table_name, record_key, field_name, old_value, "
                "new_value, reason, approved, created_at, applied_at) "
                "VALUES ('cs1', ?, 'boreholes', 'BH-1', 'status', 'A', 'B', 'fix', 0, '2026-01-01T00:00:00+00:00', '')",
                (missing_pid,),
            ),
            (
                "INSERT INTO audit_log "
                "(entry_id, project_id, actor, action, table_name, record_key, field_name, "
                "old_value, new_value, reason, source_sha256, timestamp) "
                "VALUES ('e1', ?, 'user', 'ACT', 'boreholes', 'BH-1', '', '', '', '', '', '2026-01-01T00:00:00+00:00')",
                (missing_pid,),
            ),
        ]

        for sql, params in orphaned_statements:
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(sql, params)

    # Also verify public API methods enforce FK constraints
    with pytest.raises(sqlite3.IntegrityError):
        store.save_changesets(
            [
                ChangeSet(
                    project_id=missing_pid,
                    table="boreholes",
                    record_key="BH-1",
                    field_name="status",
                    old_value="A",
                    new_value="B",
                    reason="test",
                )
            ]
        )

    with pytest.raises(sqlite3.IntegrityError):
        store.save_report(
            QARunReport(
                run_id="r-orphan",
                project_id=missing_pid,
                ruleset_version="1.0",
                source_sha256="",
            )
        )

    with pytest.raises(sqlite3.IntegrityError):
        store.append_audit_log(
            [
                AuditLogEntry(
                    project_id=missing_pid,
                    actor="tester",
                    action="CUSTOM",
                    table="boreholes",
                    record_key="BH-1",
                )
            ]
        )


def test_resave_bundle_replaces_data_without_wiping_history(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "geobridge.sqlite")
    pid = "proj-resave"

    bundle_v1 = _make_bundle(
        project_id=pid,
        name="Initial Name",
        source_sha256="1111" * 16,
        boreholes=[_make_borehole(hole_id="BH-1"), _make_borehole(hole_id="BH-2")],
        lithology=[
            LithologyInterval(
                hole_id="BH-1", depth_from=0.0, depth_to=5.0, lith_code="Pd"
            ),
            LithologyInterval(
                hole_id="BH-2", depth_from=0.0, depth_to=8.0, lith_code="Gl"
            ),
        ],
        samples=[
            SampleRecord(
                hole_id="BH-1", sample_id="S-OLD", depth_from=1.0, depth_to=1.5
            )
        ],
    )
    store.save_bundle(bundle_v1, actor="importer-v1")

    report_v1 = QAEngine().run(bundle_v1)
    store.save_report(report_v1)

    cs = ChangeSet(
        changeset_id="cs-keep",
        project_id=pid,
        table="boreholes",
        record_key="BH-1",
        field_name="status",
        old_value="OK",
        new_value="VERIFIED",
        reason="manual review",
    )
    store.save_changesets([cs])
    store.approve_changeset("cs-keep", actor="reviewer")

    custom_log = AuditLogEntry(
        entry_id="custom-entry",
        project_id=pid,
        actor="qa-lead",
        action="SIGN_OFF",
        table="project_meta",
        record_key=pid,
    )
    store.append_audit_log([custom_log])

    # Re-save with the same project_id and completely replaced child records
    bundle_v2 = _make_bundle(
        project_id=pid,
        name="Updated Name",
        source_sha256="2222" * 16,
        boreholes=[_make_borehole(hole_id="BH-3", depth_total=15.0)],
        lithology=[
            LithologyInterval(
                hole_id="BH-3", depth_from=0.0, depth_to=15.0, lith_code="Il"
            )
        ],
        samples=[
            SampleRecord(
                hole_id="BH-3", sample_id="S-NEW", depth_from=3.0, depth_to=3.5
            )
        ],
    )
    store.save_bundle(bundle_v2, actor="importer-v2")

    reloaded = store.load_bundle(pid)
    assert reloaded.project.name == "Updated Name"
    assert reloaded.project.source_sha256 == "2222" * 16
    assert reloaded.project.created_at == bundle_v1.project.created_at
    assert [b.hole_id for b in reloaded.boreholes] == ["BH-3"]
    assert [(l.hole_id, l.lith_code) for l in reloaded.lithology] == [("BH-3", "Il")]
    assert [s.sample_id for s in reloaded.samples] == ["S-NEW"]

    # Historical audit_runs, audit_findings, changesets, and audit_log remain intact
    runs = store.list_runs(pid)
    assert [r.run_id for r in runs] == [report_v1.run_id]
    assert store.list_findings(pid, run_id=report_v1.run_id) == report_v1.findings

    changesets = store.list_changesets(pid)
    assert len(changesets) == 1
    assert changesets[0].changeset_id == "cs-keep"
    assert changesets[0].approved is True

    logs = store.list_audit_log(pid)
    actors_and_actions = [(entry.actor, entry.action) for entry in logs]
    assert ("importer-v1", "IMPORT_BUNDLE") in actors_and_actions
    assert ("reviewer", "APPROVE_CHANGESET") in actors_and_actions
    assert ("qa-lead", "SIGN_OFF") in actors_and_actions
    assert ("importer-v2", "IMPORT_BUNDLE") in actors_and_actions
