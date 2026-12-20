from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Literal

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from geobridge.diff import diff_bundles, format_diff_markdown
from geobridge.exporters import (
    ExportBlockedError,
    ExportResult,
    export_ags4,
    export_audit_report_json,
    export_audit_report_markdown,
    export_borehole_cards_html,
    export_dxf,
    export_geojson,
    export_gpkg,
)
from geobridge.importers import (
    export_template_xlsx,
    import_ags4,
    import_csv_dir,
    import_mdb,
    import_xlsx,
)
from geobridge.models import (
    AuditFinding,
    Borehole,
    ChangeSet,
    DatasetBundle,
    ImportResult,
    ProjectMeta,
    Severity,
)
from geobridge.qa.engine import QAEngine, QARule, QARunReport
from geobridge.qa.rules import DEFAULT_RULES, EXTENDED_RULES, QAOptions
from geobridge.remediation import (
    apply_project_changesets,
    propose_axis_swap_changesets,
    propose_eoh_sync_changesets,
    propose_unit_scale_changesets,
)
from geobridge.storage.sqlite_store import SQLiteStore

app = typer.Typer(
    name="geobridge",
    help="Lokalny konwerter, walidator i audytor QA/QC danych wiertniczych i geotechnicznych.",
    no_args_is_help=True,
)
console = Console()


def _depth_unit_value(depth_unit: str) -> Literal["m", "cm"]:
    if depth_unit not in ("m", "cm"):
        console.print(f"[red]Nieobsługiwana jednostka głębokości: {depth_unit} (dozwolone: m, cm).[/red]")
        raise typer.Exit(code=2)
    return "cm" if depth_unit == "cm" else "m"


def _render_findings_table(findings: list[AuditFinding]) -> None:
    if not findings:
        console.print("[green]Brak niezgodności QA/QC.[/green]")
        return

    table = Table(title=f"Raport ustaleń QA/QC ({len(findings)})", show_lines=False)
    table.add_column("Waga", no_wrap=True)
    table.add_column("Kod", overflow="fold")
    table.add_column("Tabela", overflow="fold")
    table.add_column("Otwór", overflow="fold")
    table.add_column("Wiersz", overflow="fold")
    table.add_column("Komunikat", overflow="fold")

    style_map = {
        Severity.ERROR: "bold red",
        Severity.WARN: "yellow",
        Severity.INFO: "cyan",
    }
    for f in findings:
        style = style_map.get(f.severity, "")
        table.add_row(
            f"[{style}]{f.severity.value}[/{style}]" if style else f.severity.value,
            f.code,
            f.table,
            f.hole_id or "-",
            f.row_ref or "-",
            f.message,
        )
    console.print(table)


def _render_changesets_table(changesets: list[ChangeSet], title: str) -> None:
    table = Table(title=title)
    table.add_column("changeset_id", overflow="fold")
    table.add_column("tabela", overflow="fold")
    table.add_column("record_key", overflow="fold")
    table.add_column("Pole", overflow="fold")
    table.add_column("Stara -> Nowa", overflow="fold")
    table.add_column("approved", no_wrap=True)
    table.add_column("applied", no_wrap=True)
    for cs in changesets:
        table.add_row(
            cs.changeset_id,
            cs.table,
            cs.record_key,
            cs.field_name,
            f"{cs.old_value} -> {cs.new_value}",
            str(cs.approved),
            cs.applied_at.isoformat() if cs.applied_at is not None else "-",
        )
    console.print(table)


def _run_and_save_report(
    store: SQLiteStore,
    bundle: DatasetBundle,
    *,
    extra_findings: list[AuditFinding] | None = None,
    options: QAOptions | None = None,
    rules: tuple[QARule, ...] = DEFAULT_RULES,
) -> QARunReport:
    report = QAEngine(rules=rules, options=options).run(bundle)
    if extra_findings:
        report.findings = [*extra_findings, *report.findings]
    store.save_report(report)
    return report


def _load_bundle_or_exit(store: SQLiteStore, project_id: str) -> DatasetBundle:
    try:
        return store.load_bundle(project_id)
    except KeyError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc


def _latest_import_diagnostics(store: SQLiteStore, project_id: str) -> list[AuditFinding]:
    runs = store.list_runs(project_id)
    if not runs:
        return []
    latest = runs[0]
    return [
        f
        for f in store.list_findings(project_id, run_id=latest.run_id)
        if f.code.startswith("IMPORT_")
    ]


