"""PDF leadership pack, generated on the server with ReportLab.

Why server-side ReportLab: it is pure Python with prebuilt wheels (no system
libraries such as Cairo/Pango, no browser, no network), so it runs in the slim,
read-only API container and in CI unchanged; the PDF is identical whoever
prints it; and permissions are applied once, on the server, from the same data
the API already filters (RLS + personal-detail rules).

Every piece of text that comes from data (plan names, notes, class references)
is escaped before it reaches ReportLab's paragraph markup, so it can never be
read as markup (for example an <img> tag pointing at a local file). Only the
built-in Helvetica font is used; characters it cannot draw are replaced.
"""

from __future__ import annotations

import datetime as dt
import io
from typing import Any
from xml.sax.saxutils import escape

from reportlab.graphics.charts.legends import Legend
from reportlab.graphics.charts.lineplots import LinePlot
from reportlab.graphics.shapes import Drawing, String
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

INK = colors.HexColor("#1f2a37")
MUTED = colors.HexColor("#5b6675")
REQ = colors.HexColor("#2a5bd7")
SUP = colors.HexColor("#0f8a6a")
BAD = colors.HexColor("#b42318")
GOOD = colors.HexColor("#067647")
RULE = colors.HexColor("#d0d5dd")
TINT = colors.HexColor("#f2f4f7")

_REPL = {"→": "->", "›": ">", "—": "-", "–": "-", "‘": "'", "’": "'", "“": '"',
         "”": '"', "…": "...", " ": " "}


def plain(v: Any) -> str:
    """Text Helvetica can draw, for places that do not read markup (footer, title, plain cells)."""
    s = "" if v is None else str(v)
    s = "".join(_REPL.get(ch, ch) for ch in s)
    return s.encode("cp1252", "replace").decode("cp1252")


def safe(v: Any) -> str:
    """Plain text -> escaped, drawable text for a Paragraph."""
    return escape(plain(v))


def num(v: Any, digits: int = 1, sign: bool = False) -> str:
    if v is None or v == "":
        return "-"
    try:
        f = float(v)
    except (TypeError, ValueError):
        return safe(v)
    return f"{f:+,.{digits}f}" if sign else f"{f:,.{digits}f}"


def _styles() -> dict[str, ParagraphStyle]:
    ss = getSampleStyleSheet()
    base = ParagraphStyle("base", parent=ss["Normal"], fontName="Helvetica", fontSize=9, leading=12, textColor=INK)
    return {
        "base": base,
        "small": ParagraphStyle("small", parent=base, fontSize=8, leading=10, textColor=MUTED),
        "title": ParagraphStyle("title", parent=base, fontName="Helvetica-Bold", fontSize=22, leading=27, spaceAfter=4),
        "subtitle": ParagraphStyle("subtitle", parent=base, fontSize=12, leading=15, textColor=MUTED, spaceAfter=12),
        "h2": ParagraphStyle("h2", parent=base, fontName="Helvetica-Bold", fontSize=13, leading=16, spaceBefore=10, spaceAfter=6,
                             keepWithNext=1),
        "kpi_v": ParagraphStyle("kpi_v", parent=base, fontName="Helvetica-Bold", fontSize=15, leading=18),
        "kpi_l": ParagraphStyle("kpi_l", parent=base, fontSize=8, leading=10, textColor=MUTED),
        "cell": ParagraphStyle("cell", parent=base, fontSize=8, leading=10),
    }


