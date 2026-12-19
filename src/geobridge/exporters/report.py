from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from geobridge.models import AuditLogEntry, ProjectMeta
from geobridge.qa.engine import QARunReport


def _md_cell(value: object) -> str:
    text = str(value)
    return text.replace("|", "\\|").replace("\r\n", " ").replace("\n", " ").replace("\r", " ")


def export_audit_report_json(
    report: QARunReport,
    output_path: Path,
    *,
    project: ProjectMeta | None = None,
    audit_log: Sequence[AuditLogEntry] = (),
) -> Path:
    """Export a QA audit report and optional project/audit log metadata as JSON."""
    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    payload: dict[str, Any] = {
        "run_id": report.run_id,
        "project_id": report.project_id,
        "schema_version": report.schema_version,
        "ruleset_version": report.ruleset_version,
        "source_sha256": report.source_sha256,
        "created_at": report.created_at.isoformat(),
        "passed_gate": report.passed_gate,
        "counts": {
            "error_count": report.error_count,
            "warn_count": report.warn_count,
            "info_count": report.info_count,
            "total": len(report.findings),
        },
        "project": project.model_dump(mode="json") if project is not None else None,
        "findings": [finding.model_dump(mode="json") for finding in report.findings],
        "audit_log": [entry.model_dump(mode="json") for entry in audit_log],
    }

    out_path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return out_path


def export_audit_report_markdown(
    report: QARunReport,
    output_path: Path,
    *,
    project: ProjectMeta | None = None,
    audit_log: Sequence[AuditLogEntry] = (),
) -> Path:
    """Export a QA audit report and optional project/audit log metadata as Markdown."""
    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    gate_status = "PASSED" if report.passed_gate else "BLOCKED"
    lines: list[str] = [
        "# GeoBridge QA Audit Report",
        "",
        "## Metadata",
        "",
        f"- **run_id**: `{report.run_id}`",
        f"- **project_id**: `{report.project_id}`",
        f"- **schema_version**: `{report.schema_version}`",
        f"- **ruleset_version**: `{report.ruleset_version}`",
        f"- **source_sha256**: `{report.source_sha256}`",
        f"- **created_at**: `{report.created_at.isoformat()}`",
        f"- **passed_gate**: `{report.passed_gate}` ({gate_status})",
    ]

    if project is not None:
        lines.extend(
            [
                f"- **project_name**: {project.name}",
                f"- **crs_epsg**: `EPSG:{project.crs_epsg}`",
                f"- **depth_unit**: `{project.depth_unit}`",
                f"- **author**: {project.author}",
                f"- **source_file**: `{project.source_file}`",
            ]
        )

    lines.extend(
        [
            "",
            "## Summary Counts",
            "",
            "| Metric | Count |",
            "| --- | ---: |",
            f"| ERROR | {report.error_count} |",
            f"| WARN | {report.warn_count} |",
            f"| INFO | {report.info_count} |",
            f"| Total findings | {len(report.findings)} |",
            "",
            "## Findings",
            "",
        ]
    )

    if not report.findings:
        lines.append("_No QA findings reported._")
    else:
        lines.extend(
            [
                "| Severity | Code | Hole ID | Table | Row Ref | Message | Suggested Fix |",
                "| --- | --- | --- | --- | --- | --- | --- |",
            ]
        )
        for finding in report.findings:
            lines.append(
                "| "
                + " | ".join(
                    [
                        _md_cell(finding.severity.value),
                        _md_cell(finding.code),
                        _md_cell(finding.hole_id),
                        _md_cell(finding.table),
                        _md_cell(finding.row_ref),
                        _md_cell(finding.message),
                        _md_cell(finding.suggested_fix),
                    ]
                )
                + " |"
            )

    lines.extend(["", "## Audit Log", ""])
    if not audit_log:
        lines.append("_No audit log entries recorded._")
    else:
        lines.extend(
            [
                "| Timestamp | Actor | Action | Table | Record Key | Field | Old Value | New Value | Reason | Source SHA256 |",
                "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
            ]
        )
        for entry in audit_log:
            lines.append(
                "| "
                + " | ".join(
                    [
                        _md_cell(entry.timestamp.isoformat()),
                        _md_cell(entry.actor),
                        _md_cell(entry.action),
                        _md_cell(entry.table),
                        _md_cell(entry.record_key),
                        _md_cell(entry.field_name),
                        _md_cell(entry.old_value),
                        _md_cell(entry.new_value),
                        _md_cell(entry.reason),
                        _md_cell(entry.source_sha256),
                    ]
                )
                + " |"
            )

    lines.append("")
    out_path.write_text("\n".join(lines), encoding="utf-8")
    return out_path
