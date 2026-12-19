from __future__ import annotations

import csv
import io
from collections.abc import Iterable, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from geobridge.exporters.gate import ExportResult, check_export_gate
from geobridge.models import AuditFinding, DatasetBundle
from geobridge.qa.engine import QAEngine

_KNOWN_STATUS_DESCRIPTIONS: dict[str, str] = {
    "COMPLETED": "Completed borehole",
    "OPEN": "Open borehole",
    "ABANDONED": "Abandoned borehole",
    "PLANNED": "Planned borehole",
    "UNKNOWN": "Unknown borehole status",
}

_KNOWN_SAMPLE_DESCRIPTIONS: dict[str, str] = {
    "NNS": "Undisturbed sample (NNS)",
    "U": "Undisturbed sample",
    "D": "Small disturbed sample",
    "B": "Bulk sample",
    "W": "Water sample",
}

_KNOWN_CRS_DESCRIPTIONS: dict[int, str] = {
    2180: "ETRF2000-PL / CS92 (PUWG 1992)",
    2176: "ETRF2000-PL / CS2000/15 (PUWG 2000 strefa 5)",
    2177: "ETRF2000-PL / CS2000/18 (PUWG 2000 strefa 6)",
    2178: "ETRF2000-PL / CS2000/21 (PUWG 2000 strefa 7)",
    2179: "ETRF2000-PL / CS2000/24 (PUWG 2000 strefa 8)",
}


def _format_float(
    value: float | None,
    *,
    min_decimals: int = 2,
    fixed_decimals: int | None = None,
) -> str:
    """Format numeric coordinates/depths cleanly without floating-point noise."""
    if value is None:
        return ""
    clean = 0.0 if value == 0.0 else value
    if fixed_decimals is not None:
        return f"{clean:.{fixed_decimals}f}"
    text = f"{clean:.6f}".rstrip("0").rstrip(".")
    if "." not in text:
        return f"{text}.{'0' * min_decimals}" if min_decimals > 0 else text
    frac_len = len(text.split(".")[1])
    if frac_len < min_decimals:
        return text + "0" * (min_decimals - frac_len)
    return text


def _build_abbr_rows(bundle: DatasetBundle) -> list[list[str]]:
    seen: set[tuple[str, str]] = set()
    rows: list[list[str]] = []
    default_epsg = bundle.project.crs_epsg

    def add_abbr(head: str, code: str, desc: str) -> None:
        key = (head, code)
        if not code or key in seen:
            return
        seen.add(key)
        rows.append([head, code, desc])

    add_abbr("LOCA_TYPE", "BH", "Borehole")

    for bh in bundle.boreholes:
        status = bh.status.strip()
        if status:
            add_abbr(
                "LOCA_STAT",
                status,
                _KNOWN_STATUS_DESCRIPTIONS.get(status, f"Status {status}"),
            )
        epsg = bh.crs_epsg if bh.crs_epsg is not None else default_epsg
        gref_code = f"EPSG:{epsg}"
        add_abbr(
            "LOCA_GREF",
            gref_code,
            _KNOWN_CRS_DESCRIPTIONS.get(epsg, f"Coordinate Reference System {gref_code}"),
        )

    for interval in bundle.lithology:
        code = interval.lith_code.strip()
        if code:
            add_abbr("GEOL_LEG", code, f"Lithology code {code}")

    for sample in bundle.samples:
        stype = sample.sample_type.strip()
        if stype:
            add_abbr(
                "SAMP_TYPE",
                stype,
                _KNOWN_SAMPLE_DESCRIPTIONS.get(stype, f"Sample type {stype}"),
            )

    return rows


def _build_type_rows() -> list[list[str]]:
    definitions = (
        ("ID", "Unique identifier"),
        ("X", "Text"),
        ("PA", "Text listed in ABBR group"),
        ("DT", "Date/time"),
        ("2DP", "Numeric value to 2 decimal places"),
        ("U", "Variable decimal place numeric value"),
    )
    return [[code, desc] for code, desc in definitions]


def _build_unit_rows(depth_unit: str) -> list[list[str]]:
    definitions: list[tuple[str, str]] = [
        ("m", "Metre"),
        ("yyyy-mm-dd", "ISO 8601 date"),
    ]
    if depth_unit == "cm":
        definitions.append(("cm", "Centimetre"))
    return [[unit, desc] for unit, desc in definitions]


