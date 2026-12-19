from __future__ import annotations

import math
from collections import Counter, defaultdict
from dataclasses import dataclass
from statistics import median

from geobridge.models import (
    POLISH_CRS_BOUNDS,
    AuditFinding,
    Borehole,
    DatasetBundle,
    LithologyInterval,
    Severity,
)

CONTROL_CHARS = {chr(code) for code in range(0, 32) if code not in (9, 10, 13)} | {chr(127)}
MOJIBAKE_MARKERS = ("Ã", "Å", "Ä", "Â", "\ufffd")

KNOWN_LITHOLOGY_CODES: frozenset[str] = frozenset(
    {
        # PN-B-02480 / polskie symbole gruntów i skał
        "G",
        "GP",
        "GZ",
        "GΠ",
        "GPZ",
        "GL",
        "PG",
        "PS",
        "PD",
        "PR",
        "PO",
        "Ż",
        "ŻG",
        "Z",
        "ZG",
        "I",
        "IP",
        "IS",
        "IΠ",
        "IL",
        "PY",
        "Π",
        "ΠP",
        "N",
        "NB",
        "NN",
        "NM",
        "T",
        "GB",
        "K",
        "KW",
        "R",
        "KO",
        "W",
        "M",
        # PN-EN ISO 14688 (symbole międzynarodowe)
        "SA",
        "SI",
        "CL",
        "GR",
        "CO",
        "BO",
        "OR",
        "PT",
        "MG",
        "F",
        "S",
        "C",
    }
)


@dataclass(frozen=True)
class QAOptions:
    gap_tolerance_m: float = 0.05
    depth_epsilon_m: float = 1e-6
    unit_mismatch_ratio: float = 20.0
    cluster_outlier_m: float = 80_000.0
    cluster_swap_match_m: float = 30_000.0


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


def rule_crs_cluster_axis_swap(bundle: DatasetBundle, opts: QAOptions) -> list[AuditFinding]:
    """Wykrywa zamianę osi X/Y w części wspólnej EPSG:2180 przez porównanie z medianą innych otworów."""
    findings: list[AuditFinding] = []
    default_epsg = bundle.project.crs_epsg
    by_epsg: dict[int, list[Borehole]] = defaultdict(list)

    for bh in bundle.boreholes:
        if bh.x is None or bh.y is None:
            continue
        epsg = bh.crs_epsg if bh.crs_epsg is not None else default_epsg
        bounds = POLISH_CRS_BOUNDS.get(epsg)
        if bounds is None:
            continue
        min_x, max_x, min_y, max_y = bounds
        if (min_x <= bh.x <= max_x) and (min_y <= bh.y <= max_y):
            by_epsg[epsg].append(bh)

    for epsg, group in by_epsg.items():
        if len(group) < 3:
            continue
        for idx, bh in enumerate(group):
            assert bh.x is not None and bh.y is not None
            others = [other for j, other in enumerate(group) if j != idx]
            med_x = median(o.x for o in others if o.x is not None)
            med_y = median(o.y for o in others if o.y is not None)
            dist_orig = math.hypot(bh.x - med_x, bh.y - med_y)
            dist_swapped = math.hypot(bh.y - med_x, bh.x - med_y)
            if dist_orig > opts.cluster_outlier_m and dist_swapped < opts.cluster_swap_match_m:
                findings.append(
                    AuditFinding(
                        severity=Severity.WARN,
                        code="CRS_CLUSTER_AXIS_SWAP_SUSPECT",
                        hole_id=bh.hole_id,
                        table="boreholes",
                        row_ref=bh.source_row_ref,
                        message=(
                            f"Otwór {bh.hole_id} (EPSG:{epsg}) jest oddalony o {dist_orig / 1000.0:.1f} km "
                            f"od skupiska projektu, a po zamianie osi X/Y odległość spada do {dist_swapped / 1000.0:.1f} km. "
                            "Wykryto możliwą zamianę osi X/Y."
                        ),
                        suggested_fix="Zweryfikuj kolejność X/Y dla tego otworu lub użyj propose-axis-swap.",
                    )
                )
    return findings


