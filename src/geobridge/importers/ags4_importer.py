from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal
from uuid import uuid4

from pydantic import ValidationError

from geobridge.importers.tabular import (
    TableLiteral,
    _make_type_finding,
    _parse_epsg,
    _parse_float,
    compute_sha256,
)
from geobridge.models import (
    AuditFinding,
    Borehole,
    DatasetBundle,
    ImportResult,
    LithologyInterval,
    ProjectMeta,
    SampleRecord,
    Severity,
)

_EPSG_PATTERN = re.compile(r"EPSG\s*:\s*(\d+)", re.IGNORECASE)
_DEPTH_UNIT_PATTERN = re.compile(r"\bdepth_unit\s*=\s*(m|cm)\b", re.IGNORECASE)
_MOISTURE_PATTERN = re.compile(r"(?:^|;\s*)moisture=([^;]+)")
_CONSISTENCY_PATTERN = re.compile(r"(?:^|;\s*)consistency=([^;]+)")


@dataclass
class _AGS4Group:
    name: str
    headings: list[str] = field(default_factory=list)
    units: list[str] = field(default_factory=list)
    types: list[str] = field(default_factory=list)
    heading_line_no: int = 0
    rows: list[tuple[int, dict[str, str]]] = field(default_factory=list)


def _make_read_finding(row_ref: str, message: str, suggested_fix: str) -> AuditFinding:
    return AuditFinding(
        severity=Severity.ERROR,
        code="IMPORT_READ_ERROR",
        table="project_meta",
        row_ref=row_ref,
        message=message,
        suggested_fix=suggested_fix,
    )


def _decode_ags4_bytes(raw_bytes: bytes, path: Path) -> tuple[str | None, list[AuditFinding]]:
    try:
        return raw_bytes.decode("utf-8-sig", errors="strict"), []
    except UnicodeDecodeError:
        pass

    try:
        decoded = raw_bytes.decode("cp1250", errors="strict")
    except UnicodeDecodeError as exc:
        return None, [
            _make_read_finding(
                row_ref=path.name,
                message=f"Nie można odczytać pliku AGS4 '{path.name}' (UTF-8/CP1250): {exc}.",
                suggested_fix="Zapisz plik AGS4 w kodowaniu UTF-8.",
            )
        ]

    return decoded, [
        AuditFinding(
            severity=Severity.WARN,
            code="IMPORT_ENCODING_FALLBACK",
            table="project_meta",
            row_ref=path.name,
            message=f"Plik AGS4 '{path.name}' nie jest zakodowany w UTF-8 — użyto fallbacku CP1250.",
            suggested_fix="Zapisz plik AGS4 w kodowaniu UTF-8.",
        )
    ]


