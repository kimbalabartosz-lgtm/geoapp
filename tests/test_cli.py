from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from geobridge.cli import app
from geobridge.importers import export_template_xlsx
from geobridge.models import (
    Borehole,
    DatasetBundle,
    LithologyInterval,
    ProjectMeta,
    SampleRecord,
)
from geobridge.storage.sqlite_store import SQLiteStore
from tests.fixtures.dirty_bundle import build_dirty_bundle

runner = CliRunner()


def _clean_bundle() -> DatasetBundle:
    return DatasetBundle(
        project=ProjectMeta(
            project_id="proj-cli-clean",
            name="Linia kolejowa CLI",
            crs_epsg=2180,
            depth_unit="m",
            author="qa_tester",
        ),
        boreholes=[
            Borehole(
                hole_id="BH-01",
                x=520_120.5,
                y=638_410.2,
                z_collar=112.4,
                depth_total=5.0,
                crs_epsg=2180,
                status="COMPLETED",
            )
        ],
        lithology=[
            LithologyInterval(
                hole_id="BH-01",
                depth_from=0.0,
                depth_to=2.0,
                lith_code="G",
                lith_description="Glina piaszczysta",
            ),
            LithologyInterval(
                hole_id="BH-01",
                depth_from=2.0,
                depth_to=5.0,
                lith_code="Ps",
                lith_description="Piasek średni",
            ),
        ],
        samples=[
            SampleRecord(
                hole_id="BH-01",
                sample_id="S-01",
                depth_from=1.0,
                depth_to=1.5,
                sample_type="NNS",
                notes="Próbka OK",
            )
        ],
    )


def test_cli_end_to_end_clean_import_audit_and_export(tmp_path: Path) -> None:
    xlsx_path = tmp_path / "clean.xlsx"
    db_path = tmp_path / "project.sqlite"
    ags_path = tmp_path / "out.ags"
    gpkg_path = tmp_path / "out.gpkg"
    json_path = tmp_path / "report.json"
    md_path = tmp_path / "report.md"

    export_template_xlsx(_clean_bundle(), xlsx_path)

    res_imp = runner.invoke(
        app,
        [
            "import-xlsx",
            str(xlsx_path),
            "--db",
            str(db_path),
            "--project-id",
            "proj-cli-1",
            "--name",
            "CLI Clean",
            "--strict",
        ],
    )
    assert res_imp.exit_code == 0, res_imp.output

    res_audit = runner.invoke(
        app,
        [
            "audit",
            "proj-cli-1",
            "--db",
            str(db_path),
            "--report-json",
            str(json_path),
            "--report-md",
            str(md_path),
        ],
    )
    assert res_audit.exit_code == 0, res_audit.output
    assert json_path.exists() and md_path.exists()
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert payload["passed_gate"] is True
    assert payload["counts"]["error_count"] == 0

    res_ags = runner.invoke(
        app,
        ["export-ags4", "proj-cli-1", str(ags_path), "--db", str(db_path)],
    )
    assert res_ags.exit_code == 0, res_ags.output
    assert ags_path.exists()

    res_gpkg = runner.invoke(
        app,
        ["export-gpkg", "proj-cli-1", str(gpkg_path), "--db", str(db_path)],
    )
    assert res_gpkg.exit_code == 0, res_gpkg.output
    assert gpkg_path.exists()

    res_projects = runner.invoke(app, ["projects", "--db", str(db_path)])
    assert res_projects.exit_code == 0
    assert "proj-cli-1" in res_projects.output


def test_cli_dirty_blocks_export_and_remediates_axis_swap(tmp_path: Path) -> None:
    db_path = tmp_path / "dirty.sqlite"
    ags_path = tmp_path / "blocked.ags"
    gpkg_path = tmp_path / "blocked.gpkg"

    store = SQLiteStore(db_path)
    swapped_bundle = DatasetBundle(
        project=ProjectMeta(
            project_id="proj-swap",
            name="Zamienione osie",
            crs_epsg=2177,
        ),
        boreholes=[
            Borehole(
                hole_id="BH-SWAP",
                x=6_450_000.0,
                y=5_780_000.0,
                z_collar=98.0,
                depth_total=4.0,
                crs_epsg=2177,
                status="COMPLETED",
                source_row_ref="BH:2",
            )
        ],
    )
    store.save_bundle(swapped_bundle, actor="test")

    res_blocked = runner.invoke(
        app,
        ["export-ags4", "proj-swap", str(ags_path), "--db", str(db_path)],
    )
    assert res_blocked.exit_code == 1
    assert not ags_path.exists()

    res_gpkg_blocked = runner.invoke(
        app,
        ["export-gpkg", "proj-swap", str(gpkg_path), "--db", str(db_path)],
    )
    assert res_gpkg_blocked.exit_code == 1
    assert not gpkg_path.exists()

    # Propose -> approve -> apply -> audit -> export
    res_prop = runner.invoke(
        app,
        ["propose-axis-swap", "proj-swap", "--db", str(db_path)],
    )
    assert res_prop.exit_code == 0, res_prop.output

    changesets = store.list_changesets("proj-swap", approved=False)
    assert len(changesets) == 2
    for cs in changesets:
        res_app = runner.invoke(
            app,
            ["changeset-approve", cs.changeset_id, "--db", str(db_path), "--actor", "lead"],
        )
        assert res_app.exit_code == 0, res_app.output

    res_apply = runner.invoke(
        app,
        ["changeset-apply", "proj-swap", "--db", str(db_path), "--actor", "lead"],
    )
    assert res_apply.exit_code == 0, res_apply.output

    res_audit = runner.invoke(app, ["audit", "proj-swap", "--db", str(db_path)])
    assert res_audit.exit_code == 0, res_audit.output

    res_ags = runner.invoke(
        app,
        ["export-ags4", "proj-swap", str(ags_path), "--db", str(db_path)],
    )
    assert res_ags.exit_code == 0, res_ags.output
    assert ags_path.exists()

    res_log = runner.invoke(app, ["audit-log", "proj-swap", "--db", str(db_path), "--json"])
    assert res_log.exit_code == 0
    actions = {entry["action"] for entry in json.loads(res_log.output)}
    assert {"IMPORT_BUNDLE", "APPROVE_CHANGESET", "APPLY_CHANGESET"}.issubset(actions)