def _finalize_import(
    result: ImportResult,
    *,
    db: Path,
    author: str,
    title: str,
    strict: bool,
) -> None:
    store = SQLiteStore(db)
    store.save_bundle(result.bundle, actor=author)
    report = _run_and_save_report(store, result.bundle, extra_findings=result.diagnostics)

    proj = result.bundle.project
    console.print(
        Panel(
            f"[bold]project_id:[/bold] {proj.project_id}\n"
            f"[bold]run_id:[/bold] {report.run_id}\n"
            f"[bold]source_sha256:[/bold] {proj.source_sha256}\n"
            f"[bold]Rekordy:[/bold] otwory={len(result.bundle.boreholes)}, "
            f"litologia={len(result.bundle.lithology)}, próbki={len(result.bundle.samples)}, "
            f"woda={len(result.bundle.water_observations)}, sondowania={len(result.bundle.insitu_tests)}\n"
            f"[bold]QA:[/bold] ERROR={report.error_count}, WARN={report.warn_count}, "
            f"passed_gate={report.passed_gate}",
            title=title,
        )
    )
    _render_findings_table(report.findings)
    if strict and not report.passed_gate:
        raise typer.Exit(code=1)


def _run_gated_export(
    *,
    db: Path,
    project_id: str,
    output: Path,
    force: bool,
    label: str,
    exporter: Callable[..., ExportResult],
) -> None:
    store = SQLiteStore(db)
    bundle = _load_bundle_or_exit(store, project_id)
    extra = _latest_import_diagnostics(store, project_id)
    try:
        res = exporter(bundle, output, force=force, extra_findings=extra)
    except ExportBlockedError as exc:
        console.print(f"[red]{exc}[/red]")
        _render_findings_table(exc.report.findings)
        raise typer.Exit(code=1) from exc

    console.print(f"[green]Wyeksportowano {label}:[/green] {res.output_path} ({res.row_counts})")


@app.command("template-xlsx")
def template_xlsx_cmd(
    output: Annotated[Path, typer.Argument(help="Ścieżka docelowa szablonu .xlsx")],
) -> None:
    """Tworzy przykładowy skoroszyt Excel (.xlsx) zgodny ze schematem GeoBridge."""
    sample_bundle = DatasetBundle(
        project=ProjectMeta(name="Szablon GeoBridge", crs_epsg=2180),
        boreholes=[
            Borehole(
                hole_id="BH-01",
                x=520_120.5,
                y=638_410.2,
                z_collar=112.4,
                depth_total=10.0,
                crs_epsg=2180,
                status="COMPLETED",
            )
        ],
    )
    out = export_template_xlsx(sample_bundle, output)
    console.print(f"[green]Utworzono szablon Excel:[/green] {out}")


@app.command("import-xlsx")
def import_xlsx_cmd(
    source: Annotated[Path, typer.Argument(help="Ścieżka do pliku Excel (.xlsx)")],
    db: Annotated[Path, typer.Option("--db", help="Ścieżka do pliku SQLite projektu")] = Path(
        "geobridge.sqlite"
    ),
    project_id: Annotated[str | None, typer.Option("--project-id", help="Opcjonalne ID projektu")] = None,
    name: Annotated[str | None, typer.Option("--name", help="Nazwa projektu")] = None,
    crs: Annotated[int, typer.Option("--crs", help="Kod EPSG układu odniesienia")] = 2180,
    depth_unit: Annotated[str, typer.Option("--depth-unit", help="Jednostka głębokości: m lub cm")] = "m",
    author: Annotated[str, typer.Option("--author", help="Autor importu")] = "cli",
    strict: Annotated[
        bool, typer.Option("--strict", help="Zwróć kod wyjścia 1 jeśli audyt wykryje błędy ERROR")
    ] = False,
) -> None:
    """Importuje dane z pliku .xlsx do bazy SQLite i zapisuje wstępny raport QA."""
    if not source.exists():
        console.print(f"[red]Plik nie istnieje: {source}[/red]")
        raise typer.Exit(code=1)

    unit = _depth_unit_value(depth_unit)
    result = import_xlsx(
        source,
        project_name=name,
        project_id=project_id,
        crs_epsg=crs,
        depth_unit=unit,
        author=author,
    )
    _finalize_import(result, db=db, author=author, title="Import XLSX zakończony", strict=strict)