def _parse_ags4_groups(
    text: str,
    source_name: str,
) -> tuple[dict[str, _AGS4Group], list[AuditFinding]]:
    findings: list[AuditFinding] = []
    groups: dict[str, _AGS4Group] = {}

    if not text.strip():
        findings.append(
            _make_read_finding(
                row_ref=source_name,
                message=f"Plik AGS4 '{source_name}' jest pusty.",
                suggested_fix="Dostarcz niepusty plik AGS4 zawierający co najmniej grupy PROJ i LOCA.",
            )
        )
        return groups, findings

    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    current: _AGS4Group | None = None
    expected_stage: Literal["NONE", "HEADING", "UNIT", "TYPE", "DATA"] = "NONE"
    ignore_current_group = False
    line_no = 0

    def _finish_current_group(at_line: int) -> None:
        nonlocal current, expected_stage, ignore_current_group
        if current is not None:
            if expected_stage in {"HEADING", "UNIT", "TYPE"}:
                findings.append(
                    _make_read_finding(
                        row_ref=f"AGS4:{current.name}:{at_line}",
                        message=(
                            f"Grupa AGS4 '{current.name}' jest niekompletna "
                            f"(brak wiersza {expected_stage})."
                        ),
                        suggested_fix="Uzupełnij kolejność wierszy GROUP, HEADING, UNIT, TYPE, DATA.",
                    )
                )
            elif not ignore_current_group:
                groups[current.name] = current
        current = None
        expected_stage = "NONE"
        ignore_current_group = False

    try:
        for line_no, row in enumerate(reader, start=1):
            if not row or (len(row) == 1 and not row[0].strip()):
                _finish_current_group(line_no)
                continue

            descriptor = row[0].strip()
            group_label = current.name if current is not None else "FILE"
            row_ref = f"AGS4:{group_label}:{line_no}"

            if descriptor == "GROUP":
                _finish_current_group(line_no)
                if len(row) != 2 or not row[1].strip():
                    findings.append(
                        _make_read_finding(
                            row_ref=f"AGS4:GROUP:{line_no}",
                            message="Wiersz GROUP musi mieć dokładnie 2 kolumny z niepustą nazwą grupy.",
                            suggested_fix="Popraw wiersz GROUP na format: \"GROUP\",\"NAZWA\".",
                        )
                    )
                    continue
                group_name = row[1].strip()
                if group_name in groups:
                    findings.append(
                        _make_read_finding(
                            row_ref=f"AGS4:{group_name}:{line_no}",
                            message=f"Zduplikowana grupa AGS4 '{group_name}'.",
                            suggested_fix="Połącz lub usuń zduplikowane definicje grupy w pliku AGS4.",
                        )
                    )
                    ignore_current_group = True
                current = _AGS4Group(name=group_name)
                expected_stage = "HEADING"

            elif descriptor == "HEADING":
                if current is None or expected_stage != "HEADING":
                    findings.append(
                        _make_read_finding(
                            row_ref=row_ref,
                            message=(
                                f"Nieoczekiwany wiersz HEADING w linii {line_no} "
                                f"(oczekiwano {expected_stage if current else 'GROUP'})."
                            ),
                            suggested_fix="Sprawdź kolejność deskryptorów AGS4 (GROUP -> HEADING -> UNIT -> TYPE).",
                        )
                    )
                    continue
                if len(row) < 2:
                    findings.append(
                        _make_read_finding(
                            row_ref=row_ref,
                            message=f"Grupa '{current.name}' zawiera pusty wiersz HEADING.",
                            suggested_fix="Dodaj nazwy kolumn w wierszu HEADING.",
                        )
                    )
                    ignore_current_group = True
                    expected_stage = "UNIT"
                    continue
                current.headings = [h.strip() for h in row[1:]]
                current.heading_line_no = line_no
                expected_stage = "UNIT"

            elif descriptor == "UNIT":
                if current is None or expected_stage != "UNIT":
                    findings.append(
                        _make_read_finding(
                            row_ref=row_ref,
                            message=f"Nieoczekiwany wiersz UNIT w grupie '{group_label}'.",
                            suggested_fix="Wiersz UNIT powinien występować bezpośrednio po HEADING.",
                        )
                    )
                    continue
                if not ignore_current_group and len(row) - 1 != len(current.headings):
                    findings.append(
                        _make_read_finding(
                            row_ref=row_ref,
                            message=(
                                f"Liczba kolumn UNIT ({len(row) - 1}) != HEADING ({len(current.headings)}) "
                                f"w grupie '{current.name}'."
                            ),
                            suggested_fix="Dopasuj liczbę kolumn w wierszu UNIT do HEADING.",
                        )
                    )
                current.units = [u.strip() for u in row[1:]]
                expected_stage = "TYPE"

            elif descriptor == "TYPE":
                if current is None or expected_stage != "TYPE":
                    findings.append(
                        _make_read_finding(
                            row_ref=row_ref,
                            message=f"Nieoczekiwany wiersz TYPE w grupie '{group_label}'.",
                            suggested_fix="Wiersz TYPE powinien występować bezpośrednio po UNIT.",
                        )
                    )
                    continue
                if not ignore_current_group and len(row) - 1 != len(current.headings):
                    findings.append(
                        _make_read_finding(
                            row_ref=row_ref,
                            message=(
                                f"Liczba kolumn TYPE ({len(row) - 1}) != HEADING ({len(current.headings)}) "
                                f"w grupie '{current.name}'."
                            ),
                            suggested_fix="Dopasuj liczbę kolumn w wierszu TYPE do HEADING.",
                        )
                    )
                current.types = [t.strip() for t in row[1:]]
                expected_stage = "DATA"

            elif descriptor == "DATA":
                if current is None or expected_stage != "DATA":
                    findings.append(
                        _make_read_finding(
                            row_ref=row_ref,
                            message=f"Wiersz DATA przed kompletnym nagłówkiem grupy '{group_label}'.",
                            suggested_fix="Poprzedź wiersze DATA kompletem GROUP, HEADING, UNIT, TYPE.",
                        )
                    )
                    continue
                values = row[1:]
                if len(values) != len(current.headings):
                    findings.append(
                        _make_read_finding(
                            row_ref=row_ref,
                            message=(
                                f"Liczba kolumn DATA ({len(values)}) != HEADING ({len(current.headings)}) "
                                f"w grupie '{current.name}'."
                            ),
                            suggested_fix="Upewnij się, że wiersz DATA ma dokładnie tyle samo pól co HEADING.",
                        )
                    )
                    continue
                if not ignore_current_group:
                    row_map: dict[str, str] = {}
                    for heading, val in zip(current.headings, values, strict=True):
                        if heading and heading not in row_map:
                            row_map[heading] = val.strip()
                    current.rows.append((line_no, row_map))

            else:
                findings.append(
                    _make_read_finding(
                        row_ref=row_ref,
                        message=f"Nieznany deskryptor AGS4 '{descriptor}' w linii {line_no}.",
                        suggested_fix="Dozwolone deskryptory w pierwszej kolumnie to: GROUP, HEADING, UNIT, TYPE, DATA.",
                    )
                )

    except csv.Error as exc:
        group_label = current.name if current is not None else "FILE"
        findings.append(
            _make_read_finding(
                row_ref=f"AGS4:{group_label}:{line_no + 1}",
                message=f"Błąd składni CSV w pliku AGS4 '{source_name}': {exc}.",
                suggested_fix="Napraw cudzysłowy lub separatory CSV w pliku AGS4.",
            )
        )
        return groups, findings

    _finish_current_group(line_no)
    return groups, findings


