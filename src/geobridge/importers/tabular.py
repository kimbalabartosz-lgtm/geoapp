from __future__ import annotations

import csv
import hashlib
import io
import math
import re
import zipfile
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Literal, Protocol, TypeVar
from uuid import uuid4

import openpyxl
from openpyxl.styles import Font
from openpyxl.utils.exceptions import InvalidFileException
from pydantic import ValidationError

from geobridge.models import (
    AuditFinding,
    Borehole,
    DatasetBundle,
    ImportResult,
    InSituTest,
    LithologyInterval,
    ProjectMeta,
    SampleRecord,
    Severity,
    WaterObservation,
)

_CHUNK_SIZE = 65536
_MAX_HEADER_SCAN_ROWS = 10
_TModel = TypeVar("_TModel")

TableKey = Literal["boreholes", "lithology", "samples", "water", "insitu"]
TableLiteral = Literal[
    "boreholes",
    "lithology_intervals",
    "sample_records",
    "water_observations",
    "insitu_tests",
]

_POLISH_TRANSLATION = str.maketrans("ąćęłńóśźż", "acelnoszz")
_UNIT_SUFFIX_RE = re.compile(
    r"\s*[\[\(]\s*(?:m|cm|mm|m\s*n\.?\s*p\.?\s*m\.?)\s*[\]\)]\s*$",
    re.IGNORECASE,
)
_SEP_RE = re.compile(r"[\s\-_]+")

_SHEET_ALIASES: dict[TableKey, tuple[str, ...]] = {
    "boreholes": ("boreholes", "borehole", "otwory", "otwor", "lokalizacje", "lokalizacja", "bh", "loca"),
    "lithology": ("lithology", "lithology_intervals", "litologia", "warstwy", "warstwa", "geologia", "geol"),
    "samples": ("samples", "sample_records", "sample", "probki", "probka", "samp"),
    "water": ("water", "water_observations", "water_observation", "woda", "zwierciadlo", "hydro"),
    "insitu": ("insitu", "insitu_tests", "insitu_test", "in_situ", "sondowania", "sondowanie", "cpt", "spt"),
}

_SHEET_LOOKUP: dict[str, TableKey] = {
    alias: table_key for table_key, aliases in _SHEET_ALIASES.items() for alias in aliases
}

_CSV_PRIORITY: dict[TableKey, tuple[str, ...]] = {
    "boreholes": ("boreholes", "otwory", "lokalizacje"),
    "lithology": ("lithology", "litologia", "warstwy", "geologia"),
    "samples": ("samples", "probki"),
    "water": ("water_observations", "water", "woda", "zwierciadlo", "hydro"),
    "insitu": ("insitu_tests", "insitu", "sondowania", "cpt", "spt"),
}

_BOREHOLE_HEADERS: tuple[str, ...] = (
    "hole_id",
    "x",
    "y",
    "z_collar",
    "depth_total",
    "crs_epsg",
    "status",
)
_LITHOLOGY_HEADERS: tuple[str, ...] = (
    "hole_id",
    "depth_from",
    "depth_to",
    "lith_code",
    "lith_description",
    "moisture_state",
    "consistency",
)
_SAMPLE_HEADERS: tuple[str, ...] = (
    "hole_id",
    "sample_id",
    "depth_from",
    "depth_to",
    "sample_type",
    "notes",
)
_WATER_HEADERS: tuple[str, ...] = (
    "hole_id",
    "depth_water",
    "observation_type",
    "observed_at",
    "notes",
)
_INSITU_HEADERS: tuple[str, ...] = (
    "hole_id",
    "test_type",
    "depth_from",
    "depth_to",
    "value_summary",
    "notes",
)