def rule_elevation_plausibility(bundle: DatasetBundle, _: QAOptions) -> list[AuditFinding]:
    findings: list[AuditFinding] = []
    default_epsg = bundle.project.crs_epsg
    for bh in bundle.boreholes:
        if bh.z_collar is None:
            continue
        epsg = bh.crs_epsg if bh.crs_epsg is not None else default_epsg
        if epsg not in POLISH_CRS_BOUNDS:
            continue
        if bh.z_collar < -5.0 or bh.z_collar > 2500.0:
            findings.append(
                AuditFinding(
                    severity=Severity.WARN,
                    code="ELEVATION_OUT_OF_RANGE",
                    hole_id=bh.hole_id,
                    table="boreholes",
                    row_ref=bh.source_row_ref,
                    message=(
                        f"Otwór {bh.hole_id}: rzędna terenu z_collar={bh.z_collar} wykracza poza "
                        "typowy zakres dla Polski (-5..2500 m n.p.m.)."
                    ),
                    suggested_fix="Sprawdź jednostkę rzędnej lub mapowanie kolumny z_collar.",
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

    for obs in bundle.water_observations:
        if obs.depth_water < 0.0:
            findings.append(
                AuditFinding(
                    severity=Severity.ERROR,
                    code="DEPTH_NEGATIVE_OR_ZERO",
                    hole_id=obs.hole_id,
                    table="water_observations",
                    row_ref=obs.source_row_ref,
                    message=f"Obserwacja wody ({obs.depth_water}) w {obs.hole_id}: ujemna głębokość.",
                    suggested_fix="Popraw głębokość zwierciadła wody na wartość >= 0.",
                )
            )

    for test in bundle.insitu_tests:
        if test.depth_from < 0.0 or test.depth_to < test.depth_from:
            findings.append(
                AuditFinding(
                    severity=Severity.ERROR,
                    code="DEPTH_NEGATIVE_OR_ZERO",
                    hole_id=test.hole_id,
                    table="insitu_tests",
                    row_ref=test.source_row_ref,
                    message=f"Badanie {test.test_type} ({test.depth_from}-{test.depth_to}): nieprawidłowy zakres głębokości.",
                    suggested_fix="Popraw głębokości badania polowego.",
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

    for obs in bundle.water_observations:
        eoh = eoh_by_hole.get(obs.hole_id)
        if eoh is not None and obs.depth_water > eoh + eps:
            findings.append(
                AuditFinding(
                    severity=Severity.ERROR,
                    code="DEPTH_EXCEEDS_EOH",
                    hole_id=obs.hole_id,
                    table="water_observations",
                    row_ref=obs.source_row_ref,
                    message=f"Zwierciadło wody ({obs.depth_water}) przekracza głębokość końcową otworu ({eoh}).",
                    suggested_fix="Zweryfikuj głębokość wody lub depth_total otworu.",
                )
            )

    for test in bundle.insitu_tests:
        eoh = eoh_by_hole.get(test.hole_id)
        if eoh is not None and test.depth_to > eoh + eps:
            findings.append(
                AuditFinding(
                    severity=Severity.ERROR,
                    code="DEPTH_EXCEEDS_EOH",
                    hole_id=test.hole_id,
                    table="insitu_tests",
                    row_ref=test.source_row_ref,
                    message=f"Badanie {test.test_type} ({test.depth_to}) przekracza głębokość końcową otworu ({eoh}).",
                    suggested_fix="Zweryfikuj głębokość badania lub depth_total otworu.",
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


def rule_sample_outside_lithology(bundle: DatasetBundle, opts: QAOptions) -> list[AuditFinding]:
    """Sprawdza, czy próbki mieszczą się w opisanych interwałach litologicznych danego otworu."""
    findings: list[AuditFinding] = []
    eps = opts.depth_epsilon_m * _unit_scale(bundle)
    by_hole: dict[str, list[LithologyInterval]] = defaultdict(list)
    for interval in bundle.lithology:
        if interval.depth_to > interval.depth_from:
            by_hole[interval.hole_id].append(interval)

    merged_by_hole: dict[str, list[tuple[float, float]]] = {}
    for hole_id, intervals in by_hole.items():
        ordered = sorted(intervals, key=lambda x: (x.depth_from, x.depth_to))
        merged: list[tuple[float, float]] = []
        for itv in ordered:
            if not merged or itv.depth_from > merged[-1][1] + eps:
                merged.append((itv.depth_from, itv.depth_to))
            else:
                merged[-1] = (merged[-1][0], max(merged[-1][1], itv.depth_to))
        merged_by_hole[hole_id] = merged

    for sample in bundle.samples:
        spans = merged_by_hole.get(sample.hole_id)
        if not spans:
            continue
        covered = any(
            start - eps <= sample.depth_from and sample.depth_to <= end + eps
            for start, end in spans
        )
        if not covered:
            findings.append(
                AuditFinding(
                    severity=Severity.WARN,
                    code="SAMPLE_OUTSIDE_LITHOLOGY",
                    hole_id=sample.hole_id,
                    table="sample_records",
                    row_ref=sample.source_row_ref,
                    message=(
                        f"Próbka {sample.sample_id} ({sample.depth_from}-{sample.depth_to}) "
                        f"w {sample.hole_id} nie mieści się w żadnym opisanym interwale litologicznym."
                    ),
                    suggested_fix="Uzupełnij brakującą warstwę litologiczną lub skoryguj głębokość próbki.",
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

    for obs in bundle.water_observations:
        if obs.hole_id not in known_holes:
            findings.append(
                AuditFinding(
                    severity=Severity.ERROR,
                    code="ORPHAN_CHILD_RECORD",
                    hole_id=obs.hole_id,
                    table="water_observations",
                    row_ref=obs.source_row_ref,
                    message=f"Obserwacja wody wskazuje na nieistniejący otwór: {obs.hole_id}.",
                    suggested_fix="Dodaj otwór do tabeli boreholes lub popraw hole_id.",
                )
            )

    for test in bundle.insitu_tests:
        if test.hole_id not in known_holes:
            findings.append(
                AuditFinding(
                    severity=Severity.ERROR,
                    code="ORPHAN_CHILD_RECORD",
                    hole_id=test.hole_id,
                    table="insitu_tests",
                    row_ref=test.source_row_ref,
                    message=f"Badanie {test.test_type} wskazuje na nieistniejący otwór: {test.hole_id}.",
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

    for obs in bundle.water_observations:
        for field_name, val in (("observed_at", obs.observed_at), ("notes", obs.notes)):
            issue = _find_bad_text(val)
            if issue:
                findings.append(
                    AuditFinding(
                        severity=Severity.ERROR,
                        code="ENCODING_OR_CTRL_CHARS",
                        hole_id=obs.hole_id,
                        table="water_observations",
                        row_ref=obs.source_row_ref,
                        message=f"Pole {field_name} zawiera {issue}.",
                        suggested_fix="Zapisz plik wejściowy w UTF-8 i usuń znaki sterujące.",
                    )
                )

    for test in bundle.insitu_tests:
        for field_name, val in (("value_summary", test.value_summary), ("notes", test.notes)):
            issue = _find_bad_text(val)
            if issue:
                findings.append(
                    AuditFinding(
                        severity=Severity.ERROR,
                        code="ENCODING_OR_CTRL_CHARS",
                        hole_id=test.hole_id,
                        table="insitu_tests",
                        row_ref=test.source_row_ref,
                        message=f"Pole {field_name} zawiera {issue}.",
                        suggested_fix="Zapisz plik wejściowy w UTF-8 i usuń znaki sterujące.",
                    )
                )
    return findings


def rule_lith_code_unknown(bundle: DatasetBundle, _: QAOptions) -> list[AuditFinding]:
    """Opcjonalna reguła (INFO) sprawdzająca kod litologii wg PN-B-02480 i ISO 14688."""
    findings: list[AuditFinding] = []
    for interval in bundle.lithology:
        raw = interval.lith_code.strip()
        if not raw:
            continue
        # Akceptuj kody złożone (np. "Ps/G", "G+Ps") jeśli wszystkie tokeny są znane
        parts = [p.strip().upper() for p in raw.replace("+", "/").split("/") if p.strip()]
        if not parts or any(p not in KNOWN_LITHOLOGY_CODES for p in parts):
            findings.append(
                AuditFinding(
                    severity=Severity.INFO,
                    code="LITH_CODE_UNRECOGNIZED",
                    hole_id=interval.hole_id,
                    table="lithology_intervals",
                    row_ref=interval.source_row_ref,
                    message=(
                        f"Kod litologii '{raw}' w {interval.hole_id} "
                        "nie znajduje się w podstawowym słowniku PN-B-02480 / ISO 14688."
                    ),
                    suggested_fix="Zweryfikuj symbol gruntu lub użyj własnego słownika projektu.",
                )
            )
    return findings


DEFAULT_RULES = (
    rule_bh_missing_coords,
    rule_crs_out_of_bounds,
    rule_crs_cluster_axis_swap,
    rule_elevation_plausibility,
    rule_depth_negative_or_zero,
    rule_depth_exceeds_eoh,
    rule_interval_overlap,
    rule_interval_gap,
    rule_sample_outside_lithology,
    rule_duplicate_hole_id,
    rule_duplicate_sample_id,
    rule_unit_mismatch_suspect,
    rule_orphan_child_record,
    rule_empty_lith_description,
    rule_encoding_or_ctrl_chars,
)

EXTENDED_RULES = (*DEFAULT_RULES, rule_lith_code_unknown)
