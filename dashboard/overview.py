"""Overview page: the report's metrics, recommendations and trends.

Everything shown comes from ops.view(); this module only renders it. The
offline snapshot renders the same view (snapshot_calc.js reproduces it and
test_snapshot_parity.py checks the two agree).
"""

from __future__ import annotations

import math
import pandas as pd
import plotly.graph_objects as go
from dash import Input, Output, State, ctx, dcc, html, no_update
from dash.exceptions import PreventUpdate

import ops as O

DEFAULT_PERIOD = "all"    # the software decision needs every upgrade so far
PERIODS = [("this_week", "This week"), ("last_week", "Last week"), ("4_weeks", "Last 4 weeks"),
           ("this_month", "This month"), ("last_month", "Last month"), ("all", "All data")]
GRANS = [("daily", "Daily"), ("weekly", "Weekly (Sun)"), ("monthly", "Monthly")]
CRANE_COLORS = {"GC01": "#2a78d6", "GC02": "#1baf7a", "GC03": "#eda100", "GC04": "#4a3aa7", "GC05": "#d9467a"}
CAUSE_COLORS = {"fail_hoisting": "#c3c2b7", "fail_move_limit": "#9467bd",
                "fail_detection_error": "#2ca02c", "fail_uncertain_targets": "#d62728",
                "fail_ccs_timeout": "#17becf", "fail_other": "#e377c2"}
PRIORITY_CLS = {"HIGH": "bad", "MEDIUM": "warn", "LOW": "neutral", "GOOD": "good"}
PLACE_DAILY_STYLE = [("p_ok", "ok", "#1f77b4"), ("p_fail_coarse", "fail_coarse", "#ff7f0e"),
                     ("p_fail_fine", "fail_fine", "#2ca02c"), ("p_reseat", "fail_reseat", "#d62728"),
                     ("p_unknown", "unknown", "#9467bd")]
PLACE_WEEKLY_STYLE = [("p_ok", "ok", "#1f77b4"), 
                      ("p_det", "fail_detection_error", "#2ca02c"),
                      ("p_uncertain", "fail_uncertain_targets", "#d62728"),
                      ("p_timeout", "fail_timeout", "#9467bd"), ("p_reseat", "fail_reseat", "#8c564b"),
                      ("p_other", "fail_other", "#e377c2")]
SUMMARY_COLS = [("jobs", "Jobs", "n"), ("picks", "Picks", "n"), ("places", "Places", "n"),
                ("reseats", "Reseats", "n"), ("reseat_pct", "Reseat %", "p"),
                ("other_faults", "Other Faults", "n"), ("other_fault_pct", "Other Fault %", "p")] + \
               [(c, label, "n") for c, label in O.CAUSES]
KPI_DEFS = [("jobs", "Jobs", "n", None, "ov_jobs"),
            ("reseat_pct", "Reseat %", "p", False, "ov_reseat_pct"),
            ("other_fault_pct", "Other fault %", "p", False, "ov_other_fault_pct")]
SUMMARY_TITLE = {"daily": "Daily summary", "weekly": "Weekly summary (weeks start Sunday)",
                 "monthly": "Monthly summary"}
UNIT = {"daily": "day", "weekly": "week (Sun)", "monthly": "month"}
PERIOD_FMT = {"daily": "%a %d %b %Y", "weekly": "week of %d %b %Y", "monthly": "%B %Y"}


def _n(v):
    return "–" if v is None or pd.isna(v) else f"{int(v):,}"


def _p(v):
    return "–" if v is None or pd.isna(v) else f"{v:.1f}%"


def _ts(day: str) -> pd.Timestamp:
    return pd.Timestamp(day)


def layout(first=None, last=None):
    return html.Div([
        html.Div([
            dcc.RadioItems(id="ov-period", value=DEFAULT_PERIOD,
                           options=[{"label": l, "value": v} for v, l in PERIODS],
                           className="seg", inputClassName="seg-input", labelClassName="seg-label"),
            html.Div(dcc.DatePickerRange(
                id="ov-dates", start_date_placeholder_text="from", end_date_placeholder_text="to",
                clearable=True, display_format="DD MMM YYYY", minimum_nights=0,
                min_date_allowed=first.date() if first is not None else None,
                max_date_allowed=last.date() if last is not None else None,
                initial_visible_month=last.date() if last is not None else None),
                className="datepick",
                title="Pick a start and end date (the same day twice for one day). Picking dates "
                      "replaces the preset; clear them (✕) to go back."),
            dcc.RadioItems(id="ov-gran", value="weekly",
                           options=[{"label": l, "value": v} for v, l in GRANS],
                           className="seg", inputClassName="seg-input", labelClassName="seg-label"),
            html.Div([
                html.Button("⬇ Shareable snapshot", id="btn-report", className="btn",
                            title="One HTML file with this overview for all cranes — opens offline"),
                html.Button("⬇ Summary CSV", id="ov-btn-csv", className="btn"),
            ], className="btn-row"),
            dcc.Download(id="dl-report"),
            dcc.Download(id="ov-dl-csv"),
        ], className="controls controls-row"),
        html.Div(id="ov-period-note", className="muted-note"),
        html.Div(id="ov-verdict"),
        html.Div(id="ov-kpis", className="kpi-row"),
        html.H2("Software versions"),
        html.Div(id="ov-versions"),
        html.H2("Cranes"),
        html.Div(id="ov-cranes"),
        html.H2("Faults"),
        html.Div(id="ov-faults"),
        html.H2("Trend"),
        html.Div(id="ov-trend"),
        html.H2(id="ov-summary-title"),
        html.Div(id="ov-summary"),
        html.H2(id="ov-daily-title"),
        html.Div(id="ov-daily"),
        html.Details([
            html.Summary(html.Span("More detail — upgrade comparisons, failed jobs, other charts"),
                         className="section-summary"),
            html.Div([
                html.H3("Upgrades — same crane, before vs after"),
                html.Div(id="ov-decision"),
                html.Details([
                    html.Summary([html.Span("Failed jobs in this period"),
                                  html.Span(id="ov-failed-count", className="summary-count")],
                                 className="section-summary"),
                    html.Div(id="ov-failed"),
                ], className="problems-details"),
                html.H3("Other things to look at"),
                html.Div(id="ov-recs", className="action-grid"),
                html.H3("Charts"),
                html.Div(id="ov-charts"),
            ], className="more-body"),
        ], className="problems-details more-details"),
        html.Div(id="ov-footnote", className="footnote"),
        dcc.Interval(id="ov-refresh", interval=10_000),
        dcc.Store(id="ov-datakey"),        # which data version this page shows
    ])