def _extract_epsg_hint(proj_loc: str, proj_memo: str) -> int | None:
    if proj_loc:
        if proj_loc.isdigit():
            try:
                return _parse_epsg(int(proj_loc))
            except ValueError:
                pass
        match = _EPSG_PATTERN.search(proj_loc)
        if match:
            try:
                return _parse_epsg(int(match.group(1)))
            except ValueError:
                pass
    if proj_memo:
        match = _EPSG_PATTERN.search(proj_memo)
        if match:
            try:
                return _parse_epsg(int(match.group(1)))
            except ValueError:
                pass
    return None


def _parse_ags4_optional_float(
    raw: str,
    *,
    field_name: str,
    table: TableLiteral,
    row_ref: str,
    hole_id: str,
    findings: list[AuditFinding],
) -> float | None:
    if not raw:
        return None
    try:
        return _parse_float(raw)
    except ValueError as exc:
        findings.append(
            _make_type_finding(
                table=table,
                row_ref=row_ref,
                hole_id=hole_id,
                message=f"Otwór {hole_id}: nieprawidłowa liczba w polu '{field_name}' ({raw!r}): {exc}.",
                suggested_fix=f"Popraw wartość w kolumnie '{field_name}' na skończoną liczbę.",
            )
        )
        return None


def _parse_ags4_required_float(
    raw: str,
    *,
    field_name: str,
    table: TableLiteral,
    row_ref: str,
    hole_id: str,
    findings: list[AuditFinding],
) -> float | None:
    if not raw:
        findings.append(
            _make_type_finding(
                table=table,
                row_ref=row_ref,
                hole_id=hole_id,
                message=f"Otwór {hole_id}: brak wymaganej wartości liczbowej w polu '{field_name}'.",
                suggested_fix=f"Uzupełnij wartość liczbową w kolumnie '{field_name}'.",
            )
        )
        return None
    return _parse_ags4_optional_float(
        raw,
        field_name=field_name,
        table=table,
        row_ref=row_ref,
        hole_id=hole_id,
        findings=findings,
    )