_COLUMN_ALIASES: dict[TableKey, dict[str, str]] = {
    "boreholes": {
        "hole_id": "hole_id",
        "id_otworu": "hole_id",
        "otwor": "hole_id",
        "otwor_id": "hole_id",
        "loca_id": "hole_id",
        "nr_otworu": "hole_id",
        "nazwa_otworu": "hole_id",
        "id": "hole_id",
        "x": "x",
        "northing": "x",
        "wsp_x": "x",
        "x_puwg": "x",
        "y": "y",
        "easting": "y",
        "wsp_y": "y",
        "y_puwg": "y",
        "z_collar": "z_collar",
        "rzedna": "z_collar",
        "z": "z_collar",
        "rzedna_terenu": "z_collar",
        "wysokosc": "z_collar",
        "collar_z": "z_collar",
        "elevation": "z_collar",
        "z_terenu": "z_collar",
        "depth_total": "depth_total",
        "glebokosc_koncowa": "depth_total",
        "eoh": "depth_total",
        "glebokosc": "depth_total",
        "glebokosc_calkowita": "depth_total",
        "max_depth": "depth_total",
        "total_depth": "depth_total",
        "crs_epsg": "crs_epsg",
        "epsg": "crs_epsg",
        "crs": "crs_epsg",
        "uklad": "crs_epsg",
        "uklad_wspolrzednych": "crs_epsg",
        "srid": "crs_epsg",
        "status": "status",
        "stan_otworu": "status",
    },
    "lithology": {
        "hole_id": "hole_id",
        "id_otworu": "hole_id",
        "otwor": "hole_id",
        "otwor_id": "hole_id",
        "loca_id": "hole_id",
        "nr_otworu": "hole_id",
        "nazwa_otworu": "hole_id",
        "depth_from": "depth_from",
        "od": "depth_from",
        "glebokosc_od": "depth_from",
        "top": "depth_from",
        "strop": "depth_from",
        "from": "depth_from",
        "geol_top": "depth_from",
        "depth_to": "depth_to",
        "do": "depth_to",
        "glebokosc_do": "depth_to",
        "base": "depth_to",
        "spag": "depth_to",
        "to": "depth_to",
        "geol_base": "depth_to",
        "lith_code": "lith_code",
        "kod": "lith_code",
        "symbol": "lith_code",
        "kod_gruntu": "lith_code",
        "geol_code": "lith_code",
        "lithology_code": "lith_code",
        "lith_description": "lith_description",
        "opis": "lith_description",
        "opis_litologii": "lith_description",
        "opis_gruntu": "lith_description",
        "litologia": "lith_description",
        "description": "lith_description",
        "geol_desc": "lith_description",
        "moisture_state": "moisture_state",
        "wilgotnosc": "moisture_state",
        "moisture": "moisture_state",
        "stopien_wilgotnosci": "moisture_state",
        "consistency": "consistency",
        "konsystencja": "consistency",
        "stan": "consistency",
        "stan_gruntu": "consistency",
    },
    "samples": {
        "hole_id": "hole_id",
        "id_otworu": "hole_id",
        "otwor": "hole_id",
        "otwor_id": "hole_id",
        "loca_id": "hole_id",
        "nr_otworu": "hole_id",
        "nazwa_otworu": "hole_id",
        "sample_id": "sample_id",
        "nr_probki": "sample_id",
        "id_probki": "sample_id",
        "probka": "sample_id",
        "samp_id": "sample_id",
        "numer_probki": "sample_id",
        "depth_from": "depth_from",
        "od": "depth_from",
        "glebokosc_od": "depth_from",
        "top": "depth_from",
        "strop": "depth_from",
        "from": "depth_from",
        "samp_top": "depth_from",
        "depth_to": "depth_to",
        "do": "depth_to",
        "glebokosc_do": "depth_to",
        "base": "depth_to",
        "spag": "depth_to",
        "to": "depth_to",
        "samp_base": "depth_to",
        "sample_type": "sample_type",
        "typ_probki": "sample_type",
        "rodzaj": "sample_type",
        "rodzaj_probki": "sample_type",
        "typ": "sample_type",
        "samp_type": "sample_type",
        "notes": "notes",
        "uwagi": "notes",
        "komentarz": "notes",
        "opis": "notes",
        "uwagi_probki": "notes",
        "comment": "notes",
    },
    "water": {
        "hole_id": "hole_id",
        "id_otworu": "hole_id",
        "otwor": "hole_id",
        "otwor_id": "hole_id",
        "loca_id": "hole_id",
        "nr_otworu": "hole_id",
        "nazwa_otworu": "hole_id",
        "depth_water": "depth_water",
        "zwierciadlo": "depth_water",
        "glebokosc_wody": "depth_water",
        "depth": "depth_water",
        "glebokosc": "depth_water",
        "poziom_wody": "depth_water",
        "zwierciadlo_wody": "depth_water",
        "water_depth": "depth_water",
        "observation_type": "observation_type",
        "typ": "observation_type",
        "rodzaj": "observation_type",
        "typ_obserwacji": "observation_type",
        "rodzaj_zwierciadla": "observation_type",
        "type": "observation_type",
        "observed_at": "observed_at",
        "data": "observed_at",
        "czas": "observed_at",
        "data_pomiaru": "observed_at",
        "data_czas": "observed_at",
        "date": "observed_at",
        "notes": "notes",
        "uwagi": "notes",
        "komentarz": "notes",
        "opis": "notes",
        "comment": "notes",
    },
    "insitu": {
        "hole_id": "hole_id",
        "id_otworu": "hole_id",
        "otwor": "hole_id",
        "otwor_id": "hole_id",
        "loca_id": "hole_id",
        "nr_otworu": "hole_id",
        "nazwa_otworu": "hole_id",
        "test_type": "test_type",
        "typ": "test_type",
        "rodzaj": "test_type",
        "typ_badania": "test_type",
        "rodzaj_badania": "test_type",
        "typ_sondowania": "test_type",
        "metoda": "test_type",
        "type": "test_type",
        "depth_from": "depth_from",
        "od": "depth_from",
        "glebokosc_od": "depth_from",
        "top": "depth_from",
        "strop": "depth_from",
        "from": "depth_from",
        "depth_to": "depth_to",
        "do": "depth_to",
        "glebokosc_do": "depth_to",
        "base": "depth_to",
        "spag": "depth_to",
        "to": "depth_to",
        "value_summary": "value_summary",
        "wynik": "value_summary",
        "wartosc": "value_summary",
        "wyniki": "value_summary",
        "wartosci": "value_summary",
        "summary": "value_summary",
        "rezultat": "value_summary",
        "result": "value_summary",
        "value": "value_summary",
        "notes": "notes",
        "uwagi": "notes",
        "komentarz": "notes",
        "opis": "notes",
        "comment": "notes",
    },
}


@dataclass(frozen=True)
class _TableSpec:
    key: TableKey
    table_literal: TableLiteral
    required_columns: tuple[str, ...]
    missing_sheet_severity: Severity | None
    suggested_fix_missing: str = ""


class _CellProto(Protocol):
    font: object


class _WorksheetProto(Protocol):
    freeze_panes: str | None

    def append(self, iterable: Sequence[object]) -> None: ...

    def __getitem__(self, key: int) -> Iterable[_CellProto]: ...


_TABLE_SPECS: dict[TableKey, _TableSpec] = {
    "boreholes": _TableSpec(
        key="boreholes",
        table_literal="boreholes",
        required_columns=("hole_id",),
        missing_sheet_severity=Severity.ERROR,
        suggested_fix_missing="Dodaj arkusz/plik 'boreholes' (lub 'otwory') z kolumną 'hole_id'.",
    ),
    "lithology": _TableSpec(
        key="lithology",
        table_literal="lithology_intervals",
        required_columns=("hole_id", "depth_from", "depth_to"),
        missing_sheet_severity=Severity.WARN,
        suggested_fix_missing="Dodaj arkusz/plik 'lithology' (lub 'litologia'), jeśli dane zawierają opisy warstw.",
    ),
    "samples": _TableSpec(
        key="samples",
        table_literal="sample_records",
        required_columns=("hole_id", "sample_id", "depth_from", "depth_to"),
        missing_sheet_severity=Severity.WARN,
        suggested_fix_missing="Dodaj arkusz/plik 'samples' (lub 'probki'), jeśli dane zawierają wykaz próbek.",
    ),
    "water": _TableSpec(
        key="water",
        table_literal="water_observations",
        required_columns=("hole_id", "depth_water"),
        missing_sheet_severity=None,
    ),
    "insitu": _TableSpec(
        key="insitu",
        table_literal="insitu_tests",
        required_columns=("hole_id", "depth_from", "depth_to"),
        missing_sheet_severity=None,
    ),
}


