"""Self-contained, offline HTML snapshot of the overview.

The file carries the overview's data (daily counts, the report's history and one
compact row per job) plus a JavaScript copy of ops.view() (snapshot_calc.js),
so it offers the same crane, preset, custom date range and granularity choices
as the dashboard and opens in any browser without the dashboard, the database
or a network connection. test_snapshot_parity.py checks the JavaScript returns
exactly what ops.view() returns.
"""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import plotly.io as pio
from plotly.offline import get_plotlyjs

import ops as O
import overview as V
from help_text import HELP, LABELS

BASE = Path(__file__).resolve().parent
EPOCH = pd.Timestamp("1970-01-01")
HELP_KEYS = ["ov_jobs", "ov_picks", "ov_places", "ov_reseats", "ov_reseat_pct", "ov_other_faults",
             "ov_other_fault_pct", "ov_trend_reseat", "ov_trend_faults", "ov_hourly_bar", "ov_versions",
             "place_daily", "place_weekly"]


# ------------------------------------------------------------ data export ---
def _days(s: pd.Series) -> list:
    return [int(x) for x in (s - EPOCH).dt.days]


def _ints(s: pd.Series) -> list:
    return [None if pd.isna(v) else int(v) for v in s]


def _codes(s: pd.Series, values: list) -> list:
    idx = {v: i for i, v in enumerate(values)}
    return [-1 if (v is None or (isinstance(v, float) and np.isnan(v))) else idx[v] for v in s]


def snapshot_data(ops: dict) -> dict:
    """The data snapshot_calc.js needs to reproduce ops.view(), in compact columns."""
    d = ops["daily"]
    daily = {"date": _days(d["date"]), "crane": [O.CRANES.index(c) for c in d["crane"]]}
    for c in O.COUNTS + O.PLACE_COLS:
        daily[c] = _ints(d[c])
    hist = {}
    for g, h in ops["hist"].items():
        if h is not None and len(h):
            hist[g] = {"period": _days(h["period"]),
                       **{c: _ints(h[c]) for c in ["jobs", "picks", "places", "reseats", "other_faults"]}}
    j = ops["jobs"].sort_values("start_ts", kind="stable")
    ms = (j["start_ts"] - EPOCH) // pd.Timedelta(milliseconds=1)
    dicts = {"mode": sorted(j["mode"].dropna().unique()), "outcome": sorted(j["report_outcome"].dropna().unique()),
             "result": sorted(set(j["result_coarse"].dropna()) | set(j["result_fine"].dropna())),
             "length": sorted(float(x) for x in j["container_length"].dropna().unique()),
             "rail": sorted(j["rail_car"].dropna().unique()), "version": sorted(j["version"].dropna().unique())}
    dicts["length"] = [int(x) if x.is_integer() else x for x in dicts["length"]]
    jobs = {
        "t": [int(x) for x in np.diff(ms.to_numpy(), prepend=0)],   # ms, each relative to the previous job
        "crane": [O.CRANES.index(c) for c in j["crane"]],
        "mode": _codes(j["mode"], dicts["mode"]), "out": _codes(j["report_outcome"], dicts["outcome"]),
        "r_coarse": _codes(j["result_coarse"], dicts["result"]), "r_fine": _codes(j["result_fine"], dicts["result"]),
        "len": _codes(j["container_length"].map(lambda x: x if pd.isna(x) else (int(x) if float(x).is_integer() else x)),
                      dicts["length"]),
        "rail": _codes(j["rail_car"], dicts["rail"]),
        "ver": _codes(j["version"], dicts["version"]),
        # ids are only shown for failed jobs
        "id": [i if o != "ok" else "" for i, o in zip(j["job_id"], j["report_outcome"])],
        "dict": dicts,
    }
    consts = {"CRANES": O.CRANES, "SHORT": O.SHORT, "CAUSES": [list(c) for c in O.CAUSES], "COUNTS": O.COUNTS,
              "PLACE_COLS": O.PLACE_COLS, "KPI_KEYS": O.KPI_KEYS, "MIN_PLACES": O.MIN_PLACES,
              "FAILED_LIMIT": O.FAILED_LIMIT, "VERSION_MIN": O.VERSION_MIN,
              "SAME_PTS": O.SAME_PTS, "Z95": O.Z95, "Z80": O.Z80, "Z99": O.Z99, "MIN_DAYS": O.MIN_DAYS,
              "AI_FAULTS": O.AI_FAULTS}
    r = ops.get("stale")
    stale = [] if r is None or not len(r) else [
        {c: (f"{x[c]:%Y-%m-%d %H:%M:%S}" if c in ("start", "end") else x[c] if isinstance(x[c], str)
             else O._num(x[c])) for c in O.STALE_COLS} for _, x in r.iterrows()]
    return {"consts": consts, "daily": daily, "hist": hist, "jobs": jobs, "stale": stale}


