"""Inline SVG renderers for the CareRoute UI: the city map and the per-nurse
Gantt timeline. No external assets, no CDN, no JS charting library — plain
SVG strings that get dropped straight into a Jinja template.

Public API
----------
render_map(scenario, plan=None, width=760, height=620) -> str
render_gantt(scenario, plan, width=920, row_h=34) -> str
nurse_color(index, theme="light") -> str
legend_html(scenario) -> str

Color palette: validated with the dataviz-skill six-checks validator
(CVD-safe adjacent pairing, >=3:1 contrast on light/dark/high-contrast chart
surfaces). Slot 1 matches the project accent (#2f6db4 light / #4a8fd1 dark
/ #ffd60a high-contrast) so the "current nurse" highlight reads as
on-brand. Identity never rides on color alone: every route/bar also
carries the nurse's name in the legend and in native <title> hover text.

All colors actually used to *render* the SVG/legend come from the page's
global CSS custom properties (``static/style.css``'s ``:root``, which
swaps per ``data-theme="light"|"dark"|"hc"``) -- there is exactly one
source of truth for on-screen color. A previous version duplicated every
token into a `.cr-viz`-scoped ``<style>`` block re-declared on every call;
besides the duplication, that scoping was actually a bug: ``legend_html()``
renders a `<ul class="map-legend">` that sits as a *sibling* of the
`<svg class="cr-viz">` in the template, never a descendant of it, so it
never inherited those scoped `--nurse-*` custom properties and its
swatches rendered colorless. Referencing the global vars directly fixes
that for free.

The ``_NURSE_COLORS_*`` lists below back only the small ``nurse_color()``
pure-Python helper (no Flask/CSS dependency, for callers that want a raw
hex string, e.g. tests or a future non-browser export) -- keep them equal
to ``static/style.css``'s ``--nurse-0..7`` per theme; they are not read by
``render_map``/``render_gantt``/``legend_html`` themselves.
"""

from __future__ import annotations

from html import escape
from typing import Iterable

# --- palette (validated: see dataviz skill; keep in sync with
# static/style.css's --nurse-0..7 per data-theme) --------------------------

_NURSE_COLORS_LIGHT = [
    "#2f6db4",  # 1 blue (project accent)
    "#1baf7a",  # 2 aqua
    "#eda100",  # 3 yellow
    "#008300",  # 4 green
    "#4a3aa7",  # 5 violet
    "#e34948",  # 6 red
    "#e87ba4",  # 7 magenta
    "#eb6834",  # 8 orange
]
_NURSE_COLORS_DARK = [
    "#4a8fd1",  # 1 blue (project accent, lightened)
    "#199e70",  # 2 aqua
    "#c98500",  # 3 yellow
    "#008300",  # 4 green
    "#9085e9",  # 5 violet
    "#e66767",  # 6 red
    "#d55181",  # 7 magenta
    "#d95926",  # 8 orange
]
_NURSE_COLORS_HC = [
    "#ffd60a",  # 1 yellow (accent)
    "#00e5ff",  # 2 cyan
    "#ff6ec7",  # 3 magenta
    "#3ddc84",  # 4 green
    "#7ea6ff",  # 5 periwinkle
    "#ff9933",  # 6 orange
    "#c9a6ff",  # 7 violet
    "#00b8a0",  # 8 teal -- deliberately NOT red: --bad/--critical already
    #            owns red for the "dropped/unserved" marker, so no nurse
    #            route color is allowed to collide with that meaning.
]

_PALETTES_BY_THEME = {"light": _NURSE_COLORS_LIGHT, "dark": _NURSE_COLORS_DARK, "hc": _NURSE_COLORS_HC}


def nurse_color(index: int, theme: str = "light") -> str:
    palette = _PALETTES_BY_THEME.get(theme, _NURSE_COLORS_LIGHT)
    return palette[index % len(palette)]


def _fmt_hhmm(minutes) -> str:
    try:
        m = int(round(float(minutes)))
    except (TypeError, ValueError):
        return "--:--"
    m = max(0, m)
    return f"{(m // 60) % 24:02d}:{m % 60:02d}"


def _nurse_index_map(scenario: dict) -> dict:
    nurses = scenario.get("nurses") or []
    return {n["id"]: i for i, n in enumerate(nurses)}


def _patient_lookup(scenario: dict) -> dict:
    return {p["id"]: p for p in (scenario.get("patients") or [])}


