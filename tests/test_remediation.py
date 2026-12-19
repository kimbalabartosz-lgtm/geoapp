from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from geobridge.models import (
    AuditFinding,
    Borehole,
    ChangeSet,
    DatasetBundle,
    InSituTest,
    LithologyInterval,
    ProjectMeta,
    SampleRecord,
    Severity,
    WaterObservation,
)
from geobridge.qa.engine import QAEngine
from geobridge.remediation import (
    apply_changesets_to_bundle,
    apply_project_changesets,
    propose_axis_swap_changesets,
    propose_eoh_sync_changesets,
    propose_unit_scale_changesets,
)
from geobridge.storage.sqlite_store import SQLiteStore
from tests.fixtures.dirty_bundle import build_dirty_bundle


def _make_sample_bundle() -> DatasetBundle:
    return DatasetBundle(
        project=ProjectMeta(
            project_id="proj-rem-001",
            name="Test remediation",
            crs_epsg=2180,
            source_sha256="a" * 64,
        ),
        boreholes=[
            Borehole(
                hole_id="BH-1",
                x=520_000.0,
                y=640_000.0,
                z_collar=110.0,
                depth_total=10.0,
                crs_epsg=2180,
                status="COMPLETED",
                source_row_ref="BH:1",
            ),
            Borehole(
                hole_id="BH-2",
                x=None,
                y=640_100.0,
                z_collar=None,
                depth_total=8.0,
                crs_epsg=None,
                status="OPEN",
                source_row_ref="",
            ),
        ],
        lithology=[
            LithologyInterval(
                hole_id="BH-1",
                depth_from=0.0,
                depth_to=2.5,
                lith_code="G",
                lith_description="Glina",
                source_row_ref="",
            ),
        ],
        samples=[
            SampleRecord(
                hole_id="BH-1",
                sample_id="S-1",
                depth_from=1.0,
                depth_to=1.5,
                sample_type="NNS",
                notes="OK",
                source_row_ref="",
            ),
        ],
    )


def test_propose_axis_swap_epsg_2177_and_2180_without_mutating_bundle() -> None:
    bundle = DatasetBundle(
        project=ProjectMeta(project_id="proj-swap", name="Axis swap test", crs_epsg=2180),
        boreholes=[
            Borehole(
                hole_id="BH-2180",
                x=890_000.0,
                y=520_000.0,
                z_collar=120.0,
                depth_total=15.0,
                status="OK",
                source_row_ref="",
            ),
            Borehole(
                hole_id="BH-2177",
                x=6_450_000.0,
                y=5_780_000.0,
                z_collar=98.0,
                depth_total=12.0,
                crs_epsg=2177,
                status="OK",
                source_row_ref="BH:10",
            ),
            Borehole(
                hole_id="BH-DEG",
                x=52.23,
                y=21.01,
                z_collar=100.0,
                depth_total=10.0,
                status="OK",
                source_row_ref="BH:11",
            ),
        ],
    )
    snapshot = bundle.model_copy(deep=True)
    report = QAEngine().run(bundle)

    proposed = propose_axis_swap_changesets(bundle, report.findings)

    # Should propose swaps only for BH-2180 and BH-2177, ignoring BH-DEG (degrees, no axis swap hint)
    assert len(proposed) == 4
    assert all(not cs.approved for cs in proposed)
    assert all(cs.applied_at is None for cs in proposed)
    assert all(cs.table == "boreholes" for cs in proposed)
    assert all("CRS_OUT_OF_BOUNDS" in cs.reason for cs in proposed)

    by_key_field = {(cs.record_key, cs.field_name): cs for cs in proposed}
    assert by_key_field[("BH-2180", "x")].old_value == "890000.0"
    assert by_key_field[("BH-2180", "x")].new_value == "520000.0"
    assert by_key_field[("BH-2180", "y")].old_value == "520000.0"
    assert by_key_field[("BH-2180", "y")].new_value == "890000.0"

    assert by_key_field[("BH:10", "x")].old_value == "6450000.0"
    assert by_key_field[("BH:10", "x")].new_value == "5780000.0"
    assert by_key_field[("BH:10", "y")].old_value == "5780000.0"
    assert by_key_field[("BH:10", "y")].new_value == "6450000.0"

    assert bundle == snapshot


