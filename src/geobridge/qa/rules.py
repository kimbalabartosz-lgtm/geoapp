from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass

from geobridge.models import (
    POLISH_CRS_BOUNDS,
    AuditFinding,
    DatasetBundle,
    LithologyInterval,
    Severity,
)

CONTROL_CHARS = {chr(code) for code in range(0, 32) if code not in (9, 10, 13)} | {chr(127)}
MOJIBAKE_MARKERS = ("Ã", "Å", "Ä", "Â", "\ufffd")


@dataclass(frozen=True)
class QAOptions:
    gap_tolerance_m: float = 0.05
    depth_epsilon_m: float = 1e-6
    unit_mismatch_ratio: float = 20.0


def _unit_scale(bundle: DatasetBundle) -> float:
    return 100.0 if bundle.project.depth_unit == "cm" else 1.0


def _find_bad_text(text: str) -> str | None:
    for ch in text:
        if ch in CONTROL_CHARS:
            return f"znak sterujący U+{ord(ch):04X}"
    for marker in MOJIBAKE_MARKERS:
        if marker in text:
            return f"podejrzenie uszkodzonego kodowania ({marker})"
    return None


def _matching_polish_epsg_zones(x: float, y: float, exclude_epsg: int) -> list[int]:
    matches: list[int] = []
    for candidate_epsg, (min_x, max_x, min_y, max_y) in POLISH_CRS_BOUNDS.items():
        if candidate_epsg == exclude_epsg:
            continue
        if min_x <= x <= max_x and min_y <= y <= max_y:
            matches.append(candidate_epsg)
    return matches


def rule_bh_missing_coords(bundle: DatasetBundle, _: QAOptions) -> list[AuditFinding]:
    findings: list[AuditFinding] = []
    for bh in bundle.boreholes:
        missing: list[str] = []
        if bh.x is None:
            missing.append("x")
        if bh.y is None:
            missing.append("y")
        if bh.z_collar is None:
            missing.append("z_collar")
        if missing:
            findings.append(
                AuditFinding(
                    severity=Severity.ERROR,
                    code="BH_MISSING_COORDS",
                    hole_id=bh.hole_id,
                    table="boreholes",
                    row_ref=bh.source_row_ref,
                    message=f"Otwór {bh.hole_id}: brak współrzędnych/rzędnej ({', '.join(missing)}).",
                    suggested_fix="Uzupełnij brakujące współrzędne z karty otworu lub tabeli geodezyjnej.",
                )
            )
    return findings


def rule_crs_out_of_bounds(bundle: DatasetBundle, _: QAOptions) -> list[AuditFinding]:
    findings: list[AuditFinding] = []
    default_epsg = bundle.project.crs_epsg

    for bh in bundle.boreholes:
        if bh.x is None or bh.y is None:
            continue
        epsg = bh.crs_epsg if bh.crs_epsg is not None else default_epsg

        # Wykrycie stopni geograficznych zamiast metrów
        if -180.0 <= bh.x <= 180.0 and -180.0 <= bh.y <= 180.0 and epsg in POLISH_CRS_BOUNDS:
            findings.append(
                AuditFinding(
                    severity=Severity.ERROR,
                    code="CRS_OUT_OF_BOUNDS",
                    hole_id=bh.hole_id,
                    table="boreholes",
                    row_ref=bh.source_row_ref,
                    message=f"Otwór {bh.hole_id}: współrzędne ({bh.x}, {bh.y}) wyglądają na stopnie, a EPSG={epsg} wymaga metrów.",
                    suggested_fix=f"Przelicz współrzędne do EPSG:{epsg} lub skoryguj metadane CRS.",
                )
            )
            continue

        bounds = POLISH_CRS_BOUNDS.get(epsg)
        if bounds is None:
            continue

        min_x, max_x, min_y, max_y = bounds
        in_expected = (min_x <= bh.x <= max_x) and (min_y <= bh.y <= max_y)
        if not in_expected:
            swapped = (min_x <= bh.y <= max_x) and (min_y <= bh.x <= max_y)
            other_zones = _matching_polish_epsg_zones(bh.x, bh.y, exclude_epsg=epsg)
            if swapped:
                hint = "Wykryto możliwą zamianę osi X/Y (Northing/Easting) — zweryfikuj kolejność kolumn."
            elif other_zones:
                zones_str = ", ".join(f"EPSG:{z}" for z in other_zones)
                hint = f"Współrzędne pasują do innego układu polskiego ({zones_str}) — zweryfikuj metadane CRS."
            else:
                hint = f"Sprawdź zgodność współrzędnych z zakresem EPSG:{epsg}."
            findings.append(
                AuditFinding(
                    severity=Severity.ERROR,
                    code="CRS_OUT_OF_BOUNDS",
                    hole_id=bh.hole_id,
                    table="boreholes",
                    row_ref=bh.source_row_ref,
                    message=f"Otwór {bh.hole_id}: współrzędne ({bh.x}, {bh.y}) poza zakresem EPSG:{epsg}. {hint}",
                    suggested_fix=hint,
                )
            )
    return findings