@app.command("import-csv")
def import_csv_cmd(
    directory: Annotated[Path, typer.Argument(help="Katalog z plikami CSV (boreholes/lithology/samples)")],
    db: Annotated[Path, typer.Option("--db", help="Ścieżka do pliku SQLite projektu")] = Path(
        "geobridge.sqlite"
    ),
    project_id: Annotated[str | None, typer.Option("--project-id", help="Opcjonalne ID projektu")] = None,
    name: Annotated[str | None, typer.Option("--name", help="Nazwa projektu")] = None,
    crs: Annotated[int, typer.Option("--crs", help="Kod EPSG układu odniesienia")] = 2180,
    depth_unit: Annotated[str, typer.Option("--depth-unit", help="Jednostka głębokości: m lub cm")] = "m",
    author: Annotated[str, typer.Option("--author", help="Autor importu")] = "cli",
    strict: Annotated[
        bool, typer.Option("--strict", help="Zwróć kod wyjścia 1 jeśli audyt wykryje błędy ERROR")
    ] = False,
) -> None:
    """Importuje dane z katalogu CSV do bazy SQLite i zapisuje wstępny raport QA."""
    if not directory.exists() or not directory.is_dir():
        console.print(f"[red]Katalog nie istnieje: {directory}[/red]")
        raise typer.Exit(code=1)

    unit = _depth_unit_value(depth_unit)
    result = import_csv_dir(
        directory,
        project_name=name,
        project_id=project_id,
        crs_epsg=crs,
        depth_unit=unit,
        author=author,
    )
    _finalize_import(result, db=db, author=author, title="Import CSV zakończony", strict=strict)


@app.command("import-ags4")
def import_ags4_cmd(
    source: Annotated[Path, typer.Argument(help="Ścieżka do pliku AGS4 (.ags)")],
    db: Annotated[Path, typer.Option("--db", help="Ścieżka do pliku SQLite projektu")] = Path(
        "geobridge.sqlite"
    ),
    project_id: Annotated[str | None, typer.Option("--project-id", help="Opcjonalne ID projektu")] = None,
    name: Annotated[str | None, typer.Option("--name", help="Nazwa projektu")] = None,
    crs: Annotated[int, typer.Option("--crs", help="Domyślny kod EPSG jeśli brak w AGS4")] = 2180,
    depth_unit: Annotated[str, typer.Option("--depth-unit", help="Jednostka głębokości: m lub cm")] = "m",
    author: Annotated[str, typer.Option("--author", help="Autor importu")] = "cli",
    strict: Annotated[
        bool, typer.Option("--strict", help="Zwróć kod wyjścia 1 jeśli audyt wykryje błędy ERROR")
    ] = False,
) -> None:
    """Importuje dane z pliku AGS4 (.ags) do bazy SQLite i uruchamia wstępny audyt QA."""
    if not source.exists():
        console.print(f"[red]Plik nie istnieje: {source}[/red]")
        raise typer.Exit(code=1)

    unit = _depth_unit_value(depth_unit)
    result = import_ags4(
        source,
        project_name=name,
        project_id=project_id,
        crs_epsg=crs,
        depth_unit=unit,
        author=author,
    )
    _finalize_import(result, db=db, author=author, title="Import AGS4 zakończony", strict=strict)


@app.command("import-mdb")
def import_mdb_cmd(
    source: Annotated[Path, typer.Argument(help="Ścieżka do bazy Access/GeoStar (.mdb / .accdb)")],
    db: Annotated[Path, typer.Option("--db", help="Ścieżka do pliku SQLite projektu")] = Path(
        "geobridge.sqlite"
    ),
    project_id: Annotated[str | None, typer.Option("--project-id", help="Opcjonalne ID projektu")] = None,
    name: Annotated[str | None, typer.Option("--name", help="Nazwa projektu")] = None,
    crs: Annotated[int, typer.Option("--crs", help="Kod EPSG układu odniesienia")] = 2180,
    depth_unit: Annotated[str, typer.Option("--depth-unit", help="Jednostka głębokości: m lub cm")] = "m",
    author: Annotated[str, typer.Option("--author", help="Autor importu")] = "cli",
    strict: Annotated[
        bool, typer.Option("--strict", help="Zwróć kod wyjścia 1 jeśli audyt wykryje błędy ERROR")
    ] = False,
) -> None:
    """Importuje dane z pliku Access (.mdb/.accdb) przez ODBC (wymaga opcjonalnego \\[mdb])."""
    if not source.exists():
        console.print(f"[red]Plik nie istnieje: {source}[/red]")
        raise typer.Exit(code=1)

    unit = _depth_unit_value(depth_unit)
    try:
        result = import_mdb(
            source,
            project_name=name,
            project_id=project_id,
            crs_epsg=crs,
            depth_unit=unit,
            author=author,
        )
    except RuntimeError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc

    _finalize_import(result, db=db, author=author, title="Import MDB zakończony", strict=strict)