def test_propose_axis_swap_skips_missing_coords_and_ambiguous_matches() -> None:
    bundle = DatasetBundle(
        project=ProjectMeta(project_id="proj-edge", name="Edge", crs_epsg=2180),
        boreholes=[
            Borehole(hole_id="BH-DUP", x=890_000.0, y=520_000.0, source_row_ref=""),
            Borehole(hole_id="BH-DUP", x=890_000.0, y=520_000.0, source_row_ref=""),
            Borehole(hole_id="BH-NONE", x=None, y=520_000.0, source_row_ref="BH:2"),
        ],
    )
    findings = [
        AuditFinding(
            severity=Severity.ERROR,
            code="CRS_OUT_OF_BOUNDS",
            hole_id="BH-DUP",
            table="boreholes",
            row_ref="",
            message="Wykryto możliwą zamianę osi X/Y.",
        ),
        AuditFinding(
            severity=Severity.ERROR,
            code="CRS_OUT_OF_BOUNDS",
            hole_id="BH-NONE",
            table="boreholes",
            row_ref="BH:2",
            message="Wykryto możliwą zamianę osi X/Y.",
        ),
    ]
    assert propose_axis_swap_changesets(bundle, findings) == []


def test_apply_changesets_rejects_unapproved_and_already_applied() -> None:
    bundle = _make_sample_bundle()
    snapshot = bundle.model_copy(deep=True)

    unapproved = ChangeSet(
        project_id=bundle.project.project_id,
        table="boreholes",
        record_key="BH:1",
        field_name="depth_total",
        old_value="10.0",
        new_value="12.0",
        reason="Correction",
        approved=False,
    )
    with pytest.raises(ValueError, match="approved=False"):
        apply_changesets_to_bundle(bundle, [unapproved])

    already_applied = ChangeSet(
        project_id=bundle.project.project_id,
        table="boreholes",
        record_key="BH:1",
        field_name="depth_total",
        old_value="10.0",
        new_value="12.0",
        reason="Correction",
        approved=True,
        applied_at=datetime.now(UTC),
    )
    with pytest.raises(ValueError, match="zastosowany"):
        apply_changesets_to_bundle(bundle, [already_applied])

    assert bundle == snapshot


@pytest.mark.parametrize(
    ("table", "record_key", "field_name", "old_value", "new_value"),
    [
        ("boreholes", "MISSING-BH", "x", "520000.0", "530000.0"),
        ("lithology_intervals", "BH-1:0.0:99.0", "lith_code", "G", "Gp"),
        ("sample_records", "BH-1:MISSING", "notes", "OK", "Updated"),
        ("boreholes", "", "x", "520000.0", "530000.0"),
        ("boreholes", "BH:1", "nonexistent_field", "1", "2"),
        ("boreholes", "BH:1", "x", "520000.0", "not-a-float"),
        ("boreholes", "BH:1", "x", "520000.0", "NaN"),
        ("boreholes", "BH:1", "y", "640000.0", "inf"),
        ("boreholes", "BH:1", "hole_id", "BH-1", "   "),
        ("boreholes", "BH:1", "crs_epsg", "2180", "999"),
        ("boreholes", "BH:1", "depth_total", "999.0", "12.0"),
        ("boreholes", "BH:1", "x", "", "530000.0"),
        ("lithology_intervals", "BH-1:0.0:2.5", "depth_from", "0.0", "nan"),
        ("sample_records", "BH-1:S-1", "depth_to", "1.5", "invalid"),
    ],
)
def test_apply_changesets_rejects_invalid_targets_types_and_stale_values(
    table: str,
    record_key: str,
    field_name: str,
    old_value: str,
    new_value: str,
) -> None:
    bundle = _make_sample_bundle()
    snapshot = bundle.model_copy(deep=True)
    cs = ChangeSet(
        project_id=bundle.project.project_id,
        table=table,  # type: ignore[arg-type]
        record_key=record_key,
        field_name=field_name,
        old_value=old_value,
        new_value=new_value,
        reason="Test validation",
        approved=True,
    )
    with pytest.raises(ValueError):
        apply_changesets_to_bundle(bundle, [cs])
    assert bundle == snapshot