def compute_sha256(path: Path) -> str:
    """Oblicza skrót SHA-256 pliku w trybie porcjowanym (chunked)."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(_CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def _compute_combined_sha256(paths: Sequence[Path]) -> str:
    """Oblicza deterministyczny skrót SHA-256 dla listy plików posortowanej po nazwie."""
    digest = hashlib.sha256()
    for file_path in sorted(paths, key=lambda p: p.name):
        digest.update(file_path.name.encode("utf-8"))
        digest.update(b"\x00")
        with file_path.open("rb") as fh:
            while chunk := fh.read(_CHUNK_SIZE):
                digest.update(chunk)
        digest.update(b"\x00")
    return digest.hexdigest()


def _normalize_token(raw: object) -> str:
    if raw is None:
        return ""
    text = str(raw).strip().lower()
    if not text:
        return ""
    text = _UNIT_SUFFIX_RE.sub("", text)
    text = text.translate(_POLISH_TRANSLATION)
    return _SEP_RE.sub("_", text).strip("_")


def _is_blank_cell(raw: object) -> bool:
    if raw is None:
        return True
    if isinstance(raw, str):
        return raw.strip() == ""
    return False


def _parse_float(raw: object) -> float | None:
    """Parsuje liczbę zmiennoprzecinkową (obsługuje polski przecinek dziesiętny, odrzuca NaN/Inf)."""
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise ValueError("wartość logiczna nie może być liczbą")
    if isinstance(raw, (int, float)):
        num = float(raw)
    elif isinstance(raw, str):
        cleaned = raw.strip().replace("\xa0", "").replace("\u202f", "")
        if not cleaned:
            return None
        if "," in cleaned and "." not in cleaned and cleaned.count(",") == 1:
            cleaned = cleaned.replace(",", ".")
        num = float(cleaned)
    else:
        raise ValueError(f"nieobsługiwany typ wartości liczbowej: {type(raw).__name__}")

    if not math.isfinite(num):
        raise ValueError("wartość liczbowa musi być skończona (bez NaN/Inf)")
    return num


def _parse_epsg(raw: object) -> int | None:
    """Parsuje kod EPSG jako liczbę całkowitą z zakresu [1024, 99999]."""
    if _is_blank_cell(raw):
        return None
    if isinstance(raw, bool):
        raise ValueError("wartość logiczna nie jest poprawnym kodem EPSG")
    if isinstance(raw, int):
        code = raw
    else:
        num = _parse_float(raw)
        if num is None:
            return None
        if not num.is_integer():
            raise ValueError(f"kod EPSG musi być liczbą całkowitą, otrzymano: {raw!r}")
        code = int(num)
    if not (1024 <= code <= 99999):
        raise ValueError(f"kod EPSG poza dozwolonym zakresem [1024, 99999]: {code}")
    return code


def _parse_text(raw: object) -> str:
    """Konwertuje komórkę na oczyszczony tekst; odrzuca bool, NaN/Inf i typy nietypowe (np. daty)."""
    if raw is None:
        return ""
    if isinstance(raw, bool):
        raise ValueError("wartość logiczna w polu tekstowym")
    if isinstance(raw, str):
        return raw.strip()
    if isinstance(raw, int):
        return str(raw)
    if isinstance(raw, float):
        if not math.isfinite(raw):
            raise ValueError("wartość NaN/Inf w polu tekstowym")
        return str(int(raw)) if raw.is_integer() else str(raw)
    raise ValueError(f"nieobsługiwany typ wartości tekstowej: {type(raw).__name__}")


def _make_type_finding(
    table: TableLiteral,
    row_ref: str,
    hole_id: str,
    message: str,
    suggested_fix: str,
) -> AuditFinding:
    return AuditFinding(
        severity=Severity.ERROR,
        code="IMPORT_TYPE_ERROR",
        hole_id=hole_id,
        table=table,
        row_ref=row_ref,
        message=message,
        suggested_fix=suggested_fix,
    )


def _resolve_columns(
    header_row: Sequence[object] | None,
    spec: _TableSpec,
    source_name: str,
    *,
    header_row_num: int = 1,
) -> tuple[dict[int, str], list[AuditFinding]]:
    findings: list[AuditFinding] = []
    col_map: dict[int, str] = {}
    seen_fields: dict[str, int] = {}
    aliases = _COLUMN_ALIASES[spec.key]
    header_ref = f"{source_name}:{header_row_num}"

    if header_row is not None:
        for idx, raw_header in enumerate(header_row):
            normalized = _normalize_token(raw_header)
            if not normalized:
                continue
            canonical = aliases.get(normalized)
            if canonical is None:
                continue
            if canonical in seen_fields:
                findings.append(
                    AuditFinding(
                        severity=Severity.WARN,
                        code="IMPORT_DUPLICATE_COLUMN",
                        table=spec.table_literal,
                        row_ref=header_ref,
                        message=(
                            f"Arkusz/plik '{source_name}': zduplikowany alias dla kolumny "
                            f"'{canonical}' ('{raw_header}'). Użyto pierwszej kolumny."
                        ),
                        suggested_fix=f"Usuń zduplikowaną kolumnę dla '{canonical}'.",
                    )
                )
                continue
            seen_fields[canonical] = idx
            col_map[idx] = canonical

    missing_required = [col for col in spec.required_columns if col not in seen_fields]
    for col in missing_required:
        findings.append(
            AuditFinding(
                severity=Severity.ERROR,
                code="IMPORT_MISSING_COLUMN",
                table=spec.table_literal,
                row_ref=header_ref,
                message=f"Arkusz/plik '{source_name}': brak wymaganej kolumny '{col}'.",
                suggested_fix=f"Dodaj kolumnę '{col}' (lub jej obsługiwany alias) w wierszu nagłówka.",
            )
        )

    return col_map, findings


def _extract_row_dict(raw_row: Sequence[object], col_map: dict[int, str]) -> dict[str, object]:
    row_dict: dict[str, object] = {}
    row_len = len(raw_row)
    for col_idx, field_name in col_map.items():
        row_dict[field_name] = raw_row[col_idx] if col_idx < row_len else None
    return row_dict


def _parse_required_hole_id(
    row_data: dict[str, object],
    table: TableLiteral,
    row_ref: str,
) -> tuple[str | None, AuditFinding | None]:
    raw_hole = row_data.get("hole_id")
    try:
        hole_id = _parse_text(raw_hole)
    except ValueError as exc:
        return None, _make_type_finding(
            table=table,
            row_ref=row_ref,
            hole_id="",
            message=f"Nieprawidłowa wartość hole_id ({raw_hole!r}): {exc}.",
            suggested_fix="Podaj poprawny niepusty identyfikator otworu w kolumnie 'hole_id'.",
        )
    if not hole_id:
        return None, _make_type_finding(
            table=table,
            row_ref=row_ref,
            hole_id="",
            message="Brak wymaganego identyfikatora otworu w kolumnie 'hole_id'.",
            suggested_fix="Uzupełnij identyfikator otworu w kolumnie 'hole_id'.",
        )
    return hole_id, None


def _parse_borehole_row(
    row_data: dict[str, object],
    row_ref: str,
) -> tuple[Borehole | None, list[AuditFinding]]:
    findings: list[AuditFinding] = []
    hole_id, hole_err = _parse_required_hole_id(row_data, "boreholes", row_ref)
    if hole_err is not None or hole_id is None:
        if hole_err is not None:
            findings.append(hole_err)
        return None, findings

    parsed_floats: dict[str, float | None] = {}
    for field_name in ("x", "y", "z_collar", "depth_total"):
        raw_val = row_data.get(field_name)
        try:
            parsed_floats[field_name] = _parse_float(raw_val)
        except ValueError as exc:
            parsed_floats[field_name] = None
            findings.append(
                _make_type_finding(
                    table="boreholes",
                    row_ref=row_ref,
                    hole_id=hole_id,
                    message=f"Otwór {hole_id}: nieprawidłowa liczba w kolumnie '{field_name}' ({raw_val!r}): {exc}.",
                    suggested_fix=f"Popraw wartość w kolumnie '{field_name}' na poprawną liczbę.",
                )
            )

    parsed_epsg: int | None = None
    if "crs_epsg" in row_data:
        raw_epsg = row_data.get("crs_epsg")
        try:
            parsed_epsg = _parse_epsg(raw_epsg)
        except ValueError as exc:
            findings.append(
                _make_type_finding(
                    table="boreholes",
                    row_ref=row_ref,
                    hole_id=hole_id,
                    message=f"Otwór {hole_id}: nieprawidłowy kod EPSG ({raw_epsg!r}): {exc}.",
                    suggested_fix="Podaj kod EPSG jako liczbę całkowitą z zakresu 1024..99999 lub pozostaw puste.",
                )
            )

    status = "UNKNOWN"
    if "status" in row_data:
        raw_status = row_data.get("status")
        try:
            parsed_status = _parse_text(raw_status)
            if parsed_status:
                status = parsed_status
        except ValueError as exc:
            findings.append(
                _make_type_finding(
                    table="boreholes",
                    row_ref=row_ref,
                    hole_id=hole_id,
                    message=f"Otwór {hole_id}: nieprawidłowy tekst w kolumnie 'status' ({raw_status!r}): {exc}.",
                    suggested_fix="Podaj poprawny opis tekstowy statusu otworu.",
                )
            )

    try:
        borehole = Borehole(
            hole_id=hole_id,
            x=parsed_floats["x"],
            y=parsed_floats["y"],
            z_collar=parsed_floats["z_collar"],
            depth_total=parsed_floats["depth_total"],
            crs_epsg=parsed_epsg,
            status=status,
            source_row_ref=row_ref,
        )
    except ValidationError as exc:
        findings.append(
            _make_type_finding(
                table="boreholes",
                row_ref=row_ref,
                hole_id=hole_id,
                message=f"Otwór {hole_id}: błąd walidacji rekordu Borehole: {exc}.",
                suggested_fix="Zweryfikuj poprawność wartości w wierszu otworu.",
            )
        )
        return None, findings

    return borehole, findings


def _parse_optional_texts(
    row_data: dict[str, object],
    field_names: tuple[str, ...],
    table: TableLiteral,
    row_ref: str,
    hole_id: str,
    findings: list[AuditFinding],
) -> dict[str, str]:
    result: dict[str, str] = {}
    for name in field_names:
        raw_val = row_data.get(name)
        try:
            result[name] = _parse_text(raw_val)
        except ValueError as exc:
            result[name] = ""
            findings.append(
                _make_type_finding(
                    table=table,
                    row_ref=row_ref,
                    hole_id=hole_id,
                    message=f"Otwór {hole_id}: nieprawidłowy tekst w kolumnie '{name}' ({raw_val!r}): {exc}.",
                    suggested_fix=f"Popraw wartość tekstową w kolumnie '{name}'.",
                )
            )
    return result


def _parse_required_depths(
    row_data: dict[str, object],
    table: TableLiteral,
    row_ref: str,
    hole_id: str,
    findings: list[AuditFinding],
) -> tuple[float | None, float | None]:
    parsed: dict[str, float | None] = {}
    for name in ("depth_from", "depth_to"):
        raw_val = row_data.get(name)
        try:
            val = _parse_float(raw_val)
        except ValueError as exc:
            val = None
            findings.append(
                _make_type_finding(
                    table=table,
                    row_ref=row_ref,
                    hole_id=hole_id,
                    message=f"Otwór {hole_id}: nieprawidłowa głębokość w kolumnie '{name}' ({raw_val!r}): {exc}.",
                    suggested_fix=f"Podaj skończoną wartość liczbową w kolumnie '{name}'.",
                )
            )
        else:
            if val is None:
                findings.append(
                    _make_type_finding(
                        table=table,
                        row_ref=row_ref,
                        hole_id=hole_id,
                        message=f"Otwór {hole_id}: brak wymaganej głębokości w kolumnie '{name}'.",
                        suggested_fix=f"Uzupełnij wymaganą wartość liczbową w kolumnie '{name}'.",
                    )
                )
        parsed[name] = val
    return parsed["depth_from"], parsed["depth_to"]


def _parse_lithology_row(
    row_data: dict[str, object],
    row_ref: str,
) -> tuple[LithologyInterval | None, list[AuditFinding]]:
    findings: list[AuditFinding] = []
    hole_id, hole_err = _parse_required_hole_id(row_data, "lithology_intervals", row_ref)
    if hole_err is not None or hole_id is None:
        if hole_err is not None:
            findings.append(hole_err)
        return None, findings

    depth_from, depth_to = _parse_required_depths(
        row_data, "lithology_intervals", row_ref, hole_id, findings
    )
    texts = _parse_optional_texts(
        row_data,
        ("lith_code", "lith_description", "moisture_state", "consistency"),
        "lithology_intervals",
        row_ref,
        hole_id,
        findings,
    )

    if depth_from is None or depth_to is None:
        return None, findings

    try:
        interval = LithologyInterval(
            hole_id=hole_id,
            depth_from=depth_from,
            depth_to=depth_to,
            lith_code=texts["lith_code"],
            lith_description=texts["lith_description"],
            moisture_state=texts["moisture_state"],
            consistency=texts["consistency"],
            source_row_ref=row_ref,
        )
    except ValidationError as exc:
        findings.append(
            _make_type_finding(
                table="lithology_intervals",
                row_ref=row_ref,
                hole_id=hole_id,
                message=f"Otwór {hole_id}: błąd walidacji warstwy litologicznej: {exc}.",
                suggested_fix="Zweryfikuj poprawność danych w wierszu litologii.",
            )
        )
        return None, findings

    return interval, findings


def _parse_sample_row(
    row_data: dict[str, object],
    row_ref: str,
) -> tuple[SampleRecord | None, list[AuditFinding]]:
    findings: list[AuditFinding] = []
    hole_id, hole_err = _parse_required_hole_id(row_data, "sample_records", row_ref)
    if hole_err is not None or hole_id is None:
        if hole_err is not None:
            findings.append(hole_err)
        return None, findings

    sample_id = ""
    raw_sample_id = row_data.get("sample_id")
    try:
        sample_id = _parse_text(raw_sample_id)
    except ValueError as exc:
        findings.append(
            _make_type_finding(
                table="sample_records",
                row_ref=row_ref,
                hole_id=hole_id,
                message=f"Otwór {hole_id}: nieprawidłowy identyfikator próbki 'sample_id' ({raw_sample_id!r}): {exc}.",
                suggested_fix="Podaj poprawny niepusty identyfikator w kolumnie 'sample_id'.",
            )
        )
    else:
        if not sample_id:
            findings.append(
                _make_type_finding(
                    table="sample_records",
                    row_ref=row_ref,
                    hole_id=hole_id,
                    message=f"Otwór {hole_id}: brak wymaganego identyfikatora próbki w kolumnie 'sample_id'.",
                    suggested_fix="Uzupełnij identyfikator próbki w kolumnie 'sample_id'.",
                )
            )

    depth_from, depth_to = _parse_required_depths(
        row_data, "sample_records", row_ref, hole_id, findings
    )
    texts = _parse_optional_texts(
        row_data,
        ("sample_type", "notes"),
        "sample_records",
        row_ref,
        hole_id,
        findings,
    )

    if not sample_id or depth_from is None or depth_to is None:
        return None, findings

    try:
        sample = SampleRecord(
            hole_id=hole_id,
            sample_id=sample_id,
            depth_from=depth_from,
            depth_to=depth_to,
            sample_type=texts["sample_type"],
            notes=texts["notes"],
            source_row_ref=row_ref,
        )
    except ValidationError as exc:
        findings.append(
            _make_type_finding(
                table="sample_records",
                row_ref=row_ref,
                hole_id=hole_id,
                message=f"Otwór {hole_id}: błąd walidacji rekordu próbki: {exc}.",
                suggested_fix="Zweryfikuj poprawność danych w wierszu próbki.",
            )
        )
        return None, findings

    return sample, findings


def _normalize_observation_type(raw_text: str) -> Literal["STRUCK", "STABILIZED", "OTHER"]:
    token = _normalize_token(raw_text)
    if not token:
        return "STABILIZED"
    if token in {"nawiercone", "nawiercony", "nawiercono", "struck"}:
        return "STRUCK"
    if token in {"ustabilizowane", "ustabilizowany", "ustabilizowano", "stabilized", "stabilised"}:
        return "STABILIZED"
    return "OTHER"


def _normalize_test_type(raw_text: str) -> Literal["CPT", "SPT", "DPL", "OTHER"]:
    token = _normalize_token(raw_text).upper()
    if token == "CPT":
        return "CPT"
    if token == "SPT":
        return "SPT"
    if token == "DPL":
        return "DPL"
    return "OTHER"


def _parse_observed_at(
    raw_val: object,
    row_ref: str,
    hole_id: str,
    findings: list[AuditFinding],
) -> str:
    if isinstance(raw_val, datetime):
        if (
            raw_val.hour == 0
            and raw_val.minute == 0
            and raw_val.second == 0
            and raw_val.microsecond == 0
        ):
            return raw_val.date().isoformat()
        return raw_val.isoformat()
    if isinstance(raw_val, date):
        return raw_val.isoformat()
    try:
        return _parse_text(raw_val)
    except ValueError as exc:
        findings.append(
            _make_type_finding(
                table="water_observations",
                row_ref=row_ref,
                hole_id=hole_id,
                message=f"Otwór {hole_id}: nieprawidłowa wartość w kolumnie 'observed_at' ({raw_val!r}): {exc}.",
                suggested_fix="Podaj datę/czas pomiaru jako tekst (np. YYYY-MM-DD).",
            )
        )
        return ""


def _parse_water_row(
    row_data: dict[str, object],
    row_ref: str,
) -> tuple[WaterObservation | None, list[AuditFinding]]:
    findings: list[AuditFinding] = []
    hole_id, hole_err = _parse_required_hole_id(row_data, "water_observations", row_ref)
    if hole_err is not None or hole_id is None:
        if hole_err is not None:
            findings.append(hole_err)
        return None, findings

    depth_water: float | None = None
    raw_depth = row_data.get("depth_water")
    try:
        depth_water = _parse_float(raw_depth)
    except ValueError as exc:
        findings.append(
            _make_type_finding(
                table="water_observations",
                row_ref=row_ref,
                hole_id=hole_id,
                message=f"Otwór {hole_id}: nieprawidłowa głębokość wody 'depth_water' ({raw_depth!r}): {exc}.",
                suggested_fix="Podaj skończoną wartość liczbową w kolumnie 'depth_water'.",
            )
        )
    else:
        if depth_water is None:
            findings.append(
                _make_type_finding(
                    table="water_observations",
                    row_ref=row_ref,
                    hole_id=hole_id,
                    message=f"Otwór {hole_id}: brak wymaganej głębokości w kolumnie 'depth_water'.",
                    suggested_fix="Uzupełnij wymaganą wartość liczbową w kolumnie 'depth_water'.",
                )
            )

    obs_texts = _parse_optional_texts(
        row_data,
        ("observation_type", "notes"),
        "water_observations",
        row_ref,
        hole_id,
        findings,
    )
    observed_at = _parse_observed_at(row_data.get("observed_at"), row_ref, hole_id, findings)

    if depth_water is None:
        return None, findings

    try:
        record = WaterObservation(
            hole_id=hole_id,
            depth_water=depth_water,
            observation_type=_normalize_observation_type(obs_texts["observation_type"]),
            observed_at=observed_at,
            notes=obs_texts["notes"],
            source_row_ref=row_ref,
        )
    except ValidationError as exc:
        findings.append(
            _make_type_finding(
                table="water_observations",
                row_ref=row_ref,
                hole_id=hole_id,
                message=f"Otwór {hole_id}: błąd walidacji obserwacji wody: {exc}.",
                suggested_fix="Zweryfikuj poprawność danych w wierszu obserwacji wody.",
            )
        )
        return None, findings

    return record, findings


def _parse_insitu_row(
    row_data: dict[str, object],
    row_ref: str,
) -> tuple[InSituTest | None, list[AuditFinding]]:
    findings: list[AuditFinding] = []
    hole_id, hole_err = _parse_required_hole_id(row_data, "insitu_tests", row_ref)
    if hole_err is not None or hole_id is None:
        if hole_err is not None:
            findings.append(hole_err)
        return None, findings

    depth_from, depth_to = _parse_required_depths(
        row_data, "insitu_tests", row_ref, hole_id, findings
    )
    texts = _parse_optional_texts(
        row_data,
        ("test_type", "value_summary", "notes"),
        "insitu_tests",
        row_ref,
        hole_id,
        findings,
    )

    if depth_from is None or depth_to is None:
        return None, findings

    try:
        record = InSituTest(
            hole_id=hole_id,
            test_type=_normalize_test_type(texts["test_type"]),
            depth_from=depth_from,
            depth_to=depth_to,
            value_summary=texts["value_summary"],
            notes=texts["notes"],
            source_row_ref=row_ref,
        )
    except ValidationError as exc:
        findings.append(
            _make_type_finding(
                table="insitu_tests",
                row_ref=row_ref,
                hole_id=hole_id,
                message=f"Otwór {hole_id}: błąd walidacji badania in-situ: {exc}.",
                suggested_fix="Zweryfikuj poprawność danych w wierszu badania in-situ.",
            )
        )
        return None, findings

    return record, findings


def _is_header_candidate(raw_row: Sequence[object], spec: _TableSpec) -> bool:
    aliases = _COLUMN_ALIASES[spec.key]
    matched_canonicals: set[str] = set()
    for cell in raw_row:
        normalized = _normalize_token(cell)
        if not normalized:
            continue
        canonical = aliases.get(normalized)
        if canonical is not None:
            matched_canonicals.add(canonical)
    if len(matched_canonicals) >= 2:
        return True
    return any(req in matched_canonicals for req in spec.required_columns)


def _parse_table_rows(
    rows: Iterable[Sequence[object]],
    spec: _TableSpec,
    source_name: str,
    row_parser: Callable[[dict[str, object], str], tuple[_TModel | None, list[AuditFinding]]],
) -> tuple[list[_TModel], list[AuditFinding]]:
    """Wspólny potok wykrywania nagłówków i parsowania wierszy dla arkuszy/tabel."""
    iterator = enumerate(rows, start=1)
    buffered_non_empty: list[tuple[int, Sequence[object]]] = []
    header_row: Sequence[object] | None = None
    header_row_num = 1
    found_header = False

    for row_idx, raw_row in iterator:
        if all(_is_blank_cell(cell) for cell in raw_row):
            continue
        if _is_header_candidate(raw_row, spec):
            header_row = raw_row
            header_row_num = row_idx
            found_header = True
            break
        buffered_non_empty.append((row_idx, raw_row))
        if len(buffered_non_empty) >= _MAX_HEADER_SCAN_ROWS:
            break

    if not found_header and buffered_non_empty:
        header_row_num, header_row = buffered_non_empty[0]

    col_map, diagnostics = _resolve_columns(
        header_row,
        spec,
        source_name,
        header_row_num=header_row_num,
    )

    if found_header and header_row_num > 1:
        diagnostics.insert(
            0,
            AuditFinding(
                severity=Severity.INFO,
                code="IMPORT_HEADER_OFFSET",
                table=spec.table_literal,
                row_ref=f"{source_name}:{header_row_num}",
                message=(
                    f"Arkusz/plik '{source_name}': wykryto wiersz nagłówka w wierszu "
                    f"{header_row_num} (pominięto wcześniejsze wiersze tytułowe/puste)."
                ),
                suggested_fix="Jeśli przesunięcie nagłówka jest zamierzone, informację można zignorować.",
                requires_human_approval=False,
            ),
        )

    if any(f.code == "IMPORT_MISSING_COLUMN" for f in diagnostics):
        return [], diagnostics

    records: list[_TModel] = []
    for row_idx, raw_row in iterator:
        if all(_is_blank_cell(cell) for cell in raw_row):
            continue
        row_ref = f"{source_name}:{row_idx}"
        row_data = _extract_row_dict(raw_row, col_map)
        record, row_findings = row_parser(row_data, row_ref)
        diagnostics.extend(row_findings)
        if record is not None:
            records.append(record)

    return records, diagnostics


def _missing_sheet_finding(spec: _TableSpec) -> AuditFinding | None:
    if spec.missing_sheet_severity is None:
        return None
    return AuditFinding(
        severity=spec.missing_sheet_severity,
        code="IMPORT_MISSING_SHEET",
        table=spec.table_literal,
        row_ref="",
        message=f"Brak oczekiwanego arkusza/pliku dla tabeli '{spec.table_literal}'.",
        suggested_fix=spec.suggested_fix_missing,
    )


def _extract_table_records(
    *,
    table_key: TableKey,
    table_sources: dict[TableKey, tuple[str, Iterable[Sequence[object]]]],
    skipped_missing: set[TableKey],
    row_parser: Callable[[dict[str, object], str], tuple[_TModel | None, list[AuditFinding]]],
    diagnostics: list[AuditFinding],
) -> list[_TModel]:
    spec = _TABLE_SPECS[table_key]
    if table_key in table_sources:
        source_name, rows = table_sources[table_key]
        records, table_diag = _parse_table_rows(rows, spec, source_name, row_parser)
        diagnostics.extend(table_diag)
        return records
    if table_key not in skipped_missing:
        missing_finding = _missing_sheet_finding(spec)
        if missing_finding is not None:
            diagnostics.append(missing_finding)
    return []


def _assemble_import_result(
    *,
    table_sources: dict[TableKey, tuple[str, Iterable[Sequence[object]]]],
    pre_diagnostics: list[AuditFinding],
    skip_missing_tables: set[TableKey] | None = None,
    project_name: str,
    project_id: str | None,
    crs_epsg: int,
    depth_unit: Literal["m", "cm"],
    author: str,
    source_file: str,
    source_sha256: str,
) -> ImportResult:
    diagnostics = list(pre_diagnostics)
    skipped_missing = skip_missing_tables or set()

    boreholes = _extract_table_records(
        table_key="boreholes",
        table_sources=table_sources,
        skipped_missing=skipped_missing,
        row_parser=_parse_borehole_row,
        diagnostics=diagnostics,
    )
    lithology = _extract_table_records(
        table_key="lithology",
        table_sources=table_sources,
        skipped_missing=skipped_missing,
        row_parser=_parse_lithology_row,
        diagnostics=diagnostics,
    )
    samples = _extract_table_records(
        table_key="samples",
        table_sources=table_sources,
        skipped_missing=skipped_missing,
        row_parser=_parse_sample_row,
        diagnostics=diagnostics,
    )
    water_observations = _extract_table_records(
        table_key="water",
        table_sources=table_sources,
        skipped_missing=skipped_missing,
        row_parser=_parse_water_row,
        diagnostics=diagnostics,
    )
    insitu_tests = _extract_table_records(
        table_key="insitu",
        table_sources=table_sources,
        skipped_missing=skipped_missing,
        row_parser=_parse_insitu_row,
        diagnostics=diagnostics,
    )

    project = ProjectMeta(
        project_id=project_id if project_id is not None else str(uuid4()),
        name=project_name,
        crs_epsg=crs_epsg,
        depth_unit=depth_unit,
        author=author,
        source_file=source_file,
        source_sha256=source_sha256,
    )
    bundle = DatasetBundle(
        project=project,
        boreholes=boreholes,
        lithology=lithology,
        samples=samples,
        water_observations=water_observations,
        insitu_tests=insitu_tests,
    )
    return ImportResult(bundle=bundle, diagnostics=diagnostics)


def export_template_xlsx(bundle: DatasetBundle, path: Path) -> Path:
    """Zapisuje skoroszyt Excela (boreholes, lithology, samples oraz opcjonalnie water_observations/insitu_tests)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    wb = openpyxl.Workbook()
    header_font = Font(bold=True)

    try:
        ws_bh = wb.active
        ws_bh.title = "boreholes"
        ws_lith = wb.create_sheet("lithology")
        ws_samp = wb.create_sheet("samples")

        bh_rows: list[list[object]] = [
            [bh.hole_id, bh.x, bh.y, bh.z_collar, bh.depth_total, bh.crs_epsg, bh.status]
            for bh in bundle.boreholes
        ]
        lith_rows: list[list[object]] = [
            [
                item.hole_id,
                item.depth_from,
                item.depth_to,
                item.lith_code,
                item.lith_description,
                item.moisture_state,
                item.consistency,
            ]
            for item in bundle.lithology
        ]
        samp_rows: list[list[object]] = [
            [
                item.hole_id,
                item.sample_id,
                item.depth_from,
                item.depth_to,
                item.sample_type,
                item.notes,
            ]
            for item in bundle.samples
        ]

        sheets_data: list[tuple[_WorksheetProto, tuple[str, ...], list[list[object]]]] = [
            (ws_bh, _BOREHOLE_HEADERS, bh_rows),
            (ws_lith, _LITHOLOGY_HEADERS, lith_rows),
            (ws_samp, _SAMPLE_HEADERS, samp_rows),
        ]

        if bundle.water_observations:
            ws_water = wb.create_sheet("water_observations")
            water_rows: list[list[object]] = [
                [
                    item.hole_id,
                    item.depth_water,
                    item.observation_type,
                    item.observed_at,
                    item.notes,
                ]
                for item in bundle.water_observations
            ]
            sheets_data.append((ws_water, _WATER_HEADERS, water_rows))

        if bundle.insitu_tests:
            ws_insitu = wb.create_sheet("insitu_tests")
            insitu_rows: list[list[object]] = [
                [
                    item.hole_id,
                    item.test_type,
                    item.depth_from,
                    item.depth_to,
                    item.value_summary,
                    item.notes,
                ]
                for item in bundle.insitu_tests
            ]
            sheets_data.append((ws_insitu, _INSITU_HEADERS, insitu_rows))

        for ws, headers, rows in sheets_data:
            ws.append(list(headers))
            for cell in ws[1]:
                cell.font = header_font
            ws.freeze_panes = "A2"
            for row in rows:
                ws.append(row)

        wb.save(path)
    finally:
        wb.close()

    return path


