from __future__ import annotations

import html
import math
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path

from geobridge.exporters.gate import ExportResult, check_export_gate
from geobridge.exporters.gpkg import write_text_atomic
from geobridge.models import (
    AuditFinding,
    Borehole,
    DatasetBundle,
    InSituTest,
    LithologyInterval,
    SampleRecord,
    WaterObservation,
)
from geobridge.qa.engine import QAEngine

_LITHOLOGY_COLORS: dict[str, str] = {
    # Sands
    "PS": "#f6e08b",
    "PD": "#fae89e",
    "PR": "#f2cf66",
    "PO": "#f5dc82",
    "SA": "#f6e08b",
    "P": "#f6e08b",
    # Gravels / Coarse
    "Ż": "#e6b87d",
    "ŻG": "#dba668",
    "Z": "#e6b87d",
    "ZG": "#dba668",
    "GR": "#e6b87d",
    "CO": "#d9a268",
    "BO": "#cc9156",
    # Clays / Loams
    "G": "#c9966b",
    "GP": "#d6a87c",
    "GZ": "#bf885a",
    "GΠ": "#c49674",
    "GPZ": "#cf9c74",
    "GL": "#b88258",
    "CL": "#c9966b",
    # Silts
    "PY": "#c8cfa0",
    "Π": "#c8cfa0",
    "ΠP": "#d2d8ae",
    "SI": "#c8cfa0",
    "PG": "#d9d8a0",
    # Heavy clays
    "I": "#94a3b8",
    "IP": "#a3b1c2",
    "IS": "#8a99ad",
    "IΠ": "#9aa8ba",
    "IL": "#8291a6",
    "C": "#94a3b8",
    # Organic / Peat
    "T": "#78716c",
    "NM": "#8c8279",
    "OR": "#78716c",
    "PT": "#78716c",
    "GB": "#6b645e",
    # Fills
    "N": "#cbd5e1",
    "NB": "#cbd5e1",
    "NN": "#cbd5e1",
    "MG": "#cbd5e1",
    # Rock
    "K": "#a8a29e",
    "KW": "#a8a29e",
    "R": "#a8a29e",
    "KO": "#b5afa9",
    "W": "#d6d3d1",
    "M": "#c7c3be",
}

_FALLBACK_LITH_COLOR = "#e2e8f0"


def _esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def _lith_color(interval: LithologyInterval) -> str:
    code = interval.lith_code.strip().upper()
    if code in _LITHOLOGY_COLORS:
        return _LITHOLOGY_COLORS[code]
    desc = interval.lith_description.lower()
    if "piasek" in desc or "sand" in desc:
        return "#f6e08b"
    if "żwir" in desc or "zwir" in desc or "gravel" in desc:
        return "#e6b87d"
    if "glina" in desc or "clay" in desc:
        return "#c9966b"
    if "pył" in desc or "pyl" in desc or "silt" in desc:
        return "#c8cfa0"
    if "ił" in desc or "il " in desc:
        return "#94a3b8"
    if "torf" in desc or "namuł" in desc or "peat" in desc:
        return "#78716c"
    if "nasyp" in desc or "fill" in desc:
        return "#cbd5e1"
    return _FALLBACK_LITH_COLOR


def _fmt_opt(value: float | None, unit: str = "") -> str:
    if value is None:
        return "—"
    suffix = f" {unit}" if unit else ""
    return f"{value:g}{suffix}"


def _compute_max_depth(
    bh: Borehole,
    lithology: Sequence[LithologyInterval],
    samples: Sequence[SampleRecord],
    waters: Sequence[WaterObservation],
    insitus: Sequence[InSituTest],
) -> float:
    candidates: list[float] = []
    if bh.depth_total is not None and bh.depth_total > 0:
        candidates.append(bh.depth_total)
    candidates.extend(max(itv.depth_from, itv.depth_to) for itv in lithology)
    candidates.extend(max(smp.depth_from, smp.depth_to) for smp in samples)
    candidates.extend(obs.depth_water for obs in waters)
    candidates.extend(max(tst.depth_from, tst.depth_to) for tst in insitus)
    positive = [c for c in candidates if math.isfinite(c) and c > 0]
    return max(positive) if positive else 1.0


def _nice_depth_step(max_depth: float) -> float:
    raw_step = max_depth / 6.0
    for step in (0.5, 1.0, 2.0, 5.0, 10.0, 20.0, 50.0, 100.0, 200.0, 500.0):
        if step >= raw_step:
            return step
    return max(1.0, round(raw_step))