def rule_depth_negative_or_zero(bundle: DatasetBundle, opts: QAOptions) -> list[AuditFinding]:
    findings: list[AuditFinding] = []
    eps = opts.depth_epsilon_m * _unit_scale(bundle)

    for bh in bundle.boreholes:
        if bh.depth_total is not None and bh.depth_total <= 0.0:
            findings.append(
                AuditFinding(
                    severity=Severity.ERROR,
                    code="DEPTH_NEGATIVE_OR_ZERO",
                    hole_id=bh.hole_id,
                    table="boreholes",
                    row_ref=bh.source_row_ref,
                    message=f"Otwór {bh.hole_id}: ujemna lub zerowa głębokość końcowa ({bh.depth_total}).",
                    suggested_fix="Popraw depth_total otworu na wartość dodatnią.",
                )
            )

    for interval in bundle.lithology:
        if interval.depth_from < 0.0 or interval.depth_to <= 0.0:
            findings.append(
                AuditFinding(
                    severity=Severity.ERROR,
                    code="DEPTH_NEGATIVE_OR_ZERO",
                    hole_id=interval.hole_id,
                    table="lithology_intervals",
                    row_ref=interval.source_row_ref,
                    message=f"Interwał {interval.depth_from}-{interval.depth_to}: ujemna lub zerowa głębokość.",
                    suggested_fix="Zweryfikuj znak i jednostkę głębokości w arkuszu źródłowym.",
                )
            )
        elif interval.depth_to <= interval.depth_from + eps:
            findings.append(
                AuditFinding(
                    severity=Severity.ERROR,
                    code="DEPTH_NEGATIVE_OR_ZERO",
                    hole_id=interval.hole_id,
                    table="lithology_intervals",
                    row_ref=interval.source_row_ref,
                    message=f"Interwał {interval.depth_from}-{interval.depth_to}: depth_to <= depth_from.",
                    suggested_fix="Popraw granice interwału lub kolejność kolumn od/do.",
                )
            )

    for sample in bundle.samples:
        if sample.depth_from < 0.0 or sample.depth_to < sample.depth_from:
            findings.append(
                AuditFinding(
                    severity=Severity.ERROR,
                    code="DEPTH_NEGATIVE_OR_ZERO",
                    hole_id=sample.hole_id,
                    table="sample_records",
                    row_ref=sample.source_row_ref,
                    message=f"Próbka {sample.sample_id} ({sample.depth_from}-{sample.depth_to}): nieprawidłowy zakres głębokości.",
                    suggested_fix="Popraw głębokości próbki przed eksportem.",
                )
            )
    return findings


def rule_depth_exceeds_eoh(bundle: DatasetBundle, opts: QAOptions) -> list[AuditFinding]:
    findings: list[AuditFinding] = []
    eps = opts.depth_epsilon_m * _unit_scale(bundle)
    eoh_by_hole: dict[str, float] = {
        bh.hole_id: bh.depth_total for bh in bundle.boreholes if bh.depth_total is not None
    }

    for interval in bundle.lithology:
        eoh = eoh_by_hole.get(interval.hole_id)
        if eoh is not None and interval.depth_to > eoh + eps:
            findings.append(
                AuditFinding(
                    severity=Severity.ERROR,
                    code="DEPTH_EXCEEDS_EOH",
                    hole_id=interval.hole_id,
                    table="lithology_intervals",
                    row_ref=interval.source_row_ref,
                    message=f"Interwał {interval.depth_from}-{interval.depth_to} przekracza głębokość końcową otworu ({eoh}).",
                    suggested_fix="Zaktualizuj depth_total otworu lub skoryguj depth_to interwału.",
                )
            )

    for sample in bundle.samples:
        eoh = eoh_by_hole.get(sample.hole_id)
        if eoh is not None and sample.depth_to > eoh + eps:
            findings.append(
                AuditFinding(
                    severity=Severity.ERROR,
                    code="DEPTH_EXCEEDS_EOH",
                    hole_id=sample.hole_id,
                    table="sample_records",
                    row_ref=sample.source_row_ref,
                    message=f"Próbka {sample.sample_id} ({sample.depth_to}) przekracza głębokość końcową otworu ({eoh}).",
                    suggested_fix="Zweryfikuj głębokość poboru próbki lub depth_total otworu.",
                )
            )
    return findings