def test_cli_import_csv_and_template_xlsx(tmp_path: Path) -> None:
    tpl = tmp_path / "tpl.xlsx"
    res_tpl = runner.invoke(app, ["template-xlsx", str(tpl)])
    assert res_tpl.exit_code == 0, res_tpl.output
    assert tpl.exists()

    csv_dir = tmp_path / "csv_in"
    csv_dir.mkdir()
    (csv_dir / "boreholes.csv").write_text(
        "hole_id;x;y;z_collar;depth_total;crs_epsg;status\n"
        "BH-1;520000;640000;110,5;6,0;2180;COMPLETED\n",
        encoding="utf-8",
    )
    (csv_dir / "lithology.csv").write_text(
        "hole_id;depth_from;depth_to;lith_code;lith_description\n"
        "BH-1;0;6;G;Glina\n",
        encoding="utf-8",
    )
    db_path = tmp_path / "csv.sqlite"
    res_csv = runner.invoke(
        app,
        ["import-csv", str(csv_dir), "--db", str(db_path), "--project-id", "proj-csv", "--strict"],
    )
    assert res_csv.exit_code == 0, res_csv.output

    rep_path = tmp_path / "rep.md"
    res_rep = runner.invoke(
        app,
        ["export-report", "proj-csv", str(rep_path), "--db", str(db_path), "--format", "md"],
    )
    assert res_rep.exit_code == 0, res_rep.output
    assert "proj-csv" in rep_path.read_text(encoding="utf-8")


def test_cli_dirty_bundle_strict_import_fails_and_force_exports(tmp_path: Path) -> None:
    xlsx_path = tmp_path / "dirty.xlsx"
    db_path = tmp_path / "dirty_imp.sqlite"
    ags_path = tmp_path / "forced.ags"

    dirty = build_dirty_bundle().model_copy(deep=True)
    # XML/xlsx nie dopuszcza znaku sterującego \x07 — zastępujemy markerem mojibake (również łapie ENCODING_OR_CTRL_CHARS)
    for itv in dirty.lithology:
        itv.lith_description = itv.lith_description.replace("\x07", "Ã")
    export_template_xlsx(dirty, xlsx_path)
    res = runner.invoke(
        app,
        [
            "import-xlsx",
            str(xlsx_path),
            "--db",
            str(db_path),
            "--project-id",
            "proj-dirty-cli",
            "--strict",
        ],
    )
    assert res.exit_code == 1

    res_force = runner.invoke(
        app,
        [
            "export-ags4",
            "proj-dirty-cli",
            str(ags_path),
            "--db",
            str(db_path),
            "--force",
        ],
    )
    assert res_force.exit_code == 0, res_force.output
    assert ags_path.exists()


def test_cli_import_type_error_blocks_subsequent_export(tmp_path: Path) -> None:
    csv_dir = tmp_path / "bad_csv"
    csv_dir.mkdir()
    (csv_dir / "boreholes.csv").write_text(
        "hole_id,x,y,z_collar,depth_total,crs_epsg,status\n"
        "BH-1,520000,640000,110.0,5.0,2180,COMPLETED\n",
        encoding="utf-8",
    )
    (csv_dir / "lithology.csv").write_text(
        "hole_id,depth_from,depth_to,lith_code,lith_description\n"
        "BH-1,0.0,5.0,G,Glina\n"
        "BH-1,bad_num,6.0,Ps,Piasek\n",
        encoding="utf-8",
    )
    db_path = tmp_path / "bad_imp.sqlite"
    ags_path = tmp_path / "blocked.ags"

    res_imp = runner.invoke(
        app,
        ["import-csv", str(csv_dir), "--db", str(db_path), "--project-id", "proj-bad-imp"],
    )
    assert res_imp.exit_code == 0, res_imp.output

    res_exp = runner.invoke(
        app,
        ["export-ags4", "proj-bad-imp", str(ags_path), "--db", str(db_path)],
    )
    assert res_exp.exit_code == 1
    assert "IMPORT_TYPE_ERROR" in res_exp.output
    assert not ags_path.exists()