def test_apply_changesets_rejects_ambiguous_record_keys_and_allows_row_ref_disambiguation() -> None:
    dirty = build_dirty_bundle()
    snapshot = dirty.model_copy(deep=True)

    ambiguous_bh = ChangeSet(
        project_id=dirty.project.project_id,
        table="boreholes",
        record_key="BH-01",
        field_name="status",
        old_value="COMPLETED",
        new_value="VERIFIED",
        reason="Ambiguous key",
        approved=True,
    )
    with pytest.raises(ValueError, match="niejednoznaczny"):
        apply_changesets_to_bundle(dirty, [ambiguous_bh])

    ambiguous_sample = ChangeSet(
        project_id=dirty.project.project_id,
        table="sample_records",
        record_key="BH-01:S-01",
        field_name="notes",
        old_value="OK",
        new_value="Updated",
        reason="Ambiguous sample",
        approved=True,
    )
    with pytest.raises(ValueError, match="niejednoznaczny"):
        apply_changesets_to_bundle(dirty, [ambiguous_sample])

    assert dirty == snapshot

    specific_bh = ChangeSet(
        project_id=dirty.project.project_id,
        table="boreholes",
        record_key="BH:3",
        field_name="status",
        old_value="COMPLETED",
        new_value="VERIFIED",
        reason="Target exact duplicate row",
        approved=True,
    )
    updated, entries = apply_changesets_to_bundle(dirty, [specific_bh], actor="alice")
    assert dirty == snapshot
    assert updated.boreholes[0].status == "COMPLETED"
    assert updated.boreholes[1].status == "VERIFIED"
    assert len(entries) == 1
    assert entries[0].action == "APPLY_CHANGESET"
    assert entries[0].actor == "alice"


def test_apply_changesets_nullable_fields_and_composite_keys() -> None:
    bundle = _make_sample_bundle()
    changesets = [
        ChangeSet(
            project_id=bundle.project.project_id,
            table="boreholes",
            record_key="BH-2",
            field_name="x",
            old_value="",
            new_value="521000.0",
            reason="Fill missing x",
            approved=True,
        ),
        ChangeSet(
            project_id=bundle.project.project_id,
            table="boreholes",
            record_key="BH:1",
            field_name="crs_epsg",
            old_value="2180",
            new_value="null",
            reason="Clear override EPSG",
            approved=True,
        ),
        ChangeSet(
            project_id=bundle.project.project_id,
            table="boreholes",
            record_key="BH:1",
            field_name="depth_total",
            old_value="10",
            new_value="None",
            reason="Clear depth_total",
            approved=True,
        ),
        ChangeSet(
            project_id=bundle.project.project_id,
            table="lithology_intervals",
            record_key="BH-1:0.0:2.5",
            field_name="lith_description",
            old_value="Glina",
            new_value="Glina zwałowa",
            reason="Update lithology description",
            approved=True,
        ),
        ChangeSet(
            project_id=bundle.project.project_id,
            table="sample_records",
            record_key="BH-1:S-1",
            field_name="notes",
            old_value="OK",
            new_value="Zweryfikowano",
            reason="Update sample note",
            approved=True,
        ),
    ]

    updated, entries = apply_changesets_to_bundle(bundle, changesets)
    assert updated.boreholes[1].x == 521_000.0
    assert updated.boreholes[0].crs_epsg is None
    assert updated.boreholes[0].depth_total is None
    assert updated.lithology[0].lith_description == "Glina zwałowa"
    assert updated.samples[0].notes == "Zweryfikowano"
    assert len(entries) == 5
    assert all(e.source_sha256 == bundle.project.source_sha256 for e in entries)