def _layouts(ui: dict) -> tuple[dict, dict, dict]:
    """The dashboard's chart layout, its Plotly template and the 'no data' note."""
    fig = json.loads(pio.to_json(go.Figure(layout=ui["base_layout"]("", height=300)), validate=False))
    template = fig["layout"].pop("template", None)
    empty = json.loads(pio.to_json(ui["empty_fig"](""), validate=False))["layout"]["annotations"][0]
    return fig["layout"], template, empty


def build_snapshot(ops: dict, ui: dict, generated: dt.datetime | None = None) -> str:
    generated = generated or dt.datetime.now()
    base, template, empty = _layouts(ui)
    first, last = O.data_range(ops)
    data = {
        "generated": generated.strftime("%d %b %Y %H:%M"),
        "first": f"{first:%Y-%m-%d}" if first is not None else None,
        "last": f"{last:%Y-%m-%d}" if last is not None else None,
        "cranes": [{"key": "all", "label": "All cranes"}] + [{"key": c, "label": O.crane_label(c)} for c in O.CRANES],
        "periods": [{"key": k, "label": l} for k, l in V.PERIODS],
        "default_period": V.DEFAULT_PERIOD,
        "grans": [{"key": k, "label": l} for k, l in V.GRANS],
        "help": {k: [[l, t] for l, t in zip(LABELS, HELP[k])] for k in HELP_KEYS},
        "template": template, "base_layout": base, "empty_note": empty,
        "footnote": V.footnote(ops),
        "ui": {"kpi_defs": V.KPI_DEFS, "priority_cls": V.PRIORITY_CLS, "unit": V.UNIT,
               "summary_title": V.SUMMARY_TITLE, "summary_cols": V.SUMMARY_COLS, "crane_colors": V.CRANE_COLORS,
               "cause_colors": V.CAUSE_COLORS, "place_weekly_style": V.PLACE_WEEKLY_STYLE,
               "place_daily_style": V.PLACE_DAILY_STYLE, "verdict_cls": V.VERDICT_CLS,
               "criteria": [[k, n] for k, n, _h, _u in O.CRITERIA], "crit_help": V.CRIT_HELP,
               "version_palette": V.VERSION_PALETTE, "min_days": O.MIN_DAYS, "fault_rows": V.FAULT_ROWS,
               "fault_help": V.FAULT_HELP, "stale_help": V.STALE_HELP},
        "raw": snapshot_data(ops), "sheet_version": O.SHEET_VERSION,
    }
    payload = json.dumps(data, separators=(",", ":"), ensure_ascii=False, default=str).replace("</", "<\\/")
    tpl = (BASE / "snapshot_template.html").read_text(encoding="utf-8")
    for marker, content in {
        "/*__CSS__*/": (BASE / "assets" / "style.css").read_text(encoding="utf-8"),
        "/*__PLOTLY__*/": get_plotlyjs(),
        "/*__DATA__*/": "window.SNAPSHOT = " + payload + ";",
        "/*__CALC__*/": (BASE / "snapshot_calc.js").read_text(encoding="utf-8"),
        "/*__UI__*/": (BASE / "snapshot_ui.js").read_text(encoding="utf-8"),
    }.items():
        tpl = tpl.replace(marker, content, 1)
    return tpl


def snapshot_filename(generated: dt.datetime | None = None) -> str:
    generated = generated or dt.datetime.now()
    return f"crane_snapshot_{generated:%Y%m%d_%H%M}.html"
