from __future__ import annotations

import sqlite3
import struct
import tempfile
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from pyproj import CRS, Transformer
from pyproj.exceptions import CRSError

from geobridge.exporters.gate import ExportResult, check_export_gate
from geobridge.models import AuditFinding, DatasetBundle
from geobridge.qa.engine import QAEngine

_GPKG_APPLICATION_ID = 1196444487  # 0x47504B47 ('GPKG')
_GPKG_USER_VERSION = 10300  # GeoPackage 1.3.0

_GPKG_CORE_SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE gpkg_spatial_ref_sys (
    srs_name TEXT NOT NULL,
    srs_id INTEGER NOT NULL PRIMARY KEY,
    organization TEXT NOT NULL,
    organization_coordsys_id INTEGER NOT NULL,
    definition TEXT NOT NULL,
    description TEXT
);

CREATE TABLE gpkg_contents (
    table_name TEXT NOT NULL PRIMARY KEY,
    data_type TEXT NOT NULL,
    identifier TEXT UNIQUE,
    description TEXT DEFAULT '',
    last_change DATETIME NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
    min_x DOUBLE,
    min_y DOUBLE,
    max_x DOUBLE,
    max_y DOUBLE,
    srs_id INTEGER,
    CONSTRAINT fk_gc_r_srs_id FOREIGN KEY (srs_id) REFERENCES gpkg_spatial_ref_sys(srs_id)
);

CREATE TABLE gpkg_geometry_columns (
    table_name TEXT NOT NULL,
    column_name TEXT NOT NULL,
    geometry_type_name TEXT NOT NULL,
    srs_id INTEGER NOT NULL,
    z TINYINT NOT NULL,
    m TINYINT NOT NULL,
    CONSTRAINT pk_geom_cols PRIMARY KEY (table_name, column_name),
    CONSTRAINT uk_gc_table_name UNIQUE (table_name),
    CONSTRAINT fk_gc_tn FOREIGN KEY (table_name) REFERENCES gpkg_contents(table_name),
    CONSTRAINT fk_gc_srs FOREIGN KEY (srs_id) REFERENCES gpkg_spatial_ref_sys(srs_id)
);

CREATE TABLE boreholes (
    fid INTEGER PRIMARY KEY AUTOINCREMENT,
    geom BLOB,
    hole_id TEXT NOT NULL,
    x REAL,
    y REAL,
    z_collar REAL,
    depth_total REAL,
    crs_epsg INTEGER,
    status TEXT NOT NULL,
    source_row_ref TEXT NOT NULL
);

CREATE TABLE lithology_intervals (
    fid INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL,
    hole_id TEXT NOT NULL,
    depth_from REAL NOT NULL,
    depth_to REAL NOT NULL,
    lith_code TEXT NOT NULL,
    lith_description TEXT NOT NULL,
    moisture_state TEXT NOT NULL,
    consistency TEXT NOT NULL,
    source_row_ref TEXT NOT NULL
);

CREATE TABLE sample_records (
    fid INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL,
    hole_id TEXT NOT NULL,
    sample_id TEXT NOT NULL,
    depth_from REAL NOT NULL,
    depth_to REAL NOT NULL,
    sample_type TEXT NOT NULL,
    notes TEXT NOT NULL,
    source_row_ref TEXT NOT NULL
);

CREATE TABLE water_observations (
    fid INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL,
    hole_id TEXT NOT NULL,
    depth_water REAL NOT NULL,
    observation_type TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    notes TEXT NOT NULL,
    source_row_ref TEXT NOT NULL
);

CREATE TABLE insitu_tests (
    fid INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL,
    hole_id TEXT NOT NULL,
    test_type TEXT NOT NULL,
    depth_from REAL NOT NULL,
    depth_to REAL NOT NULL,
    value_summary TEXT NOT NULL,
    notes TEXT NOT NULL,
    source_row_ref TEXT NOT NULL
);