# ------------------------------------------------------------------ pieces ---
def kpi_tiles(kpis, ui):
    cur, prev = kpis["cur"], kpis["prev"]
    tiles = []
    for key, label, kind, higher_better, help_key in KPI_DEFS:
        v = cur.get(key)
        pv = prev.get(key) if prev else None
        delta = None
        if pv is not None and v is not None:
            if kind == "p":
                d = v - pv
                txt = f"{'▲' if d >= 0 else '▼'}{abs(d):.1f} pts vs previous ({_p(pv)})"
            else:
                d = (v - pv) / pv * 100 if pv else 0
                txt = f"{'▲' if d >= 0 else '▼'}{abs(d):.0f}% vs previous ({_n(pv)})"
            if higher_better is None:
                cls, word = "neutral", ("MORE" if d > 0 else "FEWER" if d < 0 else "SAME")
            elif abs(d) < 0.5:
                cls, word = "neutral", "STABLE"
            else:
                worse = (d > 0) != bool(higher_better)
                cls, word = ("bad", "WORSE") if worse else ("good", "BETTER")
            delta = html.Div([html.Span(word, className=f"badge {cls}"),
                              html.Span(" " + txt, className="kpi-change")], className="kpi-delta-row")
        tiles.append(html.Div([
            html.Div([html.Span([html.Span(label, className="kpi-label"), *ui["help_tip"](help_key)],
                                className="kpi-label-group"),
                      html.Span("" if higher_better is None else "lower is better", className="kpi-hint")],
                     className="kpi-label-row"),
            html.Div(html.Span(_p(v) if kind == "p" else _n(v), className="kpi-value")),
            delta or html.Div(html.Span("nothing earlier to compare — pick a shorter period", className="badge neutral"),
                              className="kpi-delta-row"),
        ], className="kpi-tile"))
    return tiles


def rec_cards(recs):
    return [html.Div([
        html.Div([html.Span(r["scope"], className="action-title"),
                  html.Span(r["priority"], className=f"badge {PRIORITY_CLS[r['priority']]}")],
                 className="action-head"),
        html.Div(r["title"], className="action-headline"),
        html.Ul([html.Li(e) for e in r["evidence"]], className="action-evidence") if r["evidence"] else None,
        html.Div([html.Strong("→ Do this: "), r["action"]], className="action-do"),
    ], className=f"action-card {PRIORITY_CLS[r['priority']]}") for r in recs]


def _when(ts):
    return "–" if ts is None else f"{_ts(ts):%d %b %Y %H:%M}"


def _ver_cell(st):
    if st["version"] is None:
        return "report days without job detail"
    return [f"v{st['version']}", html.Span(" now", className="badge good")] if st["now"] else f"v{st['version']}"


def _measures(r):
    return [html.Td(_n(r["jobs"])), html.Td(_n(r["places"])), html.Td(_n(r["reseats"])),
            html.Td(html.Span(_p(r["reseat_pct"]), className="badge bad") if r.get("flag") else _p(r["reseat_pct"])),
            html.Td(_n(r["other_faults"])), html.Td(_p(r["other_fault_pct"]))]


def crane_table(v):
    """Each crane's period totals; when it ran more than one software version (or has
    days known only from the report), the rows under it split those totals."""
    rows = []
    for r in v["cranes"]:
        sts = r["stretches"]
        one = sts[0] if len(sts) == 1 else None
        stale = [x for x in v["stale"] if x["crane"] == r["crane"]]
        rows.append(html.Tr([
            html.Td(O.crane_label(r["crane"]), className="score-kpi"),
            html.Td(_ver_cell(one) if one else "", className="mono"),
            html.Td(_when(one["start"]) if one else ""), html.Td(_when(one["end"]) if one else ""),
            *_measures(r), html.Td(stale_cell(stale)), html.Td(stale_time(stale)),
            html.Td(f"{r['top_cause']} ({r['top_n']})" if r["top_cause"] else "–"),
        ], className="crane-first" if rows else None))
        if len(sts) > 1:
            for st in sts:
                rows.append(html.Tr([html.Td(""), html.Td(_ver_cell(st), className="mono"),
                                     html.Td(_when(st["start"])), html.Td(_when(st["end"])), *_measures(st),
                                     html.Td(stale_cell([x for x in stale if x["version"] == st["version"]])
                                             if st["version"] else ""),
                                     html.Td(stale_time([x for x in stale if x["version"] == st["version"]])
                                             if st["version"] else ""),
                                     html.Td("")], className="sub-row"))
    head = ["Crane", "Version", "From", "To", "Jobs", "Places", "Reseats", "Reseat %", "Other faults",
            "Other fault %", "Stale cameras", "Time stale", "Biggest other fault"]
    now = " · ".join(f"{O.SHORT[r['crane']]} v{r['running']}" for r in v["cranes"] if r.get("running"))
    note = html.Div("For the selected period. When a crane ran more than one software version in it, the rows "
                    "under it split its numbers by version ('now' = the version it still runs; 'report days without job detail' = "
                    "days the legacy report only has totals for; report days count as v" + O.SHEET_VERSION + ")." + (f" Running now: {now}." if now else ""), className="muted-note")
    return html.Div([note, html.Div(html.Table([html.Thead(html.Tr([
        html.Th(h, title=STALE_HELP.get(h)) for h in head])), html.Tbody(rows)],
        className="daily-table vs-table"), className="table-wrap")])