def _depot_xy(scenario: dict, xs: list, ys: list):
    depot = scenario.get("depot")
    if isinstance(depot, dict) and "x_km" in depot:
        return float(depot["x_km"]), float(depot.get("y_km", depot["x_km"]))
    if "depot_x_km" in scenario:
        return float(scenario["depot_x_km"]), float(scenario.get("depot_y_km", scenario["depot_x_km"]))
    if xs and ys:
        return (min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0
    return 6.0, 6.0


def _patient_nurse_of(plan: dict | None) -> dict:
    """patient_id -> nurse_id, from a solved plan's routes."""
    out = {}
    if not plan:
        return out
    for nurse_id, stops in (plan.get("routes") or {}).items():
        for stop in stops:
            out[stop["patient_id"]] = nurse_id
    return out


def _dropped_set(plan: dict | None) -> set:
    if not plan:
        return set()
    dropped = plan.get("dropped") or []
    out = set()
    for d in dropped:
        if isinstance(d, dict):
            out.add(d.get("patient_id") or d.get("id"))
        else:
            out.add(d)
    return out


def legend_html(scenario: dict, plan: dict | None = None) -> str:
    """A standalone HTML legend (color swatch + nurse name), so identity
    never relies on the SVG colors alone. Reused beside both the map and
    the Gantt chart."""
    nurses = scenario.get("nurses") or []
    routes = (plan or {}).get("routes") or {}
    rows = []
    for i, n in enumerate(nurses):
        color = f"var(--nurse-{i % 8})"
        n_visits = len(routes.get(n["id"], [])) if plan else None
        count_txt = f" &middot; {n_visits} visit{'s' if n_visits != 1 else ''}" if n_visits is not None else ""
        rows.append(
            f'<li class="legend-item"><span class="legend-swatch" style="background:{color}"></span>'
            f'<span class="legend-label">{escape(n.get("name", n["id"]))}{count_txt}</span></li>'
        )
    dropped = _dropped_set(plan)
    if dropped:
        rows.append(
            '<li class="legend-item"><span class="legend-swatch legend-swatch--unserved"></span>'
            f'<span class="legend-label">Unserved ({len(dropped)})</span></li>'
        )
    return '<ul class="map-legend">' + "".join(rows) + "</ul>"


def _svg_style_vars() -> str:
    """Structural SVG styling only. All *color* tokens (``--nurse-0..7``,
    ``--surface``, ``--ink``, ``--ink-2``, ``--muted``, ``--grid``,
    ``--bad``) are inherited from the page's global ``:root`` custom
    properties (``static/style.css``), which already swap per
    ``data-theme="light"|"dark"|"hc"`` -- see this module's docstring for
    why re-declaring them here was both duplicative and buggy. Scoping
    just these structural rules to ``.cr-viz`` keeps them from leaking
    onto the rest of the page."""
    return """
    .cr-viz text { font-family: system-ui, -apple-system, "Segoe UI", sans-serif; fill: var(--ink-2); }
    .cr-viz .cr-axis { stroke: var(--grid); stroke-width: 1; }
    .cr-viz .cr-title { fill: var(--ink); font-weight: 600; }
    """


def render_map(scenario: dict, plan: dict | None = None, width: int = 760, height: int = 620) -> str:
    """City map: patient dots sized by visit duration, colored by assigned
    nurse; depot as a star; one polyline per nurse route, in order visited.
    Every mark carries a native <title> for hover detail."""
    patients = scenario.get("patients") or []
    nurses = scenario.get("nurses") or []
    xs = [float(p.get("x_km", 0)) for p in patients]
    ys = [float(p.get("y_km", 0)) for p in patients]
    depot_x, depot_y = _depot_xy(scenario, xs, ys)
    xs_all = xs + [depot_x]
    ys_all = ys + [depot_y]
    xmin, xmax = (min(xs_all), max(xs_all)) if xs_all else (0.0, 12.0)
    ymin, ymax = (min(ys_all), max(ys_all)) if ys_all else (0.0, 12.0)
    if xmax - xmin < 1e-6:
        xmax = xmin + 1.0
    if ymax - ymin < 1e-6:
        ymax = ymin + 1.0
    pad = 36
    span_x, span_y = xmax - xmin, ymax - ymin
    scale = min((width - 2 * pad) / span_x, (height - 2 * pad) / span_y)

    def to_px(x, y):
        px = pad + (x - xmin) * scale
        py = height - pad - (y - ymin) * scale  # north-up
        return px, py

    nurse_idx = _nurse_index_map(scenario)
    assigned = _patient_nurse_of(plan)
    dropped = _dropped_set(plan)
    n_colors = len(nurses) or 1

    parts = [f'<svg class="cr-viz" viewBox="0 0 {width} {height}" width="100%" '
              f'height="{height}" role="img" aria-label="City map with per-nurse routes">',
              f"<style>{_svg_style_vars()}</style>",
              f'<rect x="0" y="0" width="{width}" height="{height}" fill="var(--surface)" rx="10"/>']

    # light reference grid (every 2km)
    step = max(1, round(span_x / 6))
    gx = xmin - (xmin % step) if step else xmin
    while gx <= xmax:
        x0, _ = to_px(gx, ymin)
        parts.append(f'<line class="cr-axis" x1="{x0:.1f}" y1="{pad}" x2="{x0:.1f}" y2="{height - pad}"/>')
        gx += step
    gy = ymin - (ymin % step) if step else ymin
    while gy <= ymax:
        _, y0 = to_px(xmin, gy)
        parts.append(f'<line class="cr-axis" x1="{pad}" y1="{y0:.1f}" x2="{width - pad}" y2="{y0:.1f}"/>')
        gy += step

    # routes (drawn under the dots)
    if plan:
        for nurse in nurses:
            nid = nurse["id"]
            stops = (plan.get("routes") or {}).get(nid) or []
            if not stops:
                continue
            i = nurse_idx.get(nid, 0)
            color = f"var(--nurse-{i % 8})"
            pts = [to_px(depot_x, depot_y)]
            plookup = _patient_lookup(scenario)
            for stop in stops:
                p = plookup.get(stop["patient_id"])
                if p is None:
                    continue
                pts.append(to_px(float(p.get("x_km", 0)), float(p.get("y_km", 0))))
            if len(pts) < 2:
                continue
            path = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
            parts.append(
                f'<polyline points="{path}" fill="none" stroke="{color}" '
                f'stroke-width="2.5" stroke-linejoin="round" stroke-linecap="round" opacity="0.85">'
                f'<title>{escape(nurse.get("name", nid))} — {len(stops)} visits</title></polyline>'
            )
            # faint dashed return-to-depot leg
            lx, ly = pts[-1]
            dx, dy = to_px(depot_x, depot_y)
            parts.append(
                f'<line x1="{lx:.1f}" y1="{ly:.1f}" x2="{dx:.1f}" y2="{dy:.1f}" '
                f'stroke="{color}" stroke-width="1.5" stroke-dasharray="3,4" opacity="0.35"/>'
            )

    # depot star
    dcx, dcy = to_px(depot_x, depot_y)
    parts.append(_star_path(dcx, dcy, 9, 4) + '<title>Depot / agency office</title>')

    # patient dots
    for p in patients:
        px, py = to_px(float(p.get("x_km", 0)), float(p.get("y_km", 0)))
        dur = float(p.get("duration_min", 20) or 20)
        r = max(5.0, min(14.0, 5.0 + dur / 12.0))
        pid = p["id"]
        if pid in dropped:
            color = "var(--bad)"
            extra = ' stroke-dasharray="2,2"'
        else:
            nid = assigned.get(pid)
            i = nurse_idx.get(nid, None) if nid is not None else None
            color = f"var(--nurse-{i % 8})" if i is not None else "var(--muted)"
            extra = ""
        window = p.get("base_window") or [None, None]
        title_bits = [
            escape(str(p.get("name", pid))),
            f"{escape(str(p.get('care_type', '')))}",
            f"{dur:.0f} min",
            f"window {_fmt_hhmm(window[0])}–{_fmt_hhmm(window[1])}" if window[0] is not None else "",
        ]
        if pid in dropped:
            title_bits.append("UNSERVED")
        title = " · ".join(b for b in title_bits if b)
        parts.append(
            f'<circle cx="{px:.1f}" cy="{py:.1f}" r="{r:.1f}" fill="{color}" '
            f'stroke="var(--surface)" stroke-width="2"{extra}><title>{title}</title></circle>'
        )

    parts.append("</svg>")
    return "".join(parts)


def _star_path(cx: float, cy: float, r_outer: float, r_inner: float) -> str:
    import math

    pts = []
    for k in range(10):
        r = r_outer if k % 2 == 0 else r_inner
        ang = math.pi / 2 + k * math.pi / 5
        pts.append((cx + r * math.cos(ang), cy - r * math.sin(ang)))
    d = "M " + " L ".join(f"{x:.1f},{y:.1f}" for x, y in pts) + " Z"
    return f'<path d="{d}" fill="var(--ink)" stroke="var(--surface)" stroke-width="1.5"/>'


def render_gantt(scenario: dict, plan: dict | None, width: int = 920, row_h: int = 34) -> str:
    """Per-nurse timeline: one row per nurse, a light shift band, a bar per
    visit (start_min -> end_min) colored by nurse, a thin lead-in line for
    arrival -> start wait time, and hour gridlines."""
    nurses = scenario.get("nurses") or []
    plookup = _patient_lookup(scenario)
    nurse_idx = _nurse_index_map(scenario)

    all_starts = [n.get("shift_start_min", 420) for n in nurses] or [420]
    all_ends = [n.get("shift_end_min", 1020) for n in nurses] or [1020]
    routes = (plan or {}).get("routes") or {}
    for stops in routes.values():
        for s in stops:
            all_ends.append(s.get("end_min", 0))
            all_starts.append(s.get("arrival_min", s.get("start_min", 0)))
    t_min = max(0, min(all_starts) - 30)
    t_max = max(all_ends) + 30 if all_ends else 1080

    left_label_w = 130
    pad_r = 20
    top_pad = 30
    plot_w = width - left_label_w - pad_r
    height = top_pad + row_h * max(1, len(nurses)) + 24
    scale = plot_w / max(1, (t_max - t_min))

    def tx(minute):
        return left_label_w + (minute - t_min) * scale

    parts = [f'<svg class="cr-viz" viewBox="0 0 {width} {height}" width="100%" '
              f'height="{height}" role="img" aria-label="Per-nurse daily timeline">',
              f"<style>{_svg_style_vars()}</style>",
              f'<rect x="0" y="0" width="{width}" height="{height}" fill="var(--surface)" rx="10"/>']

    # hour gridlines
    hour0 = (t_min // 60) * 60
    h = hour0
    while h <= t_max:
        x = tx(h)
        parts.append(f'<line class="cr-axis" x1="{x:.1f}" y1="{top_pad - 6}" x2="{x:.1f}" y2="{height - 18}"/>')
        parts.append(f'<text x="{x:.1f}" y="{top_pad - 12}" font-size="11" text-anchor="middle">{_fmt_hhmm(h)}</text>')
        h += 60

    for row, nurse in enumerate(nurses):
        nid = nurse["id"]
        y = top_pad + row * row_h
        i = nurse_idx.get(nid, row)
        color = f"var(--nurse-{i % 8})"
        # shift band
        s0, s1 = nurse.get("shift_start_min", 420), nurse.get("shift_end_min", 1020)
        parts.append(
            f'<rect x="{tx(s0):.1f}" y="{y + 4}" width="{max(0.0, tx(s1) - tx(s0)):.1f}" '
            f'height="{row_h - 12}" fill="{color}" opacity="0.08" rx="4"/>'
        )
        parts.append(
            f'<text x="8" y="{y + row_h / 2 + 4:.1f}" font-size="12.5" class="cr-title">'
            f'{escape(nurse.get("name", nid))}</text>'
        )
        for stop in routes.get(nid, []):
            p = plookup.get(stop["patient_id"], {})
            arrival = stop.get("arrival_min", stop.get("start_min", 0))
            start = stop.get("start_min", arrival)
            end = stop.get("end_min", start)
            if arrival < start:
                parts.append(
                    f'<line x1="{tx(arrival):.1f}" y1="{y + row_h / 2:.1f}" x2="{tx(start):.1f}" '
                    f'y2="{y + row_h / 2:.1f}" stroke="{color}" stroke-width="1.5" stroke-dasharray="2,3" opacity="0.6"/>'
                )
            bx0, bx1 = tx(start), tx(end)
            bw = max(2.0, bx1 - bx0)
            label = str(p.get("name", stop["patient_id"]))
            title = (
                f"{escape(label)} · {escape(str(p.get('care_type', '')))} · "
                f"arr {_fmt_hhmm(arrival)} · {_fmt_hhmm(start)}–{_fmt_hhmm(end)}"
            )
            parts.append(
                f'<rect x="{bx0:.1f}" y="{y + 6}" width="{bw:.1f}" height="{row_h - 16}" rx="4" '
                f'fill="{color}"><title>{title}</title></rect>'
            )
            # selective direct label: only if it fits comfortably
            if bw > 8 * min(len(label), 10) + 6:
                parts.append(
                    f'<text x="{bx0 + 4:.1f}" y="{y + row_h / 2 + 4:.1f}" font-size="10.5" fill="var(--chart-on-mark)">'
                    f'{escape(label[: max(3, int(bw // 7))])}</text>'
                )
        parts.append(f'<line class="cr-axis" x1="{left_label_w}" y1="{y + row_h}" x2="{width - pad_r}" y2="{y + row_h}"/>')

    dropped = _dropped_set(plan)
    if dropped:
        names = [plookup.get(pid, {}).get("name", pid) for pid in dropped]
        parts.append(
            f'<text x="{left_label_w}" y="{height - 6}" font-size="11" fill="var(--bad)">'
            f'Unserved: {escape(", ".join(str(n) for n in names))}</text>'
        )

    parts.append("</svg>")
    return "".join(parts)