@app.command("audit")
def audit_cmd(
    project_id: Annotated[str, typer.Argument(help="ID projektu w bazie SQLite")],
    db: Annotated[Path, typer.Option("--db", help="Ścieżka do pliku SQLite")] = Path(
        "geobridge.sqlite"
    ),
    gap_tolerance: Annotated[
        float, typer.Option("--gap-tolerance", help="Tolerancja przerw między interwałami [m]")
    ] = 0.05,
    check_lith_codes: Annotated[
        bool,
        typer.Option("--check-lith-codes", help="Sprawdź kody litologii wg PN-B-02480 / ISO 14688 (INFO)"),
    ] = False,
    report_json: Annotated[Path | None, typer.Option("--report-json", help="Zapisz raport JSON")] = None,
    report_md: Annotated[Path | None, typer.Option("--report-md", help="Zapisz raport Markdown")] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Wypisz wynik audytu jako JSON")] = False,
) -> None:
    """Uruchamia reguły QA/QC dla projektu w bazie SQLite i zapisuje wynik audytu."""
    store = SQLiteStore(db)
    bundle = _load_bundle_or_exit(store, project_id)
    rules = EXTENDED_RULES if check_lith_codes else DEFAULT_RULES
    report = _run_and_save_report(
        store,
        bundle,
        options=QAOptions(gap_tolerance_m=gap_tolerance),
        rules=rules,
    )
    audit_log = store.list_audit_log(project_id)

    if report_json is not None:
        export_audit_report_json(
            report, report_json, project=bundle.project, audit_log=audit_log
        )
    if report_md is not None:
        export_audit_report_markdown(
            report, report_md, project=bundle.project, audit_log=audit_log
        )

    if as_json:
        typer.echo(
            json.dumps(
                {
                    "run_id": report.run_id,
                    "project_id": report.project_id,
                    "schema_version": report.schema_version,
                    "ruleset_version": report.ruleset_version,
                    "source_sha256": report.source_sha256,
                    "passed_gate": report.passed_gate,
                    "error_count": report.error_count,
                    "warn_count": report.warn_count,
                    "info_count": report.info_count,
                    "findings": [f.model_dump(mode="json") for f in report.findings],
                },
                ensure_ascii=False,
            )
        )
    else:
        console.print(
            f"[bold]run_id:[/bold] {report.run_id} | "
            f"[bold]schema:[/bold] {report.schema_version} | "
            f"[bold]ruleset:[/bold] {report.ruleset_version} | "
            f"[bold]ERROR={report.error_count} WARN={report.warn_count} INFO={report.info_count}[/bold]"
        )
        _render_findings_table(report.findings)
    if not report.passed_gate:
        raise typer.Exit(code=1)


@app.command("export-ags4")
def export_ags4_cmd(
    project_id: Annotated[str, typer.Argument(help="ID projektu w bazie SQLite")],
    output: Annotated[Path, typer.Argument(help="Ścieżka docelowa pliku .ags")],
    db: Annotated[Path, typer.Option("--db", help="Ścieżka do pliku SQLite")] = Path(
        "geobridge.sqlite"
    ),
    force: Annotated[
        bool, typer.Option("--force", help="Wymuś eksport mimo błędów QA (niezalecane)")
    ] = False,
) -> None:
    """Eksportuje projekt do formatu AGS4 (v4.1) po przejściu bramki QA."""
    _run_gated_export(
        db=db, project_id=project_id, output=output, force=force, label="AGS4", exporter=export_ags4
    )


@app.command("export-gpkg")
def export_gpkg_cmd(
    project_id: Annotated[str, typer.Argument(help="ID projektu w bazie SQLite")],
    output: Annotated[Path, typer.Argument(help="Ścieżka docelowa pliku .gpkg")],
    db: Annotated[Path, typer.Option("--db", help="Ścieżka do pliku SQLite")] = Path(
        "geobridge.sqlite"
    ),
    force: Annotated[
        bool, typer.Option("--force", help="Wymuś eksport mimo błędów QA (niezalecane)")
    ] = False,
) -> None:
    """Eksportuje projekt do OGC GeoPackage (.gpkg) po przejściu bramki QA."""
    _run_gated_export(
        db=db,
        project_id=project_id,
        output=output,
        force=force,
        label="GeoPackage",
        exporter=export_gpkg,
    )


@app.command("export-geojson")
def export_geojson_cmd(
    project_id: Annotated[str, typer.Argument(help="ID projektu w bazie SQLite")],
    output: Annotated[Path, typer.Argument(help="Ścieżka docelowa pliku .geojson")],
    db: Annotated[Path, typer.Option("--db", help="Ścieżka do pliku SQLite")] = Path(
        "geobridge.sqlite"
    ),
    force: Annotated[
        bool, typer.Option("--force", help="Wymuś eksport mimo błędów QA (niezalecane)")
    ] = False,
) -> None:
    """Eksportuje projekt do RFC 7946 GeoJSON (WGS84 / EPSG:4326) po przejściu bramki QA."""
    _run_gated_export(
        db=db,
        project_id=project_id,
        output=output,
        force=force,
        label="GeoJSON",
        exporter=export_geojson,
    )