def _partial_text(row, gran):
    return " (partial)" if row.get("partial") and gran != "daily" else ""


def trend_figs(v, ui):
    gran, fleet = v["gran"], v["trend"]["fleet"]
    if not fleet:
        return [ui["empty_fig"]("Reseat %"), ui["empty_fig"]("Other faults by cause")]
    f1 = go.Figure(layout=ui["base_layout"](f"Reseat % per {UNIT[gran]}", height=320))
    multi = "per_crane" in v["trend"]
    if multi:
        for c, rows in v["trend"]["per_crane"].items():
            if rows:
                f1.add_scatter(x=[r["period"] for r in rows], y=[r["reseat_pct"] for r in rows], name=O.SHORT[c],
                               mode="lines+markers", line=dict(color=CRANE_COLORS[c], width=2), marker=dict(size=5))
    f1.add_scatter(x=[r["period"] for r in fleet], y=[r["reseat_pct"] for r in fleet],
                   name="All cranes" if multi else O.crane_label(v["sel"]), mode="lines+markers",
                   line=dict(color="#0b0b0b", width=3, dash="dot" if multi else "solid"), marker=dict(size=6))
    f1.update_yaxes(ticksuffix="%", rangemode="tozero")
    f2 = go.Figure(layout=ui["base_layout"](f"Other faults by cause per {UNIT[gran]}", height=320))
    comp = [r for r in fleet if r["source"] == "computed"]
    for c, label in O.CAUSES:
        ys = [r[c] for r in comp]
        if any(ys):
            f2.add_bar(x=[r["period"] for r in comp], y=ys, name=label,
                       marker=dict(color=CAUSE_COLORS[c], line=dict(width=0)))
    f2.update_layout(barmode="stack", bargap=0.3)
    if not comp:
        f2 = ui["empty_fig"](f"Other faults by cause per {UNIT[gran]}")
    return [f1, f2]


def summary_title(v):
    if v["gran"] != "daily":
        return SUMMARY_TITLE[v["gran"]]
    return f"Daily summary — {'all cranes' if v['sel'] == 'all' else O.SHORT[v['sel']]}"


def summary_table(rows, gran, total=None):
    if not rows:
        return html.Div("No data in this period.", className="muted-note")
    fmt = {"daily": "%a %d %b %Y", "weekly": "week of %d %b %Y", "monthly": "%B %Y"}[gran]
    head = [{"daily": "Date", "weekly": "Week", "monthly": "Month"}[gran]] + [l for _c, l, _k in SUMMARY_COLS]
    body = []
    for r in rows:
        badges = []
        if r["source"] == "report history":
            badges.append(html.Span(" report", className="badge neutral"))
        elif r.get("partial") and gran != "daily":
            badges.append(html.Span(" partial", className="badge warn"))
        cells = [html.Td([f"{_ts(r['period']):{fmt}}"] + badges)]
        for col, _l, kind in SUMMARY_COLS:
            cells.append(html.Td(_p(r.get(col)) if kind == "p" else _n(r.get(col))))
        body.append(html.Tr(cells))
    # the period total, unless the report's older weekly/monthly totals are mixed in
    if total and not any(r["source"] == "report history" for r in rows):
        body.insert(0, html.Tr([html.Td("Whole period")] +
                               [html.Td(_p(total.get(c)) if k == "p" else _n(total.get(c))) for c, _l, k in SUMMARY_COLS],
                               className="total-row"))
    return html.Div(html.Table([html.Thead(html.Tr([html.Th(h) for h in head])), html.Tbody(body)],
                               className="daily-table"), className="table-wrap summary-wrap")


def hourly_fig(hv, ui):
    bh = hv["by_hour"]
    if not any(r["places"] for r in bh):
        return ui["empty_fig"]("Reseat % by hour of day")
    rate = [round(r["reseats"] / r["places"] * 100, 1) if r["places"] else None for r in bh]
    f1 = go.Figure(layout=ui["base_layout"]("Reseat % by hour of day (whole period)", height=300))
    f1.add_bar(x=[f"{r['hour']:02d}:00" for r in bh], y=rate, marker=dict(color="#d62728", line=dict(width=0)),
               customdata=[[r["reseats"], r["places"]] for r in bh],
               hovertemplate="%{x}: %{y:.1f}% (%{customdata[0]} of %{customdata[1]} places)<extra></extra>")
    f1.update_yaxes(ticksuffix="%")
    f1.update_layout(hovermode="closest")
    return f1