def import_xlsx(
    path: Path,
    *,
    project_name: str | None = None,
    project_id: str | None = None,
    crs_epsg: int = 2180,
    depth_unit: Literal["m", "cm"] = "m",
    author: str = "unknown",
) -> ImportResult:
    """Importuje dane otworowe ze skoroszytu Excel (.xlsx) z pełnym raportowaniem diagnostyki."""
    source_sha256 = compute_sha256(path)
    resolved_name = (project_name or "").strip() or path.stem or "imported_project"
    pre_diagnostics: list[AuditFinding] = []
    table_sources: dict[TableKey, tuple[str, list[tuple[object, ...]]]] = {}

    try:
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    except (InvalidFileException, zipfile.BadZipFile, EOFError, KeyError, ValueError) as exc:
        pre_diagnostics.append(
            AuditFinding(
                severity=Severity.ERROR,
                code="IMPORT_READ_ERROR",
                table="project_meta",
                row_ref=path.name,
                message=f"Nie można odczytać pliku Excel '{path.name}': {exc}.",
                suggested_fix="Zapisz plik ponownie jako poprawny skoroszyt .xlsx.",
            )
        )
        project = ProjectMeta(
            project_id=project_id if project_id is not None else str(uuid4()),
            name=resolved_name,
            crs_epsg=crs_epsg,
            depth_unit=depth_unit,
            author=author,
            source_file=path.name,
            source_sha256=source_sha256,
        )
        return ImportResult(bundle=DatasetBundle(project=project), diagnostics=pre_diagnostics)

    try:
        for sheet_name in wb.sheetnames:
            norm_sheet = _normalize_token(sheet_name)
            table_key = _SHEET_LOOKUP.get(norm_sheet)
            if table_key is None:
                continue
            if table_key in table_sources:
                existing_name, _ = table_sources[table_key]
                pre_diagnostics.append(
                    AuditFinding(
                        severity=Severity.WARN,
                        code="IMPORT_DUPLICATE_SHEET",
                        table=_TABLE_SPECS[table_key].table_literal,
                        row_ref=sheet_name,
                        message=(
                            f"Wykryto zduplikowany arkusz '{sheet_name}' dla tabeli "
                            f"'{_TABLE_SPECS[table_key].table_literal}'. Użyto '{existing_name}'."
                        ),
                        suggested_fix="Pozostaw jeden arkusz dla danej tabeli.",
                    )
                )
                continue
            ws = wb[sheet_name]
            rows: list[tuple[object, ...]] = [tuple(row) for row in ws.iter_rows(values_only=True)]
            table_sources[table_key] = (sheet_name, rows)
    finally:
        wb.close()

    return _assemble_import_result(
        table_sources=dict(table_sources),
        pre_diagnostics=pre_diagnostics,
        project_name=resolved_name,
        project_id=project_id,
        crs_epsg=crs_epsg,
        depth_unit=depth_unit,
        author=author,
        source_file=path.name,
        source_sha256=source_sha256,
    )