def _table(rows: list[list[Any]], widths: list[float], numeric_cols: set[int] | None = None,
           colour_col: int | None = None, raw: list[list[Any]] | None = None) -> Table:
    t = Table(rows, colWidths=widths, repeatRows=1, hAlign="LEFT")
    style = [
        ("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 8),
        ("FONT", (0, 1), (-1, -1), "Helvetica", 8),
        ("TEXTCOLOR", (0, 0), (-1, -1), INK),
        ("BACKGROUND", (0, 0), (-1, 0), TINT),
        ("LINEBELOW", (0, 0), (-1, 0), 0.6, RULE),
        ("LINEBELOW", (0, 1), (-1, -1), 0.25, RULE),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]
    for c in numeric_cols or set():
        style.append(("ALIGN", (c, 0), (c, -1), "RIGHT"))
    if colour_col is not None and raw:
        for i, r in enumerate(raw, start=1):
            v = r[colour_col]
            if isinstance(v, (int, float)):
                style.append(("TEXTCOLOR", (colour_col, i), (colour_col, i), BAD if v < -0.01 else GOOD))
    t.setStyle(TableStyle(style))
    return t


def _short_date(p: str) -> str:
    try:
        return dt.date.fromisoformat(p[:10]).strftime("%d %b %y")
    except ValueError:
        return p[:10]


def _chart(periods: list[str], required: dict, supply: dict, width: float) -> Drawing:
    h = 70 * mm
    d = Drawing(width, h)
    if not periods:
        d.add(String(10, h / 2, "No weeks to chart.", fontName="Helvetica", fontSize=9, fillColor=MUTED))
        return d
    lp = LinePlot()
    lp.x, lp.y = 38, 28
    lp.width, lp.height = width - 50, h - 48
    req = [(i, float(required.get(p) or 0.0)) for i, p in enumerate(periods)]
    sup = [(i, float(supply.get(p) or 0.0)) for i, p in enumerate(periods)]
    lp.data = [req, sup]
    lp.lines[0].strokeColor, lp.lines[0].strokeWidth = REQ, 1.6
    lp.lines[1].strokeColor, lp.lines[1].strokeWidth = SUP, 1.6
    lp.lines[1].strokeDashArray = (3, 2)
    vals = [v for _, v in req + sup]
    lo, hi = min(vals + [0.0]), max(vals + [1.0])
    pad = (hi - lo) * 0.08 or 1.0
    lp.yValueAxis.valueMin, lp.yValueAxis.valueMax = lo - (pad if lo < 0 else 0), hi + pad
    lp.yValueAxis.labels.fontName, lp.yValueAxis.labels.fontSize = "Helvetica", 7
    lp.yValueAxis.strokeColor = RULE
    lp.xValueAxis.valueMin, lp.xValueAxis.valueMax = 0, max(len(periods) - 1, 1)
    step = max(1, -(-len(periods) // 8))   # at most 8 labels
    lp.xValueAxis.valueSteps = list(range(0, len(periods), step))
    lp.xValueAxis.labelTextFormat = lambda i: _short_date(periods[int(i)]) if 0 <= int(i) < len(periods) else ""
    lp.xValueAxis.labels.fontName, lp.xValueAxis.labels.fontSize = "Helvetica", 7
    lp.xValueAxis.strokeColor = RULE
    d.add(lp)
    lg = Legend()
    lg.x, lg.y = 40, h - 6
    lg.fontName, lg.fontSize = "Helvetica", 8
    lg.alignment = "right"
    lg.columnMaximum = 1
    lg.deltax = 110
    lg.colorNamePairs = [(REQ, "FTE Required"), (SUP, "Projected Supply")]
    d.add(lg)
    return d


def build_pack(pack: dict) -> bytes:
    """Render the leadership pack described by ``pack`` (see routers/governance.py)."""
    st = _styles()
    buf = io.BytesIO()
    title = plain(pack.get("title"))
    generated = f"Generated {safe(pack.get('generated'))} by {safe(pack.get('generated_by'))}"

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 7)
        canvas.setFillColor(MUTED)
        canvas.drawString(15 * mm, 10 * mm, f"{title[:80]} - leadership pack - internal")
        canvas.drawRightString(A4[0] - 15 * mm, 10 * mm, f"Page {doc.page}")
        canvas.restoreState()

    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=15 * mm,
                            bottomMargin=18 * mm, title=f"{title} leadership pack", author="CAP-CONNECT")
    w = A4[0] - 30 * mm
    story: list[Any] = []

    # ---- cover ------------------------------------------------------------
    story.append(Paragraph(escape(title), st["title"]))
    story.append(Paragraph("Capacity leadership pack" + (" - business area roll-up" if pack.get("kind") == "rollup" else ""),
                           st["subtitle"]))
    scope = [[Paragraph(f"<b>{safe(k)}</b>", st["cell"]), Paragraph(safe(v) or "-", st["cell"])] for k, v in pack.get("scope") or []]
    if scope:
        t = Table(scope, colWidths=[45 * mm, w - 45 * mm], hAlign="LEFT")
        t.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 0.25, RULE), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
        story.append(t)
    appr = pack.get("approval")
    if appr:
        status = safe(appr.get("status") or "draft").title()
        line = f"<b>Approval:</b> {status}"
        if appr.get("by"):
            line += f" - approved by {safe(appr['by'])} on {safe(str(appr.get('at') or '')[:10])}"
        if appr.get("note"):
            line += f" - \"{safe(appr['note'])}\""
        story.append(Spacer(1, 6))
        story.append(Paragraph(line, st["base"]))
    story.append(Spacer(1, 4))
    whose = "these plans'" if pack.get("kind") == "rollup" else "this plan's"
    story.append(Paragraph(f"{generated}. Figures are {whose} saved values (personal what-ifs are never included).", st["small"]))

    # ---- KPIs ---------------------------------------------------------------
    k = pack.get("kpis") or {}
    # Shortfalls count from this week on (RB8-4); a plan wholly in the past shows its whole span.
    since = "whole plan" if k.get("short_whole_plan") else (f"from {k['short_from']}" if k.get("short_from") else "")
    tiles = [
        ("Average FTE required", num(k.get("avg_required"))),
        ("Average projected supply", num(k.get("avg_supply"))),
        ("Average over/under", num(k.get("avg_over_under"), sign=True)),
        (f"Weeks short ({since})" if since else "Weeks short", str(k.get("weeks_short", "-"))),
        (f"Peak weekly shortfall ({since})" if since else "Peak weekly shortfall", num(k.get("peak_shortfall"))),
        ("Next 12 weeks avg gap", num(k.get("next12_avg_gap"), sign=True)),
    ]
    story.append(Paragraph("Key figures", st["h2"]))
    cells = [[Paragraph(v, st["kpi_v"]) for _, v in tiles[i:i + 3]] for i in (0, 3)]
    labels = [[Paragraph(safe(lbl), st["kpi_l"]) for lbl, _ in tiles[i:i + 3]] for i in (0, 3)]
    grid = [cells[0], labels[0], cells[1], labels[1]]
    kt = Table(grid, colWidths=[w / 3] * 3)
    kt.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), TINT), ("BOX", (0, 0), (-1, -1), 0.5, RULE),
                            ("LINEBELOW", (0, 1), (-1, 1), 0.5, colors.white), ("TOPPADDING", (0, 0), (-1, -1), 4)]))
    story.append(kt)
    story.append(Paragraph(f"Over {k.get('weeks', 0)} weeks. Over/under = projected supply - FTE required (negative = short).",
                           st["small"]))

    # ---- chart --------------------------------------------------------------
    ch = pack.get("chart") or {}
    story.append(KeepTogether([Paragraph("Required vs supply (weekly FTE)", st["h2"]),
                               _chart(ch.get("periods") or [], ch.get("required") or {}, ch.get("supply") or {}, w)]))

    # ---- monthly over/under ---------------------------------------------------
    monthly = pack.get("monthly") or []
    story.append(Paragraph("Over/under by month", st["h2"]))
    if monthly:
        raw = [[m["month"][:7], m["required"], m["supply"], m["over_under"]] for m in monthly]
        rows = [["Month", "FTE required", "Projected supply", "Over/under"]] + [
            [r[0], num(r[1]), num(r[2]), num(r[3], sign=True)] for r in raw]
        story.append(_table(rows, [35 * mm, 40 * mm, 40 * mm, 40 * mm], {1, 2, 3}, colour_col=3, raw=raw))
    else:
        story.append(Paragraph("No months to show.", st["small"]))

    # ---- per plan (roll-up) -------------------------------------------------------
    if pack.get("plans"):
        story.append(Paragraph("Plans in this roll-up", st["h2"]))
        raw = [[p["plan"], p["approval"], p["avg_over_under"], p["weeks_short"], p.get("drift_req"), p.get("drift_sup")]
               for p in pack["plans"]]
        rows = [["Plan", "Approval", "Avg over/under", "Weeks short",
                 "Req. vs approved", "Supply vs approved"]] + [
            [Paragraph(safe(r[0]), st["cell"]), plain(r[1]), num(r[2], sign=True), str(r[3]), num(r[4], sign=True),
             num(r[5], sign=True)] for r in raw]
        story.append(_table(rows, [50 * mm, 20 * mm, 25 * mm, 20 * mm, 32 * mm, 33 * mm], {2, 3, 4, 5}, colour_col=2, raw=raw))
        story.append(Paragraph("Requirement/supply vs approved: average weekly change since each plan's last approval "
                               "baseline ('-' when the plan has never been approved)."
                               + (f" Weeks short: {since}." if since else ""), st["small"]))

    # ---- hiring ----------------------------------------------------------------
    hiring = pack.get("hiring") or []
    story.append(Paragraph("Hiring plan", st["h2"]))
    if hiring:
        show_plan = pack.get("kind") == "rollup"
        head = (["Plan"] if show_plan else []) + ["Class", "Training start", "Production start", "Planned", "Joined", "Status"]
        rows = [head]
        for h in hiring[:60]:
            rows.append(([Paragraph(safe(h["plan"]), st["cell"])] if show_plan else []) + [
                Paragraph(safe(h["class"]), st["cell"]), plain(h["training_start"]), plain(h["production_start"]),
                num(h["planned"], 0), "-" if h.get("joined") is None else str(h["joined"]), plain(h["status"])])
        widths = ([40 * mm] if show_plan else []) + [32 * mm, 26 * mm, 28 * mm, 18 * mm, 16 * mm, 20 * mm]
        story.append(_table(rows, widths, {len(head) - 3, len(head) - 2}))
        total = sum(float(h["planned"] or 0) for h in hiring)
        story.append(Paragraph(f"{len(hiring)} classes, {total:,.0f} planned graduates"
                               + (" (first 60 shown)" if len(hiring) > 60 else "") + ".", st["small"]))
    else:
        story.append(Paragraph("No new-hire classes planned.", st["small"]))

    # ---- risks -------------------------------------------------------------------
    risks = pack.get("risks") or []
    story.append(Paragraph(f"Risks: largest shortfall weeks ({since})" if since else "Risks: largest shortfall weeks", st["h2"]))
    if risks:
        raw = [[r["week"], r["required"], r["supply"], r["gap"]] for r in risks]
        rows = [["Week commencing", "FTE required", "Projected supply", "Shortfall"]] + [
            [r[0], num(r[1]), num(r[2]), num(r[3], sign=True)] for r in raw]
        story.append(_table(rows, [35 * mm, 40 * mm, 40 * mm, 40 * mm], {1, 2, 3}, colour_col=3, raw=raw))
    else:
        story.append(Paragraph("No week is short of the requirement.", st["small"]))

    # ---- drift -------------------------------------------------------------------
    if pack.get("kind") == "plan":
        dr = pack.get("drift")
        story.append(Paragraph("Drift vs last approved baseline", st["h2"]))
        if dr:
            kind = "" if dr.get("kind") == "approval" else (
                " This plan has no approval baseline yet, so its latest manual baseline is used.")
            story.append(Paragraph(f"Baseline <b>{safe(dr['name'])}</b>, taken {safe(str(dr['taken'])[:16].replace('T', ' '))}."
                                   + safe(kind), st["base"]))
            for line in dr.get("explanation") or []:
                story.append(Paragraph(safe(line), st["base"]))
            drivers = [d for d in dr.get("drivers") or [] if abs(d.get("avg_d_req") or 0) >= 0.005 or abs(d.get("avg_d_sup") or 0) >= 0.005]
            if drivers:
                rows = [["Driver", "FTE required (avg/week)", "Projected supply (avg/week)"]] + [
                    [Paragraph(safe(d["label"]), st["cell"]), num(d["avg_d_req"], 2, True), num(d["avg_d_sup"], 2, True)]
                    for d in drivers]
                story.append(Spacer(1, 4))
                story.append(_table(rows, [80 * mm, 45 * mm, 45 * mm], {1, 2}))
        else:
            story.append(Paragraph("This plan has no baseline yet.", st["small"]))

    # ---- notes -------------------------------------------------------------------
    notes = pack.get("notes") or []
    if pack.get("kind") == "plan":
        story.append(Paragraph("Notes", st["h2"]))
        if notes:
            rows = [["Date", "By", "Note"]] + [[plain(n["when"]), Paragraph(safe(n["user"]), st["cell"]),
                                                Paragraph(safe(n["note"]), st["cell"])] for n in notes]
            story.append(_table(rows, [22 * mm, 35 * mm, w - 57 * mm]))
        else:
            story.append(Paragraph("No notes.", st["small"]))

    story.append(Spacer(1, 8))
    story.append(Paragraph("Over/under, shortfall and drift figures are FTE. Drift attributes the change since the baseline "
                           "to drivers by sequential substitution (see Help > Baselines and drift).", st["small"]))
    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()
