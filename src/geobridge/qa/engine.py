from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from uuid import uuid4

from geobridge.models import (
    RULESET_VERSION,
    SCHEMA_VERSION,
    AuditFinding,
    AuditRunMeta,
    DatasetBundle,
    Severity,
)
from geobridge.qa.rules import DEFAULT_RULES, QAOptions

QARule = Callable[[DatasetBundle, QAOptions], list[AuditFinding]]


@dataclass
class QARunReport:
    run_id: str
    project_id: str
    ruleset_version: str
    source_sha256: str
    schema_version: str = SCHEMA_VERSION
    findings: list[AuditFinding] = field(default_factory=list)
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    @property
    def error_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == Severity.ERROR)

    @property
    def warn_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == Severity.WARN)

    @property
    def info_count(self) -> int:
        return sum(1 for f in self.findings if f.severity == Severity.INFO)

    @property
    def passed_gate(self) -> bool:
        return self.error_count == 0

    def to_meta(self) -> AuditRunMeta:
        return AuditRunMeta(
            run_id=self.run_id,
            project_id=self.project_id,
            ruleset_version=self.ruleset_version,
            schema_version=self.schema_version,
            source_sha256=self.source_sha256,
            error_count=self.error_count,
            warn_count=self.warn_count,
            info_count=self.info_count,
            passed_gate=self.passed_gate,
            created_at=self.created_at,
        )


class QAEngine:
    def __init__(
        self,
        rules: tuple[QARule, ...] = DEFAULT_RULES,
        options: QAOptions | None = None,
        ruleset_version: str = RULESET_VERSION,
    ) -> None:
        self.rules = rules
        self.options = options or QAOptions()
        self.ruleset_version = ruleset_version

    def run(self, bundle: DatasetBundle) -> QARunReport:
        run_id = str(uuid4())
        findings: list[AuditFinding] = []
        for rule in self.rules:
            findings.extend(rule(bundle, self.options))

        return QARunReport(
            run_id=run_id,
            project_id=bundle.project.project_id,
            ruleset_version=self.ruleset_version,
            source_sha256=bundle.project.source_sha256,
            schema_version=bundle.project.schema_version,
            findings=findings,
        )
