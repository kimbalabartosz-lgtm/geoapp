from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from geobridge.models import (
    AuditFinding,
    AuditLogEntry,
    AuditRunMeta,
    Borehole,
    ChangeSet,
    DatasetBundle,
    InSituTest,
    LithologyInterval,
    ProjectMeta,
    SampleRecord,
    Severity,
    WaterObservation,
)
from geobridge.qa.engine import QARunReport

SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS project_meta (
    project_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    crs_epsg INTEGER NOT NULL,
    depth_unit TEXT NOT NULL,
    author TEXT NOT NULL,
    source_file TEXT NOT NULL,
    source_sha256 TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS boreholes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL REFERENCES project_meta(project_id) ON DELETE CASCADE,
    hole_id TEXT NOT NULL,
    x REAL,
    y REAL,
    z_collar REAL,
    depth_total REAL,
    crs_epsg INTEGER,
    status TEXT NOT NULL,
    source_row_ref TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS lithology_intervals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL REFERENCES project_meta(project_id) ON DELETE CASCADE,
    hole_id TEXT NOT NULL,
    depth_from REAL NOT NULL,
    depth_to REAL NOT NULL,
    lith_code TEXT NOT NULL,
    lith_description TEXT NOT NULL,
    moisture_state TEXT NOT NULL,
    consistency TEXT NOT NULL,
    source_row_ref TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sample_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL REFERENCES project_meta(project_id) ON DELETE CASCADE,
    hole_id TEXT NOT NULL,
    sample_id TEXT NOT NULL,
    depth_from REAL NOT NULL,
    depth_to REAL NOT NULL,
    sample_type TEXT NOT NULL,
    notes TEXT NOT NULL,
    source_row_ref TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS water_observations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL REFERENCES project_meta(project_id) ON DELETE CASCADE,
    hole_id TEXT NOT NULL,
    depth_water REAL NOT NULL,
    observation_type TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    notes TEXT NOT NULL,
    source_row_ref TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS insitu_tests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL REFERENCES project_meta(project_id) ON DELETE CASCADE,
    hole_id TEXT NOT NULL,
    test_type TEXT NOT NULL,
    depth_from REAL NOT NULL,
    depth_to REAL NOT NULL,
    value_summary TEXT NOT NULL,
    notes TEXT NOT NULL,
    source_row_ref TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_runs (
    run_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES project_meta(project_id) ON DELETE CASCADE,
    ruleset_version TEXT NOT NULL,
    schema_version TEXT NOT NULL,
    source_sha256 TEXT NOT NULL,
    error_count INTEGER NOT NULL,
    warn_count INTEGER NOT NULL,
    info_count INTEGER NOT NULL,
    passed_gate INTEGER NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_findings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    project_id TEXT NOT NULL REFERENCES project_meta(project_id) ON DELETE CASCADE,
    run_id TEXT NOT NULL,
    ruleset_version TEXT NOT NULL,
    severity TEXT NOT NULL,
    code TEXT NOT NULL,
    hole_id TEXT NOT NULL,
    table_name TEXT NOT NULL,
    row_ref TEXT NOT NULL,
    message TEXT NOT NULL,
    suggested_fix TEXT NOT NULL,
    requires_human_approval INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS changesets (
    changeset_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES project_meta(project_id) ON DELETE CASCADE,
    table_name TEXT NOT NULL,
    record_key TEXT NOT NULL,
    field_name TEXT NOT NULL,
    old_value TEXT NOT NULL,
    new_value TEXT NOT NULL,
    reason TEXT NOT NULL,
    approved INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    applied_at TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS audit_log (
    entry_id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL REFERENCES project_meta(project_id) ON DELETE CASCADE,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    table_name TEXT NOT NULL,
    record_key TEXT NOT NULL,
    field_name TEXT NOT NULL,
    old_value TEXT NOT NULL,
    new_value TEXT NOT NULL,
    reason TEXT NOT NULL,
    source_sha256 TEXT NOT NULL,
    timestamp TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_bh_project_hole ON boreholes(project_id, hole_id);
CREATE INDEX IF NOT EXISTS idx_lith_project_hole ON lithology_intervals(project_id, hole_id);
CREATE INDEX IF NOT EXISTS idx_samp_project_hole ON sample_records(project_id, hole_id);
CREATE INDEX IF NOT EXISTS idx_water_project_hole ON water_observations(project_id, hole_id);
CREATE INDEX IF NOT EXISTS idx_insitu_project_hole ON insitu_tests(project_id, hole_id);
CREATE INDEX IF NOT EXISTS idx_findings_project_run ON audit_findings(project_id, run_id);
CREATE INDEX IF NOT EXISTS idx_runs_project ON audit_runs(project_id, created_at);
CREATE INDEX IF NOT EXISTS idx_changesets_project ON changesets(project_id, approved);
"""


class SQLiteStore:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.executescript(SCHEMA_SQL)
            # Idempotent migration for databases created before applied_at existed
            cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(changesets)").fetchall()
            }
            if "applied_at" not in cols:
                conn.execute(
                    "ALTER TABLE changesets ADD COLUMN applied_at TEXT NOT NULL DEFAULT ''"
                )

    def _insert_audit_log(
        self, conn: sqlite3.Connection, entries: Iterable[AuditLogEntry]
    ) -> None:
        rows = [
            (
                e.entry_id,
                e.project_id,
                e.actor,
                e.action,
                e.table,
                e.record_key,
                e.field_name,
                e.old_value,
                e.new_value,
                e.reason,
                e.source_sha256,
                e.timestamp.isoformat(),
            )
            for e in entries
        ]
        conn.executemany(
            """
            INSERT INTO audit_log (
                entry_id, project_id, actor, action, table_name, record_key,
                field_name, old_value, new_value, reason, source_sha256, timestamp
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )

    @staticmethod
    def _row_to_project(row: sqlite3.Row) -> ProjectMeta:
        return ProjectMeta(
            project_id=row["project_id"],
            name=row["name"],
            crs_epsg=row["crs_epsg"],
            depth_unit=row["depth_unit"],
            author=row["author"],
            source_file=row["source_file"],
            source_sha256=row["source_sha256"],
            schema_version=row["schema_version"],
            created_at=row["created_at"],
        )

    def save_bundle(self, bundle: DatasetBundle, actor: str = "importer") -> None:
        proj = bundle.project
        audit_entry = AuditLogEntry(
            project_id=proj.project_id,
            actor=actor,
            action="IMPORT_BUNDLE",
            table="project_meta",
            record_key=proj.project_id,
            new_value=json.dumps(
                {
                    "boreholes": len(bundle.boreholes),
                    "lithology": len(bundle.lithology),
                    "samples": len(bundle.samples),
                    "water_observations": len(bundle.water_observations),
                    "insitu_tests": len(bundle.insitu_tests),
                }
            ),
            reason=f"Import z pliku {proj.source_file or 'in-memory'}",
            source_sha256=proj.source_sha256,
        )
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO project_meta (
                    project_id, name, crs_epsg, depth_unit, author,
                    source_file, source_sha256, schema_version, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(project_id) DO UPDATE SET
                    name=excluded.name,
                    crs_epsg=excluded.crs_epsg,
                    depth_unit=excluded.depth_unit,
                    author=excluded.author,
                    source_file=excluded.source_file,
                    source_sha256=excluded.source_sha256,
                    schema_version=excluded.schema_version
                """,
                (
                    proj.project_id,
                    proj.name,
                    proj.crs_epsg,
                    proj.depth_unit,
                    proj.author,
                    proj.source_file,
                    proj.source_sha256,
                    proj.schema_version,
                    proj.created_at.isoformat(),
                ),
            )

            conn.execute("DELETE FROM boreholes WHERE project_id = ?", (proj.project_id,))
            conn.execute("DELETE FROM lithology_intervals WHERE project_id = ?", (proj.project_id,))
            conn.execute("DELETE FROM sample_records WHERE project_id = ?", (proj.project_id,))
            conn.execute("DELETE FROM water_observations WHERE project_id = ?", (proj.project_id,))
            conn.execute("DELETE FROM insitu_tests WHERE project_id = ?", (proj.project_id,))

            conn.executemany(
                """
                INSERT INTO boreholes (
                    project_id, hole_id, x, y, z_collar, depth_total, crs_epsg, status, source_row_ref
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        proj.project_id,
                        b.hole_id,
                        b.x,
                        b.y,
                        b.z_collar,
                        b.depth_total,
                        b.crs_epsg,
                        b.status,
                        b.source_row_ref,
                    )
                    for b in bundle.boreholes
                ],
            )

            conn.executemany(
                """
                INSERT INTO lithology_intervals (
                    project_id, hole_id, depth_from, depth_to, lith_code,
                    lith_description, moisture_state, consistency, source_row_ref
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        proj.project_id,
                        itv.hole_id,
                        itv.depth_from,
                        itv.depth_to,
                        itv.lith_code,
                        itv.lith_description,
                        itv.moisture_state,
                        itv.consistency,
                        itv.source_row_ref,
                    )
                    for itv in bundle.lithology
                ],
            )

            conn.executemany(
                """
                INSERT INTO sample_records (
                    project_id, hole_id, sample_id, depth_from, depth_to,
                    sample_type, notes, source_row_ref
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        proj.project_id,
                        s.hole_id,
                        s.sample_id,
                        s.depth_from,
                        s.depth_to,
                        s.sample_type,
                        s.notes,
                        s.source_row_ref,
                    )
                    for s in bundle.samples
                ],
            )

            conn.executemany(
                """
                INSERT INTO water_observations (
                    project_id, hole_id, depth_water, observation_type,
                    observed_at, notes, source_row_ref
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        proj.project_id,
                        w.hole_id,
                        w.depth_water,
                        w.observation_type,
                        w.observed_at,
                        w.notes,
                        w.source_row_ref,
                    )
                    for w in bundle.water_observations
                ],
            )

            conn.executemany(
                """
                INSERT INTO insitu_tests (
                    project_id, hole_id, test_type, depth_from, depth_to,
                    value_summary, notes, source_row_ref
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        proj.project_id,
                        t.hole_id,
                        t.test_type,
                        t.depth_from,
                        t.depth_to,
                        t.value_summary,
                        t.notes,
                        t.source_row_ref,
                    )
                    for t in bundle.insitu_tests
                ],
            )

            self._insert_audit_log(conn, [audit_entry])

    def load_bundle(self, project_id: str) -> DatasetBundle:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM project_meta WHERE project_id = ?", (project_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Nie znaleziono projektu: {project_id}")

            project = self._row_to_project(row)

            boreholes = [
                Borehole(
                    hole_id=r["hole_id"],
                    x=r["x"],
                    y=r["y"],
                    z_collar=r["z_collar"],
                    depth_total=r["depth_total"],
                    crs_epsg=r["crs_epsg"],
                    status=r["status"],
                    source_row_ref=r["source_row_ref"],
                )
                for r in conn.execute(
                    "SELECT * FROM boreholes WHERE project_id = ? ORDER BY id", (project_id,)
                )
            ]

            lithology = [
                LithologyInterval(
                    hole_id=r["hole_id"],
                    depth_from=r["depth_from"],
                    depth_to=r["depth_to"],
                    lith_code=r["lith_code"],
                    lith_description=r["lith_description"],
                    moisture_state=r["moisture_state"],
                    consistency=r["consistency"],
                    source_row_ref=r["source_row_ref"],
                )
                for r in conn.execute(
                    "SELECT * FROM lithology_intervals WHERE project_id = ? ORDER BY id",
                    (project_id,),
                )
            ]

            samples = [
                SampleRecord(
                    hole_id=r["hole_id"],
                    sample_id=r["sample_id"],
                    depth_from=r["depth_from"],
                    depth_to=r["depth_to"],
                    sample_type=r["sample_type"],
                    notes=r["notes"],
                    source_row_ref=r["source_row_ref"],
                )
                for r in conn.execute(
                    "SELECT * FROM sample_records WHERE project_id = ? ORDER BY id", (project_id,)
                )
            ]

            water_observations = [
                WaterObservation(
                    hole_id=r["hole_id"],
                    depth_water=r["depth_water"],
                    observation_type=r["observation_type"],
                    observed_at=r["observed_at"],
                    notes=r["notes"],
                    source_row_ref=r["source_row_ref"],
                )
                for r in conn.execute(
                    "SELECT * FROM water_observations WHERE project_id = ? ORDER BY id",
                    (project_id,),
                )
            ]

            insitu_tests = [
                InSituTest(
                    hole_id=r["hole_id"],
                    test_type=r["test_type"],
                    depth_from=r["depth_from"],
                    depth_to=r["depth_to"],
                    value_summary=r["value_summary"],
                    notes=r["notes"],
                    source_row_ref=r["source_row_ref"],
                )
                for r in conn.execute(
                    "SELECT * FROM insitu_tests WHERE project_id = ? ORDER BY id",
                    (project_id,),
                )
            ]

        return DatasetBundle(
            project=project,
            boreholes=boreholes,
            lithology=lithology,
            samples=samples,
            water_observations=water_observations,
            insitu_tests=insitu_tests,
        )

    def list_projects(self) -> list[ProjectMeta]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM project_meta ORDER BY created_at DESC"
            ).fetchall()
        return [self._row_to_project(r) for r in rows]

    def delete_project(self, project_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM project_meta WHERE project_id = ?", (project_id,)
            )
            return cur.rowcount > 0

    def save_findings(
        self,
        project_id: str,
        run_id: str,
        ruleset_version: str,
        findings: Iterable[AuditFinding],
    ) -> None:
        rows = [
            (
                project_id,
                run_id,
                ruleset_version,
                f.severity.value,
                f.code,
                f.hole_id,
                f.table,
                f.row_ref,
                f.message,
                f.suggested_fix,
                1 if f.requires_human_approval else 0,
            )
            for f in findings
        ]
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO audit_findings (
                    project_id, run_id, ruleset_version, severity, code,
                    hole_id, table_name, row_ref, message, suggested_fix,
                    requires_human_approval
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )

    def save_report(self, report: QARunReport) -> None:
        finding_rows = [
            (
                report.project_id,
                report.run_id,
                report.ruleset_version,
                f.severity.value,
                f.code,
                f.hole_id,
                f.table,
                f.row_ref,
                f.message,
                f.suggested_fix,
                1 if f.requires_human_approval else 0,
            )
            for f in report.findings
        ]
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO audit_runs (
                    run_id, project_id, ruleset_version, schema_version,
                    source_sha256, error_count, warn_count, info_count,
                    passed_gate, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    report.run_id,
                    report.project_id,
                    report.ruleset_version,
                    report.schema_version,
                    report.source_sha256,
                    report.error_count,
                    report.warn_count,
                    report.info_count,
                    1 if report.passed_gate else 0,
                    report.created_at.isoformat(),
                ),
            )
            conn.execute(
                "DELETE FROM audit_findings WHERE project_id = ? AND run_id = ?",
                (report.project_id, report.run_id),
            )
            conn.executemany(
                """
                INSERT INTO audit_findings (
                    project_id, run_id, ruleset_version, severity, code,
                    hole_id, table_name, row_ref, message, suggested_fix,
                    requires_human_approval
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                finding_rows,
            )

    def list_runs(self, project_id: str) -> list[AuditRunMeta]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM audit_runs WHERE project_id = ? ORDER BY created_at DESC",
                (project_id,),
            ).fetchall()
        return [
            AuditRunMeta(
                run_id=r["run_id"],
                project_id=r["project_id"],
                ruleset_version=r["ruleset_version"],
                schema_version=r["schema_version"],
                source_sha256=r["source_sha256"],
                error_count=r["error_count"],
                warn_count=r["warn_count"],
                info_count=r["info_count"],
                passed_gate=bool(r["passed_gate"]),
                created_at=r["created_at"],
            )
            for r in rows
        ]

    def list_findings(self, project_id: str, run_id: str | None = None) -> list[AuditFinding]:
        query = "SELECT * FROM audit_findings WHERE project_id = ?"
        params: list[object] = [project_id]
        if run_id is not None:
            query += " AND run_id = ?"
            params.append(run_id)
        query += " ORDER BY id"

        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
        return [
            AuditFinding(
                severity=Severity(r["severity"]),
                code=r["code"],
                hole_id=r["hole_id"],
                table=r["table_name"],
                row_ref=r["row_ref"],
                message=r["message"],
                suggested_fix=r["suggested_fix"],
                requires_human_approval=bool(r["requires_human_approval"]),
            )
            for r in rows
        ]

    def save_changesets(self, changesets: Iterable[ChangeSet]) -> None:
        rows = [
            (
                cs.changeset_id,
                cs.project_id,
                cs.table,
                cs.record_key,
                cs.field_name,
                cs.old_value,
                cs.new_value,
                cs.reason,
                1 if cs.approved else 0,
                cs.created_at.isoformat(),
                cs.applied_at.isoformat() if cs.applied_at is not None else "",
            )
            for cs in changesets
        ]
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT OR REPLACE INTO changesets (
                    changeset_id, project_id, table_name, record_key, field_name,
                    old_value, new_value, reason, approved, created_at, applied_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )

    def list_changesets(
        self,
        project_id: str,
        *,
        approved: bool | None = None,
        unapplied_only: bool = False,
    ) -> list[ChangeSet]:
        query = "SELECT * FROM changesets WHERE project_id = ?"
        params: list[object] = [project_id]
        if approved is not None:
            query += " AND approved = ?"
            params.append(1 if approved else 0)
        if unapplied_only:
            query += " AND applied_at = ''"
        query += " ORDER BY created_at ASC"

        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
        return [
            ChangeSet(
                changeset_id=r["changeset_id"],
                project_id=r["project_id"],
                table=r["table_name"],
                record_key=r["record_key"],
                field_name=r["field_name"],
                old_value=r["old_value"],
                new_value=r["new_value"],
                reason=r["reason"],
                approved=bool(r["approved"]),
                created_at=r["created_at"],
                applied_at=r["applied_at"] or None,
            )
            for r in rows
        ]

    def approve_changeset(self, changeset_id: str, actor: str = "reviewer") -> ChangeSet:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM changesets WHERE changeset_id = ?", (changeset_id,)
            ).fetchone()
            if row is None:
                raise KeyError(f"Nie znaleziono ChangeSet: {changeset_id}")
            conn.execute(
                "UPDATE changesets SET approved = 1 WHERE changeset_id = ?",
                (changeset_id,),
            )
            proj_row = conn.execute(
                "SELECT source_sha256 FROM project_meta WHERE project_id = ?",
                (row["project_id"],),
            ).fetchone()
            source_sha = proj_row["source_sha256"] if proj_row is not None else ""
            self._insert_audit_log(
                conn,
                [
                    AuditLogEntry(
                        project_id=row["project_id"],
                        actor=actor,
                        action="APPROVE_CHANGESET",
                        table=row["table_name"],
                        record_key=row["record_key"],
                        field_name=row["field_name"],
                        old_value=row["old_value"],
                        new_value=row["new_value"],
                        reason=row["reason"],
                        source_sha256=source_sha,
                    )
                ],
            )
            updated = conn.execute(
                "SELECT * FROM changesets WHERE changeset_id = ?", (changeset_id,)
            ).fetchone()
        assert updated is not None
        return ChangeSet(
            changeset_id=updated["changeset_id"],
            project_id=updated["project_id"],
            table=updated["table_name"],
            record_key=updated["record_key"],
            field_name=updated["field_name"],
            old_value=updated["old_value"],
            new_value=updated["new_value"],
            reason=updated["reason"],
            approved=bool(updated["approved"]),
            created_at=updated["created_at"],
            applied_at=updated["applied_at"] or None,
        )

    def mark_changesets_applied(
        self,
        changeset_ids: Iterable[str],
        applied_at: datetime | None = None,
    ) -> None:
        ts = (applied_at or datetime.now(UTC)).isoformat()
        rows = [(ts, cid) for cid in changeset_ids]
        with self._connect() as conn:
            conn.executemany(
                "UPDATE changesets SET applied_at = ? WHERE changeset_id = ?",
                rows,
            )

    def append_audit_log(self, entries: Iterable[AuditLogEntry]) -> None:
        with self._connect() as conn:
            self._insert_audit_log(conn, entries)

    def list_audit_log(self, project_id: str) -> list[AuditLogEntry]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM audit_log WHERE project_id = ? ORDER BY timestamp ASC",
                (project_id,),
            ).fetchall()
        return [
            AuditLogEntry(
                entry_id=r["entry_id"],
                project_id=r["project_id"],
                actor=r["actor"],
                action=r["action"],
                table=r["table_name"],
                record_key=r["record_key"],
                field_name=r["field_name"],
                old_value=r["old_value"],
                new_value=r["new_value"],
                reason=r["reason"],
                source_sha256=r["source_sha256"],
                timestamp=r["timestamp"],
            )
            for r in rows
        ]