def rule_interval_overlap(bundle: DatasetBundle, opts: QAOptions) -> list[AuditFinding]:
    findings: list[AuditFinding] = []
    eps = opts.depth_epsilon_m * _unit_scale(bundle)
    by_hole: dict[str, list[LithologyInterval]] = defaultdict(list)
    for interval in bundle.lithology:
        by_hole[interval.hole_id].append(interval)

    for hole_id, intervals in by_hole.items():
        ordered = sorted(intervals, key=lambda x: (x.depth_from, x.depth_to))
        if not ordered:
            continue
        furthest = ordered[0]
        for curr in ordered[1:]:
            if curr.depth_from < furthest.depth_to - eps:
                findings.append(
                    AuditFinding(
                        severity=Severity.ERROR,
                        code="INTERVAL_OVERLAP",
                        hole_id=hole_id,
                        table="lithology_intervals",
                        row_ref=f"{furthest.source_row_ref}|{curr.source_row_ref}",
                        message=(
                            f"Nakładanie interwałów w {hole_id}: "
                            f"[{furthest.depth_from}, {furthest.depth_to}] i [{curr.depth_from}, {curr.depth_to}]."
                        ),
                        suggested_fix="Ustal wspólną granicę interwałów po zatwierdzeniu profilu.",
                    )
                )
            if curr.depth_to > furthest.depth_to:
                furthest = curr
    return findings


def rule_interval_gap(bundle: DatasetBundle, opts: QAOptions) -> list[AuditFinding]:
    findings: list[AuditFinding] = []
    gap_tol = opts.gap_tolerance_m * _unit_scale(bundle)
    unit = bundle.project.depth_unit
    eoh_by_hole: dict[str, float] = {
        bh.hole_id: bh.depth_total for bh in bundle.boreholes if bh.depth_total is not None
    }
    by_hole: dict[str, list[LithologyInterval]] = defaultdict(list)
    for interval in bundle.lithology:
        by_hole[interval.hole_id].append(interval)

    for hole_id, intervals in by_hole.items():
        ordered = sorted(intervals, key=lambda x: (x.depth_from, x.depth_to))
        if not ordered:
            continue
        if ordered[0].depth_from > gap_tol:
            findings.append(
                AuditFinding(
                    severity=Severity.WARN,
                    code="INTERVAL_GAP",
                    hole_id=hole_id,
                    table="lithology_intervals",
                    row_ref=ordered[0].source_row_ref,
                    message=f"Luka od 0.0 do {ordered[0].depth_from} w otworze {hole_id}.",
                    suggested_fix="Dodaj brakujący interwał przypowierzchniowy lub potwierdź nadkład.",
                )
            )
        furthest = ordered[0]
        for curr in ordered[1:]:
            gap = curr.depth_from - furthest.depth_to
            if gap > gap_tol:
                findings.append(
                    AuditFinding(
                        severity=Severity.WARN,
                        code="INTERVAL_GAP",
                        hole_id=hole_id,
                        table="lithology_intervals",
                        row_ref=f"{furthest.source_row_ref}|{curr.source_row_ref}",
                        message=f"Luka {gap:.3f} {unit} między {furthest.depth_to} a {curr.depth_from} w otworze {hole_id}.",
                        suggested_fix="Sprawdź, czy nie pominięto warstwy litologicznej.",
                    )
                )
            if curr.depth_to > furthest.depth_to:
                furthest = curr

        eoh = eoh_by_hole.get(hole_id)
        if eoh is not None and eoh > 0.0 and (eoh - furthest.depth_to) > gap_tol:
            trailing_gap = eoh - furthest.depth_to
            findings.append(
                AuditFinding(
                    severity=Severity.WARN,
                    code="INTERVAL_GAP",
                    hole_id=hole_id,
                    table="lithology_intervals",
                    row_ref=furthest.source_row_ref,
                    message=(
                        f"Niepełny profil w otworze {hole_id}: luka {trailing_gap:.3f} {unit} "
                        f"od {furthest.depth_to} do głębokości końcowej {eoh}."
                    ),
                    suggested_fix="Uzupełnij brakującą warstwę spągową lub zweryfikuj depth_total.",
                )
            )
    return findings