def _render_borehole_svg(
    bh: Borehole,
    lithology: Sequence[LithologyInterval],
    samples: Sequence[SampleRecord],
    waters: Sequence[WaterObservation],
    insitus: Sequence[InSituTest],
    depth_unit: str,
) -> str:
    max_depth = _compute_max_depth(bh, lithology, samples, waters, insitus)
    svg_w = 820
    top_pad = 34.0
    bottom_pad = 24.0
    plot_h = max(240.0, min(480.0, max_depth * 28.0))
    svg_h = top_pad + plot_h + bottom_pad

    def y_of(depth: float) -> float:
        clamped = max(0.0, min(depth, max_depth))
        return top_pad + (clamped / max_depth) * plot_h

    parts: list[str] = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {svg_w} {svg_h:.1f}" '
        f'width="100%" class="profile-svg" role="img" '
        f'aria-label="Profil geotechniczny {_esc(bh.hole_id)}">',
        '<rect x="0" y="0" width="100%" height="100%" fill="#ffffff" rx="6" />',
        # Column headers
        f'<text x="48" y="18" text-anchor="end" class="svg-hdr">Głęb. [{_esc(depth_unit)}]</text>',
        '<text x="122" y="18" text-anchor="middle" class="svg-hdr">Litologia</text>',
        '<text x="200" y="18" text-anchor="start" class="svg-hdr">Opis warstw</text>',
        '<text x="530" y="18" text-anchor="start" class="svg-hdr">Próbki</text>',
        '<text x="665" y="18" text-anchor="start" class="svg-hdr">Badania in-situ</text>',
        # Depth axis line
        f'<line x1="54" y1="{top_pad:.1f}" x2="54" y2="{top_pad + plot_h:.1f}" '
        'stroke="#64748b" stroke-width="1.2" />',
        # Lithology column frame
        f'<rect x="66" y="{top_pad:.1f}" width="112" height="{plot_h:.1f}" '
        'fill="#f8fafc" stroke="#cbd5e1" stroke-width="1" />',
    ]

    # Depth scale ticks
    step = _nice_depth_step(max_depth)
    ticks: list[float] = []
    cur = 0.0
    while cur < max_depth - 1e-9:
        ticks.append(round(cur, 6))
        cur += step
    ticks.append(max_depth)
    for tick in ticks:
        ty = y_of(tick)
        parts.append(
            f'<line x1="48" y1="{ty:.2f}" x2="54" y2="{ty:.2f}" '
            'stroke="#64748b" stroke-width="1" />'
        )
        parts.append(
            f'<line x1="66" y1="{ty:.2f}" x2="806" y2="{ty:.2f}" '
            'stroke="#f1f5f9" stroke-width="1" />'
        )
        parts.append(
            f'<text x="45" y="{ty + 3.5:.2f}" text-anchor="end" class="svg-tick">'
            f"{tick:g}</text>"
        )

    # Lithology rectangles + descriptions
    for itv in lithology:
        y1 = y_of(itv.depth_from)
        y2 = y_of(itv.depth_to)
        rect_h = max(2.0, y2 - y1)
        color = _lith_color(itv)
        code = itv.lith_code.strip() or "?"
        desc = itv.lith_description.strip()
        tooltip = f"{itv.depth_from:g}-{itv.depth_to:g} {depth_unit}: {code}"
        if desc:
            tooltip += f" — {desc}"
        parts.append(
            f'<rect x="66" y="{y1:.2f}" width="112" height="{rect_h:.2f}" '
            f'fill="{color}" stroke="#334155" stroke-width="1">'
            f"<title>{_esc(tooltip)}</title></rect>"
        )
        if rect_h >= 14.0:
            parts.append(
                f'<text x="122" y="{y1 + rect_h / 2 + 4:.2f}" text-anchor="middle" '
                f'class="svg-lith-code">{_esc(code)}</text>'
            )
        if rect_h >= 11.0:
            label_text = f"{itv.depth_from:g}-{itv.depth_to:g} {depth_unit} [{code}]"
            if desc:
                short_desc = desc if len(desc) <= 44 else desc[:41] + "..."
                label_text += f" {short_desc}"
            parts.append(
                f'<text x="190" y="{y1 + rect_h / 2 + 3.5:.2f}" class="svg-desc">'
                f"{_esc(label_text)}</text>"
            )

    # EOH marker line if depth_total is set
    if bh.depth_total is not None and bh.depth_total > 0:
        eoh_y = y_of(bh.depth_total)
        parts.append(
            f'<line x1="60" y1="{eoh_y:.2f}" x2="184" y2="{eoh_y:.2f}" '
            'stroke="#0f172a" stroke-width="2" />'
        )

    # WaterObservation markers (blue water-table line + inverted triangle)
    for obs in waters:
        wy = y_of(obs.depth_water)
        tri = f"176,{wy - 7:.2f} 186,{wy - 7:.2f} 181,{wy:.2f}"
        w_label = f"ZW {obs.depth_water:g} {depth_unit} ({obs.observation_type})"
        parts.append(
            f'<g class="water-marker"><title>{_esc(w_label)}</title>'
            f'<line x1="58" y1="{wy:.2f}" x2="192" y2="{wy:.2f}" '
            'stroke="#0284c7" stroke-width="2" stroke-dasharray="5,3" />'
            f'<polygon points="{tri}" fill="#0284c7" stroke="#0369a1" stroke-width="0.8" />'
            f'<text x="196" y="{wy - 3:.2f}" class="svg-water">{_esc(w_label)}</text>'
            "</g>"
        )

    # SampleRecord ticks
    for sample in samples:
        sy1 = y_of(sample.depth_from)
        sy2 = y_of(sample.depth_to)
        sh = max(3.0, sy2 - sy1)
        s_label = sample.sample_id
        if sample.sample_type:
            s_label += f" ({sample.sample_type})"
        s_tip = f"Próbka {s_label}: {sample.depth_from:g}-{sample.depth_to:g} {depth_unit}"
        parts.append(
            f'<g class="sample-marker"><title>{_esc(s_tip)}</title>'
            f'<rect x="526" y="{sy1:.2f}" width="8" height="{sh:.2f}" '
            'fill="#059669" rx="1" />'
            f'<line x1="522" y1="{sy1:.2f}" x2="538" y2="{sy1:.2f}" '
            'stroke="#047857" stroke-width="1.4" />'
            f'<line x1="522" y1="{sy1 + sh:.2f}" x2="538" y2="{sy1 + sh:.2f}" '
            'stroke="#047857" stroke-width="1.4" />'
            f'<text x="542" y="{sy1 + sh / 2 + 3.5:.2f}" class="svg-sample">'
            f"{_esc(s_label)}</text></g>"
        )

    # InSituTest interval bars
    for test in insitus:
        ty1 = y_of(test.depth_from)
        ty2 = y_of(test.depth_to)
        th = max(4.0, ty2 - ty1)
        t_label: str = test.test_type
        if test.value_summary:
            summary = (
                test.value_summary
                if len(test.value_summary) <= 22
                else test.value_summary[:19] + "..."
            )
            t_label += f": {summary}"
        t_tip = (
            f"Badanie {test.test_type} ({test.depth_from:g}-{test.depth_to:g} {depth_unit}): "
            f"{test.value_summary}"
        )
        parts.append(
            f'<g class="insitu-marker"><title>{_esc(t_tip)}</title>'
            f'<rect x="662" y="{ty1:.2f}" width="9" height="{th:.2f}" '
            'fill="#7c3aed" fill-opacity="0.8" stroke="#5b21b6" stroke-width="1" rx="2" />'
            f'<text x="676" y="{ty1 + th / 2 + 3.5:.2f}" class="svg-insitu">'
            f"{_esc(t_label)}</text></g>"
        )

    parts.append("</svg>")
    return "\n".join(parts)


