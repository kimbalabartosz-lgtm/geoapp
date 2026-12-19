from __future__ import annotations

import importlib
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any, Literal

from geobridge.importers.tabular import (
    _CSV_PRIORITY,
    _SHEET_LOOKUP,
    _TABLE_SPECS,
    TableKey,
    _assemble_import_result,
    _normalize_token,
    compute_sha256,
)
from geobridge.models import AuditFinding, ImportResult, Severity


def _require_pyodbc() -> Any:
    try:
        return importlib.import_module("pyodbc")
    except ImportError as exc:
        raise RuntimeError(
            "Brak biblioteki 'pyodbc' wymaganej do importu baz Access (.mdb/.accdb). "
            'Zainstaluj opcjonalną zależność poleceniem: pip install "geobridge-qa[mdb]" '
            "oraz zainstaluj sterownik ODBC Microsoft Access Database Engine."
        ) from exc


def _open_pyodbc_connection(pyodbc_mod: Any, path: Path) -> Any:
    conn_str = (
        f"Driver={{Microsoft Access Driver (*.mdb, *.accdb)}};"
        f"DBQ={path.resolve()};"
    )
    try:
        return pyodbc_mod.connect(conn_str)
    except Exception as exc:
        raise RuntimeError(
            f"Nie można otworzyć bazy Access '{path.name}' przez sterownik ODBC "
            "(Microsoft Access Driver (*.mdb, *.accdb)). "
            'Upewnij się, że zainstalowano pakiet (pip install "geobridge-qa[mdb]") '
            "oraz odpowiedni sterownik ODBC Microsoft Access Database Engine "
            f"(zgodny z architekturą Pythona 64-bit/32-bit). Szczegóły: {exc}"
        ) from exc


def _list_table_names(cursor: Any) -> list[str]:
    tables_fn = getattr(cursor, "tables", None)
    if callable(tables_fn):
        try:
            discovered: list[str] = []
            for row in tables_fn():
                table_type = getattr(row, "table_type", None)
                if table_type is None and isinstance(row, (tuple, list)) and len(row) >= 4:
                    table_type = row[3]
                if isinstance(table_type, str) and table_type.upper() == "SYSTEM TABLE":
                    continue

                table_name = getattr(row, "table_name", None)
                if table_name is None and isinstance(row, (tuple, list)):
                    if len(row) >= 3:
                        table_name = row[2]
                    elif len(row) == 1:
                        table_name = row[0]
                if table_name:
                    discovered.append(str(table_name))
            return discovered
        except (AttributeError, NotImplementedError):
            pass

    cursor.execute(
        "SELECT name FROM sqlite_master WHERE type IN ('table', 'view') "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name"
    )
    return [str(row[0]) for row in cursor.fetchall() if row and row[0]]


def _quote_identifier(name: str) -> str:
    if "]" not in name:
        return f"[{name}]"
    escaped = name.replace('"', '""')
    return f'"{escaped}"'


def _select_matching_tables(
    table_names: Sequence[str],
) -> tuple[dict[TableKey, str], list[AuditFinding]]:
    candidates: dict[TableKey, list[str]] = {key: [] for key in _TABLE_SPECS}
    for name in sorted(table_names, key=str.lower):
        table_key = _SHEET_LOOKUP.get(_normalize_token(name))
        if table_key is not None:
            candidates[table_key].append(name)

    selected: dict[TableKey, str] = {}
    findings: list[AuditFinding] = []
    for table_key, names in candidates.items():
        if not names:
            continue
        priority = _CSV_PRIORITY[table_key]

        def _rank(tbl: str, prio: tuple[str, ...] = priority) -> tuple[int, str]:
            norm = _normalize_token(tbl)
            idx = prio.index(norm) if norm in prio else len(prio)
            return (idx, tbl.lower())

        ordered = sorted(names, key=_rank)
        chosen = ordered[0]
        selected[table_key] = chosen
        for extra in ordered[1:]:
            findings.append(
                AuditFinding(
                    severity=Severity.WARN,
                    code="IMPORT_DUPLICATE_SHEET",
                    table=_TABLE_SPECS[table_key].table_literal,
                    row_ref=extra,
                    message=(
                        f"Wykryto zduplikowaną tabelę '{extra}' w bazie dla "
                        f"'{_TABLE_SPECS[table_key].table_literal}'. Użyto '{chosen}'."
                    ),
                    suggested_fix="Pozostaw jedną tabelę dla danego typu danych w bazie.",
                )
            )

    return selected, findings


def import_mdb(
    path: Path,
    *,
    project_name: str | None = None,
    project_id: str | None = None,
    crs_epsg: int = 2180,
    depth_unit: Literal["m", "cm"] = "m",
    author: str = "unknown",
    connection_factory: Callable[[Path], Any] | None = None,
) -> ImportResult:
    """Importuje dane otworowe z bazy Access (.mdb/.accdb) lub połączenia DB-API."""
    pyodbc_mod = _require_pyodbc() if connection_factory is None else None
    source_sha256 = compute_sha256(path)
    resolved_name = (project_name or "").strip() or path.stem or "imported_project"
    conn = (
        connection_factory(path)
        if connection_factory is not None
        else _open_pyodbc_connection(pyodbc_mod, path)
    )

    pre_diagnostics: list[AuditFinding] = []
    table_sources: dict[TableKey, tuple[str, Iterable[Sequence[object]]]] = {}
    errored_tables: set[TableKey] = set()

    cursor: Any = None
    try:
        cursor = conn.cursor()
        discovered_names = _list_table_names(cursor)
        selected_tables, dup_findings = _select_matching_tables(discovered_names)
        pre_diagnostics.extend(dup_findings)

        for table_key, table_name in selected_tables.items():
            try:
                cursor.execute(f"SELECT * FROM {_quote_identifier(table_name)}")
                description = cursor.description or ()
                headers = tuple(str(col[0]) for col in description)
                fetched_rows = cursor.fetchall()
                rows: list[tuple[object, ...]] = [
                    headers,
                    *(tuple(row) for row in fetched_rows),
                ]
                table_sources[table_key] = (table_name, rows)
            except Exception as exc:
                errored_tables.add(table_key)
                pre_diagnostics.append(
                    AuditFinding(
                        severity=Severity.ERROR,
                        code="IMPORT_READ_ERROR",
                        table=_TABLE_SPECS[table_key].table_literal,
                        row_ref=table_name,
                        message=f"Nie można odczytać tabeli '{table_name}' z bazy '{path.name}': {exc}.",
                        suggested_fix="Sprawdź strukturę i uprawnienia tabeli w pliku bazy danych.",
                    )
                )
    finally:
        if cursor is not None and hasattr(cursor, "close"):
            cursor.close()
        conn.close()

    return _assemble_import_result(
        table_sources=table_sources,
        pre_diagnostics=pre_diagnostics,
        skip_missing_tables=errored_tables,
        project_name=resolved_name,
        project_id=project_id,
        crs_epsg=crs_epsg,
        depth_unit=depth_unit,
        author=author,
        source_file=path.name,
        source_sha256=source_sha256,
    )