def _parse_loca_gref(
    raw_gref: str,
    *,
    row_ref: str,
    hole_id: str,
    findings: list[AuditFinding],
) -> int | None:
    if not raw_gref:
        return None
    match = _EPSG_PATTERN.fullmatch(raw_gref)
    if match:
        candidate = match.group(1)
    elif raw_gref.upper().startswith("EPSG:"):
        findings.append(
            _make_type_finding(
                table="boreholes",
                row_ref=row_ref,
                hole_id=hole_id,
                message=f"Otwór {hole_id}: nieprawidłowy kod EPSG w LOCA_GREF ({raw_gref!r}).",
                suggested_fix="Podaj poprawny kod układu w formacie 'EPSG:XXXX' (np. EPSG:2180).",
            )
        )
        return None
    elif raw_gref.isdigit():
        candidate = raw_gref
    else:
        return None

    try:
        return _parse_epsg(int(candidate))
    except ValueError as exc:
        findings.append(
            _make_type_finding(
                table="boreholes",
                row_ref=row_ref,
                hole_id=hole_id,
                message=f"Otwór {hole_id}: nieprawidłowy kod EPSG w LOCA_GREF ({raw_gref!r}): {exc}.",
                suggested_fix="Podaj kod EPSG z zakresu 1024..99999.",
            )
        )
        return None


def _parse_loca_group(
    groups: dict[str, _AGS4Group],
    source_name: str,
    findings: list[AuditFinding],
) -> list[Borehole]:
    loca = groups.get("LOCA")
    if loca is None:
        findings.append(
            AuditFinding(
                severity=Severity.ERROR,
                code="IMPORT_MISSING_GROUP",
                table="boreholes",
                row_ref=source_name,
                message=f"Plik AGS4 '{source_name}': brak wymaganej grupy 'LOCA'.",
                suggested_fix="Dodaj grupę LOCA zawierającą definicje otworów (LOCA_ID).",
            )
        )
        return []

    if "LOCA_ID" not in loca.headings:
        findings.append(
            AuditFinding(
                severity=Severity.ERROR,
                code="IMPORT_MISSING_COLUMN",
                table="boreholes",
                row_ref=f"AGS4:LOCA:{loca.heading_line_no}",
                message="Grupa AGS4 'LOCA': brak wymaganej kolumny 'LOCA_ID'.",
                suggested_fix="Dodaj kolumnę 'LOCA_ID' w nagłówku grupy LOCA.",
            )
        )
        return []

    boreholes: list[Borehole] = []
    for line_no, row in loca.rows:
        row_ref = f"AGS4:LOCA:{line_no}"
        hole_id = row.get("LOCA_ID", "").strip()
        if not hole_id:
            findings.append(
                _make_type_finding(
                    table="boreholes",
                    row_ref=row_ref,
                    hole_id="",
                    message="Brak wymaganego identyfikatora otworu w polu 'LOCA_ID'.",
                    suggested_fix="Uzupełnij identyfikator otworu w kolumnie 'LOCA_ID'.",
                )
            )
            continue

        x = _parse_ags4_optional_float(
            row.get("LOCA_NATN", ""),
            field_name="LOCA_NATN",
            table="boreholes",
            row_ref=row_ref,
            hole_id=hole_id,
            findings=findings,
        )
        y = _parse_ags4_optional_float(
            row.get("LOCA_NATE", ""),
            field_name="LOCA_NATE",
            table="boreholes",
            row_ref=row_ref,
            hole_id=hole_id,
            findings=findings,
        )
        z_collar = _parse_ags4_optional_float(
            row.get("LOCA_GL", ""),
            field_name="LOCA_GL",
            table="boreholes",
            row_ref=row_ref,
            hole_id=hole_id,
            findings=findings,
        )
        depth_total = _parse_ags4_optional_float(
            row.get("LOCA_FDEP", ""),
            field_name="LOCA_FDEP",
            table="boreholes",
            row_ref=row_ref,
            hole_id=hole_id,
            findings=findings,
        )
        bh_epsg = _parse_loca_gref(
            row.get("LOCA_GREF", "").strip(),
            row_ref=row_ref,
            hole_id=hole_id,
            findings=findings,
        )
        status = row.get("LOCA_STAT", "").strip() or "UNKNOWN"

        try:
            boreholes.append(
                Borehole(
                    hole_id=hole_id,
                    x=x,
                    y=y,
                    z_collar=z_collar,
                    depth_total=depth_total,
                    crs_epsg=bh_epsg,
                    status=status,
                    source_row_ref=row_ref,
                )
            )
        except ValidationError as exc:
            findings.append(
                _make_type_finding(
                    table="boreholes",
                    row_ref=row_ref,
                    hole_id=hole_id,
                    message=f"Otwór {hole_id}: błąd walidacji rekordu Borehole: {exc}.",
                    suggested_fix="Zweryfikuj poprawność wartości w wierszu LOCA.",
                )
            )

    return boreholes


