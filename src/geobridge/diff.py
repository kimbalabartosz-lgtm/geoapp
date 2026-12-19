from __future__ import annotations

from typing import TypeAlias

from pydantic import BaseModel, Field

from geobridge.models import Borehole, DatasetBundle

DiffScalar: TypeAlias = float | int | str | None

_COMPARED_BOREHOLE_FIELDS: tuple[str, ...] = (
    "x",
    "y",
    "z_collar",
    "depth_total",
    "crs_epsg",
    "status",
)


class BoreholeChange(BaseModel):
    """Field-level differences for a borehole present in both bundles."""

    hole_id: str
    changed_fields: dict[str, tuple[DiffScalar, DiffScalar]] = Field(default_factory=dict)


class DatasetDiff(BaseModel):
    """Structured summary of differences between two DatasetBundle snapshots."""

    old_project_id: str
    new_project_id: str
    old_sha256: str
    new_sha256: str
    added_boreholes: list[str] = Field(default_factory=list)
    removed_boreholes: list[str] = Field(default_factory=list)
    modified_boreholes: list[BoreholeChange] = Field(default_factory=list)
    lithology_count_delta: int = 0
    sample_count_delta: int = 0
    water_count_delta: int = 0
    insitu_count_delta: int = 0
    has_changes: bool = False


def _index_boreholes(boreholes: list[Borehole]) -> dict[str, Borehole]:
    indexed: dict[str, Borehole] = {}
    for bh in boreholes:
        if bh.hole_id not in indexed:
            indexed[bh.hole_id] = bh
    return indexed


def diff_bundles(old_bundle: DatasetBundle, new_bundle: DatasetBundle) -> DatasetDiff:
    """Compare two DatasetBundle instances and return a DatasetDiff summary."""
    old_by_id = _index_boreholes(old_bundle.boreholes)
    new_by_id = _index_boreholes(new_bundle.boreholes)

    old_ids = set(old_by_id)
    new_ids = set(new_by_id)

    added_boreholes = sorted(new_ids - old_ids)
    removed_boreholes = sorted(old_ids - new_ids)

    modified_boreholes: list[BoreholeChange] = []
    for hole_id in sorted(old_ids & new_ids):
        old_bh = old_by_id[hole_id]
        new_bh = new_by_id[hole_id]
        changed_fields: dict[str, tuple[DiffScalar, DiffScalar]] = {}
        for field_name in _COMPARED_BOREHOLE_FIELDS:
            old_val: DiffScalar = getattr(old_bh, field_name)
            new_val: DiffScalar = getattr(new_bh, field_name)
            if old_val != new_val:
                changed_fields[field_name] = (old_val, new_val)
        if changed_fields:
            modified_boreholes.append(
                BoreholeChange(hole_id=hole_id, changed_fields=changed_fields)
            )

    lithology_count_delta = len(new_bundle.lithology) - len(old_bundle.lithology)
    sample_count_delta = len(new_bundle.samples) - len(old_bundle.samples)
    water_count_delta = len(new_bundle.water_observations) - len(
        old_bundle.water_observations
    )
    insitu_count_delta = len(new_bundle.insitu_tests) - len(old_bundle.insitu_tests)

    has_changes = bool(
        added_boreholes
        or removed_boreholes
        or modified_boreholes
        or lithology_count_delta
        or sample_count_delta
        or water_count_delta
        or insitu_count_delta
    )

    return DatasetDiff(
        old_project_id=old_bundle.project.project_id,
        new_project_id=new_bundle.project.project_id,
        old_sha256=old_bundle.project.source_sha256,
        new_sha256=new_bundle.project.source_sha256,
        added_boreholes=added_boreholes,
        removed_boreholes=removed_boreholes,
        modified_boreholes=modified_boreholes,
        lithology_count_delta=lithology_count_delta,
        sample_count_delta=sample_count_delta,
        water_count_delta=water_count_delta,
        insitu_count_delta=insitu_count_delta,
        has_changes=has_changes,
    )


def _md_cell(value: object) -> str:
    text = "—" if value is None else str(value)
    return (
        text.replace("|", "\\|")
        .replace("\r\n", " ")
        .replace("\n", " ")
        .replace("\r", " ")
    )


def _fmt_delta(delta: int) -> str:
    return f"+{delta}" if delta > 0 else str(delta)


def format_diff_markdown(diff: DatasetDiff) -> str:
    """Render a DatasetDiff object as a readable Markdown changelog."""
    status = "CHANGES_DETECTED" if diff.has_changes else "NO_CHANGES"
    lines: list[str] = [
        "# GeoBridge Dataset Diff",
        "",
        "## Metadata",
        "",
        f"- **status**: `{status}` (`has_changes={diff.has_changes}`)",
        f"- **old_project_id**: `{diff.old_project_id}`",
        f"- **new_project_id**: `{diff.new_project_id}`",
        f"- **old_sha256**: `{diff.old_sha256}`",
        f"- **new_sha256**: `{diff.new_sha256}`",
        "",
        "## Borehole Changes",
        "",
        f"- **Added ({len(diff.added_boreholes)})**: "
        + (", ".join(f"`{hole_id}`" for hole_id in diff.added_boreholes) or "_None_"),
        f"- **Removed ({len(diff.removed_boreholes)})**: "
        + (", ".join(f"`{hole_id}`" for hole_id in diff.removed_boreholes) or "_None_"),
        "",
        "### Modified Boreholes",
        "",
    ]

    if not diff.modified_boreholes:
        lines.append("_No modified boreholes._")
    else:
        lines.extend(
            [
                "| Hole ID | Field | Old Value | New Value |",
                "| --- | --- | --- | --- |",
            ]
        )
        for change in diff.modified_boreholes:
            for field_name, (old_val, new_val) in change.changed_fields.items():
                lines.append(
                    f"| {_md_cell(change.hole_id)} | `{_md_cell(field_name)}` "
                    f"| {_md_cell(old_val)} | {_md_cell(new_val)} |"
                )

    lines.extend(
        [
            "",
            "## Child Record Count Deltas",
            "",
            "| Table | Delta |",
            "| --- | ---: |",
            f"| lithology_intervals | {_fmt_delta(diff.lithology_count_delta)} |",
            f"| sample_records | {_fmt_delta(diff.sample_count_delta)} |",
            f"| water_observations | {_fmt_delta(diff.water_count_delta)} |",
            f"| insitu_tests | {_fmt_delta(diff.insitu_count_delta)} |",
            "",
        ]
    )
    return "\n".join(lines)