def test_apply_project_changesets_invalid_does_not_corrupt_store(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "geobridge.sqlite")
    bundle = _make_sample_bundle()
    store.save_bundle(bundle, actor="importer")

    bad_cs = ChangeSet(
        project_id=bundle.project.project_id,
        table="boreholes",
        record_key="BH:1",
        field_name="x",
        old_value="520000.0",
        new_value="not-a-float",
        reason="Broken edit",
        approved=False,
    )
    store.save_changesets([bad_cs])
    store.approve_changeset(bad_cs.changeset_id, actor="reviewer")

    with pytest.raises(ValueError):
        apply_project_changesets(store, bundle.project.project_id, actor="reviewer")

    loaded = store.load_bundle(bundle.project.project_id)
    assert loaded.boreholes[0].x == 520_000.0

    still_pending = store.list_changesets(
        bundle.project.project_id,
        approved=True,
        unapplied_only=True,
    )
    assert [cs.changeset_id for cs in still_pending] == [bad_cs.changeset_id]
    assert not any(
        entry.action == "APPLY_CHANGESET"
        for entry in store.list_audit_log(bundle.project.project_id)
    )


def test_end_to_end_remediation_dirty_bundle_and_audit_trail(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "geobridge.sqlite")
    dirty = build_dirty_bundle()
    project_id = dirty.project.project_id
    store.save_bundle(dirty, actor="importer")

    engine = QAEngine()
    initial_report = engine.run(store.load_bundle(project_id))
    assert any(f.code == "CRS_OUT_OF_BOUNDS" for f in initial_report.findings)

    proposed = propose_axis_swap_changesets(dirty, initial_report.findings)
    assert len(proposed) == 2
    assert all(not cs.approved for cs in proposed)
    store.save_changesets(proposed)

    # Unapproved changesets must not be applied
    assert apply_project_changesets(store, project_id, actor="reviewer") == []

    for cs in proposed:
        store.approve_changeset(cs.changeset_id, actor="reviewer")

    applied_entries = apply_project_changesets(store, project_id, actor="reviewer")
    assert len(applied_entries) == 2
    assert all(e.action == "APPLY_CHANGESET" for e in applied_entries)
    assert all(e.source_sha256 == dirty.project.source_sha256 for e in applied_entries)

    reloaded = store.load_bundle(project_id)
    bh03 = next(bh for bh in reloaded.boreholes if bh.hole_id == "BH-03")
    assert bh03.x == 5_780_000.0
    assert bh03.y == 6_450_000.0

    # Re-applying is a no-op once marked applied
    assert apply_project_changesets(store, project_id, actor="reviewer") == []

    rerun_report = engine.run(reloaded)
    assert not any(f.code == "CRS_OUT_OF_BOUNDS" for f in rerun_report.findings)

    actions = [entry.action for entry in store.list_audit_log(project_id)]
    assert "IMPORT_BUNDLE" in actions
    assert "APPROVE_CHANGESET" in actions
    assert "APPLY_CHANGESET" in actions


