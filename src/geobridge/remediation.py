from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from types import NoneType
from typing import TypeVar, get_args

from pydantic import BaseModel, ValidationError

from geobridge.models import (
    AuditFinding,
    AuditLogEntry,
    Borehole,
    ChangeSet,
    DatasetBundle,
    LithologyInterval,
    SampleRecord,
)
from geobridge.storage.sqlite_store import SQLiteStore

_ModelT = TypeVar("_ModelT", bound=BaseModel)
_NONE_STRINGS = frozenset({"", "none", "null"})


def _matches_borehole_key(bh: Borehole, record_key: str) -> bool:
    return (bool(bh.source_row_ref) and bh.source_row_ref == record_key) or bh.hole_id == record_key


def _matches_lithology_key(itv: LithologyInterval, record_key: str) -> bool:
    return (
        bool(itv.source_row_ref) and itv.source_row_ref == record_key
    ) or f"{itv.hole_id}:{itv.depth_from}:{itv.depth_to}" == record_key


def _matches_sample_key(smp: SampleRecord, record_key: str) -> bool:
    return (
        bool(smp.source_row_ref) and smp.source_row_ref == record_key
    ) or f"{smp.hole_id}:{smp.sample_id}" == record_key


def _find_unique_borehole(
    boreholes: Sequence[Borehole],
    finding: AuditFinding,
) -> Borehole | None:
    if finding.row_ref:
        matches = [bh for bh in boreholes if bh.source_row_ref == finding.row_ref]
        if len(matches) > 1 and finding.hole_id:
            matches = [bh for bh in matches if bh.hole_id == finding.hole_id]
        return matches[0] if len(matches) == 1 else None

    if finding.hole_id:
        matches = [bh for bh in boreholes if bh.hole_id == finding.hole_id]
        return matches[0] if len(matches) == 1 else None

    return None


def _resolve_borehole_record_key(
    boreholes: Sequence[Borehole],
    target: Borehole,
) -> str | None:
    # Prefer source_row_ref when unique so duplicate hole_ids can still be targeted unambiguously.
    candidates = [key for key in (target.source_row_ref, target.hole_id) if key]
    for key in candidates:
        matched = [bh for bh in boreholes if _matches_borehole_key(bh, key)]
        if len(matched) == 1 and matched[0] is target:
            return key
    return None


def _allows_none(annotation: object) -> bool:
    return annotation is NoneType or NoneType in get_args(annotation)


def _old_value_matches(current_val: object, old_value: str) -> bool:
    """Compare ChangeSet old_value against current field value with type-aware normalization."""
    if current_val is None:
        return old_value.strip().lower() in _NONE_STRINGS

    if isinstance(current_val, bool):
        return old_value.strip().lower() == str(current_val).lower()

    if isinstance(current_val, int):
        try:
            return int(old_value.strip()) == current_val
        except ValueError:
            return False

    if isinstance(current_val, float):
        try:
            parsed = float(old_value.strip())
        except ValueError:
            return False
        return math.isfinite(parsed) and parsed == current_val

    if isinstance(current_val, str):
        return old_value == current_val or old_value.strip() == current_val

    return old_value == str(current_val)


def _parse_new_value(new_value: str, annotation: object) -> object:
    if _allows_none(annotation) and new_value.strip().lower() in _NONE_STRINGS:
        return None
    return new_value


def _update_matching_record(
    records: list[_ModelT],
    matcher: Callable[[_ModelT, str], bool],
    cs: ChangeSet,
) -> None:
    if not cs.record_key.strip():
        raise ValueError(f"ChangeSet {cs.changeset_id}: pusty record_key.")

    matching_indices = [idx for idx, rec in enumerate(records) if matcher(rec, cs.record_key)]
    if not matching_indices:
        raise ValueError(
            f"ChangeSet {cs.changeset_id}: nie znaleziono rekordu '{cs.record_key}' w tabeli '{cs.table}'."
        )
    if len(matching_indices) > 1:
        raise ValueError(
            f"ChangeSet {cs.changeset_id}: niejednoznaczny record_key '{cs.record_key}' "
            f"w tabeli '{cs.table}' (dopasowano {len(matching_indices)} rekordów)."
        )

    idx = matching_indices[0]
    rec = records[idx]
    model_cls = type(rec)

    if cs.field_name not in model_cls.model_fields:
        raise ValueError(
            f"ChangeSet {cs.changeset_id}: nieznane pole '{cs.field_name}' "
            f"dla modelu {model_cls.__name__}."
        )

    current_val: object = getattr(rec, cs.field_name)
    if not _old_value_matches(current_val, cs.old_value):
        raise ValueError(
            f"ChangeSet {cs.changeset_id}: niezgodna wartość old_value dla "
            f"{cs.table}.{cs.field_name} (oczekiwano {cs.old_value!r}, aktualnie {current_val!r})."
        )

    field_info = model_cls.model_fields[cs.field_name]
    updated_data = rec.model_dump()
    updated_data[cs.field_name] = _parse_new_value(cs.new_value, field_info.annotation)

    try:
        validated = model_cls.model_validate(updated_data)
    except ValidationError as exc:
        raise ValueError(
            f"ChangeSet {cs.changeset_id}: nieprawidłowa wartość {cs.new_value!r} "
            f"dla {cs.table}.{cs.field_name}: {exc}"
        ) from exc

    records[idx] = validated