@app.command("export-dxf")
def export_dxf_cmd(
    project_id: Annotated[str, typer.Argument(help="ID projektu w bazie SQLite")],
    output: Annotated[Path, typer.Argument(help="Ścieżka docelowa pliku .dxf")],
    db: Annotated[Path, typer.Option("--db", help="Ścieżka do pliku SQLite")] = Path(
        "geobridge.sqlite"
    ),
    force: Annotated[
        bool, typer.Option("--force", help="Wymuś eksport mimo błędów QA (niezalecane)")
    ] = False,
) -> None:
    """Eksportuje otwory i etykiety do ASCII DXF R12 (CAD) po przejściu bramki QA."""
    _run_gated_export(
        db=db, project_id=project_id, output=output, force=force, label="DXF", exporter=export_dxf
    )


@app.command("export-cards")
def export_cards_cmd(
    project_id: Annotated[str, typer.Argument(help="ID projektu w bazie SQLite")],
    output: Annotated[Path, typer.Argument(help="Ścieżka docelowa raportu HTML z kartami SVG")],
    db: Annotated[Path, typer.Option("--db", help="Ścieżka do pliku SQLite")] = Path(
        "geobridge.sqlite"
    ),
    force: Annotated[
        bool, typer.Option("--force", help="Wymuś eksport mimo błędów QA (niezalecane)")
    ] = False,
) -> None:
    """Generuje samodzielne karty otworów HTML z profilami SVG po przejściu bramki QA."""
    _run_gated_export(
        db=db,
        project_id=project_id,
        output=output,
        force=force,
        label="karty otworów HTML/SVG",
        exporter=export_borehole_cards_html,
    )


@app.command("export-report")
def export_report_cmd(
    project_id: Annotated[str, typer.Argument(help="ID projektu w bazie SQLite")],
    output: Annotated[Path, typer.Argument(help="Ścieżka docelowa raportu")],
    db: Annotated[Path, typer.Option("--db", help="Ścieżka do pliku SQLite")] = Path(
        "geobridge.sqlite"
    ),
    fmt: Annotated[str, typer.Option("--format", help="Format raportu: json lub md")] = "md",
) -> None:
    """Generuje raport audytowy QA w formacie JSON lub Markdown."""
    if fmt not in ("json", "md"):
        console.print(f"[red]Nieznany format raportu: {fmt} (dozwolone: json, md).[/red]")
        raise typer.Exit(code=2)

    store = SQLiteStore(db)
    bundle = _load_bundle_or_exit(store, project_id)
    report = _run_and_save_report(store, bundle)
    audit_log = store.list_audit_log(project_id)

    if fmt == "json":
        out = export_audit_report_json(report, output, project=bundle.project, audit_log=audit_log)
    else:
        out = export_audit_report_markdown(
            report, output, project=bundle.project, audit_log=audit_log
        )
    console.print(f"[green]Zapisano raport ({fmt}):[/green] {out}")


@app.command("propose-axis-swap")
def propose_axis_swap_cmd(
    project_id: Annotated[str, typer.Argument(help="ID projektu w bazie SQLite")],
    db: Annotated[Path, typer.Option("--db", help="Ścieżka do pliku SQLite")] = Path(
        "geobridge.sqlite"
    ),
) -> None:
    """Tworzy niezatwierdzone ChangeSety zamiany X/Y dla otworów z podejrzeniem zamiany osi."""
    store = SQLiteStore(db)
    bundle = _load_bundle_or_exit(store, project_id)
    report = QAEngine().run(bundle)
    proposals = propose_axis_swap_changesets(bundle, report.findings)
    if not proposals:
        console.print("[yellow]Brak kandydatów do zamiany osi X/Y.[/yellow]")
        return

    store.save_changesets(proposals)
    _render_changesets_table(proposals, f"Zaproponowane ChangeSety ({len(proposals)})")


@app.command("propose-unit-fix")
def propose_unit_fix_cmd(
    project_id: Annotated[str, typer.Argument(help="ID projektu w bazie SQLite")],
    db: Annotated[Path, typer.Option("--db", help="Ścieżka do pliku SQLite")] = Path(
        "geobridge.sqlite"
    ),
    factor: Annotated[
        float, typer.Option("--factor", help="Mnożnik przeliczeniowy (domyślnie 0.01 dla cm -> m)")
    ] = 0.01,
) -> None:
    """Tworzy niezatwierdzone ChangeSety przeliczające głębokości przy UNIT_MISMATCH_SUSPECT."""
    store = SQLiteStore(db)
    bundle = _load_bundle_or_exit(store, project_id)
    report = QAEngine().run(bundle)
    try:
        proposals = propose_unit_scale_changesets(bundle, report.findings, factor=factor)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=2) from exc

    if not proposals:
        console.print("[yellow]Brak interwałów zakwalifikowanych do korekty jednostek.[/yellow]")
        return

    store.save_changesets(proposals)
    _render_changesets_table(proposals, f"Zaproponowane korekty jednostek ({len(proposals)})")