def _decode_csv_bytes(
    raw_bytes: bytes,
    file_path: Path,
    table_literal: TableLiteral,
) -> tuple[str | None, list[AuditFinding]]:
    try:
        return raw_bytes.decode("utf-8-sig", errors="strict"), []
    except UnicodeDecodeError:
        pass

    try:
        decoded = raw_bytes.decode("cp1250", errors="strict")
    except UnicodeDecodeError as exc:
        return None, [
            AuditFinding(
                severity=Severity.ERROR,
                code="IMPORT_ENCODING_ERROR",
                table=table_literal,
                row_ref=file_path.name,
                message=(
                    f"Plik '{file_path.name}' nie mógł zostać zdekodowany jako UTF-8 ani CP1250: {exc}."
                ),
                suggested_fix="Przekonwertuj plik CSV do kodowania UTF-8.",
            )
        ]

    return decoded, [
        AuditFinding(
            severity=Severity.WARN,
            code="IMPORT_ENCODING_FALLBACK",
            table=table_literal,
            row_ref=file_path.name,
            message=(
                f"Plik '{file_path.name}' nie jest zakodowany w UTF-8 — użyto fallbacku CP1250."
            ),
            suggested_fix="Zapisz plik CSV w kodowaniu UTF-8 (utf-8 lub utf-8-sig).",
        )
    ]


