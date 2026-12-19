from __future__ import annotations

from geobridge.models import (
    Borehole,
    DatasetBundle,
    LithologyInterval,
    ProjectMeta,
    SampleRecord,
)


def build_dirty_bundle() -> DatasetBundle:
    """Generuje deterministyczny, 'brudny' zestaw danych pokrywający 12 reguł QA."""
    project = ProjectMeta(
        project_id="proj-dirty-001",
        name="Testowy obiekt kolejowy (EPSG:2180)",
        crs_epsg=2180,
        depth_unit="m",
        author="student_qa",
        source_file="dirty_boreholes.xlsx",
        source_sha256="0" * 64,
    )

    boreholes = [
        Borehole(
            hole_id="BH-01",
            x=520_120.5,
            y=638_410.2,
            z_collar=112.4,
            depth_total=10.0,
            crs_epsg=2180,
            status="COMPLETED",
            source_row_ref="BH:2",
        ),
        Borehole(
            hole_id="BH-01",  # DUPLICATE_HOLE_ID
            x=520_120.5,
            y=638_410.2,
            z_collar=112.4,
            depth_total=10.0,
            crs_epsg=2180,
            status="COMPLETED",
            source_row_ref="BH:3",
        ),
        Borehole(
            hole_id="BH-02",
            x=None,  # BH_MISSING_COORDS
            y=638_500.0,
            z_collar=None,
            depth_total=8.0,
            crs_epsg=2180,
            status="OPEN",
            source_row_ref="BH:4",
        ),
        Borehole(
            hole_id="BH-03",
            x=6_450_000.0,  # CRS_OUT_OF_BOUNDS (wygląda na zamianę osi dla EPSG:2177)
            y=5_780_000.0,
            z_collar=98.0,
            depth_total=6.0,
            crs_epsg=2177,
            status="COMPLETED",
            source_row_ref="BH:5",
        ),
    ]

    lithology = [
        LithologyInterval(
            hole_id="BH-01",
            depth_from=0.0,
            depth_to=1.5,
            lith_code="G",
            lith_description="Glina piaszczysta",
            source_row_ref="GEOL:2",
        ),
        LithologyInterval(
            hole_id="BH-01",
            depth_from=1.2,  # INTERVAL_OVERLAP z 0.0-1.5
            depth_to=4.0,
            lith_code="Ps",
            lith_description="Piasek średni",
            source_row_ref="GEOL:3",
        ),
        LithologyInterval(
            hole_id="BH-01",
            depth_from=5.0,  # INTERVAL_GAP (luka 4.0 -> 5.0)
            depth_to=12.0,  # DEPTH_EXCEEDS_EOH (12.0 > 10.0)
            lith_code="",
            lith_description="",  # EMPTY_LITH_DESCRIPTION
            source_row_ref="GEOL:4",
        ),
        LithologyInterval(
            hole_id="BH-01",
            depth_from=2.0,
            depth_to=2.0,  # DEPTH_NEGATIVE_OR_ZERO
            lith_code="I",
            lith_description="Ił",
            source_row_ref="GEOL:5",
        ),
        LithologyInterval(
            hole_id="BH-99",  # ORPHAN_CHILD_RECORD
            depth_from=0.0,
            depth_to=3.0,
            lith_code="Ż",
            lith_description="Żwir\x07",  # ENCODING_OR_CTRL_CHARS
            source_row_ref="GEOL:6",
        ),
        LithologyInterval(
            hole_id="BH-02",
            depth_from=0.0,
            depth_to=80.0,  # UNIT_MISMATCH_SUSPECT (np. cm zamiast m)
            lith_code="G",
            lith_description="Glina",
            source_row_ref="GEOL:7",
        ),
    ]

    samples = [
        SampleRecord(
            hole_id="BH-01",
            sample_id="S-01",
            depth_from=1.0,
            depth_to=1.5,
            sample_type="NNS",
            notes="OK",
            source_row_ref="SAMP:2",
        ),
        SampleRecord(
            hole_id="BH-01",
            sample_id="S-01",  # DUPLICATE_SAMPLE_ID
            depth_from=2.0,
            depth_to=2.5,
            sample_type="NNS",
            notes="Duplikat",
            source_row_ref="SAMP:3",
        ),
    ]

    return DatasetBundle(
        project=project,
        boreholes=boreholes,
        lithology=lithology,
        samples=samples,
    )