@app.command("propose-eoh-sync")
def propose_eoh_sync_cmd(
    project_id: Annotated[str, typer.Argument(help="ID projektu w bazie SQLite")],
    db: Annotated[Path, typer.Option("--db", help="Ścieżka do pliku SQLite")] = Path(
        "geobridge.sqlite"
    ),
) -> None:
    """Tworzy niezatwierdzone ChangeSety wyrównujące depth_total otworu do maksymalnej warstwy/próbki."""
    store = SQLiteStore(db)
    bundle = _load_bundle_or_exit(store, project_id)
    report = QAEngine().run(bundle)
    proposals = propose_eoh_sync_changesets(bundle, report.findings)
    if not proposals:
        console.print("[yellow]Brak otworów wymagających synchronizacji depth_total.[/yellow]")
        return

    store.save_changesets(proposals)
    _render_changesets_table(proposals, f"Zaproponowane korekty depth_total ({len(proposals)})")


@app.command("changesets")
def changesets_cmd(
    project_id: Annotated[str, typer.Argument(help="ID projektu w bazie SQLite")],
    db: Annotated[Path, typer.Option("--db", help="Ścieżka do pliku SQLite")] = Path(
        "geobridge.sqlite"
    ),
    pending: Annotated[bool, typer.Option("--pending", help="Pokaż wyłącznie jeszcze niezastosowane")] = False,
    approved_only: Annotated[bool, typer.Option("--approved", help="Filtruj po zatwierdzonych")] = False,
    as_json: Annotated[bool, typer.Option("--json", help="Wypisz jako JSON")] = False,
) -> None:
    """Wyświetla zarejestrowane ChangeSety projektu."""
    store = SQLiteStore(db)
    _load_bundle_or_exit(store, project_id)
    items = store.list_changesets(
        project_id,
        approved=True if approved_only else None,
        unapplied_only=pending,
    )
    if as_json:
        typer.echo(json.dumps([cs.model_dump(mode="json") for cs in items], ensure_ascii=False))
        return
    if not items:
        console.print("[yellow]Brak ChangeSetów spełniających kryteria.[/yellow]")
        return
    _render_changesets_table(items, f"ChangeSety projektu {project_id} ({len(items)})")


@app.command("changeset-create")
def changeset_create_cmd(
    project_id: Annotated[str, typer.Argument(help="ID projektu")],
    table_name: Annotated[str, typer.Option("--table", help="Tabela: boreholes, lithology_intervals, sample_records")],
    record_key: Annotated[str, typer.Option("--record-key", help="Klucz rekordu (np. BH:5 lub BH-01)")],
    field_name: Annotated[str, typer.Option("--field", help="Nazwa pola modelu")],
    old_value: Annotated[str, typer.Option("--old-value", help="Dotychczasowa wartość")],
    new_value: Annotated[str, typer.Option("--new-value", help="Nowa wartość")],
    reason: Annotated[str, typer.Option("--reason", help="Uzasadnienie zmiany")],
    db: Annotated[Path, typer.Option("--db", help="Ścieżka do pliku SQLite")] = Path(
        "geobridge.sqlite"
    ),
) -> None:
    """Rejestruje nowy niezatwierdzony ChangeSet w bazie projektu."""
    if table_name not in ("boreholes", "lithology_intervals", "sample_records"):
        console.print(f"[red]Nieprawidłowa tabela: {table_name}[/red]")
        raise typer.Exit(code=2)

    store = SQLiteStore(db)
    _load_bundle_or_exit(store, project_id)
    cs = ChangeSet(
        project_id=project_id,
        table=table_name,  # type: ignore[arg-type]
        record_key=record_key,
        field_name=field_name,
        old_value=old_value,
        new_value=new_value,
        reason=reason,
        approved=False,
    )
    store.save_changesets([cs])
    console.print(f"[green]Zapisano ChangeSet:[/green] {cs.changeset_id}")