def _place_bars(rows, style, labels, title, show_text, ui):
    fig = go.Figure(layout=ui["base_layout"](title, height=360))
    for col, name, color in style:
        n = [r[col] or 0 for r in rows]
        pct = [round(k / r["p_n"] * 100, 2) if r["p_n"] else None for k, r in zip(n, rows)]
        fig.add_bar(x=labels, y=pct, name=name, marker=dict(color=color, line=dict(width=0)),
                    text=[f"{p:g}" if k else "" for p, k in zip(pct, n)] if show_text else None,
                    textposition="outside", textfont=dict(size=10),
                    customdata=[[k, r["p_n"]] for k, r in zip(n, rows)],
                    hovertemplate=f"{name}: %{{y:.2f}}% (%{{customdata[0]}} of %{{customdata[1]}})<extra></extra>")
    fig.update_layout(barmode="group", bargap=0.25, bargroupgap=0.05)
    fig.update_yaxes(range=[0, 108], title=dict(text="percentage", font=dict(size=11)))
    fig.update_xaxes(type="category")
    return fig


def place_section(v, ui):
    pv = v["place"]
    if not pv["weekly"]:
        return html.Div("No place jobs with job-level detail in this period.", className="muted-note")
    parts = [html.Div("Place jobs only, hoisting interruptions left out. "
                      "fail_coarse / fail_fine = the AI failed at gantry height or at fine-positioning height; "
                      "fail_timeout = move limit + CCS timeout. Weekly chart weeks start Monday.", className="muted-note")]
    labels = [f"{_ts(r['week']):%d %b}{' (partial)' if r['partial'] else ''}<br>jobs: {r['p_n']}" for r in pv["weekly"]]
    parts.append(html.Div(ui["chart"](_place_bars(pv["weekly"], PLACE_WEEKLY_STYLE, labels,
                                                  "Place job outcomes, by week", True, ui),
                                      "place_weekly"), className="panel"))
    for c, rows in pv["daily"].items():
        labels = [f"{_ts(r['date']):%d %b}<br>({r['p_n']})" for r in rows]
        fig = _place_bars(rows, PLACE_DAILY_STYLE, labels,
                          f"{O.crane_label(c)}: number of jobs {sum(r['p_n'] for r in rows)}", len(rows) <= 14, ui)
        parts.append(html.Div(ui["chart"](fig, "place_daily"), className="panel place-panel"))
    return html.Div(parts)


VERDICT_CLS = {"better": "good", "worse": "bad", "leaning better": "good-soft", "leaning worse": "warn",
               "about the same": "neutral", "no difference seen": "neutral", "not clear yet": "neutral",
               "too few jobs": "neutral", "unchanged on the crane": "neutral", "mixed signals": "neutral"}


VERSION_PALETTE = ["#9ec5f0", "#2a78d6", "#1baf7a", "#eda100", "#4a3aa7", "#e34948", "#7f7f7f"]


CRIT_NAMES = {k: n for k, n, _h, _u in O.CRITERIA}
CRIT_HELP = {"reseats": "reseats ÷ places", "completion": "jobs the AI finished ÷ jobs (= 100 − other fault %)",
             "ai_faults": "jobs failed by the AI itself (move limit, detection error, uncertain targets, "
                          "CCS timeout) ÷ jobs — hoisting interruptions by the crane/operator left out",
             "unexplained": "failed jobs with no stated reason ÷ failed jobs — how well the version reports "
                            "its faults"}


def _upgrade_state(u):
    """better / worse / same, with 'early' when the new version has run under MIN_DAYS."""
    if not u["short"]:
        return "better" if u["winner"] == u["new"] else "worse" if u["winner"] == u["old"] else "same"
    return "early better" if u["score"] > 0 else "early worse" if u["score"] < 0 else "early same"


def _days_to_confirm(u, end):
    """Rough days until this upgrade's reseat change can be told apart from chance, at today's pace."""
    rs = next(c for c in u["criteria"] if c["key"] == "reseats")
    days = (pd.Timestamp(end) - pd.Timestamp(u["at"])).total_seconds() / 86400
    more = max(O.MIN_DAYS - days, 0)
    if rs["before"] is not None and rs["after"] is not None and days > 0 and rs["a"][1]:
        p1, p2 = rs["b"][0] / rs["b"][1], rs["a"][0] / rs["a"][1]
        if p1 != p2:
            k = 1.96 + 0.84
            need = k * k * (p1 * (1 - p1) + p2 * (1 - p2)) / ((p1 - p2) * (p1 - p2))
            more = max(more, (need - rs["a"][1]) / (rs["a"][1] / days))
    return more