def _detect_csv_delimiter(text: str) -> str:
    non_empty_lines = [line for line in text.splitlines() if line.strip()]
    if not non_empty_lines:
        return ","
    sample_lines = non_empty_lines[:20]
    max_offset = min(_MAX_HEADER_SCAN_ROWS, len(sample_lines) - 1) + 1
    for start in range(max_offset):
        candidate_lines = sample_lines[start:]
        sample = "\n".join(candidate_lines)
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=",;")
            if dialect.delimiter in {",", ";"}:
                other = ";" if dialect.delimiter == "," else ","
                delim_lines = sum(dialect.delimiter in line for line in candidate_lines)
                other_lines = sum(other in line for line in candidate_lines)
                if delim_lines == 0 and other_lines > 0:
                    return other
                return dialect.delimiter
        except csv.Error:
            continue

    semi_total = sum(line.count(";") for line in sample_lines)
    comma_total = sum(line.count(",") for line in sample_lines)
    return ";" if semi_total > comma_total else ","


def _discover_csv_files(directory: Path) -> tuple[dict[TableKey, Path], list[AuditFinding]]:
    if not directory.exists():
        raise FileNotFoundError(f"Katalog nie istnieje: {directory}")
    if not directory.is_dir():
        raise NotADirectoryError(f"Ścieżka nie jest katalogiem: {directory}")

    candidates: dict[TableKey, list[Path]] = {key: [] for key in _TABLE_SPECS}
    for entry in sorted(directory.iterdir(), key=lambda p: p.name.lower()):
        if not entry.is_file() or entry.suffix.lower() != ".csv":
            continue
        table_key = _SHEET_LOOKUP.get(_normalize_token(entry.stem))
        if table_key is not None:
            candidates[table_key].append(entry)

    selected: dict[TableKey, Path] = {}
    findings: list[AuditFinding] = []
    for table_key, paths in candidates.items():
        if not paths:
            continue
        priority = _CSV_PRIORITY[table_key]

        def _rank(p: Path, prio: tuple[str, ...] = priority) -> tuple[int, str]:
            norm = _normalize_token(p.stem)
            idx = prio.index(norm) if norm in prio else len(prio)
            return (idx, p.name.lower())

        ordered = sorted(paths, key=_rank)
        chosen = ordered[0]
        selected[table_key] = chosen
        for extra in ordered[1:]:
            findings.append(
                AuditFinding(
                    severity=Severity.WARN,
                    code="IMPORT_DUPLICATE_SHEET",
                    table=_TABLE_SPECS[table_key].table_literal,
                    row_ref=extra.name,
                    message=(
                        f"Wykryto zduplikowany plik CSV '{extra.name}' dla tabeli "
                        f"'{_TABLE_SPECS[table_key].table_literal}'. Użyto '{chosen.name}'."
                    ),
                    suggested_fix="Pozostaw jeden plik CSV dla danej tabeli.",
                )
            )

    return selected, findings