def export_borehole_cards_html(
    bundle: DatasetBundle,
    output_path: Path,
    *,
    force: bool = False,
    extra_findings: Sequence[AuditFinding] = (),
    engine: QAEngine | None = None,
) -> ExportResult:
    """Export borehole cards as a self-contained UTF-8 HTML5 document with inline SVG profiles."""
    report = check_export_gate(
        bundle,
        extra_findings=extra_findings,
        force=force,
        engine=engine,
    )

    out_path = Path(output_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    proj = bundle.project
    unit = proj.depth_unit

    lith_by_hole: dict[str, list[LithologyInterval]] = defaultdict(list)
    for itv in bundle.lithology:
        lith_by_hole[itv.hole_id].append(itv)
    for hole_lith in lith_by_hole.values():
        hole_lith.sort(key=lambda x: (x.depth_from, x.depth_to))

    samples_by_hole: dict[str, list[SampleRecord]] = defaultdict(list)
    for smp in bundle.samples:
        samples_by_hole[smp.hole_id].append(smp)
    for hole_smp in samples_by_hole.values():
        hole_smp.sort(key=lambda x: (x.depth_from, x.depth_to, x.sample_id))

    water_by_hole: dict[str, list[WaterObservation]] = defaultdict(list)
    for obs in bundle.water_observations:
        water_by_hole[obs.hole_id].append(obs)
    for hole_wtr in water_by_hole.values():
        hole_wtr.sort(key=lambda x: (x.depth_water, x.observation_type))

    insitu_by_hole: dict[str, list[InSituTest]] = defaultdict(list)
    for tst in bundle.insitu_tests:
        insitu_by_hole[tst.hole_id].append(tst)
    for hole_tst in insitu_by_hole.values():
        hole_tst.sort(key=lambda x: (x.depth_from, x.depth_to, x.test_type))

    gate_label = "PASSED" if report.passed_gate else "BLOCKED (FORCED)"
    gate_cls = "badge-pass" if report.passed_gate else "badge-fail"
    generated_at = datetime.now(UTC).isoformat()

    cards_html: list[str] = []
    if not bundle.boreholes:
        cards_html.append('<p class="empty-state">Brak otworów w zestawie danych.</p>')

    for bh in bundle.boreholes:
        effective_epsg = bh.crs_epsg if bh.crs_epsg is not None else proj.crs_epsg
        hole_lith = lith_by_hole.get(bh.hole_id, [])
        hole_smp = samples_by_hole.get(bh.hole_id, [])
        hole_wtr = water_by_hole.get(bh.hole_id, [])
        hole_tst = insitu_by_hole.get(bh.hole_id, [])

        svg_markup = _render_borehole_svg(
            bh,
            hole_lith,
            hole_smp,
            hole_wtr,
            hole_tst,
            unit,
        )

        water_summary = (
            ", ".join(
                f"{obs.depth_water:g} {unit} ({obs.observation_type})"
                for obs in hole_wtr
            )
            or "brak"
        )
        sample_summary = (
            ", ".join(
                f"{smp.sample_id} [{smp.depth_from:g}-{smp.depth_to:g} {unit}]"
                for smp in hole_smp
            )
            or "brak"
        )
        insitu_summary = (
            ", ".join(
                f"{tst.test_type} [{tst.depth_from:g}-{tst.depth_to:g} {unit}]"
                + (f": {tst.value_summary}" if tst.value_summary else "")
                for tst in hole_tst
            )
            or "brak"
        )

        cards_html.append(
            f"""
            <article class="card" id="hole-{_esc(bh.hole_id)}">
              <header class="card-header">
                <div>
                  <h2>Otwór {_esc(bh.hole_id)}</h2>
                  <p class="coords">
                    X: <strong>{_esc(_fmt_opt(bh.x))}</strong> &nbsp;|&nbsp;
                    Y: <strong>{_esc(_fmt_opt(bh.y))}</strong> &nbsp;|&nbsp;
                    CRS: <strong>EPSG:{effective_epsg}</strong> &nbsp;|&nbsp;
                    Rzędna z_collar: <strong>{_esc(_fmt_opt(bh.z_collar, "m"))}</strong> &nbsp;|&nbsp;
                    Głębokość końcowa: <strong>{_esc(_fmt_opt(bh.depth_total, unit))}</strong>
                  </p>
                </div>
                <span class="status-badge">{_esc(bh.status)}</span>
              </header>
              <div class="svg-wrap">
                {svg_markup}
              </div>
              <footer class="card-meta">
                <div><strong>Woda podziemna:</strong> {_esc(water_summary)}</div>
                <div><strong>Próbki ({len(hole_smp)}):</strong> {_esc(sample_summary)}</div>
                <div><strong>Badania in-situ ({len(hole_tst)}):</strong> {_esc(insitu_summary)}</div>
              </footer>
            </article>
            """
        )

    document = f"""<!DOCTYPE html>
<html lang="pl">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Karty otworów — {_esc(proj.name)}</title>
  <style>
    :root {{
      color-scheme: light;
      font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif;
    }}
    body {{
      margin: 0;
      padding: 24px;
      background: #f1f5f9;
      color: #0f172a;
      line-height: 1.45;
    }}
    .container {{
      max-width: 980px;
      margin: 0 auto;
    }}
    .qa-banner {{
      background: #ffffff;
      border: 1px solid #cbd5e1;
      border-left: 5px solid #0284c7;
      border-radius: 8px;
      padding: 16px 20px;
      margin-bottom: 20px;
      box-shadow: 0 1px 2px rgba(15, 23, 42, 0.05);
    }}
    .qa-banner-top {{
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      margin-bottom: 10px;
    }}
    .qa-banner h1 {{
      margin: 0;
      font-size: 1.25rem;
    }}
    .meta-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
      gap: 6px 16px;
      font-size: 0.85rem;
      color: #334155;
    }}
    .mono {{
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      word-break: break-all;
    }}
    .badge-pass, .badge-fail, .status-badge {{
      display: inline-block;
      padding: 3px 10px;
      border-radius: 999px;
      font-size: 0.78rem;
      font-weight: 600;
    }}
    .badge-pass {{ background: #dcfce7; color: #166534; }}
    .badge-fail {{ background: #fee2e2; color: #991b1b; }}
    .status-badge {{ background: #e2e8f0; color: #1e293b; }}
    .card {{
      background: #ffffff;
      border: 1px solid #cbd5e1;
      border-radius: 8px;
      padding: 16px 20px;
      margin-bottom: 20px;
      break-inside: avoid;
      box-shadow: 0 1px 2px rgba(15, 23, 42, 0.05);
    }}
    .card-header {{
      display: flex;
      justify-content: space-between;
      align-items: flex-start;
      gap: 12px;
      border-bottom: 1px solid #e2e8f0;
      padding-bottom: 10px;
      margin-bottom: 12px;
    }}
    .card-header h2 {{
      margin: 0 0 4px 0;
      font-size: 1.1rem;
    }}
    .coords {{
      margin: 0;
      font-size: 0.85rem;
      color: #475569;
    }}
    .svg-wrap {{
      overflow-x: auto;
    }}
    .profile-svg {{
      display: block;
      max-width: 100%;
      height: auto;
    }}
    .svg-hdr {{ font-size: 11px; font-weight: 700; fill: #334155; }}
    .svg-tick {{ font-size: 10px; fill: #475569; }}
    .svg-lith-code {{ font-size: 11px; font-weight: 700; fill: #0f172a; }}
    .svg-desc {{ font-size: 11px; fill: #1e293b; }}
    .svg-water {{ font-size: 10.5px; font-weight: 600; fill: #0369a1; }}
    .svg-sample {{ font-size: 10.5px; font-weight: 600; fill: #047857; }}
    .svg-insitu {{ font-size: 10.5px; font-weight: 600; fill: #5b21b6; }}
    .card-meta {{
      margin-top: 10px;
      padding-top: 10px;
      border-top: 1px solid #e2e8f0;
      font-size: 0.84rem;
      color: #334155;
      display: grid;
      gap: 4px;
    }}
    .empty-state {{
      background: #ffffff;
      border: 1px dashed #94a3b8;
      border-radius: 8px;
      padding: 24px;
      text-align: center;
      color: #475569;
    }}
  </style>
</head>
<body>
  <main class="container">
    <section class="qa-banner">
      <div class="qa-banner-top">
        <h1>Karty otworów geotechnicznych — {_esc(proj.name)}</h1>
        <span class="{gate_cls}">QA: {gate_label} (E:{report.error_count} / W:{report.warn_count} / I:{report.info_count})</span>
      </div>
      <div class="meta-grid">
        <div><strong>project_id:</strong> <span class="mono">{_esc(proj.project_id)}</span></div>
        <div><strong>schema_version:</strong> <span class="mono">{_esc(report.schema_version)}</span></div>
        <div><strong>ruleset_version:</strong> <span class="mono">{_esc(report.ruleset_version)}</span></div>
        <div><strong>CRS projektu:</strong> <span class="mono">EPSG:{proj.crs_epsg}</span></div>
        <div><strong>source_sha256:</strong> <span class="mono">{_esc(report.source_sha256)}</span></div>
        <div><strong>Wygenerowano:</strong> <span class="mono">{_esc(generated_at)}</span></div>
      </div>
    </section>
    {"".join(cards_html)}
  </main>
</body>
</html>
"""

    write_text_atomic(out_path, document, prefix=".cards_tmp_", suffix=".html")

    return ExportResult(
        output_path=out_path,
        report=report,
        row_counts={
            "boreholes": len(bundle.boreholes),
            "lithology_intervals": len(bundle.lithology),
            "sample_records": len(bundle.samples),
            "water_observations": len(bundle.water_observations),
            "insitu_tests": len(bundle.insitu_tests),
        },
    )