def verdict_banner(v):
    """The answer at the top: are the cranes on one software version, and is it the better one?"""
    vv = v["versions"]
    running = {r["crane"]: r.get("running") for r in v["cranes"] if r.get("running")}
    if not running:
        return html.Div("No software version information in this period.", className="muted-note")
    order = vv["all"]
    on = {}
    for c, ver in running.items():
        on.setdefault(ver, []).append(O.SHORT[c])
    target = max(on, key=lambda ver: (len(on[ver]), order.index(ver)))
    if len(on) == 1:
        head = (f"All cranes run v{target}" if len(v["cranes"]) > 1 else f"{on[target][0]} runs v{target}")
    else:
        head = "Cranes run different versions: " + "; ".join(
            f"v{ver} on {', '.join(cs)}" for ver, cs in sorted(on.items(), key=lambda x: -order.index(x[0])))
    lines, cls = [], "neutral"
    ends = {(r["crane"], st["start"]): st["end"] for r in v["cranes"] for st in r["stretches"] if st["start"]}
    ups = [u for u in vv["upgrades"] if u["new"] == target and running.get(u["crane"]) == target]
    if ups:
        fin = vv["final"]
        if fin["best"]:
            lines.append(f"{fin['title']}. {fin['confidence']}.")
        # upgrades under MIN_DAYS are only read when there is nothing better to go on
        base = [u for u in ups if not u["short"]] or ups
        olds = {u["old"] for u in base}
        old = f"v{olds.pop()}" if len(olds) == 1 else "the version it replaced"
        states = [_upgrade_state(u) for u in base]
        good = sum(s.endswith("better") for s in states)
        bad = sum(s.endswith("worse") for s in states)
        word, cls = (("better than", "good") if good > bad else ("worse than", "bad") if bad > good
                     else ("about the same as", "neutral"))
        k = max(good, bad)
        where = f" on {k} of {len(base)} cranes judged" if k and len(base) > 1 else ""
        rs = [next(c for c in u["criteria"] if c["key"] == "reseats") for u in base]
        rs = [c for c in rs if c["before"] is not None and c["after"] is not None]
        avg = (f" Reseats {sum(c['before'] for c in rs) / len(rs):.1f}% → {sum(c['after'] for c in rs) / len(rs):.1f}%"
               f"{' on average' if len(rs) > 1 else ''}." if rs else "")
        early = any(s.startswith("early") for s in states)
        lines.append(f"{'Early readings: ' if early else ''}v{target} is {word} {old}{where}.{avg}")
        for u in ups:
            if u["short"]:
                more = max(1, math.ceil(_days_to_confirm(u, ends.get((u["crane"], u["at"]), u["at"]))))
                lines.append(f"{O.SHORT[u['crane']]} is too early to judge: its reseat change needs about {more} more "
                             f"day{'s' if more != 1 else ''} of data at the current pace.")
    if len(on) > 1:
        lines.append(f"Goal: one stable version on all cranes — v{target} is on {len(on[target])} of {len(running)}.")
    return html.Div([html.Div(head, className="action-headline decision-title")] +
                    [html.Div(t, className="early-signs") for t in lines],
                    className=f"action-card decision-card {cls}")


FAULT_HELP = {
    "reseats": "The container was placed but had to be lifted and set down again (named in a later reseat "
               "request).",
    "other_faults": "Every job that did not finish normally (all the rows below).",
    "fail_hoisting": "The crane side stopped the job before the AI finished: in the logs the crane system ('CCS') "
                     "closes the job, e.g. the operator takes over, a timeout or an interlock. Usually not the AI's fault.",
    "fail_move_limit": "The AI needed more correction moves than allowed.",
    "fail_detection_error": "The camera software could not find the container.",
    "fail_uncertain_targets": "The AI did not trust the corner targets it found.",
    "fail_ccs_timeout": "The crane system did not answer the AI in time.",
    "fail_other": "The job failed and the software gave no reason.",
}


def versions_glance(v):
    vv = v["versions"]
    if not vv["scorecard"]:
        return html.Div("No software version information in this period.", className="muted-note")
    body = []
    for r in vv["scorecard"]:
        on = [O.SHORT[c["crane"]] for c in v["cranes"] if c.get("running") == r["version"]]
        body.append(html.Tr([
            html.Td(f"v{r['version']}", className="score-kpi"),
            html.Td(f"{len(on)} crane{'s' if len(on) != 1 else ''} ({', '.join(on)})" if on else "none now"),
            html.Td(f"{_ts(r['start']):%d %b %Y}"), html.Td(_n(r["jobs"])),
            html.Td(_p(r["reseats"])), html.Td(_p(r["other_fault_pct"])),
            html.Td(stale_cell([x for x in v["stale"] if x["version"] == r["version"]])),
            html.Td(stale_time([x for x in v["stale"] if x["version"] == r["version"]])),
        ]))
    head = ["Version", "Running now on", "Since", "Jobs", "Reseat %", "Other fault %", "Stale cameras", "Time stale"]
    return html.Div([
        html.Div(html.Table([html.Thead(html.Tr([html.Th(h, title=STALE_HELP.get(h))
                                                 for h in head])), html.Tbody(body)],
                            className="daily-table vs-table"), className="table-wrap"),
        html.Div("Rates are for the selected period and mix cranes — a version that ran on a good crane looks "
                 "better here. How each crane did before and after its upgrade is under 'More detail'.",
                 className="muted-note"),
    ])


FAULT_ROWS = [("reseats", "Reseats", "places")] + [("other_faults", "Other faults — all", "jobs")] + \
             [(c, ("· No reason given" if c == "fail_other" else f"· {label}"), "jobs") for c, label in O.CAUSES]


