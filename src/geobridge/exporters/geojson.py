from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from geobridge.exporters.gate import ExportResult, check_export_gate
from geobridge.exporters.gpkg import CoordinateProjector, write_text_atomic
from geobridge.models import AuditFinding, DatasetBundle, LithologyInterval
from geobridge.qa.engine import QAEngine


def _build_lithology_summary(
    intervals: Sequence[LithologyInterval],
    depth_unit: str,
) -> str:
    if not intervals:
        return ""
    ordered = sorted(intervals, key=lambda item: (item.depth_from, item.depth_to))
    parts: list[str] = []
    for item in ordered:
        code = item.lith_code.strip()
        desc = item.lith_description.strip()
        if code and desc:
            label = f"{code}: {desc}"
        else:
            label = code or desc or "?"
        parts.append(f"{item.depth_from:g}-{item.depth_to:g} {depth_unit} [{label}]")
    return "; ".join(parts)


def export_geojson(
    bundle: DatasetBundle,
    output_path: Path,
    *,
    force: bool = False,
    extra_findings: Sequence[AuditFinding] = (),
    engine: QAEngine | None = None,
) -> ExportResult:
    """Export a DatasetBundle to RFC 7946 GeoJSON (WGS84 / EPSG:4326)."""
    report = check_export_gate(
        bundle,
        extra_findings=extra_findings,
        force=force,
        engine=engine,
    )

    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    proj = bundle.project
    projector = CoordinateProjector(4326)

    lith_by_hole: dict[str, list[LithologyInterval]] = defaultdict(list)
    for interval in bundle.lithology:
        lith_by_hole[interval.hole_id].append(interval)

    sample_counts: dict[str, int] = defaultdict(int)
    for sample in bundle.samples:
        sample_counts[sample.hole_id] += 1

    water_counts: dict[str, int] = defaultdict(int)
    for obs in bundle.water_observations:
        water_counts[obs.hole_id] += 1

    insitu_counts: dict[str, int] = defaultdict(int)
    for test in bundle.insitu_tests:
        insitu_counts[test.hole_id] += 1

    features: list[dict[str, Any]] = []
    for bh in bundle.boreholes:
        effective_epsg = bh.crs_epsg if bh.crs_epsg is not None else proj.crs_epsg
        geometry: dict[str, Any] | None
        if bh.x is not None and bh.y is not None:
            lon, lat = projector.to_target_xy(bh.x, bh.y, effective_epsg)
            geometry = {
                "type": "Point",
                "coordinates": [lon, lat],
            }
        else:
            geometry = None

        hole_lith = lith_by_hole.get(bh.hole_id, ())
        features.append(
            {
                "type": "Feature",
                "geometry": geometry,
                "properties": {
                    "hole_id": bh.hole_id,
                    "x": bh.x,
                    "y": bh.y,
                    "z_collar": bh.z_collar,
                    "depth_total": bh.depth_total,
                    "crs_epsg": effective_epsg,
                    "status": bh.status,
                    "lithology_count": len(hole_lith),
                    "sample_count": sample_counts.get(bh.hole_id, 0),
                    "water_count": water_counts.get(bh.hole_id, 0),
                    "insitu_count": insitu_counts.get(bh.hole_id, 0),
                    "lithology_summary": _build_lithology_summary(
                        hole_lith, proj.depth_unit
                    ),
                },
            }
        )

    payload: dict[str, Any] = {
        "type": "FeatureCollection",
        "metadata": {
            "project_id": proj.project_id,
            "name": proj.name,
            "crs_epsg": proj.crs_epsg,
            "output_crs_epsg": 4326,
            "depth_unit": proj.depth_unit,
            "schema_version": report.schema_version,
            "ruleset_version": report.ruleset_version,
            "source_sha256": proj.source_sha256,
            "passed_gate": report.passed_gate,
            "error_count": report.error_count,
            "warn_count": report.warn_count,
            "generated_at": datetime.now(UTC).isoformat(),
        },
        "features": features,
    }

    content = json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    write_text_atomic(out_path, content, prefix=".geojson_tmp_", suffix=".geojson")

    return ExportResult(
        output_path=out_path,
        report=report,
        row_counts={
            "features": len(features),
            "boreholes": len(bundle.boreholes),
            "lithology_intervals": len(bundle.lithology),
            "sample_records": len(bundle.samples),
            "water_observations": len(bundle.water_observations),
            "insitu_tests": len(bundle.insitu_tests),
        },
    )