def rule_duplicate_hole_id(bundle: DatasetBundle, _: QAOptions) -> list[AuditFinding]:
    counts = Counter(bh.hole_id for bh in bundle.boreholes)
    return [
        AuditFinding(
            severity=Severity.ERROR,
            code="DUPLICATE_HOLE_ID",
            hole_id=hole_id,
            table="boreholes",
            row_ref="",
            message=f"Zduplikowany identyfikator otworu: {hole_id} (wystąpień: {cnt}).",
            suggested_fix="Ujednolić identyfikatory otworów lub scal duplikaty.",
        )
        for hole_id, cnt in counts.items()
        if cnt > 1
    ]


def rule_duplicate_sample_id(bundle: DatasetBundle, _: QAOptions) -> list[AuditFinding]:
    counts = Counter((s.hole_id, s.sample_id) for s in bundle.samples)
    findings: list[AuditFinding] = []
    for (hole_id, sample_id), cnt in counts.items():
        if cnt > 1:
            findings.append(
                AuditFinding(
                    severity=Severity.ERROR,
                    code="DUPLICATE_SAMPLE_ID",
                    hole_id=hole_id,
                    table="sample_records",
                    row_ref="",
                    message=f"Zduplikowana próbka {sample_id} w otworze {hole_id} (wystąpień: {cnt}).",
                    suggested_fix="Nadaj unikalne sample_id dla każdej próbki.",
                )
            )
    return findings