def _parse_geol_group(
    groups: dict[str, _AGS4Group],
    findings: list[AuditFinding],
) -> list[LithologyInterval]:
    geol = groups.get("GEOL")
    if geol is None:
        return []

    missing_cols = [c for c in ("LOCA_ID", "GEOL_TOP", "GEOL_BASE") if c not in geol.headings]
    if missing_cols:
        for col in missing_cols:
            findings.append(
                AuditFinding(
                    severity=Severity.ERROR,
                    code="IMPORT_MISSING_COLUMN",
                    table="lithology_intervals",
                    row_ref=f"AGS4:GEOL:{geol.heading_line_no}",
                    message=f"Grupa AGS4 'GEOL': brak wymaganej kolumny '{col}'.",
                    suggested_fix=f"Dodaj kolumnę '{col}' w nagłówku grupy GEOL.",
                )
            )
        return []

    intervals: list[LithologyInterval] = []
    for line_no, row in geol.rows:
        row_ref = f"AGS4:GEOL:{line_no}"
        hole_id = row.get("LOCA_ID", "").strip()
        if not hole_id:
            findings.append(
                _make_type_finding(
                    table="lithology_intervals",
                    row_ref=row_ref,
                    hole_id="",
                    message="Brak wymaganego identyfikatora otworu w polu 'LOCA_ID' grupy GEOL.",
                    suggested_fix="Uzupełnij identyfikator otworu w kolumnie 'LOCA_ID'.",
                )
            )
            continue

        depth_from = _parse_ags4_required_float(
            row.get("GEOL_TOP", ""),
            field_name="GEOL_TOP",
            table="lithology_intervals",
            row_ref=row_ref,
            hole_id=hole_id,
            findings=findings,
        )
        depth_to = _parse_ags4_required_float(
            row.get("GEOL_BASE", ""),
            field_name="GEOL_BASE",
            table="lithology_intervals",
            row_ref=row_ref,
            hole_id=hole_id,
            findings=findings,
        )
        if depth_from is None or depth_to is None:
            continue

        lith_code = row.get("GEOL_LEG", "").strip() or row.get("GEOL_GEOL", "").strip()
        lith_desc = row.get("GEOL_DESC", "").strip()
        geol_rem = row.get("GEOL_REM", "").strip()
        moisture_match = _MOISTURE_PATTERN.search(geol_rem)
        consistency_match = _CONSISTENCY_PATTERN.search(geol_rem)

        try:
            intervals.append(
                LithologyInterval(
                    hole_id=hole_id,
                    depth_from=depth_from,
                    depth_to=depth_to,
                    lith_code=lith_code,
                    lith_description=lith_desc,
                    moisture_state=moisture_match.group(1).strip() if moisture_match else "",
                    consistency=consistency_match.group(1).strip() if consistency_match else "",
                    source_row_ref=row_ref,
                )
            )
        except ValidationError as exc:
            findings.append(
                _make_type_finding(
                    table="lithology_intervals",
                    row_ref=row_ref,
                    hole_id=hole_id,
                    message=f"Otwór {hole_id}: błąd walidacji warstwy GEOL: {exc}.",
                    suggested_fix="Zweryfikuj poprawność danych w wierszu GEOL.",
                )
            )

    return intervals


