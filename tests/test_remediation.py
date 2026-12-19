from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from geobridge.models import (
    AuditFinding,
    Borehole,
    ChangeSet,
    DatasetBundle,
    LithologyInterval,
    ProjectMeta,
    SampleRecord,
    Severity,
)
from geobridge.qa.engine import QAEngine
from geobridge.remediation import (
    apply_changesets_to_bundle,
    apply_project_changesets,
    propose_axis_swap_changesets,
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
        applied_at=datetime.now(timezone.utc),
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