def faults_glance(v):
    """Each fault type as a % (of places for reseats, of jobs otherwise), per version."""
    tot = v["summary_total"]
    vers = v["versions"]["scorecard"]
    cols = [("This period", tot, tot["places"], tot["jobs"])] + \
           [(f"v{r['version']}", r["counts"], r["places"], r["jobs"]) for r in vers]
    if len(vers) == 1:
        cols = cols[:1]          # one version: its column would repeat the period's
    body = []
    for key, label, of in FAULT_ROWS:
        if not any(c[1].get(key) for c in cols):
            continue
        cells = []
        for _h, counts, places, jobs in cols:
            n, base = counts.get(key) or 0, places if of == "places" else jobs
            cells.append(html.Td(f"{n / base * 100:.1f}% ({n:,})" if base else "–"))
        body.append(html.Tr([html.Td(label, className="score-kpi" if not label.startswith("·") else None,
                                     title=FAULT_HELP.get(key))] + cells,
                            className="total-row" if key == "other_faults" else None))
    head = ["Fault"] + [c[0] for c in cols]
    return html.Div([
        html.Div(html.Table([html.Thead(html.Tr([html.Th(h) for h in head])), html.Tbody(body)],
                            className="daily-table vs-table"), className="table-wrap"),
        html.Div("Hover a fault for what it means. Reseats are a % of places; the other faults a % of jobs. 'No reason given' = the job failed "
                 "without the software saying why — a version that reports its faults clearly keeps this low. "
                 "Days from the legacy report (before the crane logs) count as v" + O.SHEET_VERSION + ".", className="muted-note"),
    ])


def upgrade_marks(v):
    """[(day, label)] — one per day and new version, e.g. ('2026-06-09', 'C2, C3 → v2.5.0rc1')."""
    marks = {}
    for u in v["versions"]["upgrades"]:
        key = (u["at"][:10], u["new"])
        marks.setdefault(key, []).append(O.SHORT[u["crane"]])
    return [(d, f"{', '.join(cs)} → v{new}") for (d, new), cs in sorted(marks.items())]


STALE_HELP = {
    "Stale cameras": "Times a camera went stale for 3 minutes or more (the camera log shows it stopped sending, had "
                     "no detections, or its picture froze), taken only from the camera log. 'auto-fixed' = the camera "
                     "software logged a restart and the camera came back within 5 minutes with no service stop. "
                     "'service stop' = the log shows a stop command while it was stale (the log does "
                     "not say who sent it). The rest cleared without a restart. The version is the one in the crane's "
                     "job log at that moment; stale periods before the job logs start only count in the crane total.",
    "Time stale": "How long those cameras were stale: all stale periods added up, and the longest single one "
                  "(from the first to the last stale line in the camera log).",
}


def _dur(minutes):
    if minutes < 1:
        return "<1 min"
    return f"{minutes:.0f} min" if minutes < 90 else f"{minutes / 60:.1f} h"


def stale_time(rows):
    """'2.5 h total · longest 45 min' for a set of stale-camera periods."""
    if not rows:
        return "–"
    total = 0.0
    for r in rows:
        total += r["minutes"] or 0
    longest = max(r["minutes"] or 0 for r in rows)
    return _dur(total) if len(rows) == 1 else f"{_dur(total)} total · longest {_dur(longest)}"


def stale_cell(rows):
    """'5 (2 auto-fixed, 3 service stop)' for a set of stale-camera periods."""
    if not rows:
        return "none"
    auto = sum(r["ended"] == "fixed by automatic restart" for r in rows)
    stop = sum(r["ended"] == "service stop" for r in rows)
    failed = sum(r["ended"] == "restart did not fix it" for r in rows)
    return (f"{len(rows)} ({auto} auto-fixed, {stop} service stop"
            + (f", {failed} restart did not fix it" if failed else "") + ")")


def trend_glance(v, ui):
    rows, gran = v["trend"]["fleet"], v["gran"]
    title = f"Reseat % and other fault % per {UNIT[gran]} — dashed lines = software upgrades"
    if not rows:
        return ui["chart"](ui["empty_fig"](title), "ov_trend_reseat")
    fig = go.Figure(layout=ui["base_layout"](title, height=260))
    # each point sits in the middle of its day/week/month, so an upgrade line falls inside the period it splits
    mids, labels = [], []
    for r in rows:
        s = pd.Timestamp(r["period"])
        e = O.period_end(s, gran) + pd.Timedelta(days=1)
        mids.append(f"{s + (e - s) / 2:%Y-%m-%d %H:%M}")
        labels.append(f"{s:{PERIOD_FMT[gran]}}")
    for key, name, color in (("reseat_pct", "Reseat %", "#d62728"), ("other_fault_pct", "Other fault %", "#2a78d6")):
        fig.add_scatter(x=mids, y=[r[key] for r in rows], name=name, mode="lines+markers", customdata=labels,
                        hovertemplate=f"%{{customdata}}: %{{y:.1f}}%<extra>{name}</extra>",
                        line=dict(color=color, width=2), marker=dict(size=5))
    for i, (d, label) in enumerate(upgrade_marks(v)):
        fig.add_vline(x=pd.Timestamp(d).value / 1e6, line=dict(color="#52514e", width=1, dash="dash"))
        fig.add_annotation(x=d, y=1 - 0.09 * (i % 3), yref="paper", text=label, showarrow=False, xanchor="left",
                           font=dict(size=10, color="#52514e"), bgcolor="rgba(252,252,251,0.85)")
    fig.update_yaxes(ticksuffix="%", rangemode="tozero")
    fig.update_layout(height=300)
    return html.Div(ui["chart"](fig, "ov_trend_reseat"), className="panel")


def _upgrade_verdict(u):
    if u["short"]:
        return html.Span(f"too early — under {O.MIN_DAYS} days", className="badge neutral")
    if u["winner"] == u["new"]:
        return html.Span(f"v{u['new']} better", className="badge good")
    if u["winner"] == u["old"]:
        return html.Span(f"v{u['new']} worse", className="badge bad")
    return html.Span("no clear difference", className="badge neutral")