def _parse_samp_group(
    groups: dict[str, _AGS4Group],
    findings: list[AuditFinding],
) -> list[SampleRecord]:
    samp = groups.get("SAMP")
    if samp is None:
        return []

    missing_cols = [c for c in ("LOCA_ID", "SAMP_TOP") if c not in samp.headings]
    if "SAMP_REF" not in samp.headings and "SAMP_ID" not in samp.headings:
        missing_cols.append("SAMP_REF")
    if missing_cols:
        for col in missing_cols:
            findings.append(
                AuditFinding(
                    severity=Severity.ERROR,
                    code="IMPORT_MISSING_COLUMN",
                    table="sample_records",
                    row_ref=f"AGS4:SAMP:{samp.heading_line_no}",
                    message=f"Grupa AGS4 'SAMP': brak wymaganej kolumny '{col}'.",
                    suggested_fix=f"Dodaj kolumnę '{col}' w nagłówku grupy SAMP.",
                )
            )
        return []

    samples: list[SampleRecord] = []
    for line_no, row in samp.rows:
        row_ref = f"AGS4:SAMP:{line_no}"
        hole_id = row.get("LOCA_ID", "").strip()
        if not hole_id:
            findings.append(
                _make_type_finding(
                    table="sample_records",
                    row_ref=row_ref,
                    hole_id="",
                    message="Brak wymaganego identyfikatora otworu w polu 'LOCA_ID' grupy SAMP.",
                    suggested_fix="Uzupełnij identyfikator otworu w kolumnie 'LOCA_ID'.",
                )
            )
            continue

        sample_id = row.get("SAMP_REF", "").strip() or row.get("SAMP_ID", "").strip()
        if not sample_id:
            findings.append(
                _make_type_finding(
                    table="sample_records",
                    row_ref=row_ref,
                    hole_id=hole_id,
                    message=f"Otwór {hole_id}: brak identyfikatora próbki w polach 'SAMP_REF'/'SAMP_ID'.",
                    suggested_fix="Uzupełnij pole 'SAMP_REF' lub 'SAMP_ID'.",
                )
            )
            continue

        depth_from = _parse_ags4_required_float(
            row.get("SAMP_TOP", ""),
            field_name="SAMP_TOP",
            table="sample_records",
            row_ref=row_ref,
            hole_id=hole_id,
            findings=findings,
        )
        raw_base = row.get("SAMP_BASE", "").strip()
        if not raw_base:
            depth_to = depth_from
        else:
            depth_to = _parse_ags4_optional_float(
                raw_base,
                field_name="SAMP_BASE",
                table="sample_records",
                row_ref=row_ref,
                hole_id=hole_id,
                findings=findings,
            )

        if depth_from is None or depth_to is None:
            continue

        try:
            samples.append(
                SampleRecord(
                    hole_id=hole_id,
                    sample_id=sample_id,
                    depth_from=depth_from,
                    depth_to=depth_to,
                    sample_type=row.get("SAMP_TYPE", "").strip(),
                    notes=row.get("SAMP_REM", "").strip(),
                    source_row_ref=row_ref,
                )
            )
        except ValidationError as exc:
            findings.append(
                _make_type_finding(
                    table="sample_records",
                    row_ref=row_ref,
                    hole_id=hole_id,
                    message=f"Otwór {hole_id}: błąd walidacji próbki SAMP: {exc}.",
                    suggested_fix="Zweryfikuj poprawność danych w wierszu SAMP.",
                )
            )

    return samples