def rule_unit_mismatch_suspect(bundle: DatasetBundle, opts: QAOptions) -> list[AuditFinding]:
    findings: list[AuditFinding] = []
    lengths = [
        interval.depth_to - interval.depth_from
        for interval in bundle.lithology
        if interval.depth_to > interval.depth_from
    ]
    if len(lengths) >= 2:
        med = sorted(lengths)[len(lengths) // 2]
        if med > 0:
            for interval in bundle.lithology:
                span = interval.depth_to - interval.depth_from
                if span > 0 and (
                    span / med >= opts.unit_mismatch_ratio
                    or med / span >= opts.unit_mismatch_ratio
                ):
                    findings.append(
                        AuditFinding(
                            severity=Severity.WARN,
                            code="UNIT_MISMATCH_SUSPECT",
                            hole_id=interval.hole_id,
                            table="lithology_intervals",
                            row_ref=interval.source_row_ref,
                            message=(
                                f"Podejrzenie mieszania jednostek w {interval.hole_id}: "
                                f"miąższość {span:.3f} vs mediana {med:.3f}."
                            ),
                            suggested_fix="Sprawdź, czy część wartości nie jest podana w cm zamiast m.",
                        )
                    )
    return findings


def rule_orphan_child_record(bundle: DatasetBundle, _: QAOptions) -> list[AuditFinding]:
    known_holes = {bh.hole_id for bh in bundle.boreholes}
    findings: list[AuditFinding] = []

    for interval in bundle.lithology:
        if interval.hole_id not in known_holes:
            findings.append(
                AuditFinding(
                    severity=Severity.ERROR,
                    code="ORPHAN_CHILD_RECORD",
                    hole_id=interval.hole_id,
                    table="lithology_intervals",
                    row_ref=interval.source_row_ref,
                    message=f"Interwał litologiczny wskazuje na nieistniejący otwór: {interval.hole_id}.",
                    suggested_fix="Dodaj otwór do tabeli boreholes lub popraw hole_id.",
                )
            )

    for sample in bundle.samples:
        if sample.hole_id not in known_holes:
            findings.append(
                AuditFinding(
                    severity=Severity.ERROR,
                    code="ORPHAN_CHILD_RECORD",
                    hole_id=sample.hole_id,
                    table="sample_records",
                    row_ref=sample.source_row_ref,
                    message=f"Próbka {sample.sample_id} wskazuje na nieistniejący otwór: {sample.hole_id}.",
                    suggested_fix="Dodaj otwór do tabeli boreholes lub popraw hole_id.",
                )
            )
    return findings


def rule_empty_lith_description(bundle: DatasetBundle, _: QAOptions) -> list[AuditFinding]:
    findings: list[AuditFinding] = []
    for interval in bundle.lithology:
        if not interval.lith_code.strip() and not interval.lith_description.strip():
            findings.append(
                AuditFinding(
                    severity=Severity.WARN,
                    code="EMPTY_LITH_DESCRIPTION",
                    hole_id=interval.hole_id,
                    table="lithology_intervals",
                    row_ref=interval.source_row_ref,
                    message=f"Interwał {interval.depth_from}-{interval.depth_to} w {interval.hole_id}: brak kodu i opisu litologii.",
                    suggested_fix="Uzupełnij lith_code lub lith_description na podstawie karty otworu.",
                )
            )
    return findings


def rule_encoding_or_ctrl_chars(bundle: DatasetBundle, _: QAOptions) -> list[AuditFinding]:
    findings: list[AuditFinding] = []

    for field_name, val in (("name", bundle.project.name), ("author", bundle.project.author)):
        issue = _find_bad_text(val)
        if issue:
            findings.append(
                AuditFinding(
                    severity=Severity.ERROR,
                    code="ENCODING_OR_CTRL_CHARS",
                    hole_id="",
                    table="project_meta",
                    row_ref=bundle.project.project_id,
                    message=f"Pole projektu {field_name} zawiera {issue}.",
                    suggested_fix="Zapisz metadane projektu w UTF-8 i usuń znaki sterujące.",
                )
            )

    for bh in bundle.boreholes:
        for field_name, val in (("hole_id", bh.hole_id), ("status", bh.status)):
            issue = _find_bad_text(val)
            if issue:
                findings.append(
                    AuditFinding(
                        severity=Severity.ERROR,
                        code="ENCODING_OR_CTRL_CHARS",
                        hole_id=bh.hole_id,
                        table="boreholes",
                        row_ref=bh.source_row_ref,
                        message=f"Pole {field_name} zawiera {issue}.",
                        suggested_fix="Zapisz plik wejściowy w UTF-8 i usuń znaki sterujące.",
                    )
                )

    for interval in bundle.lithology:
        for field_name, val in (
            ("lith_code", interval.lith_code),
            ("lith_description", interval.lith_description),
            ("moisture_state", interval.moisture_state),
            ("consistency", interval.consistency),
        ):
            issue = _find_bad_text(val)
            if issue:
                findings.append(
                    AuditFinding(
                        severity=Severity.ERROR,
                        code="ENCODING_OR_CTRL_CHARS",
                        hole_id=interval.hole_id,
                        table="lithology_intervals",
                        row_ref=interval.source_row_ref,
                        message=f"Pole {field_name} zawiera {issue}.",
                        suggested_fix="Zapisz plik wejściowy w UTF-8 i usuń znaki sterujące.",
                    )
                )

    for sample in bundle.samples:
        for field_name, val in (
            ("sample_id", sample.sample_id),
            ("sample_type", sample.sample_type),
            ("notes", sample.notes),
        ):
            issue = _find_bad_text(val)
            if issue:
                findings.append(
                    AuditFinding(
                        severity=Severity.ERROR,
                        code="ENCODING_OR_CTRL_CHARS",
                        hole_id=sample.hole_id,
                        table="sample_records",
                        row_ref=sample.source_row_ref,
                        message=f"Pole {field_name} zawiera {issue}.",
                        suggested_fix="Zapisz plik wejściowy w UTF-8 i usuń znaki sterujące.",
                    )
                )
    return findings


DEFAULT_RULES = (
    rule_bh_missing_coords,
    rule_crs_out_of_bounds,
    rule_depth_negative_or_zero,
    rule_depth_exceeds_eoh,
    rule_interval_overlap,
    rule_interval_gap,
    rule_duplicate_hole_id,
    rule_duplicate_sample_id,
    rule_unit_mismatch_suspect,
    rule_orphan_child_record,
    rule_empty_lith_description,
    rule_encoding_or_ctrl_chars,
)