CREATE TABLE audit_findings (
    fid INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    ruleset_version TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    source_sha256 TEXT NOT NULL,
    severity TEXT NOT NULL,
    code TEXT NOT NULL,
    hole_id TEXT NOT NULL,
    table_name TEXT NOT NULL,
    row_ref TEXT NOT NULL,
    message TEXT NOT NULL,
    suggested_fix TEXT NOT NULL,
    requires_human_approval INTEGER NOT NULL
);
"""


def _resolve_srs_row(epsg: int) -> tuple[str, int, str, int, str, str]:
    if epsg == -1:
        return (
            "Undefined Cartesian SRS",
            -1,
            "NONE",
            -1,
            "undefined",
            "undefined cartesian coordinate reference system",
        )
    if epsg == 0:
        return (
            "Undefined geographic SRS",
            0,
            "NONE",
            0,
            "undefined",
            "undefined geographic coordinate reference system",
        )
    try:
        crs = CRS.from_epsg(epsg)
        wkt = crs.to_wkt("WKT1_GDAL")
        name = crs.name or f"EPSG:{epsg}"
        desc = f"EPSG:{epsg} ({name})"
    except CRSError:
        name = f"EPSG:{epsg}"
        wkt = "undefined"
        desc = f"Unresolved EPSG:{epsg}"
    return (name, epsg, "EPSG", epsg, wkt, desc)


def _to_gis_xy(x: float, y: float, crs: CRS) -> tuple[float, float]:
    """Return planar GIS (Easting/Lon, Northing/Lat) from canonical (x, y) based on CRS axis order."""
    if crs.axis_info and crs.axis_info[0].direction.lower() == "east":
        return (x, y)
    return (y, x)


def write_text_atomic(
    output_path: Path,
    content: str,
    *,
    prefix: str = ".geobridge_tmp_",
    suffix: str = ".tmp",
) -> Path:
    """Write UTF-8 text atomically via a sibling temporary file."""
    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        dir=out_path.parent,
        prefix=prefix,
        suffix=suffix,
        delete=False,
    ) as tmp_file:
        tmp_path = Path(tmp_file.name)
        tmp_file.write(content)
    try:
        tmp_path.replace(out_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return out_path


class CoordinateProjector:
    """Reproject canonical (x, y) borehole coordinates to planar (Easting/Lon, Northing/Lat)."""

    def __init__(self, target_epsg: int) -> None:
        self.target_epsg = target_epsg
        self.target_crs = CRS.from_epsg(target_epsg)
        self._crs_cache: dict[int, CRS] = {target_epsg: self.target_crs}
        self._transformer_cache: dict[int, Transformer] = {}

    def get_crs(self, epsg: int) -> CRS:
        if epsg not in self._crs_cache:
            self._crs_cache[epsg] = CRS.from_epsg(epsg)
        return self._crs_cache[epsg]

    def to_target_xy(self, x: float, y: float, src_epsg: int) -> tuple[float, float]:
        src_crs = self.get_crs(src_epsg)
        src_easting, src_northing = _to_gis_xy(x, y, src_crs)
        if src_epsg == self.target_epsg:
            return (src_easting, src_northing)
        if src_epsg not in self._transformer_cache:
            self._transformer_cache[src_epsg] = Transformer.from_crs(
                src_crs, self.target_crs, always_xy=True
            )
        dst_x, dst_y = self._transformer_cache[src_epsg].transform(src_easting, src_northing)
        return (float(dst_x), float(dst_y))


def _encode_gpkg_point(easting: float, northing: float, srs_id: int) -> bytes:
    """Encode a 2D point into OGC GeoPackage Binary (GP header + WKB Point)."""
    return struct.pack(
        "<2sBBi4dBIdd",
        b"GP",
        0,
        0x03,  # envelope=1 (2D [min_x, max_x, min_y, max_y]), little-endian=1
        srs_id,
        easting,
        easting,
        northing,
        northing,
        1,  # WKB little-endian (NDR)
        1,  # wkbPoint
        easting,
        northing,
    )


def export_gpkg(
    bundle: DatasetBundle,
    output_path: Path,
    *,
    force: bool = False,
    extra_findings: Sequence[AuditFinding] = (),
    engine: QAEngine | None = None,
) -> ExportResult:
    """Export a DatasetBundle to an OGC GeoPackage (.gpkg) using pure SQLite + pyproj."""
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

    srs_ids: list[int] = [-1, 0, 4326, proj.crs_epsg]
    for bh in bundle.boreholes:
        if bh.crs_epsg is not None and bh.crs_epsg not in srs_ids:
            srs_ids.append(bh.crs_epsg)
    unique_srs_ids = list(dict.fromkeys(srs_ids))
    srs_rows = [_resolve_srs_row(srs_id) for srs_id in unique_srs_ids]

    now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

    gis_coords: list[tuple[float, float]] = []
    borehole_rows: list[
        tuple[
            bytes | None,
            str,
            float | None,
            float | None,
            float | None,
            float | None,
            int,
            str,
            str,
        ]
    ] = []
    for bh in bundle.boreholes:
        effective_epsg = bh.crs_epsg if bh.crs_epsg is not None else proj.crs_epsg
        if bh.x is not None and bh.y is not None:
            dst_easting, dst_northing = projector.to_target_xy(bh.x, bh.y, effective_epsg)
            gis_coords.append((dst_easting, dst_northing))
            geom_blob: bytes | None = _encode_gpkg_point(
                dst_easting, dst_northing, proj.crs_epsg
            )
        else:
            geom_blob = None
        borehole_rows.append(
            (
                geom_blob,
                bh.hole_id,
                bh.x,
                bh.y,
                bh.z_collar,
                bh.depth_total,
                effective_epsg,
                bh.status,
                bh.source_row_ref,
            )
        )

    if gis_coords:
        min_x: float | None = min(pt[0] for pt in gis_coords)
        max_x: float | None = max(pt[0] for pt in gis_coords)
        min_y: float | None = min(pt[1] for pt in gis_coords)
        max_y: float | None = max(pt[1] for pt in gis_coords)
    else:
        min_x = max_x = min_y = max_y = None

    lith_rows = [
        (
            proj.project_id,
            interval.hole_id,
            interval.depth_from,
            interval.depth_to,
            interval.lith_code,
            interval.lith_description,
            interval.moisture_state,
            interval.consistency,
            interval.source_row_ref,
        )
        for interval in bundle.lithology
    ]

    sample_rows = [
        (
            proj.project_id,
            sample.hole_id,
            sample.sample_id,
            sample.depth_from,
            sample.depth_to,
            sample.sample_type,
            sample.notes,
            sample.source_row_ref,
        )
        for sample in bundle.samples
    ]

    water_rows = [
        (
            proj.project_id,
            obs.hole_id,
            obs.depth_water,
            obs.observation_type,
            obs.observed_at,
            obs.notes,
            obs.source_row_ref,
        )
        for obs in bundle.water_observations
    ]

    insitu_rows = [
        (
            proj.project_id,
            test.hole_id,
            test.test_type,
            test.depth_from,
            test.depth_to,
            test.value_summary,
            test.notes,
            test.source_row_ref,
        )
        for test in bundle.insitu_tests
    ]

    finding_rows = [
        (
            report.project_id,
            report.run_id,
            report.ruleset_version,
            report.schema_version,
            report.source_sha256,
            finding.severity.value,
            finding.code,
            finding.hole_id,
            finding.table,
            finding.row_ref,
            finding.message,
            finding.suggested_fix,
            1 if finding.requires_human_approval else 0,
        )
        for finding in report.findings
    ]

    with tempfile.NamedTemporaryFile(
        dir=out_path.parent,
        prefix=".gpkg_tmp_",
        suffix=".gpkg",
        delete=False,
    ) as tmp_file:
        tmp_path = Path(tmp_file.name)

    try:
        conn = sqlite3.connect(tmp_path)
        try:
            conn.execute(f"PRAGMA application_id = {_GPKG_APPLICATION_ID};")
            conn.execute(f"PRAGMA user_version = {_GPKG_USER_VERSION};")
            conn.executescript(_GPKG_CORE_SCHEMA_SQL)

            with conn:
                conn.executemany(
                    """
                    INSERT INTO gpkg_spatial_ref_sys (
                        srs_name, srs_id, organization,
                        organization_coordsys_id, definition, description
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    srs_rows,
                )

                conn.executemany(
                    """
                    INSERT INTO gpkg_contents (
                        table_name, data_type, identifier, description,
                        last_change, min_x, min_y, max_x, max_y, srs_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            "boreholes",
                            "features",
                            "boreholes",
                            f"Boreholes for project {proj.name}",
                            now_iso,
                            min_x,
                            min_y,
                            max_x,
                            max_y,
                            proj.crs_epsg,
                        ),
                        (
                            "lithology_intervals",
                            "attributes",
                            "lithology_intervals",
                            f"Lithology intervals for project {proj.name}",
                            now_iso,
                            None,
                            None,
                            None,
                            None,
                            None,
                        ),
                        (
                            "sample_records",
                            "attributes",
                            "sample_records",
                            f"Sample records for project {proj.name}",
                            now_iso,
                            None,
                            None,
                            None,
                            None,
                            None,
                        ),
                        (
                            "water_observations",
                            "attributes",
                            "water_observations",
                            f"Water observations for project {proj.name}",
                            now_iso,
                            None,
                            None,
                            None,
                            None,
                            None,
                        ),
                        (
                            "insitu_tests",
                            "attributes",
                            "insitu_tests",
                            f"In-situ tests for project {proj.name}",
                            now_iso,
                            None,
                            None,
                            None,
                            None,
                            None,
                        ),
                        (
                            "audit_findings",
                            "attributes",
                            "audit_findings",
                            f"QA audit findings for run {report.run_id}",
                            now_iso,
                            None,
                            None,
                            None,
                            None,
                            None,
                        ),
                    ],
                )

                conn.execute(
                    """
                    INSERT INTO gpkg_geometry_columns (
                        table_name, column_name, geometry_type_name, srs_id, z, m
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    ("boreholes", "geom", "POINT", proj.crs_epsg, 0, 0),
                )

                conn.executemany(
                    """
                    INSERT INTO boreholes (
                        geom, hole_id, x, y, z_collar, depth_total,
                        crs_epsg, status, source_row_ref
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    borehole_rows,
                )

                conn.executemany(
                    """
                    INSERT INTO lithology_intervals (
                        project_id, hole_id, depth_from, depth_to, lith_code,
                        lith_description, moisture_state, consistency, source_row_ref
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    lith_rows,
                )

                conn.executemany(
                    """
                    INSERT INTO sample_records (
                        project_id, hole_id, sample_id, depth_from, depth_to,
                        sample_type, notes, source_row_ref
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    sample_rows,
                )

                conn.executemany(
                    """
                    INSERT INTO water_observations (
                        project_id, hole_id, depth_water, observation_type,
                        observed_at, notes, source_row_ref
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    water_rows,
                )

                conn.executemany(
                    """
                    INSERT INTO insitu_tests (
                        project_id, hole_id, test_type, depth_from, depth_to,
                        value_summary, notes, source_row_ref
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    insitu_rows,
                )

                conn.executemany(
                    """
                    INSERT INTO audit_findings (
                        project_id, run_id, ruleset_version, schema_version,
                        source_sha256, severity, code, hole_id, table_name,
                        row_ref, message, suggested_fix, requires_human_approval
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    finding_rows,
                )
        finally:
            conn.close()

        tmp_path.replace(out_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    return ExportResult(
        output_path=out_path,
        report=report,
        row_counts={
            "boreholes": len(borehole_rows),
            "lithology_intervals": len(lith_rows),
            "sample_records": len(sample_rows),
            "water_observations": len(water_rows),
            "insitu_tests": len(insitu_rows),
            "audit_findings": len(finding_rows),
        },
    )
