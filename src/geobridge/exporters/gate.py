from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from geobridge.models import AuditFinding, DatasetBundle, Severity
from geobridge.qa.engine import QAEngine, QARunReport


class ExportBlockedError(RuntimeError):
    """Raised when the QA export gate blocks an export due to ERROR findings."""

    def __init__(self, report: QARunReport, message: str | None = None) -> None:
        self.report = report
        if message is None:
            error_codes = sorted(
                {f.code for f in report.findings if f.severity == Severity.ERROR}
            )
            sample = ", ".join(error_codes[:5])
            if len(error_codes) > 5:
                sample += f", ... (+{len(error_codes) - 5})"
            message = (
                f"Eksport zablokowany przez bramkę QA: wykryto {report.error_count} "
                f"błędów (kody: {sample or 'brak'})."
            )
        super().__init__(message)


@dataclass
class ExportResult:
    """Result returned by dataset exporters."""

    output_path: Path
    report: QARunReport
    row_counts: dict[str, int] = field(default_factory=dict)


def check_export_gate(
    bundle: DatasetBundle,
    *,
    extra_findings: Sequence[AuditFinding] = (),
    force: bool = False,
    engine: QAEngine | None = None,
) -> QARunReport:
    """Run QA validation, merge extra diagnostics, and enforce the export gate."""
    qa_engine = engine if engine is not None else QAEngine()
    report = qa_engine.run(bundle)
    if extra_findings:
        report.findings = [*extra_findings, *report.findings]
    if not force and not report.passed_gate:
        raise ExportBlockedError(report)
    return report