def import_csv_dir(
    directory: Path,
    *,
    project_name: str | None = None,
    project_id: str | None = None,
    crs_epsg: int = 2180,
    depth_unit: Literal["m", "cm"] = "m",
    author: str = "unknown",
) -> ImportResult:
    """Importuje dane otworowe z katalogu plików CSV z wykrywaniem kodowania i separatora."""
    selected_files, pre_diagnostics = _discover_csv_files(directory)
    present_paths = sorted(selected_files.values(), key=lambda p: p.name)
    source_sha256 = _compute_combined_sha256(present_paths)
    source_file = ", ".join(p.name for p in present_paths) if present_paths else directory.name
    resolved_name = (project_name or "").strip() or directory.name or "imported_project"

    table_sources: dict[TableKey, tuple[str, Iterable[Sequence[object]]]] = {}
    errored_tables: set[TableKey] = set()
    for table_key, csv_path in selected_files.items():
        table_literal = _TABLE_SPECS[table_key].table_literal
        raw_bytes = csv_path.read_bytes()
        decoded_text, enc_findings = _decode_csv_bytes(raw_bytes, csv_path, table_literal)
        pre_diagnostics.extend(enc_findings)
        if decoded_text is None:
            errored_tables.add(table_key)
            continue
        delimiter = _detect_csv_delimiter(decoded_text)
        reader = csv.reader(io.StringIO(decoded_text, newline=""), delimiter=delimiter)
        table_sources[table_key] = (csv_path.name, list(reader))

    return _assemble_import_result(
        table_sources=table_sources,
        pre_diagnostics=pre_diagnostics,
        skip_missing_tables=errored_tables,
        project_name=resolved_name,
        project_id=project_id,
        crs_epsg=crs_epsg,
        depth_unit=depth_unit,
        author=author,
        source_file=source_file,
        source_sha256=source_sha256,
    )