def _upgrades_table(upgrades):
    """One row per upgrade: the crane's own numbers before and after, and the verdict."""
    head = ["Crane", "Upgrade", "On", "Jobs before / after", "Reseat %", "Other fault %", "Verdict"]
    body = []
    for u in upgrades:
        c = {x["key"]: x for x in u["criteria"]}
        rs, cp = c["reseats"], c["completion"]
        arrow = lambda b, a: "–" if b is None or a is None else f"{b:.1f}% → {a:.1f}%"
        body.append(html.Tr([
            html.Td(O.crane_label(u["crane"]), className="score-kpi"),
            html.Td(f"v{u['old']} → v{u['new']}", className="mono"), html.Td(f"{_ts(u['at']):%d %b %Y}"),
            html.Td(f"{cp['b'][1]:,} / {cp['a'][1]:,}"),
            html.Td(arrow(rs["before"], rs["after"])),
            html.Td(arrow(None if cp["before"] is None else 100 - cp["before"],
                          None if cp["after"] is None else 100 - cp["after"])),
            html.Td(_upgrade_verdict(u)),
        ]))
    return html.Div(html.Table([html.Thead(html.Tr([html.Th(h) for h in head])), html.Tbody(body)],
                               className="daily-table vs-table"), className="table-wrap")


def decision_section(v):
    vv = v["versions"]
    if not vv["upgrades"]:
        return html.Div("No crane changed software version in this period.", className="muted-note")
    return html.Div([
        _upgrades_table(vv["upgrades"]),
        html.Div(f"Same crane, before and after. A version only counts as better or worse when the crane itself "
                 f"changed and by more than the other cranes did over the same weeks. Upgrades with under "
                 f"{O.MIN_DAYS} days on either side are not judged yet.", className="muted-note"),
    ])


def version_fig(v, ui):
    """Which version each crane ran, over the selected period."""
    order = v["versions"]["all"]
    colors = {ver: VERSION_PALETTE[i % len(VERSION_PALETTE)] for i, ver in enumerate(order)}
    labels = [O.crane_label(r["crane"]) for r in v["cranes"]]
    fig = go.Figure(layout=ui["base_layout"]("Software version on each crane in this period",
                                             height=90 + 46 * len(labels)))
    for ver in order:
        sts = [(O.crane_label(r["crane"]), st) for r in v["cranes"] for st in r["stretches"] if st["version"] == ver]
        if not sts:
            continue
        fig.add_bar(y=[c for c, _s in sts],
                    x=[max((_ts(s["end"]) - _ts(s["start"])).total_seconds() * 1000, 3.6e6) for _c, s in sts],
                    base=[s["start"] for _c, s in sts], orientation="h", name=f"v{ver}",
                    marker=dict(color=colors[ver], line=dict(width=0)),
                    customdata=[[f"{_ts(s['start']):%d %b %H:%M}", f"{_ts(s['end']):%d %b %H:%M}", s["jobs"]]
                                for _c, s in sts],
                    hovertemplate=f"v{ver}: %{{customdata[0]}} → %{{customdata[1]}} (%{{customdata[2]}} jobs)<extra></extra>")
    fig.update_layout(barmode="overlay", hovermode="closest")
    fig.update_xaxes(type="date")
    fig.update_yaxes(categoryorder="array", categoryarray=labels, autorange="reversed")
    return fig


def length_ft(mm):
    return "–" if mm is None else f"{round(mm / 304.8)} ft"


def failed_jobs(fv, links=True):
    rows_in, total = fv["rows"], fv["total"]
    if not total:
        return html.Div("No failed jobs in this period.", className="muted-note"), "0 jobs"
    head = ["Date", "Time", "Crane", "Job ID", "Type", "Length", "Coarse", "Fine", "Outcome", "Rail car", ""]
    rows = []
    for r in rows_in:
        ts = pd.Timestamp(r["ts"])
        link = dcc.Link("🎞", href=f"/review?rec={r['recording']}", title="Open camera recording") \
            if links and r["recording"] else ""
        rows.append(html.Tr([
            html.Td(f"{ts:%d %b %Y}"), html.Td(f"{ts:%H:%M:%S}"), html.Td(O.SHORT[r["crane"]]),
            html.Td(r["job_id"], className="mono"), html.Td(r["mode"]), html.Td(length_ft(r["length"])),
            html.Td(r["r_coarse"] or "–"), html.Td(r["r_fine"] or "–"), html.Td(r["outcome"]),
            html.Td(r["rail_car"] or "–", className="mono"), html.Td(link)]))
    shown = f", showing the newest {len(rows_in)} of {total:,}" if total > len(rows_in) else ""
    note = html.Div(f"Newest first{shown}." + (" 🎞 opens the job's camera recording when it is still on disk."
                                                if links else ""), className="muted-note")
    table = html.Div(html.Table([html.Thead(html.Tr([html.Th(h) for h in head])), html.Tbody(rows)],
                                className="daily-table"), className="table-wrap")
    return html.Div([note, table]), f"{total:,} jobs"


def footnote(ops):
    meta = ops["meta"]
    log_from = min(ops["log_from"].values()) if ops["log_from"] else None
    src = []
    if meta:
        src.append(f"the legacy report ({meta.get('source')}, imported {meta.get('imported_at', '')[:10]}) for dates "
                   f"before the crane logs" + (f" (logs start {log_from:%d %b %Y})" if log_from is not None else ""))
    src.append("crane guidance logs classified with the report's rules")
    return ("Definitions as in the legacy report: reseat % = reseats ÷ places · other faults = jobs − ok − "
            "reseats · other fault % = other faults ÷ jobs · weeks start Sunday · "
            "all times site time. Sources: " + "; ".join(src) + ".")