class _CsvWriter(Protocol):
    def writerow(self, row: Iterable[Any], /) -> Any: ...


def _write_group(
    writer: _CsvWriter,
    group_name: str,
    headings: Sequence[str],
    units: Sequence[str],
    types: Sequence[str],
    data_rows: Sequence[Sequence[str]],
) -> None:
    writer.writerow(["GROUP", group_name])
    writer.writerow(["HEADING", *headings])
    writer.writerow(["UNIT", *units])
    writer.writerow(["TYPE", *types])
    for row in data_rows:
        writer.writerow(["DATA", *row])


def render_ags4_text(
    bundle: DatasetBundle,
    *,
    passed_gate: bool,
    ruleset_version: str,
) -> tuple[str, dict[str, int]]:
    """Serialize a DatasetBundle into AGS4 v4.1 quoted CSV text (CRLF line endings)."""
    proj = bundle.project
    depth_unit = proj.depth_unit
    depth_type = "2DP" if depth_unit == "m" else "U"
    fixed_dp = 2 if depth_unit == "m" else None
    issue_date = datetime.now(timezone.utc).date().isoformat()

    buf = io.StringIO(newline="")
    writer = csv.writer(buf, quoting=csv.QUOTE_ALL, lineterminator="\r\n")

    abbr_rows = _build_abbr_rows(bundle)
    type_rows = _build_type_rows()
    unit_rows = _build_unit_rows(depth_unit)

    proj_memo = (
        f"EPSG:{proj.crs_epsg}; depth_unit={depth_unit}; "
        f"schema_version={proj.schema_version}; source_sha256={proj.source_sha256}; "
        f"source_file={proj.source_file}; ruleset_version={ruleset_version}; "
        f"passed_gate={passed_gate}"
    )

    tran_rows = [
        [
            "1",
            issue_date,
            proj.author or "geobridge-qa",
            "QA_PASSED" if passed_gate else "QA_FORCED_EXPORT",
            f"GeoBridge export (schema {proj.schema_version})",
            "4.1",
            proj.author or "Client",
        ]
    ]
    proj_rows = [
        [
            proj.project_id,
            proj.name,
            f"EPSG:{proj.crs_epsg}",
            "",
            proj.author,
            proj.author,
            proj_memo,
        ]
    ]

    loca_rows = [
        [
            bh.hole_id,
            "BH",
            bh.status,
            _format_float(bh.y, fixed_decimals=fixed_dp),  # LOCA_NATE = Easting (bh.y)
            _format_float(bh.x, fixed_decimals=fixed_dp),  # LOCA_NATN = Northing (bh.x)
            f"EPSG:{bh.crs_epsg if bh.crs_epsg is not None else proj.crs_epsg}",
            _format_float(bh.z_collar, fixed_decimals=fixed_dp),
            bh.source_row_ref,
            _format_float(bh.depth_total, fixed_decimals=fixed_dp),
        ]
        for bh in bundle.boreholes
    ]

    geol_rows: list[list[str]] = []
    for interval in bundle.lithology:
        rem_parts = [
            f"moisture={interval.moisture_state}" if interval.moisture_state else "",
            f"consistency={interval.consistency}" if interval.consistency else "",
            f"ref={interval.source_row_ref}" if interval.source_row_ref else "",
        ]
        geol_rem = "; ".join(part for part in rem_parts if part)
        geol_rows.append(
            [
                interval.hole_id,
                _format_float(interval.depth_from, fixed_decimals=fixed_dp),
                _format_float(interval.depth_to, fixed_decimals=fixed_dp),
                interval.lith_description,
                interval.lith_code,
                interval.lith_code,
                geol_rem,
            ]
        )

    samp_rows = [
        [
            sample.hole_id,
            _format_float(sample.depth_from, fixed_decimals=fixed_dp),
            sample.sample_id,
            sample.sample_type,
            f"{sample.hole_id}:{sample.sample_id}",
            _format_float(sample.depth_to, fixed_decimals=fixed_dp),
            sample.notes,
        ]
        for sample in bundle.samples
    ]

    groups: list[tuple[str, Sequence[str], Sequence[str], Sequence[str], Sequence[Sequence[str]]]] = [
        (
            "TRAN",
            ("TRAN_ISNO", "TRAN_DATE", "TRAN_PROD", "TRAN_STAT", "TRAN_DESC", "TRAN_AGS", "TRAN_RECV"),
            ("", "yyyy-mm-dd", "", "", "", "", ""),
            ("X", "DT", "X", "X", "X", "X", "X"),
            tran_rows,
        ),
        (
            "PROJ",
            ("PROJ_ID", "PROJ_NAME", "PROJ_LOC", "PROJ_CLNT", "PROJ_CONT", "PROJ_ENG", "PROJ_MEMO"),
            ("", "", "", "", "", "", ""),
            ("ID", "X", "X", "X", "X", "X", "X"),
            proj_rows,
        ),
        (
            "ABBR",
            ("ABBR_HDNG", "ABBR_CODE", "ABBR_DESC"),
            ("", "", ""),
            ("X", "X", "X"),
            abbr_rows,
        ),
        (
            "TYPE",
            ("TYPE_TYPE", "TYPE_DESC"),
            ("", ""),
            ("X", "X"),
            type_rows,
        ),
        (
            "UNIT",
            ("UNIT_UNIT", "UNIT_DESC"),
            ("", ""),
            ("X", "X"),
            unit_rows,
        ),
        (
            "LOCA",
            (
                "LOCA_ID",
                "LOCA_TYPE",
                "LOCA_STAT",
                "LOCA_NATE",
                "LOCA_NATN",
                "LOCA_GREF",
                "LOCA_GL",
                "LOCA_REM",
                "LOCA_FDEP",
            ),
            ("", "", "", "m", "m", "", "m", "", depth_unit),
            ("ID", "PA", "PA", "2DP", "2DP", "PA", "2DP", "X", depth_type),
            loca_rows,
        ),
        (
            "GEOL",
            ("LOCA_ID", "GEOL_TOP", "GEOL_BASE", "GEOL_DESC", "GEOL_LEG", "GEOL_GEOL", "GEOL_REM"),
            ("", depth_unit, depth_unit, "", "", "", ""),
            ("ID", depth_type, depth_type, "X", "PA", "X", "X"),
            geol_rows,
        ),
        (
            "SAMP",
            ("LOCA_ID", "SAMP_TOP", "SAMP_REF", "SAMP_TYPE", "SAMP_ID", "SAMP_BASE", "SAMP_REM"),
            ("", depth_unit, "", "", "", depth_unit, ""),
            ("ID", depth_type, "X", "PA", "ID", depth_type, "X"),
            samp_rows,
        ),
    ]

    for idx, (group_name, headings, units, types, data_rows) in enumerate(groups):
        if idx > 0:
            buf.write("\r\n")
        _write_group(writer, group_name, headings, units, types, data_rows)

    row_counts = {
        "TRAN": len(tran_rows),
        "PROJ": len(proj_rows),
        "ABBR": len(abbr_rows),
        "TYPE": len(type_rows),
        "UNIT": len(unit_rows),
        "LOCA": len(loca_rows),
        "GEOL": len(geol_rows),
        "SAMP": len(samp_rows),
    }
    return buf.getvalue(), row_counts