@app.command("changeset-approve")
def changeset_approve_cmd(
    changeset_id: Annotated[str, typer.Argument(help="ID ChangeSetu do zatwierdzenia")],
    db: Annotated[Path, typer.Option("--db", help="Ścieżka do pliku SQLite")] = Path(
        "geobridge.sqlite"
    ),
    actor: Annotated[str, typer.Option("--actor", help="Osoba zatwierdzająca")] = "reviewer",
) -> None:
    """Zatwierdza ChangeSet do wykonania (wymagane przed zmianą danych)."""
    store = SQLiteStore(db)
    try:
        cs = store.approve_changeset(changeset_id, actor=actor)
    except KeyError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    console.print(
        f"[green]Zatwierdzono ChangeSet {cs.changeset_id}[/green] "
        f"({cs.table}.{cs.record_key}.{cs.field_name}: {cs.old_value} -> {cs.new_value})"
    )


@app.command("changeset-apply")
def changeset_apply_cmd(
    project_id: Annotated[str, typer.Argument(help="ID projektu")],
    db: Annotated[Path, typer.Option("--db", help="Ścieżka do pliku SQLite")] = Path(
        "geobridge.sqlite"
    ),
    actor: Annotated[str, typer.Option("--actor", help="Osoba wykonująca aplikację")] = "reviewer",
) -> None:
    """Aplikuje wszystkie zatwierdzone, jeszcze niewykonane ChangeSety projektu."""
    store = SQLiteStore(db)
    try:
        entries = apply_project_changesets(store, project_id, actor=actor)
    except (KeyError, ValueError) as exc:
        console.print(f"[red]Błąd podczas aplikacji ChangeSetów: {exc}[/red]")
        raise typer.Exit(code=1) from exc

    if not entries:
        console.print("[yellow]Brak zatwierdzonych ChangeSetów do zastosowania.[/yellow]")
        return

    console.print(f"[green]Zastosowano {len(entries)} zmian(y) i zapisano w audit_log.[/green]")


@app.command("projects")
def projects_cmd(
    db: Annotated[Path, typer.Option("--db", help="Ścieżka do pliku SQLite")] = Path(
        "geobridge.sqlite"
    ),
    as_json: Annotated[bool, typer.Option("--json", help="Wypisz listę projektów jako JSON")] = False,
) -> None:
    """Wyświetla listę projektów zapisanych w pliku SQLite."""
    store = SQLiteStore(db)
    projects = store.list_projects()
    if as_json:
        typer.echo(json.dumps([p.model_dump(mode="json") for p in projects], ensure_ascii=False))
        return
    if not projects:
        console.print("[yellow]Brak projektów w bazie.[/yellow]")
        return

    table = Table(title=f"Projekty ({len(projects)})")
    table.add_column("project_id", overflow="fold")
    table.add_column("Nazwa", overflow="fold")
    table.add_column("EPSG", no_wrap=True)
    table.add_column("Jednostka", no_wrap=True)
    table.add_column("SHA-256 (skrót)", no_wrap=True)
    for p in projects:
        table.add_row(
            p.project_id,
            p.name,
            str(p.crs_epsg),
            p.depth_unit,
            p.source_sha256[:12] if p.source_sha256 else "-",
        )
    console.print(table)


@app.command("runs")
def runs_cmd(
    project_id: Annotated[str, typer.Argument(help="ID projektu w bazie SQLite")],
    db: Annotated[Path, typer.Option("--db", help="Ścieżka do pliku SQLite")] = Path(
        "geobridge.sqlite"
    ),
    as_json: Annotated[bool, typer.Option("--json", help="Wypisz jako JSON")] = False,
) -> None:
    """Wyświetla historię uruchomień audytów QA dla projektu."""
    store = SQLiteStore(db)
    _load_bundle_or_exit(store, project_id)
    runs = store.list_runs(project_id)
    if as_json:
        typer.echo(json.dumps([r.model_dump(mode="json") for r in runs], ensure_ascii=False))
        return
    if not runs:
        console.print("[yellow]Brak zapisanych audytów dla tego projektu.[/yellow]")
        return

    table = Table(title=f"Uruchomienia audytu {project_id} ({len(runs)})")
    table.add_column("run_id", overflow="fold")
    table.add_column("Czas", overflow="fold")
    table.add_column("Ruleset", no_wrap=True)
    table.add_column("ERROR", no_wrap=True)
    table.add_column("WARN", no_wrap=True)
    table.add_column("INFO", no_wrap=True)
    table.add_column("Gate", no_wrap=True)
    for r in runs:
        table.add_row(
            r.run_id,
            r.created_at.isoformat(),
            r.ruleset_version,
            str(r.error_count),
            str(r.warn_count),
            str(r.info_count),
            "PASSED" if r.passed_gate else "BLOCKED",
        )
    console.print(table)