def propose_axis_swap_changesets(
    bundle: DatasetBundle,
    findings: Sequence[AuditFinding],
) -> list[ChangeSet]:
    """Propose unapproved X/Y axis-swap ChangeSets from CRS_OUT_OF_BOUNDS findings."""
    proposals: list[ChangeSet] = []
    seen_record_keys: set[str] = set()

    for finding in findings:
        if finding.code != "CRS_OUT_OF_BOUNDS" or finding.table != "boreholes":
            continue
        if "zamianę osi" not in finding.message.lower():
            continue

        bh = _find_unique_borehole(bundle.boreholes, finding)
        if bh is None or bh.x is None or bh.y is None:
            continue

        record_key = _resolve_borehole_record_key(bundle.boreholes, bh)
        if record_key is None or record_key in seen_record_keys:
            continue
        seen_record_keys.add(record_key)

        reason = f"[{finding.code}] Zamiana osi X/Y dla otworu {bh.hole_id}: {finding.message}"
        proposals.extend(
            [
                ChangeSet(
                    project_id=bundle.project.project_id,
                    table="boreholes",
                    record_key=record_key,
                    field_name="x",
                    old_value=str(bh.x),
                    new_value=str(bh.y),
                    reason=reason,
                    approved=False,
                ),
                ChangeSet(
                    project_id=bundle.project.project_id,
                    table="boreholes",
                    record_key=record_key,
                    field_name="y",
                    old_value=str(bh.y),
                    new_value=str(bh.x),
                    reason=reason,
                    approved=False,
                ),
            ]
        )

    return proposals


def apply_changesets_to_bundle(
    bundle: DatasetBundle,
    changesets: Sequence[ChangeSet],
    *,
    actor: str = "reviewer",
) -> tuple[DatasetBundle, list[AuditLogEntry]]:
    """Validate and apply approved ChangeSets on a deep copy of the bundle."""
    for cs in changesets:
        if not cs.approved:
            raise ValueError(
                f"ChangeSet {cs.changeset_id} nie jest zatwierdzony (approved=False)."
            )
        if cs.applied_at is not None:
            raise ValueError(
                f"ChangeSet {cs.changeset_id} został już zastosowany ({cs.applied_at.isoformat()})."
            )

    updated_bundle = bundle.model_copy(deep=True)
    audit_entries: list[AuditLogEntry] = []

    for cs in changesets:
        if cs.table == "boreholes":
            _update_matching_record(updated_bundle.boreholes, _matches_borehole_key, cs)
        elif cs.table == "lithology_intervals":
            _update_matching_record(updated_bundle.lithology, _matches_lithology_key, cs)
        elif cs.table == "sample_records":
            _update_matching_record(updated_bundle.samples, _matches_sample_key, cs)
        else:
            raise ValueError(f"ChangeSet {cs.changeset_id}: nieobsługiwana tabela '{cs.table}'.")

        audit_entries.append(
            AuditLogEntry(
                project_id=updated_bundle.project.project_id,
                actor=actor,
                action="APPLY_CHANGESET",
                table=cs.table,
                record_key=cs.record_key,
                field_name=cs.field_name,
                old_value=cs.old_value,
                new_value=cs.new_value,
                reason=cs.reason,
                source_sha256=updated_bundle.project.source_sha256,
            )
        )

    return updated_bundle, audit_entries


def apply_project_changesets(
    store: SQLiteStore,
    project_id: str,
    *,
    actor: str = "reviewer",
) -> list[AuditLogEntry]:
    """Load bundle and approved unapplied ChangeSets, apply them, and persist audit trail."""
    bundle = store.load_bundle(project_id)
    pending = store.list_changesets(project_id, approved=True, unapplied_only=True)
    if not pending:
        return []

    updated_bundle, audit_entries = apply_changesets_to_bundle(bundle, pending, actor=actor)
    store.save_bundle(updated_bundle, actor=actor)
    store.mark_changesets_applied([cs.changeset_id for cs in pending])
    store.append_audit_log(audit_entries)
    return audit_entries
