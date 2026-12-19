from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from geobridge.exporters.gate import ExportResult, check_export_gate
from geobridge.exporters.gpkg import CoordinateProjector, write_text_atomic
from geobridge.models import AuditFinding, DatasetBundle
from geobridge.qa.engine import QAEngine


def _sanitize_dxf_text(value: str) -> str:
    return value.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")


def _pair(lines: list[str], code: int, value: object) -> None:
    lines.append(str(code))
    lines.append(str(value))


def export_dxf(
    bundle: DatasetBundle,
    output_path: Path,
    *,
    force: bool = False,
    extra_findings: Sequence[AuditFinding] = (),
    engine: QAEngine | None = None,
) -> ExportResult:
    """Export borehole locations and labels to a minimal ASCII DXF (R12 AC1009)."""
    report = check_export_gate(
        bundle,
        extra_findings=extra_findings,
        force=force,
        engine=engine,
    )

    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    proj = bundle.project
    projector = CoordinateProjector(proj.crs_epsg)

    points: list[tuple[float, float, float, str]] = []
    skipped = 0
    for bh in bundle.boreholes:
        if bh.x is None or bh.y is None:
            skipped += 1
            continue
        effective_epsg = bh.crs_epsg if bh.crs_epsg is not None else proj.crs_epsg
        easting, northing = projector.to_target_xy(bh.x, bh.y, effective_epsg)
        z_val = bh.z_collar if bh.z_collar is not None else 0.0
        label = _sanitize_dxf_text(
            f"{bh.hole_id} (Z={bh.z_collar}, EOH={bh.depth_total})"
        )
        points.append((easting, northing, z_val, label))

    lines: list[str] = []

    # HEADER section (R12 AC1009, $INSUNITS = 6 for meters)
    _pair(lines, 0, "SECTION")
    _pair(lines, 2, "HEADER")
    _pair(lines, 9, "$ACADVER")
    _pair(lines, 1, "AC1009")
    _pair(lines, 9, "$INSUNITS")
    _pair(lines, 70, 6)
    if points:
        min_e = min(pt[0] for pt in points)
        min_n = min(pt[1] for pt in points)
        min_z = min(pt[2] for pt in points)
        max_e = max(pt[0] for pt in points)
        max_n = max(pt[1] for pt in points)
        max_z = max(pt[2] for pt in points)
        _pair(lines, 9, "$EXTMIN")
        _pair(lines, 10, min_e)
        _pair(lines, 20, min_n)
        _pair(lines, 30, min_z)
        _pair(lines, 9, "$EXTMAX")
        _pair(lines, 10, max_e)
        _pair(lines, 20, max_n)
        _pair(lines, 30, max_z)
    _pair(lines, 0, "ENDSEC")

    # TABLES section (LTYPE + LAYER table with BOREHOLES and LABELS)
    _pair(lines, 0, "SECTION")
    _pair(lines, 2, "TABLES")

    _pair(lines, 0, "TABLE")
    _pair(lines, 2, "LTYPE")
    _pair(lines, 70, 1)
    _pair(lines, 0, "LTYPE")
    _pair(lines, 2, "CONTINUOUS")
    _pair(lines, 70, 0)
    _pair(lines, 3, "Solid line")
    _pair(lines, 72, 65)
    _pair(lines, 73, 0)
    _pair(lines, 40, 0.0)
    _pair(lines, 0, "ENDTAB")

    layers = (
        ("0", 7),
        ("BOREHOLES", 1),
        ("LABELS", 3),
    )
    _pair(lines, 0, "TABLE")
    _pair(lines, 2, "LAYER")
    _pair(lines, 70, len(layers))
    for layer_name, color in layers:
        _pair(lines, 0, "LAYER")
        _pair(lines, 2, layer_name)
        _pair(lines, 70, 0)
        _pair(lines, 62, color)
        _pair(lines, 6, "CONTINUOUS")
    _pair(lines, 0, "ENDTAB")
    _pair(lines, 0, "ENDSEC")

    # ENTITIES section
    _pair(lines, 0, "SECTION")
    _pair(lines, 2, "ENTITIES")
    for easting, northing, z_val, label in points:
        _pair(lines, 0, "POINT")
        _pair(lines, 8, "BOREHOLES")
        _pair(lines, 10, easting)
        _pair(lines, 20, northing)
        _pair(lines, 30, z_val)

        _pair(lines, 0, "TEXT")
        _pair(lines, 8, "LABELS")
        _pair(lines, 10, easting)
        _pair(lines, 20, northing)
        _pair(lines, 30, z_val)
        _pair(lines, 40, 2.5)
        _pair(lines, 1, label)
    _pair(lines, 0, "ENDSEC")
    _pair(lines, 0, "EOF")

    content = "\n".join(lines) + "\n"
    write_text_atomic(out_path, content, prefix=".dxf_tmp_", suffix=".dxf")

    return ExportResult(
        output_path=out_path,
        report=report,
        row_counts={
            "points": len(points),
            "labels": len(points),
            "boreholes_skipped": skipped,
        },
    )