@app.command("delete-project")
def delete_project_cmd(
    project_id: Annotated[str, typer.Argument(help="ID projektu do usunięcia")],
    db: Annotated[Path, typer.Option("--db", help="Ścieżka do pliku SQLite")] = Path(
        "geobridge.sqlite"
    ),
    yes: Annotated[bool, typer.Option("--yes", help="Potwierdź trwałe usunięcie projektu")] = False,
) -> None:
    """Usuwa projekt i wszystkie jego rekordy kaskadowo z bazy SQLite."""
    if not yes:
        console.print("[red]Wymagana flaga --yes aby trwale usunąć projekt.[/red]")
        raise typer.Exit(code=2)
    store = SQLiteStore(db)
    deleted = store.delete_project(project_id)
    if not deleted:
        console.print(f"[red]Nie znaleziono projektu: {project_id}[/red]")
        raise typer.Exit(code=1)
    console.print(f"[green]Usunięto projekt:[/green] {project_id}")


@app.command("diff")
def diff_cmd(
    project_id: Annotated[str, typer.Argument(help="ID projektu bazowego w SQLite")],
    new_source: Annotated[Path, typer.Argument(help="Nowy plik (.xlsx, .ags) lub katalog CSV do porównania")],
    db: Annotated[Path, typer.Option("--db", help="Ścieżka do pliku SQLite")] = Path(
        "geobridge.sqlite"
    ),
    report_md: Annotated[Path | None, typer.Option("--report-md", help="Zapisz raport diff jako Markdown")] = None,
    as_json: Annotated[bool, typer.Option("--json", help="Wypisz wynik porównania jako JSON")] = False,
) -> None:
    """Porównuje projekt zapisany w SQLite z nową rewizją pliku wejściowego."""
    if not new_source.exists():
        console.print(f"[red]Ścieżka nie istnieje: {new_source}[/red]")
        raise typer.Exit(code=1)

    store = SQLiteStore(db)
    old_bundle = _load_bundle_or_exit(store, project_id)
    crs = old_bundle.project.crs_epsg
    unit = old_bundle.project.depth_unit

    if new_source.is_dir():
        new_res = import_csv_dir(new_source, crs_epsg=crs, depth_unit=unit)
    elif new_source.suffix.lower() == ".ags":
        new_res = import_ags4(new_source, crs_epsg=crs, depth_unit=unit)
    elif new_source.suffix.lower() == ".xlsx":
        new_res = import_xlsx(new_source, crs_epsg=crs, depth_unit=unit)
    else:
        console.print(f"[red]Nieobsługiwany format do porównania: {new_source}[/red]")
        raise typer.Exit(code=2)

    diff = diff_bundles(old_bundle, new_res.bundle)
    if report_md is not None:
        report_md.parent.mkdir(parents=True, exist_ok=True)
        report_md.write_text(format_diff_markdown(diff), encoding="utf-8")

    if as_json:
        typer.echo(diff.model_dump_json(indent=2))
        return

    console.print(format_diff_markdown(diff))


@app.command("audit-log")
def audit_log_cmd(
    project_id: Annotated[str, typer.Argument(help="ID projektu")],
    db: Annotated[Path, typer.Option("--db", help="Ścieżka do pliku SQLite")] = Path(
        "geobridge.sqlite"
    ),
    as_json: Annotated[bool, typer.Option("--json", help="Wypisz dziennik jako JSON")] = False,
) -> None:
    """Wyświetla dziennik zmian (audit_log) dla projektu."""
    store = SQLiteStore(db)
    _load_bundle_or_exit(store, project_id)
    entries = store.list_audit_log(project_id)
    if as_json:
        typer.echo(json.dumps([e.model_dump(mode="json") for e in entries], ensure_ascii=False))
        return
    table = Table(title=f"Audit log projektu {project_id} ({len(entries)})")
    table.add_column("Czas", overflow="fold")
    table.add_column("Aktor", overflow="fold")
    table.add_column("Akcja", overflow="fold")
    table.add_column("Cel", overflow="fold")
    table.add_column("Zmiana", overflow="fold")
    table.add_column("Powód", overflow="fold")
    for e in entries:
        target = f"{e.table}:{e.record_key}" + (f".{e.field_name}" if e.field_name else "")
        diff = f"{e.old_value} -> {e.new_value}" if (e.old_value or e.new_value) else "-"
        table.add_row(
            e.timestamp.isoformat(),
            e.actor,
            e.action,
            target,
            diff,
            e.reason,
        )
    console.print(table)


def _ensure_utf8_streams() -> None:
    """Ensure stdout/stderr can emit Polish UTF-8 and Rich box characters on Windows (e.g. cp1252)."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        encoding = (getattr(stream, "encoding", "") or "").lower().replace("_", "-")
        if callable(reconfigure) and encoding not in {"utf-8", "utf8"}:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


def main() -> None:
    """CLI entrypoint initializing UTF-8 streams before Typer/Rich rendering."""
    _ensure_utf8_streams()
    app()