def test_end_to_end_remediation_clears_epsg_2180_gate(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "gate.sqlite")
    bundle = DatasetBundle(
        project=ProjectMeta(
            project_id="proj-2180-gate",
            name="PUWG1992 Gate",
            crs_epsg=2180,
            source_sha256="b" * 64,
        ),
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
    store.save_bundle(bundle, actor="importer")

    engine = QAEngine()
    before_report = engine.run(store.load_bundle(bundle.project.project_id))
    assert before_report.passed_gate is False

    proposed = propose_axis_swap_changesets(bundle, before_report.findings)
    assert len(proposed) == 2
    store.save_changesets(proposed)
    for cs in proposed:
        store.approve_changeset(cs.changeset_id, actor="reviewer")

    apply_project_changesets(store, bundle.project.project_id, actor="reviewer")

    after_report = engine.run(store.load_bundle(bundle.project.project_id))
    assert after_report.passed_gate is True
    assert after_report.findings == []


def test_propose_axis_swap_cluster_suspect_and_deduplication(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "cluster_swap.sqlite")
    bundle = DatasetBundle(
        project=ProjectMeta(
            project_id="proj-cluster-swap",
            name="Cluster Axis Swap",
            crs_epsg=2180,
            source_sha256="c" * 64,
        ),
        boreholes=[
            Borehole(
                hole_id="BH-1",
                x=520_000.0,
                y=640_000.0,
                z_collar=120.0,
                depth_total=10.0,
                source_row_ref="BH:1",
            ),
            Borehole(
                hole_id="BH-2",
                x=521_000.0,
                y=641_000.0,
                z_collar=122.0,
                depth_total=10.0,
                source_row_ref="BH:2",
            ),
            Borehole(
                hole_id="BH-SWAP",
                x=640_500.0,
                y=520_500.0,
                z_collar=118.0,
                depth_total=10.0,
                source_row_ref="BH:3",
            ),
        ],
    )
    store.save_bundle(bundle, actor="importer")

    engine = QAEngine()
    before_report = engine.run(bundle)
    assert [f.code for f in before_report.findings] == ["CRS_CLUSTER_AXIS_SWAP_SUSPECT"]
    assert before_report.findings[0].severity == Severity.WARN

    proposed = propose_axis_swap_changesets(bundle, before_report.findings)
    assert len(proposed) == 2
    assert all(not cs.approved for cs in proposed)
    assert all(cs.record_key == "BH:3" for cs in proposed)
    assert all("CRS_CLUSTER_AXIS_SWAP_SUSPECT" in cs.reason for cs in proposed)
    by_field = {cs.field_name: cs for cs in proposed}
    assert by_field["x"].old_value == "640500.0"
    assert by_field["x"].new_value == "520500.0"
    assert by_field["y"].old_value == "520500.0"
    assert by_field["y"].new_value == "640500.0"

    # Also accepts CRS_CLUSTER_AXIS_SWAP_SUSPECT without Polish hint text and deduplicates per borehole
    custom_findings = [
        AuditFinding(
            severity=Severity.WARN,
            code="CRS_CLUSTER_AXIS_SWAP_SUSPECT",
            hole_id="BH-SWAP",
            table="boreholes",
            row_ref="BH:3",
            message="Cluster outlier detected.",
        ),
        *before_report.findings,
    ]
    assert len(propose_axis_swap_changesets(bundle, custom_findings)) == 2

    store.save_changesets(proposed)
    for cs in proposed:
        store.approve_changeset(cs.changeset_id, actor="reviewer")
    apply_project_changesets(store, bundle.project.project_id, actor="reviewer")

    after_report = engine.run(store.load_bundle(bundle.project.project_id))
    assert after_report.passed_gate is True
    assert after_report.findings == []


def test_propose_unit_scale_propose_approve_apply_resolves_findings(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "unit_scale.sqlite")
    bundle = DatasetBundle(
        project=ProjectMeta(
            project_id="proj-unit-scale",
            name="Unit Scale Remediation",
            crs_epsg=2180,
            depth_unit="m",
            source_sha256="d" * 64,
        ),
        boreholes=[
            Borehole(
                hole_id="BH-1",
                x=520_000.0,
                y=640_000.0,
                z_collar=115.0,
                depth_total=10.0,
                source_row_ref="BH:1",
            )
        ],
        lithology=[
            LithologyInterval(
                hole_id="BH-1",
                depth_from=0.0,
                depth_to=2.0,
                lith_code="Pd",
                lith_description="Piasek drobny",
                source_row_ref="GEOL:1",
            ),
            LithologyInterval(
                hole_id="BH-1",
                depth_from=2.0,
                depth_to=5.0,
                lith_code="Gp",
                lith_description="Glina piaszczysta",
                source_row_ref="GEOL:2",
            ),
            LithologyInterval(
                hole_id="BH-1",
                depth_from=500.0,
                depth_to=1000.0,
                lith_code="I",
                lith_description="Ił (błędnie w cm)",
                source_row_ref="GEOL:3",
            ),
        ],
    )
    store.save_bundle(bundle, actor="importer")

    engine = QAEngine()
    before_report = engine.run(bundle)
    before_codes = {f.code for f in before_report.findings}
    assert {"UNIT_MISMATCH_SUSPECT", "DEPTH_EXCEEDS_EOH"}.issubset(before_codes)
    assert before_report.passed_gate is False

    proposed = propose_unit_scale_changesets(bundle, before_report.findings)
    assert len(proposed) == 2
    assert all(not cs.approved for cs in proposed)
    assert all(cs.table == "lithology_intervals" for cs in proposed)
    assert all(cs.record_key == "GEOL:3" for cs in proposed)
    assert all("UNIT_MISMATCH_SUSPECT" in cs.reason for cs in proposed)

    by_field = {cs.field_name: cs for cs in proposed}
    assert by_field["depth_from"].old_value == "500.0"
    assert by_field["depth_from"].new_value == "5.0"
    assert by_field["depth_to"].old_value == "1000.0"
    assert by_field["depth_to"].new_value == "10.0"

    store.save_changesets(proposed)
    for cs in proposed:
        store.approve_changeset(cs.changeset_id, actor="reviewer")
    applied = apply_project_changesets(store, bundle.project.project_id, actor="reviewer")
    assert len(applied) == 2

    reloaded = store.load_bundle(bundle.project.project_id)
    assert reloaded.lithology[2].depth_from == 5.0
    assert reloaded.lithology[2].depth_to == 10.0

    after_report = engine.run(reloaded)
    assert after_report.passed_gate is True
    assert after_report.findings == []


def test_propose_unit_scale_composite_key_rounding_and_edge_cases() -> None:
    bundle = DatasetBundle(
        project=ProjectMeta(project_id="proj-scale-edge", name="Scale Edge", crs_epsg=2180),
        boreholes=[
            Borehole(hole_id="BH-1", x=520_000.0, y=640_000.0, z_collar=100.0, depth_total=10.0),
            Borehole(hole_id="BH-2", x=520_100.0, y=640_100.0, z_collar=100.0, depth_total=10.0),
            Borehole(hole_id="BH-AMB", x=520_200.0, y=640_200.0, z_collar=100.0, depth_total=10.0),
        ],
        lithology=[
            LithologyInterval(
                hole_id="BH-1",
                depth_from=123.4567,
                depth_to=456.7891,
                lith_code="G",
                source_row_ref="",
            ),
            LithologyInterval(
                hole_id="BH-2",
                depth_from=0.0,
                depth_to=250.0,
                lith_code="Pd",
                source_row_ref="",
            ),
            LithologyInterval(
                hole_id="BH-AMB",
                depth_from=0.0,
                depth_to=1.0,
                lith_code="G",
                source_row_ref="",
            ),
            LithologyInterval(
                hole_id="BH-AMB",
                depth_from=1.0,
                depth_to=500.0,
                lith_code="I",
                source_row_ref="",
            ),
            LithologyInterval(
                hole_id="BH-1",
                depth_from=0.0,
                depth_to=1.0,
                lith_code="Ps",
                source_row_ref="DUP:REF",
            ),
            LithologyInterval(
                hole_id="BH-1",
                depth_from=1.0,
                depth_to=2.0,
                lith_code="Ps",
                source_row_ref="DUP:REF",
            ),
        ],
    )
    findings = [
        AuditFinding(
            severity=Severity.WARN,
            code="UNIT_MISMATCH_SUSPECT",
            hole_id="BH-1",
            table="lithology_intervals",
            row_ref="BH-1:123.4567:456.7891",
            message="Unit mismatch composite key",
        ),
        AuditFinding(
            severity=Severity.WARN,
            code="UNIT_MISMATCH_SUSPECT",
            hole_id="BH-2",
            table="lithology_intervals",
            row_ref="",
            message="Unit mismatch single hole fallback",
        ),
        AuditFinding(
            severity=Severity.WARN,
            code="UNIT_MISMATCH_SUSPECT",
            hole_id="BH-AMB",
            table="lithology_intervals",
            row_ref="",
            message="Ambiguous without row_ref",
        ),
        AuditFinding(
            severity=Severity.WARN,
            code="UNIT_MISMATCH_SUSPECT",
            hole_id="BH-1",
            table="lithology_intervals",
            row_ref="DUP:REF",
            message="Ambiguous duplicate row_ref",
        ),
    ]

    proposed = propose_unit_scale_changesets(bundle, findings, factor=0.01)
    assert len(proposed) == 4
    by_key_field = {(cs.record_key, cs.field_name): cs for cs in proposed}
    assert by_key_field[("BH-1:123.4567:456.7891", "depth_from")].new_value == "1.234567"
    assert by_key_field[("BH-1:123.4567:456.7891", "depth_to")].new_value == "4.567891"
    assert by_key_field[("BH-2:0.0:250.0", "depth_from")].new_value == "0.0"
    assert by_key_field[("BH-2:0.0:250.0", "depth_to")].new_value == "2.5"

    approved = [cs.model_copy(update={"approved": True}) for cs in proposed]
    updated, _ = apply_changesets_to_bundle(bundle, approved)
    assert updated.lithology[0].depth_from == 1.234567
    assert updated.lithology[0].depth_to == 4.567891
    assert updated.lithology[1].depth_to == 2.5

    for bad_factor in (0.0, -0.01, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            propose_unit_scale_changesets(bundle, findings, factor=bad_factor)


def test_propose_eoh_sync_propose_approve_apply_resolves_depth_exceeds_eoh(
    tmp_path: Path,
) -> None:
    store = SQLiteStore(tmp_path / "eoh_sync.sqlite")
    bundle = DatasetBundle(
        project=ProjectMeta(
            project_id="proj-eoh-sync",
            name="EOH Sync Remediation",
            crs_epsg=2180,
            source_sha256="e" * 64,
        ),
        boreholes=[
            Borehole(
                hole_id="BH-1",
                x=520_000.0,
                y=640_000.0,
                z_collar=110.0,
                depth_total=10.0,
                source_row_ref="BH:1",
            )
        ],
        lithology=[
            LithologyInterval(
                hole_id="BH-1",
                depth_from=0.0,
                depth_to=15.0,
                lith_code="Pd",
                lith_description="Piasek",
                source_row_ref="GEOL:1",
            )
        ],
        samples=[
            SampleRecord(
                hole_id="BH-1",
                sample_id="S-1",
                depth_from=11.0,
                depth_to=12.0,
                source_row_ref="SAMP:1",
            )
        ],
        water_observations=[
            WaterObservation(
                hole_id="BH-1",
                depth_water=13.5,
                observation_type="STRUCK",
                source_row_ref="WAT:1",
            )
        ],
        insitu_tests=[
            InSituTest(
                hole_id="BH-1",
                test_type="SPT",
                depth_from=10.0,
                depth_to=14.0,
                source_row_ref="TEST:1",
            )
        ],
    )
    store.save_bundle(bundle, actor="importer")

    engine = QAEngine()
    before_report = engine.run(bundle)
    eoh_findings = [f for f in before_report.findings if f.code == "DEPTH_EXCEEDS_EOH"]
    assert len(eoh_findings) == 4
    assert before_report.passed_gate is False

    proposed = propose_eoh_sync_changesets(bundle, before_report.findings)
    assert len(proposed) == 1
    cs = proposed[0]
    assert cs.approved is False
    assert cs.table == "boreholes"
    assert cs.record_key == "BH:1"
    assert cs.field_name == "depth_total"
    assert cs.old_value == "10.0"
    assert cs.new_value == "15.0"
    assert "DEPTH_EXCEEDS_EOH" in cs.reason

    store.save_changesets(proposed)
    store.approve_changeset(cs.changeset_id, actor="reviewer")
    applied = apply_project_changesets(store, bundle.project.project_id, actor="reviewer")
    assert len(applied) == 1

    reloaded = store.load_bundle(bundle.project.project_id)
    assert reloaded.boreholes[0].depth_total == 15.0

    after_report = engine.run(reloaded)
    assert after_report.passed_gate is True
    assert after_report.findings == []


def test_propose_eoh_sync_trailing_gap_and_edge_cases() -> None:
    engine = QAEngine()

    trailing_bundle = DatasetBundle(
        project=ProjectMeta(project_id="proj-eoh-gap", name="Trailing Gap", crs_epsg=2180),
        boreholes=[
            Borehole(
                hole_id="BH-GAP",
                x=520_000.0,
                y=640_000.0,
                z_collar=110.0,
                depth_total=10.0,
                source_row_ref="BH:1",
            ),
            Borehole(
                hole_id="BH-SAMPLE-AT-EOH",
                x=520_100.0,
                y=640_100.0,
                z_collar=110.0,
                depth_total=10.0,
                source_row_ref="BH:2",
            ),
            Borehole(
                hole_id="BH-INT-GAP",
                x=520_200.0,
                y=640_200.0,
                z_collar=110.0,
                depth_total=6.0,
                source_row_ref="BH:3",
            ),
        ],
        lithology=[
            LithologyInterval(hole_id="BH-GAP", depth_from=0.0, depth_to=6.0, lith_code="Pd"),
            LithologyInterval(
                hole_id="BH-SAMPLE-AT-EOH", depth_from=0.0, depth_to=6.0, lith_code="Pd"
            ),
            LithologyInterval(hole_id="BH-INT-GAP", depth_from=0.0, depth_to=2.0, lith_code="Pd"),
            LithologyInterval(hole_id="BH-INT-GAP", depth_from=3.0, depth_to=6.0, lith_code="Gl"),
        ],
        samples=[
            SampleRecord(
                hole_id="BH-SAMPLE-AT-EOH",
                sample_id="S-1",
                depth_from=5.0,
                depth_to=10.0,
            )
        ],
    )
    report = engine.run(trailing_bundle)
    # Remove SAMPLE_OUTSIDE_LITHOLOGY to isolate INTERVAL_GAP proposals
    gap_findings = [f for f in report.findings if f.code == "INTERVAL_GAP"]
    assert len(gap_findings) == 3

    proposed = propose_eoh_sync_changesets(trailing_bundle, gap_findings)
    assert len(proposed) == 1
    assert proposed[0].record_key == "BH:1"
    assert proposed[0].old_value == "10.0"
    assert proposed[0].new_value == "6.0"

    approved = [proposed[0].model_copy(update={"approved": True})]
    updated, _ = apply_changesets_to_bundle(trailing_bundle, approved)
    updated_bh_gap = next(bh for bh in updated.boreholes if bh.hole_id == "BH-GAP")
    assert updated_bh_gap.depth_total == 6.0
    assert not any(
        f.code == "INTERVAL_GAP" and f.hole_id == "BH-GAP"
        for f in engine.run(updated).findings
    )

    # Ambiguous duplicate borehole hole_id in dirty bundle (BH-01) is skipped safely,
    # while unique BH-02 (BH:4) is proposed cleanly.
    dirty = build_dirty_bundle()
    dirty_eoh_findings = [f for f in engine.run(dirty).findings if f.code == "DEPTH_EXCEEDS_EOH"]
    assert {f.hole_id for f in dirty_eoh_findings} == {"BH-01", "BH-02"}
    dirty_eoh_proposals = propose_eoh_sync_changesets(dirty, dirty_eoh_findings)
    assert [(cs.record_key, cs.old_value, cs.new_value) for cs in dirty_eoh_proposals] == [
        ("BH:4", "8.0", "80.0")
    ]