def import_ags4(
    path: Path,
    *,
    project_name: str | None = None,
    project_id: str | None = None,
    crs_epsg: int = 2180,
    depth_unit: Literal["m", "cm"] = "m",
    author: str = "unknown",
) -> ImportResult:
    """Importuje dane otworowe z pliku AGS4 (czysty parser CSV Pythona bez zależności opcjonalnych)."""
    source_sha256 = compute_sha256(path)
    raw_bytes = path.read_bytes()
    decoded_text, diagnostics = _decode_ags4_bytes(raw_bytes, path)

    if decoded_text is None:
        fallback_name = (project_name or "").strip() or path.stem or "imported_project"
        project = ProjectMeta(
            project_id=project_id if project_id is not None else str(uuid4()),
            name=fallback_name,
            crs_epsg=crs_epsg,
            depth_unit=depth_unit,
            author=author,
            source_file=path.name,
            source_sha256=source_sha256,
        )
        return ImportResult(bundle=DatasetBundle(project=project), diagnostics=diagnostics)

    groups, parse_findings = _parse_ags4_groups(decoded_text, path.name)
    diagnostics.extend(parse_findings)

    proj_row = groups["PROJ"].rows[0][1] if ("PROJ" in groups and groups["PROJ"].rows) else {}
    proj_id_raw = proj_row.get("PROJ_ID", "").strip()
    proj_name_raw = proj_row.get("PROJ_NAME", "").strip()
    proj_eng_raw = proj_row.get("PROJ_ENG", "").strip()
    proj_loc_raw = proj_row.get("PROJ_LOC", "").strip()
    proj_memo_raw = proj_row.get("PROJ_MEMO", "").strip()

    resolved_project_id = (
        project_id if project_id is not None else (proj_id_raw or str(uuid4()))
    )
    resolved_name = (project_name or "").strip() or proj_name_raw or path.stem or "imported_project"
    resolved_author = author if (author != "unknown" and author.strip()) else (proj_eng_raw or author)

    resolved_epsg = crs_epsg
    if crs_epsg == 2180:
        epsg_hint = _extract_epsg_hint(proj_loc_raw, proj_memo_raw)
        if epsg_hint is not None:
            resolved_epsg = epsg_hint

    resolved_depth_unit: Literal["m", "cm"] = depth_unit
    if depth_unit == "m" and proj_memo_raw:
        unit_match = _DEPTH_UNIT_PATTERN.search(proj_memo_raw)
        if unit_match and unit_match.group(1).lower() == "cm":
            resolved_depth_unit = "cm"

    boreholes = _parse_loca_group(groups, path.name, diagnostics)
    lithology = _parse_geol_group(groups, diagnostics)
    samples = _parse_samp_group(groups, diagnostics)

    project = ProjectMeta(
        project_id=resolved_project_id,
        name=resolved_name,
        crs_epsg=resolved_epsg,
        depth_unit=resolved_depth_unit,
        author=resolved_author,
        source_file=path.name,
        source_sha256=source_sha256,
    )
    bundle = DatasetBundle(
        project=project,
        boreholes=boreholes,
        lithology=lithology,
        samples=samples,
    )
    return ImportResult(bundle=bundle, diagnostics=diagnostics)