def export_ags4(
    bundle: DatasetBundle,
    output_path: Path,
    *,
    force: bool = False,
    extra_findings: Sequence[AuditFinding] = (),
    engine: QAEngine | None = None,
) -> ExportResult:
    """Export a DatasetBundle to AGS4 (v4.1) format after passing the QA export gate."""
    report = check_export_gate(
        bundle,
        extra_findings=extra_findings,
        force=force,
        engine=engine,
    )
    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    content, row_counts = render_ags4_text(
        bundle,
        passed_gate=report.passed_gate,
        ruleset_version=report.ruleset_version,
    )
    with out_path.open("w", encoding="utf-8", newline="") as handle:
        handle.write(content)

    return ExportResult(
        output_path=out_path,
        report=report,
        row_counts=row_counts,
    )


def validate_ags4_text(content: str) -> list[str]:
    """Validate structural AGS4 rules on serialized AGS4 CSV text."""
    errors: list[str] = []
    if not content.strip():
        return ["Plik AGS4 jest pusty."]

    reader = csv.reader(io.StringIO(content, newline=""))
    current_group: str | None = None
    expected_stage: str | None = None
    heading_len: int | None = None
    seen_groups: set[str] = set()
    group_data_counts: dict[str, int] = {}

    try:
        for row_num, row in enumerate(reader, start=1):
            if not row or (len(row) == 1 and row[0] == ""):
                if current_group is not None and expected_stage in {"HEADING", "UNIT", "TYPE"}:
                    errors.append(
                        f"Wiersz {row_num}: grupa {current_group} przerwana pustą linią przed {expected_stage}."
                    )
                current_group = None
                expected_stage = None
                heading_len = None
                continue

            descriptor = row[0]
            if descriptor == "GROUP":
                if current_group is not None and expected_stage in {"HEADING", "UNIT", "TYPE"}:
                    errors.append(
                        f"Wiersz {row_num}: grupa {current_group} niekompletna (brak {expected_stage}) przed nową grupą."
                    )
                if len(row) != 2 or not row[1].strip():
                    errors.append(
                        f"Wiersz {row_num}: wiersz GROUP musi mieć dokładnie 2 kolumny z nazwą grupy."
                    )
                    current_group = None
                    expected_stage = None
                    heading_len = None
                    continue
                group_name = row[1].strip()
                if group_name in seen_groups:
                    errors.append(f"Wiersz {row_num}: zduplikowana grupa {group_name}.")
                seen_groups.add(group_name)
                group_data_counts.setdefault(group_name, 0)
                current_group = group_name
                expected_stage = "HEADING"
                heading_len = None
            elif descriptor == "HEADING":
                if current_group is None or expected_stage != "HEADING":
                    errors.append(
                        f"Wiersz {row_num}: nieoczekiwany wiersz HEADING (oczekiwano {expected_stage or 'GROUP'})."
                    )
                    continue
                if len(row) < 2:
                    errors.append(f"Wiersz {row_num}: grupa {current_group} ma pusty wiersz HEADING.")
                    continue
                heading_len = len(row) - 1
                expected_stage = "UNIT"
            elif descriptor == "UNIT":
                if current_group is None or expected_stage != "UNIT" or heading_len is None:
                    errors.append(
                        f"Wiersz {row_num}: nieoczekiwany wiersz UNIT w grupie {current_group or '-'}."
                    )
                    continue
                if len(row) - 1 != heading_len:
                    errors.append(
                        f"Wiersz {row_num}: liczba kolumn UNIT ({len(row) - 1}) != HEADING ({heading_len}) w grupie {current_group}."
                    )
                expected_stage = "TYPE"
            elif descriptor == "TYPE":
                if current_group is None or expected_stage != "TYPE" or heading_len is None:
                    errors.append(
                        f"Wiersz {row_num}: nieoczekiwany wiersz TYPE w grupie {current_group or '-'}."
                    )
                    continue
                if len(row) - 1 != heading_len:
                    errors.append(
                        f"Wiersz {row_num}: liczba kolumn TYPE ({len(row) - 1}) != HEADING ({heading_len}) w grupie {current_group}."
                    )
                expected_stage = "DATA"
            elif descriptor == "DATA":
                if current_group is None or expected_stage != "DATA" or heading_len is None:
                    errors.append(
                        f"Wiersz {row_num}: wiersz DATA przed kompletnym nagłówkiem grupy {current_group or '-'}."
                    )
                    continue
                if len(row) - 1 != heading_len:
                    errors.append(
                        f"Wiersz {row_num}: liczba kolumn DATA ({len(row) - 1}) != HEADING ({heading_len}) w grupie {current_group}."
                    )
                group_data_counts[current_group] = group_data_counts.get(current_group, 0) + 1
            else:
                errors.append(
                    f"Wiersz {row_num}: nieznany deskryptor AGS4 '{descriptor}'."
                )
    except csv.Error as exc:
        errors.append(f"Błąd składni CSV w pliku AGS4: {exc}")

    if current_group is not None and expected_stage in {"HEADING", "UNIT", "TYPE"}:
        errors.append(
            f"Koniec pliku: grupa {current_group} niekompletna (brak {expected_stage})."
        )

    for required_group in ("PROJ", "LOCA"):
        if required_group not in seen_groups:
            errors.append(f"Brak wymaganej grupy {required_group}.")
        elif group_data_counts.get(required_group, 0) == 0:
            errors.append(f"Wymagana grupa {required_group} nie zawiera wierszy DATA.")

    return errors