def charts(v, ui):
    """The charts, kept out of the way at the bottom of the page."""
    parts = []
    if v["versions"]["scorecard"]:
        parts.append(html.Div(ui["chart"](version_fig(v, ui), "ov_versions"), className="panel"))
    parts.append(html.Div(ui["chart"](trend_figs(v, ui)[1], "ov_trend_faults"), className="panel"))
    parts.append(html.Div(ui["chart"](hourly_fig(v["hourly"], ui), "ov_hourly_bar"), className="panel place-panel"))
    parts.append(place_section(v, ui))
    return html.Div(parts, className="charts-body")


def render(v, ops, ui, links=True):
    """Dash components for every view-dependent section, keyed by section."""
    failed_el, failed_n = failed_jobs(v["failed"], links)
    return {"note": v["note"], "verdict": verdict_banner(v), "kpis": kpi_tiles(v["kpis"], ui),
            "versions": versions_glance(v), "faults": faults_glance(v),
            "trend": trend_glance(v, ui),
            "decision": decision_section(v),
            "cranes": crane_table(v), "summary_title": summary_title(v),
            "summary": summary_table(v["summary"], v["gran"], v["summary_total"]),
            "daily_title": summary_title(dict(v, gran="daily")) if v["summary_daily"] else "",
            "daily": summary_table(v["summary_daily"], "daily", v["summary_total"]) if v["summary_daily"] else None,
            "failed": failed_el, "failed_n": failed_n, "recs": rec_cards(v["recs"]), "charts": charts(v, ui)}


# ---------------------------------------------------------------- callbacks --
def register(app, get_ops, ui, crane_from_path):
    @app.callback(
        [Output("ov-period", "value"), Output("ov-dates", "start_date"), Output("ov-dates", "end_date")],
        [Input("ov-period", "value"), Input("ov-dates", "start_date"), Input("ov-dates", "end_date")],
        prevent_initial_call=True)
    def sync_period_and_dates(preset, dfrom, dto):
        """Keep the preset buttons and the date picker from contradicting each other."""
        if ctx.triggered_id == "ov-period":
            if preset is not None and (dfrom or dto):
                return no_update, None, None          # preset clicked: drop the custom dates
            raise PreventUpdate
        if dfrom or dto:
            if preset is not None:
                return None, no_update, no_update     # dates picked: no preset is active
            raise PreventUpdate
        if preset is None:
            return DEFAULT_PERIOD, no_update, no_update   # dates cleared: back to the default
        raise PreventUpdate

    OUT = ["note", "verdict", "kpis", "versions", "faults", "trend", "decision", "cranes", "summary_title", "summary",
           "daily_title", "daily", "failed", "failed_n", "recs", "charts"]
    IDS = {"note": "ov-period-note", "summary_title": "ov-summary-title", "daily_title": "ov-daily-title",
           "failed_n": "ov-failed-count"}

    @app.callback(
        [Output(IDS.get(k, f"ov-{k}"), "children") for k in OUT] + [Output("ov-footnote", "children"),
                                                                   Output("ov-datakey", "data")],
        [Input("url", "pathname"), Input("ov-period", "value"), Input("ov-dates", "start_date"),
         Input("ov-dates", "end_date"), Input("ov-gran", "value"), Input("ov-refresh", "n_intervals")],
        State("ov-datakey", "data"))
    def update(pathname, preset, dfrom, dto, gran, _n, shown):
        ops = get_ops()
        key = str(ops.get("_key"))
        # the 10 s timer only redraws the page when the parser has written new data
        if ctx.triggered_id == "ov-refresh" and key == shown:
            raise PreventUpdate
        sel = crane_from_path(pathname)
        if not len(ops["daily"]):
            return [html.Div("No data yet.", className="muted-note")] + [None] * len(OUT) + [key]
        if ctx.triggered_id == "ov-period" and preset:
            dfrom = dto = None    # a preset click wins; the sync callback clears the picker next
        v = O.view(ops, sel, preset or DEFAULT_PERIOD, dfrom, dto, gran or "weekly")
        r = render(v, ops, ui)
        return [r[k] for k in OUT] + [footnote(ops), key]

    @app.callback(Output("ov-dl-csv", "data"), Input("ov-btn-csv", "n_clicks"),
                  [State("url", "pathname"), State("ov-period", "value"), State("ov-dates", "start_date"),
                   State("ov-dates", "end_date"), State("ov-gran", "value")], prevent_initial_call=True)
    def download_summary(n, pathname, preset, dfrom, dto, gran):
        if not n:
            raise PreventUpdate
        ops = get_ops()
        sel = crane_from_path(pathname)
        v = O.view(ops, sel, preset or DEFAULT_PERIOD, dfrom, dto, gran or "weekly")
        cols = ["period", "source", "partial"] + [c for c, _l, _k in SUMMARY_COLS]
        out = pd.DataFrame(v["summary"]).reindex(columns=cols)
        for c, _l, kind in SUMMARY_COLS:
            out[c] = out[c].round(2) if kind == "p" else out[c].astype("Int64")
        out = out.rename(columns={c: l for c, l, _k in SUMMARY_COLS})
        scope = "all-cranes" if sel == "all" else O.SHORT[sel]
        return dict(content=out.to_csv(index=False),
                    filename=f"crane_{v['gran']}_summary_{scope}_{v['start'].replace('-', '')}_{v['end'].replace('-', '')}.csv")
