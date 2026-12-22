"""Multi-crane vision-guidance performance dashboard.

Run:  python app.py   (or run.bat in the project root, which also starts the
log watcher).  Serves http://127.0.0.1:8050 (set PORT to change).

Pages: /            consolidated view across cranes
       /C1../C5     per-crane views
       /engineering accuracy, cycle time, camera and connection health
       /review      recordings viewer for problematic jobs (camera images)
       /maintenance checklist derived from the logs

Data comes from data/crane_vision.duckdb, kept fresh by `parser.py --watch`.
KPI targets live in targets.json (edited live).
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import shutil
import tarfile
import time
import urllib.parse
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
import plotly.graph_objects as go
from dash import ALL, Dash, Input, Output, State, callback_context, dcc, html
from dash.exceptions import PreventUpdate
from flask import abort, send_from_directory
from plotly.subplots import make_subplots

from parser import CRANES, CRANE_ROOT, DB_FILE, ROOT, run_once
import ops as O
import overview
from history_import import HIST_DIR, load_history
from help_text import HELP, LABELS
from snapshot import build_snapshot, snapshot_filename

BASE = Path(__file__).resolve().parent
TARGETS_FILE = BASE / "targets.json"
REC_CACHE = BASE / "data" / "rec_cache"
ARCHIVE_DIR = ROOT / "problem_recordings"

# ---------------------------------------------------------------- palette ----
C = {
    "surface": "#fcfcfb",
    "page": "#f9f9f7",
    "ink": "#0b0b0b",
    "ink2": "#52514e",
    "muted": "#898781",
    "grid": "#e1e0d9",
    "axis": "#c3c2b7",
    "blue": "#2a78d6",
    "aqua": "#1baf7a",
    "yellow": "#eda100",
    "violet": "#4a3aa7",
    "red": "#e34948",
    "orange": "#eb6834",
    "good": "#006300",
    "bad": "#d03b3b",
}
CRANE_COLORS = dict(zip(CRANES, (C["blue"], C["aqua"], C["yellow"], C["violet"], "#d9467a")))
FONT = 'system-ui, -apple-system, "Segoe UI", sans-serif'


# ------------------------------------------------------------ data loading ----
_cache = {"mtime": None, "jobs": None, "det": None, "stab": None,
          "stab_hr": None, "incidents": None}


def _read_table(con, name):
    try:
        return con.execute(f"SELECT * FROM {name}").df()
    except duckdb.Error:
        return pd.DataFrame()


def _read_db():
    for attempt in range(6):
        try:
            con = duckdb.connect(str(DB_FILE), read_only=True)
            try:
                jobs = con.execute("SELECT * FROM jobs").df()
                det = _read_table(con, "det_health")
                stab = _read_table(con, "stability_events")
                stab_hr = _read_table(con, "stability_hourly")
                inc = _read_table(con, "incidents")
                stale = _read_table(con, "camera_stale")
            finally:
                con.close()
            return jobs, det, stab, stab_hr, inc, stale
        except duckdb.Error:
            time.sleep(0.5 * (attempt + 1))
    return (pd.DataFrame(),) * 6


def refresh_data():
    if not DB_FILE.exists():
        run_once(force=True)
    mtime = os.path.getmtime(DB_FILE)
    if _cache["mtime"] != mtime:
        jobs, det, stab, stab_hr, inc, stale = _read_db()
        if len(jobs):
            jobs["start_ts"] = pd.to_datetime(jobs["start_ts"])
            jobs["end_ts"] = pd.to_datetime(jobs["end_ts"])
            jobs["date"] = jobs["start_ts"].dt.normalize()
            jobs["hour"] = jobs["start_ts"].dt.hour
        if len(det):
            det["hour"] = pd.to_datetime(det["hour"])
        if len(stab):
            stab["ts"] = pd.to_datetime(stab["ts"])
        if len(stab_hr):
            stab_hr["hour"] = pd.to_datetime(stab_hr["hour"])
        if len(inc):
            inc["start"] = pd.to_datetime(inc["start"])
            inc["end"] = pd.to_datetime(inc["end"])
        if len(stale):
            stale["start"] = pd.to_datetime(stale["start"])
            stale["end"] = pd.to_datetime(stale["end"])
        _cache.update(mtime=mtime, jobs=jobs, det=det, stab=stab,
                      stab_hr=stab_hr, incidents=inc, stale=stale)
    return _cache["jobs"], _cache["det"]


def get_stability():
    return _cache.get("stab", pd.DataFrame()), _cache.get("stab_hr", pd.DataFrame())


def get_incidents():
    inc = _cache.get("incidents")
    return inc if inc is not None else pd.DataFrame()


def load_targets() -> dict:
    try:
        raw = json.loads(TARGETS_FILE.read_text())
        return {k: v for k, v in raw.items() if not k.startswith("_")
                and isinstance(v, (int, float))}
    except (OSError, json.JSONDecodeError):
        return {}


_ops_cache = {"key": None, "ops": None}


def get_ops() -> dict:
    """Report view of the data: crane logs + imported report history (cached)."""
    df, _det = refresh_data()
    meta = HIST_DIR / "meta.json"
    key = (_cache["mtime"], meta.stat().st_mtime if meta.exists() else None)
    if _ops_cache["key"] != key:
        ops = O.build(df, load_history())
        ops["stale"] = _cache.get("stale", pd.DataFrame())
        ops["_key"] = key
        _ops_cache.update(key=key, ops=ops)
    return _ops_cache["ops"]


def crane_from_path(pathname: str) -> str:
    """'/C1', '/engineering/C1' or '/GC01' -> 'GC01'; else 'all'."""
    seg = (pathname or "/").rstrip("/").split("/")[-1].upper()
    seg = O.BY_SHORT.get(seg, seg)
    return seg if seg in CRANES else "all"


def is_engineering(pathname: str) -> bool:
    return (pathname or "/").lower().startswith("/engineering")


# ------------------------------------------------------------- recordings ----
def recording_dirs() -> list[Path]:
    dirs = [CRANE_ROOT / c / "recordings" for c in CRANES]
    dirs.append(ARCHIVE_DIR)
    return [d for d in dirs if d.is_dir()]


def find_recording(recname: str) -> Path | None:
    for d in recording_dirs():
        p = d / recname
        if p.exists():
            return p
    return None


_SAFE_NAME = re.compile(r"^[\w.\-]+$")
_FRAME_RE = re.compile(r"time_(\d+)_index(\d)\.png$")


def prune_rec_cache(keep: int = 30) -> None:
    dirs = sorted([d for d in REC_CACHE.iterdir() if d.is_dir()],
                  key=lambda d: d.stat().st_mtime)
    for d in dirs[:-keep]:
        shutil.rmtree(d, ignore_errors=True)


def extract_recording(recname: str) -> dict | None:
    """Extract a job recording's images to the cache; return frame index."""
    if not _SAFE_NAME.match(recname):
        return None
    target = REC_CACHE / recname.replace(".tar.gz", "")
    if (target.exists() and not (target / "guidance_log.log").exists()
            and find_recording(recname) is not None):
        shutil.rmtree(target, ignore_errors=True)  # incomplete copy in the cache
    if not target.exists():
        src = find_recording(recname)
        if src is None:
            return None
        REC_CACHE.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(".part")
        try:
            shutil.rmtree(tmp, ignore_errors=True)
            tmp.mkdir(parents=True, exist_ok=True)
            with tarfile.open(src, "r:gz") as tf:
                for m in tf.getmembers():
                    if not m.isfile() or ".." in m.name:
                        continue
                    fname = Path(m.name).name
                    if not _SAFE_NAME.match(fname):
                        continue
                    keep = (fname.endswith(".png") and "/images/" in m.name) or \
                        fname == "guidance_log.log"
                    if keep:
                        with tf.extractfile(m) as fh, open(tmp / fname, "wb") as out:
                            shutil.copyfileobj(fh, out)
            os.replace(tmp, target)
        except (tarfile.TarError, OSError):
            shutil.rmtree(tmp, ignore_errors=True)
            return None
        prune_rec_cache()
    frames: dict[int, list] = {}
    for f in target.glob("time_*_index*.png"):
        m = _FRAME_RE.search(f.name)
        if m:
            ms, idx = int(m.group(1)), int(m.group(2))
            frames.setdefault(ms, [None] * 4)
            if idx < 4:
                frames[ms][idx] = f.name
    if not frames:
        return None
    times = sorted(frames)
    return {"dir": target.name, "times": times,
            "frames": {str(t): frames[t] for t in times}}


_LOG_LINE = re.compile(r"^[\d\- :,]+ - (\w+) - (.*)$")


# log lines that name the cause outright
DIAG_SIGNALS = {
    "Correction limit reached": "The AI used all its correction moves without getting the spreader aligned.",
    "Alarm 501": "The detector raised an error: it could not find the container's targets.",
    "Alarm 502": "The AI did not trust the corner targets it found and stopped.",
    "CCS wait timeout": "The crane control system (CCS) did not answer in time.",
    "Alarm 503": "A hoisting alarm stopped the job.",
    "Collision risk": "Guidance stopped the job because of a collision risk.",
    "Job cancelled by guidance": "Guidance cancelled the job.",
    "Job state: ABORTED": "The job was aborted; the log gives no reason.",
}


def job_diagnosis(jobdir: str):
    """Explain WHY a job failed from its own guidance_log.log inside the recording."""
    log_file = REC_CACHE / jobdir / "guidance_log.log"
    if not log_file.exists():
        return None
    warns, cams, retries, ccs_err, twist = {}, [0, 0, 0, 0], 0, 0, 0
    signals = set()
    last_corr = last_pred = None
    try:
        for line in log_file.read_text(encoding="utf-8",
                                       errors="replace").splitlines():
            m = _LOG_LINE.match(line)
            if not m:
                continue
            level, msg = m.groups()
            if msg.startswith("Camera votes:") and "False" in msg:
                inner = msg.split("[", 1)[-1].rstrip("]")
                for i, flag in enumerate(inner.split(",")[:4]):
                    if "False" in flag:
                        cams[i] += 1
            elif msg.startswith("Target search retry"):
                retries += 1
            elif level == "ERROR" and "CCS status" in msg:
                ccs_err += 1
            elif msg.startswith("Twistlock mismatch"):
                twist += 1
            elif msg.startswith("Correction command"):
                last_corr = msg
            elif msg.startswith("Predicted offset"):
                last_pred = msg
            signals.update(s for s in DIAG_SIGNALS if msg.startswith(s))
            if level in ("WARNING", "ERROR"):
                key = f"{level}: {msg[:110]}"
                warns[key] = warns.get(key, 0) + 1
    except OSError:
        return None

    causes = []
    if ccs_err:
        causes.append("The crane control system (CCS) closed the job before the "
                      f"vision sequence finished ({ccs_err} CCS status errors) — "
                      "the crane moved on or the operator intervened.")
    if retries:
        causes.append(f"The detector struggled to find targets in the images "
                      f"({retries} retry warnings) — poor visibility, lighting "
                      "or obstruction.")
    bad_cams = [f"camera {i} ({n}×)" for i, n in enumerate(cams) if n]
    if bad_cams:
        causes.append("Camera votes were rejected for "
                      + ", ".join(bad_cams)
                      + " — that camera's view disagreed with the others.")
    if twist:
        causes.append(f"Twistlock/corner mismatch warnings ({twist}) — possible "
                      "bent casting or misdetected corner on this container.")
    causes = [text for s, text in DIAG_SIGNALS.items() if s in signals] + causes
    if not causes:
        causes.append("No dominant fault signature in this job's log — check the "
                      "warnings below and the camera frames.")

    top_warns = sorted(warns.items(), key=lambda kv: -kv[1])[:8]
    return html.Div([
        html.Div("Why this job likely failed", className="diag-title"),
        html.Ul([html.Li(c) for c in causes], className="diag-causes"),
        html.Details([
            html.Summary(f"Log warnings/errors ({len(top_warns)} distinct, "
                         "click to expand)"),
            html.Ul([html.Li(f"{n}× {k}", className="mono small")
                     for k, n in top_warns]),
        ] + ([html.Div(last_pred, className="mono small")] if last_pred else [])
          + ([html.Div(last_corr, className="mono small")] if last_corr else []),
            className="diag-details"),
    ], className="diag-card")


# ---------------------------------------------------------------- figures ----
def base_layout(title: str, height: int = 300, **kw) -> go.Layout:
    return go.Layout(
        title=dict(text=title, font=dict(family=FONT, size=14, color=C["ink"]),
                   x=0.01, xanchor="left"),
        height=height,
        paper_bgcolor=C["surface"],
        plot_bgcolor=C["surface"],
        font=dict(family=FONT, size=12, color=C["ink2"]),
        margin=dict(l=48, r=16, t=44, b=36),
        xaxis=dict(gridcolor=C["grid"], linecolor=C["axis"], zeroline=False,
                   tickfont=dict(color=C["muted"], size=11)),
        yaxis=dict(gridcolor=C["grid"], linecolor=C["axis"],
                   zerolinecolor=C["axis"],
                   tickfont=dict(color=C["muted"], size=11)),
        legend=dict(orientation="h", y=1.02, yanchor="bottom", x=1, xanchor="right",
                    font=dict(size=11, color=C["ink2"])),
        hovermode="x unified",
        hoverlabel=dict(font=dict(family=FONT, size=12)),
        uirevision="keep",  # survive the 60 s auto-refresh without resetting zoom
        **kw,
    )


def empty_fig(title: str) -> go.Figure:
    fig = go.Figure(layout=base_layout(title))
    fig.add_annotation(text="No data for this selection", showarrow=False,
                       font=dict(size=13, color=C["muted"]))
    return fig


def help_tip(key: str) -> list:
    """ⓘ icon plus the explanation it reveals on hover/focus (see help_text.py)."""
    return [html.Span("ⓘ", className="help", tabIndex="0", role="button",
                      **{"aria-label": "What does this show?"}),
            html.Div([html.Div([html.B(f"{label}: "), text])
                      for label, text in zip(LABELS, HELP[key])],
                     className="help-pop", role="tooltip")]


def chart_head(title: str, key: str) -> html.Div:
    return html.Div([html.Span(title, className="chart-title"), *help_tip(key)],
                    className="chart-head")


def chart(fig: go.Figure, key: str) -> html.Div:
    """A graph whose title sits in an HTML header with its ⓘ explanation."""
    title = fig.layout.title.text or ""
    fig.update_layout(title_text="")
    return html.Div([chart_head(title, key),
                     dcc.Graph(figure=fig, config={"displayModeBar": False})],
                    className="chart")


def fig_throughput(d):
    g = d.groupby(["date", "mode"]).size().unstack(fill_value=0)
    fig = go.Figure(layout=base_layout("Daily jobs by type"))
    for mode, color in (("place", C["blue"]), ("pick", C["aqua"])):
        if mode in g:
            fig.add_bar(x=g.index, y=g[mode], name=mode.capitalize(),
                        marker=dict(color=color, line=dict(width=0)))
    fig.update_layout(barmode="stack", bargap=0.45)
    return fig


def fig_success(d):
    fig = go.Figure(layout=base_layout(
        "Job completion rate (inference sequence ran to the end)"))
    for mode, color in (("place", C["blue"]), ("pick", C["aqua"])):
        g = d[d["mode"] == mode].groupby("date")["success"].mean() * 100
        if len(g):
            fig.add_scatter(x=g.index, y=g.values, name=mode.capitalize(),
                            mode="lines+markers",
                            line=dict(color=color, width=2), marker=dict(size=6))
    fig.update_yaxes(range=[0, 105], ticksuffix="%")
    return fig


def fig_landing(d):
    p = d[d["mode"] == "place"].dropna(subset=["retract_x"])
    if p.empty:
        return empty_fig("Landing accuracy (place jobs, mm)")
    med = p.groupby("date")[["abs_retract_x", "abs_retract_y"]].median()
    p90 = p.groupby("date")["landing_err"].quantile(0.9)
    fig = go.Figure(layout=base_layout(
        "Landing accuracy — residual at spreader retract (place jobs, mm)"))
    fig.add_scatter(x=p90.index, y=p90.values, name="p90 planar error",
                    mode="lines", line=dict(color=C["violet"], width=2, dash="dot"))
    fig.add_scatter(x=med.index, y=med["abs_retract_x"], name="median |x| (trolley)",
                    mode="lines+markers", line=dict(color=C["blue"], width=2),
                    marker=dict(size=6))
    fig.add_scatter(x=med.index, y=med["abs_retract_y"], name="median |y| (gantry)",
                    mode="lines+markers", line=dict(color=C["aqua"], width=2),
                    marker=dict(size=6))
    return fig


def fig_skew(d):
    p = d[d["mode"] == "place"].dropna(subset=["retract_skew"])
    if p.empty:
        return empty_fig("Residual skew at retract (place jobs)")
    med = p.groupby("date")["abs_retract_skew"].median()
    p90 = p.groupby("date")["abs_retract_skew"].quantile(0.9)
    fig = go.Figure(layout=base_layout("Residual skew at retract (place jobs)"))
    fig.add_scatter(x=p90.index, y=p90.values, name="p90",
                    mode="lines", line=dict(color=C["violet"], width=2, dash="dot"))
    fig.add_scatter(x=med.index, y=med.values, name="median",
                    mode="lines+markers", line=dict(color=C["blue"], width=2),
                    marker=dict(size=6))
    return fig


def fig_cycle(d):
    ok = d[d["seq_completed"]]
    med = ok.groupby("date")["duration_s"].median()
    p90 = ok.groupby("date")["duration_s"].quantile(0.9)
    fig = go.Figure(layout=base_layout("Vision cycle time per job (trigger to close, s)"))
    fig.add_scatter(x=p90.index, y=p90.values, name="p90",
                    mode="lines", line=dict(color=C["violet"], width=2, dash="dot"))
    fig.add_scatter(x=med.index, y=med.values, name="median",
                    mode="lines+markers", line=dict(color=C["blue"], width=2),
                    marker=dict(size=6))
    fig.update_yaxes(ticksuffix=" s")
    return fig


def fig_first_shot(d):
    g = d.groupby("date")["first_err_mag"].median()
    fig = go.Figure(layout=base_layout(
        "First-shot misalignment — initial AI-measured offset (median, mm)"))
    fig.add_scatter(x=g.index, y=g.values, name="median offset",
                    mode="lines+markers", line=dict(color=C["blue"], width=2),
                    marker=dict(size=6))
    return fig


def fig_moves(d):
    g = d.groupby("date")[["gantry_moves", "micro_moves"]].mean()
    fig = go.Figure(layout=base_layout("Avg correction movements per job"))
    fig.add_bar(x=g.index, y=g["gantry_moves"], name="Gantry moves",
                marker=dict(color=C["blue"], line=dict(width=0)))
    fig.add_bar(x=g.index, y=g["micro_moves"], name="Micro-movements",
                marker=dict(color=C["aqua"], line=dict(width=0)))
    fig.update_layout(barmode="stack", bargap=0.45)
    return fig


def fig_close_mix(d):
    g = d.groupby(["date", "outcome"]).size().unstack(fill_value=0)
    tot = g.sum(axis=1)
    fig = go.Figure(layout=base_layout("Job outcomes (share of jobs)"))
    for reason, label, color in (
        ("completed", "Completed", C["blue"]),
        ("abort_ccs", "Aborted — crane closed early (CCS)", C["yellow"]),
        ("abort_desk", "Aborted — operator (remote desk)", C["red"]),
        ("abort_other", "Aborted — other", C["violet"]),
    ):
        if reason in g:
            fig.add_bar(x=g.index, y=(g[reason] / tot * 100), name=label,
                        marker=dict(color=color, line=dict(width=0)))
    fig.update_layout(barmode="stack", bargap=0.45)
    fig.update_yaxes(range=[0, 100], ticksuffix="%")
    return fig


def fig_issues(d):
    g = d.groupby("date").agg(
        retries=("retries_max", lambda s: (s > 0).sum()),
        cam=("invalid_cam_events", lambda s: (s > 0).sum()),
        iters=("iterations_exceeded", "sum"),
    )
    fig = go.Figure(layout=base_layout("Jobs with vision issues per day"))
    fig.add_bar(x=g.index, y=g["retries"], name="Target-find retries",
                marker=dict(color=C["yellow"], line=dict(width=0)))
    fig.add_bar(x=g.index, y=g["cam"], name="Camera voted invalid",
                marker=dict(color=C["orange"], line=dict(width=0)))
    fig.add_bar(x=g.index, y=g["iters"], name="Iteration limit hit",
                marker=dict(color=C["red"], line=dict(width=0)))
    fig.update_layout(barmode="stack", bargap=0.45)
    return fig


def fig_quality(d):
    g = d.groupby("date")["det_conf_mean"].mean()
    fig = go.Figure(layout=base_layout("Detection confidence (mean per job)"))
    fig.add_scatter(x=g.index, y=g.values, name="detector confidence",
                    mode="lines+markers", line=dict(color=C["blue"], width=2),
                    marker=dict(size=6))
    fig.update_yaxes(range=[0.5, 1.0])
    return fig


def fig_cameras(d):
    sums = [int(d[f"invalid_cam{i}"].sum()) if f"invalid_cam{i}" in d.columns
            else 0 for i in range(4)]
    fig = go.Figure(layout=base_layout(
        "Invalid votes per camera — which camera needs maintenance?"))
    fig.add_bar(x=[f"Camera {i}" for i in range(4)], y=sums,
                marker=dict(color=C["blue"], line=dict(width=0)),
                text=sums, textposition="outside",
                textfont=dict(size=12, color=C["ink2"]))
    fig.update_layout(bargap=0.5, hovermode="closest")
    return fig


def fig_det_health(det, crane_sel):
    fig = go.Figure(layout=base_layout(
        "Camera subsystem health — hourly stale-frame / stream failures"))
    if det is None or det.empty:
        return empty_fig("Camera subsystem health (no detector logs)")
    if crane_sel != "all":
        det = det[det["crane"] == crane_sel]
    if det.empty:
        return empty_fig("Camera subsystem health (no detector logs for this crane)")
    g = det.groupby("hour")[["frame_age_warn", "stream_open_fail"]].sum()
    fig.add_bar(x=g.index, y=g["frame_age_warn"], name="Stale-frame warnings",
                marker=dict(color=C["yellow"], line=dict(width=0)))
    fig.add_bar(x=g.index, y=g["stream_open_fail"], name="Stream open failures",
                marker=dict(color=C["red"], line=dict(width=0)))
    fig.update_layout(barmode="stack", bargap=0.35)
    return fig


def fig_crane_completion(d):
    fig = go.Figure(layout=base_layout("Completion rate by crane"))
    for crane in CRANES:
        g = d[d["crane"] == crane].groupby("date")["success"].mean() * 100
        if len(g):
            fig.add_scatter(x=g.index, y=g.values, name=crane,
                            mode="lines+markers",
                            line=dict(color=CRANE_COLORS[crane], width=2),
                            marker=dict(size=6))
    fig.update_yaxes(range=[0, 105], ticksuffix="%")
    return fig


def fig_crane_landing(d):
    fig = go.Figure(layout=base_layout("Median landing error by crane (mm)"))
    p = d[d["mode"] == "place"].dropna(subset=["retract_x"])
    for crane in CRANES:
        g = p[p["crane"] == crane].groupby("date")["landing_err"].median()
        if len(g):
            fig.add_scatter(x=g.index, y=g.values, name=crane,
                            mode="lines+markers",
                            line=dict(color=CRANE_COLORS[crane], width=2),
                            marker=dict(size=6))
    return fig


# --------------------------------------------------------- shift analysis ----
def fig_hourly_completion(d):
    g = d.groupby("hour")["success"].mean() * 100
    fig = go.Figure(layout=base_layout("Completion rate by hour of day"))
    fig.add_bar(x=g.index, y=g.values,
                marker=dict(color=C["blue"], line=dict(width=0)))
    fig.update_yaxes(range=[0, 105], ticksuffix="%")
    fig.update_xaxes(dtick=2, title=dict(text="hour of day", font=dict(size=11)))
    return fig


def fig_hourly_problems(d):
    g = d.groupby("hour")["is_problem"].mean() * 100
    fig = go.Figure(layout=base_layout("Problem-job rate by hour of day"))
    fig.add_bar(x=g.index, y=g.values,
                marker=dict(color=C["yellow"], line=dict(width=0)))
    fig.update_yaxes(ticksuffix="%")
    fig.update_xaxes(dtick=2, title=dict(text="hour of day", font=dict(size=11)))
    return fig


def day_night_table(d):
    day = d[(d["hour"] >= 6) & (d["hour"] < 18)]
    night = d[(d["hour"] < 6) | (d["hour"] >= 18)]
    kd, kn = kpi_values(day), kpi_values(night)
    rows = []
    for key, label, unit, _hb, fmt, _desc in KPI_DEFS:
        rows.append(html.Tr([
            html.Td(label, className="score-kpi"),
            html.Td(f"{_fmt(kd.get(key), fmt)} {unit}".strip()),
            html.Td(f"{_fmt(kn.get(key), fmt)} {unit}".strip()),
        ]))
    header = html.Tr([html.Th("KPI"), html.Th("Day shift (06–18)"),
                      html.Th("Night shift (18–06)")])
    return html.Table([html.Thead(header), html.Tbody(rows)],
                      className="daily-table")


# ------------------------------------------------------ rail-car watchlist ----
def railcar_section(d):
    rc = d.dropna(subset=["rail_car"]) if "rail_car" in d.columns else pd.DataFrame()
    if rc.empty:
        return html.Div("No rail car information in this selection",
                        className="muted-note")
    g = rc.groupby("rail_car").agg(
        jobs=("job_id", "count"),
        problems=("is_problem", "sum"),
        worst_sev=("severity", "max"),
        land=("landing_err", "median"),
        last=("start_ts", "max"),
    )
    g = g[g["jobs"] >= 3]
    if g.empty:
        return html.Div("No rail car seen 3+ times in this selection",
                        className="muted-note")
    g["rate"] = g["problems"] / g["jobs"] * 100
    g = g.sort_values(["rate", "problems"], ascending=False, kind="stable").head(15)
    header = html.Tr([html.Th("Rail car"), html.Th("Jobs"), html.Th("Problem jobs"),
                      html.Th("Problem rate"), html.Th("Worst severity"),
                      html.Th("Med landing err"), html.Th("Last seen")])
    rows = []
    for car, r in g.iterrows():
        cls = "bad" if r["rate"] >= 50 else ("warn" if r["rate"] >= 25 else "neutral")
        rows.append(html.Tr([
            html.Td(car, className="mono"),
            html.Td(f"{r['jobs']:.0f}"),
            html.Td(f"{r['problems']:.0f}"),
            html.Td(html.Span(f"{r['rate']:.0f}%", className=f"badge {cls}")),
            html.Td(f"{r['worst_sev']:.0f}"),
            html.Td("–" if pd.isna(r["land"]) else f"{r['land']:.0f} mm"),
            html.Td(f"{r['last']:%d %b %H:%M}"),
        ]))
    note = html.Div("Rail cars seen 3+ times, ranked by share of problematic "
                    "jobs — repeat offenders may have bent castings or bad "
                    "twistlocks.", className="muted-note")
    table = html.Table([html.Thead(header), html.Tbody(rows)],
                       className="daily-table")
    return html.Div([note, html.Div(table, className="table-wrap")])


# --------------------------------------------------------------- timeline ----
TIMELINE_ROWS = [
    ("Completion %", lambda d: d.groupby("date")["success"].mean() * 100),
    ("Landing err mm (median)",
     lambda d: d[d["mode"] == "place"].groupby("date")["landing_err"].median()),
    ("Cycle time s (median)",
     lambda d: d[d["seq_completed"]].groupby("date")["duration_s"].median()),
    ("First-shot mm (median)",
     lambda d: d.groupby("date")["first_err_mag"].median()),
    ("Corrections/job (mean)",
     lambda d: d.groupby("date")["total_moves"].mean()),
]


def version_changes(d):
    # Chronological points where a version newer than anything seen before
    # first appears; the first entry is the starting version. Cranes can run
    # different versions, so a version first seen later but numbered lower is
    # just another crane's older build, not an upgrade — and comparing row to
    # row would emit thousands of flip-flops (add_vline is O(shapes) per call).
    v = d.sort_values("start_ts")[["start_ts", "version"]].dropna()
    best, out = None, []
    for ts, ver in v.itertuples(index=False):
        if best is None or version_key(ver) > version_key(best):
            best = ver
            out.append((ts, ver))
    return out


def fig_timeline(d):
    titles = [t for t, _ in TIMELINE_ROWS]
    fig = make_subplots(rows=len(TIMELINE_ROWS), cols=1, shared_xaxes=True,
                        vertical_spacing=0.045, subplot_titles=titles)
    for i, (_title, agg) in enumerate(TIMELINE_ROWS, start=1):
        g = agg(d)
        fig.add_scatter(x=g.index, y=g.values, mode="lines+markers",
                        line=dict(color=C["blue"], width=2), marker=dict(size=5),
                        row=i, col=1, showlegend=False)
    for idx, (ts, ver) in enumerate(version_changes(d)):
        if idx == 0:
            continue
        fig.add_vline(x=ts, line=dict(color=C["violet"], width=2, dash="dash"))
        fig.add_annotation(x=ts, yref="paper", y=1.03 + 0.03 * (idx % 2), showarrow=False,
                           text=f"⬆ upgrade to v{ver}",
                           font=dict(size=12, color=C["violet"]))
    fig.update_layout(
        height=760, paper_bgcolor=C["surface"], plot_bgcolor=C["surface"],
        font=dict(family=FONT, size=12, color=C["ink2"]),
        margin=dict(l=48, r=16, t=76, b=36),
        hovermode="x unified",
        uirevision="keep",
    )
    fig.update_xaxes(gridcolor=C["grid"], linecolor=C["axis"],
                     tickfont=dict(color=C["muted"], size=11))
    fig.update_yaxes(gridcolor=C["grid"], linecolor=C["axis"],
                     tickfont=dict(color=C["muted"], size=11))
    for ann in fig.layout.annotations[:len(titles)]:
        ann.update(font=dict(size=12, color=C["ink2"]), x=0, xanchor="left")
    return fig


# ------------------------------------------------------------------- KPIs ----
KPI_DEFS = [
    ("jobs", "Jobs handled", "", None, "{:.0f}",
     "Total crane moves guided by the vision system (volume, not quality)"),
    ("success", "Completion rate", "%", True, "{:.1f}",
     "Share of jobs where AI guidance ran to the end without aborting"),
    ("cycle", "Median cycle time", "s", False, "{:.0f}",
     "Time from job trigger to close — how fast a move is finished"),
    ("landing", "Median landing error", "mm", False, "{:.0f}",
     "How far off-target containers actually landed (place jobs)"),
    ("first", "First-shot offset", "mm", False, "{:.0f}",
     "Initial misalignment the AI had to correct — crane positioning quality"),
    ("moves", "Corrections per job", "", False, "{:.2f}",
     "Extra crane movements needed to get aligned"),
]
STABLE_BAND_PCT = 2


def judge(v, pv, higher_better):
    if v is None or pv is None or pd.isna(v) or pd.isna(pv):
        return None, None, None
    # a legitimate previous value of 0 still allows a verdict
    pct = (v - pv) / abs(pv) * 100 if pv != 0 else (0.0 if v == 0 else 100.0)
    if higher_better is None:
        return ("MORE" if pct >= 0 else "FEWER"), "neutral", pct
    if abs(pct) < STABLE_BAND_PCT:
        return "STABLE", "neutral", pct
    if (pct > 0) == higher_better:
        return "IMPROVED", "good", pct
    return "WORSE", "bad", pct


def kpi_values(d):
    place = d[d["mode"] == "place"]
    return {
        "jobs": len(d),
        "success": d["success"].mean() * 100 if len(d) else np.nan,
        "cycle": d.loc[d["seq_completed"], "duration_s"].median(),
        "landing": place["landing_err"].median(),
        "first": d["first_err_mag"].median(),
        "moves": d["total_moves"].mean() if len(d) else np.nan,
    }


def _fmt(v, fmt):
    return "–" if v is None or pd.isna(v) else fmt.format(v)


def target_met(key, v, targets):
    """True/False vs target, or None when no target / no value."""
    t = targets.get(key)
    if t is None or v is None or pd.isna(v):
        return None
    return bool(v >= t) if key == "success" else bool(v <= t)


def kpi_tiles(cur, prev, prev_label, targets):
    tiles = []
    half = " (second half)" if prev_label == "vs first half" else ""
    for key, label, unit, higher_better, fmt, _desc in KPI_DEFS:
        v, pv = cur.get(key), prev.get(key)
        word, cls, pct = judge(v, pv, higher_better)
        hint = ("" if higher_better is None
                else ("higher is better" if higher_better else "lower is better"))
        if word is None:
            delta_el = html.Div(html.Span("no comparison", className="badge neutral"),
                                className="kpi-delta-row")
        else:
            arrow = "▲" if pct >= 0 else "▼"
            delta_el = html.Div([
                html.Span(word, className=f"badge {cls}"),
                html.Span(f" {_fmt(pv, fmt)} → {_fmt(v, fmt)}"
                          f"{(' ' + unit) if unit else ''} "
                          f"({arrow}{abs(pct):.1f}% {prev_label})",
                          className="kpi-change"),
            ], className="kpi-delta-row")
        met = target_met(key, v, targets)
        target_el = None
        if met is not None:
            t = targets[key]
            sign = "≥" if key == "success" else "≤"
            target_el = html.Div([
                html.Span("TARGET MET" if met else "TARGET MISSED",
                          className=f"badge {'good' if met else 'bad'}"),
                html.Span(f" target {sign} {t}{(' ' + unit) if unit else ''}",
                          className="kpi-change"),
            ], className="kpi-delta-row")
        tiles.append(html.Div(
            [html.Div([html.Span([html.Span(label + (half if key == "jobs" else ""), className="kpi-label"),
                                  *help_tip(f"kpi_{key}")],
                                 className="kpi-label-group"),
                       html.Span(hint, className="kpi-hint")],
                      className="kpi-label-row"),
             html.Div([html.Span(_fmt(v, fmt), className="kpi-value"),
                       html.Span(f" {unit}", className="kpi-unit")]),
             delta_el] + ([target_el] if target_el is not None else []),
            className="kpi-tile"))
    return tiles


def alerts_section(kc, ranged, targets):
    alerts = []
    for key, label, unit, _hb, fmt, _desc in KPI_DEFS:
        met = target_met(key, kc.get(key), targets)
        if met is False:
            t = targets[key]
            sign = "≥" if key == "success" else "≤"
            alerts.append(f"{label} is {_fmt(kc.get(key), fmt)} {unit} — target "
                          f"{sign} {t} {unit} missed".replace("  ", " "))
    sev4 = int((ranged["severity"] >= 4).sum())
    if sev4:
        alerts.append(f"{sev4} high-severity job(s) (severity ≥ 4) in this period "
                      "— review them in the problem list below")
    cam_sums = {i: int(ranged[f"invalid_cam{i}"].sum())
                if f"invalid_cam{i}" in ranged.columns else 0 for i in range(4)}
    worst_cam, worst_n = max(cam_sums.items(), key=lambda kv: kv[1])
    if worst_n >= 20 and worst_n >= 2 * max(1, sorted(cam_sums.values())[-2]):
        alerts.append(f"Camera {worst_cam} was voted invalid {worst_n}× — far more "
                      "than the others; check lens/mount/stream")
    if not alerts:
        return html.Div("✓ All targets met — no active alerts",
                        className="alert-card ok")
    return html.Div([html.Div(f"❗ {a}", className="alert-card") for a in alerts],
                    className="alerts")


def scorecard(cur, prev, prev_label):
    header = html.Tr([html.Th("KPI"), html.Th("What it measures"),
                      html.Th("Good means"),
                      html.Th(f"Previous ({prev_label.replace('vs ', '')})"),
                      html.Th("Current"), html.Th("Change"), html.Th("Verdict")])
    rows = []
    for key, label, unit, higher_better, fmt, desc in KPI_DEFS:
        v, pv = cur.get(key), prev.get(key)
        word, cls, pct = judge(v, pv, higher_better)
        good_means = ("—" if higher_better is None
                      else ("Higher" if higher_better else "Lower"))
        change = "–" if pct is None else f"{'+' if pct >= 0 else '−'}{abs(pct):.1f}%"
        verdict = (html.Span("n/a", className="badge neutral") if word is None
                   else html.Span(word, className=f"badge {cls}"))
        rows.append(html.Tr([
            html.Td(label, className="score-kpi"),
            html.Td(desc, className="score-desc"),
            html.Td(good_means),
            html.Td(f"{_fmt(pv, fmt)} {unit}".strip()),
            html.Td(f"{_fmt(v, fmt)} {unit}".strip(), className="score-cur"),
            html.Td(change),
            html.Td(verdict),
        ]))
    return html.Table([html.Thead(header), html.Tbody(rows)],
                      className="daily-table scorecard")


def verdict_banner(cur, prev, prev_label):
    improved, declined, stable = [], [], []
    for key, label, _unit, higher_better, _fmt2, _desc in KPI_DEFS:
        if higher_better is None:
            continue
        word, _cls, _pct = judge(cur.get(key), prev.get(key), higher_better)
        if word == "IMPROVED":
            improved.append(label)
        elif word == "WORSE":
            declined.append(label)
        elif word == "STABLE":
            stable.append(label)
    judged = len(improved) + len(declined) + len(stable)
    if judged == 0:
        return html.Div("Not enough data to compare periods", className="verdict neutral")
    counts = (f"{len(improved)} improved · {len(declined)} worse · "
              f"{len(stable)} stable of {judged} KPIs {prev_label}")
    if not improved and not declined:
        head, cls = "PERFORMANCE STABLE", "neutral"
    elif len(improved) > len(declined):
        head, cls = "PERFORMANCE IMPROVED", "good"
    elif len(declined) > len(improved):
        head, cls = "PERFORMANCE DECLINED", "bad"
    else:
        head, cls = "PERFORMANCE MIXED", "neutral"
    details = []
    if improved:
        details.append(html.Span(["✓ Better: ", html.B(", ".join(improved))],
                                 className="verdict-part good-text"))
    if declined:
        details.append(html.Span(["✗ Worse: ", html.B(", ".join(declined))],
                                 className="verdict-part bad-text"))
    if stable:
        details.append(html.Span(f"= Stable: {', '.join(stable)}",
                                 className="verdict-part"))
    return html.Div([
        html.Div([html.Span(head, className=f"badge big {cls}"),
                  html.Span(counts, className="verdict-counts")],
                 className="verdict-head"),
        html.Div(details, className="verdict-details"),
    ], className=f"verdict {cls}")


# ------------------------------------------------------- version analysis ----
VER_KPIS = [("success", "Completion %", True, "{:.1f}"),
            ("landing", "Landing mm", False, "{:.0f}"),
            ("cycle", "Cycle s", False, "{:.0f}"),
            ("first", "First-shot mm", False, "{:.0f}"),
            ("moves", "Moves/job", False, "{:.2f}"),
            # the legacy report's measures (reseats per place, other faults per job)
            ("reseats", "Reseats", None, "{:.0f}"),
            ("reseat_pct", "Reseat %", False, "{:.1f}"),
            ("other_fault_pct", "Other fault %", False, "{:.1f}")]


def report_kpis(sub):
    o = sub["report_outcome"] if "report_outcome" in sub else pd.Series(dtype=object)
    places = int((sub["mode"] == "place").sum())
    reseats = int((o == "fail_reseat").sum())
    other = int((~o.isin(["ok", "fail_reseat"])).sum()) if len(o) else 0
    return {"reseats": reseats, "reseat_pct": reseats / places * 100 if places else None,
            "other_fault_pct": other / len(sub) * 100 if len(sub) else None}


_VER_RE = re.compile(r"^(\d+(?:\.\d+)*)(?:[.\-]?([A-Za-z]+)\.?(\d*))?")


def version_key(ver):
    """Sort key so 2.4.0 < 2.5.0rc1 < 2.5.0 < 2.6.0rc1."""
    m = _VER_RE.match(str(ver))
    if not m:
        return ((), 0, str(ver), 0)
    release = tuple(int(x) for x in m.group(1).split("."))
    if m.group(2):
        return (release, 0, m.group(2).lower(), int(m.group(3) or 0))
    return (release, 1, "", 0)


def version_stats(d):
    # Ordered by version number, not first appearance: in the all-cranes view
    # one crane's logs can start on a newer build than another's older logs.
    v = d.dropna(subset=["version"])
    order = sorted(v["version"].unique(), key=version_key)
    rows = []
    for ver in order:
        sub = v[v["version"] == ver]
        rows.append({"version": ver, "jobs": len(sub),
                     "first": sub["start_ts"].min(), "last": sub["start_ts"].max(),
                     "kpis": {**kpi_values(sub), **report_kpis(sub)}})
    return rows


def version_section(d):
    rows = version_stats(d)
    if not rows:
        return html.Div("No version information found", className="muted-note")
    current_ver = d.dropna(subset=["version"]).sort_values("start_ts")["version"].iloc[-1]
    latest = next(r for r in rows if r["version"] == current_ver)
    running = html.Div([
        html.Span("Now running: ", className="ver-label"),
        html.Span(f"v{latest['version']}", className="ver-current"),
        html.Span(f"  (since {latest['first']:%d %b %Y %H:%M} · "
                  f"{latest['jobs']} jobs so far)", className="ver-since"),
    ], className="ver-running")
    # cranes differ more than versions do, so pooled rates get no verdict
    pooled = d["crane"].nunique() > 1
    header = html.Tr([html.Th("Version"), html.Th("Active"), html.Th("Jobs")]
                     + [html.Th(lbl) for _k, lbl, _h, _f in VER_KPIS]
                     + ([] if pooled else [html.Th("Change vs previous version")]))
    trs = []
    for i, r in enumerate(rows):
        k = r["kpis"]
        cells = [html.Td(f"v{r['version']}", className="score-kpi"),
                 html.Td(f"{r['first']:%d %b} – {r['last']:%d %b}"),
                 html.Td(f"{r['jobs']}")]
        for key, _lbl, _hb, fmt in VER_KPIS:
            cells.append(html.Td(_fmt(k.get(key), fmt)))
        if pooled:
            pass
        elif i == 0:
            cells.append(html.Td(html.Span("baseline", className="badge neutral")))
        else:
            pk = rows[i - 1]["kpis"]
            better = worse = 0
            parts = []
            for key, lbl, hb, _fmt2 in VER_KPIS:
                if hb is None:
                    continue
                word, _cls, _p = judge(k.get(key), pk.get(key), hb)
                if word == "IMPROVED":
                    better += 1
                    parts.append(html.Span(f"✓ {lbl}", className="ver-part good-text"))
                elif word == "WORSE":
                    worse += 1
                    parts.append(html.Span(f"✗ {lbl}", className="ver-part bad-text"))
            if better > worse:
                badge = html.Span("UPGRADE IMPROVED", className="badge good")
            elif worse > better:
                badge = html.Span("UPGRADE WORSE", className="badge bad")
            else:
                badge = html.Span("MIXED", className="badge neutral")
            small_n = " (few jobs — early to judge)" if r["jobs"] < 100 else ""
            cells.append(html.Td([badge, html.Span(small_n, className="ver-since"),
                                  html.Div(parts, className="ver-parts")]))
        trs.append(html.Tr(cells))
    table = html.Table([html.Thead(header), html.Tbody(trs)],
                       className="daily-table scorecard")
    note = html.Div("Version KPIs use the full history for this scope (not the "
                    "date-range filter) so upgrades are compared on all available "
                    "data." + (" They mix cranes, so no verdict is given here: see the "
                               "same-crane comparison on the overview, or pick one crane."
                               if pooled else ""), className="muted-note")
    return html.Div([running, html.Div(table, className="table-wrap"), note])


# --------------------------------------------------------- problem jobs ------
PROBLEM_COLS = ["start_ts", "crane", "job_id", "mode", "duration_s",
                "landing_err", "severity", "problem_reasons", "recording"]


def problem_jobs(d, limit=50):
    p = d[d["is_problem"]].sort_values(["severity", "start_ts"],
                                       ascending=[False, False])
    return p[PROBLEM_COLS].head(limit)


def problem_section(d):
    total = len(d)
    probs = d[d["is_problem"]]
    if probs.empty:
        return html.Div("No problematic jobs in this selection 🎉",
                        className="muted-note")
    top = problem_jobs(d)
    note = html.Div(
        f"{len(probs)} of {total} jobs flagged ({len(probs) / total * 100:.1f}%) — "
        f"showing the {len(top)} most severe. Click any row with a 🎞 to open its "
        "camera recording in the viewer. Archive "
        "the flagged ones you want to keep.",
        className="muted-note")
    header = html.Tr([html.Th("Timestamp"), html.Th("Crane"), html.Th("Job ID"),
                      html.Th("Type"), html.Th("Dur s"), html.Th("Land err"),
                      html.Th("Sev"), html.Th("Issues"), html.Th("Recording")])
    rows = []
    for _, r in top.iterrows():
        sev_cls = "bad" if r["severity"] >= 4 else ("warn" if r["severity"] >= 2
                                                    else "neutral")
        has_rec = find_recording(r["recording"]) is not None
        rec_cell = (html.Span(f"🎞 {r['recording']}", className="mono small rec-link")
                    if has_rec else
                    html.Span(f"{r['recording']} (rotated out)",
                              className="mono small"))
        cells = [
            html.Td(f"{r['start_ts']:%Y-%m-%d %H:%M:%S}", className="mono"),
            html.Td(r["crane"]),
            html.Td(r["job_id"], className="mono"),
            html.Td(r["mode"]),
            html.Td("–" if pd.isna(r["duration_s"]) else f"{r['duration_s']:.0f}"),
            html.Td("–" if pd.isna(r["landing_err"]) else f"{r['landing_err']:.0f}"),
            html.Td(html.Span(f"{r['severity']}", className=f"badge {sev_cls}")),
            html.Td(r["problem_reasons"], className="score-desc"),
            html.Td(rec_cell),
        ]
        if has_rec:
            rows.append(html.Tr(
                cells, id={"type": "prob-row", "rec": r["recording"]},
                className="clickable-row",
                title="Click to open the camera recording"))
        else:
            rows.append(html.Tr(cells))
    table = html.Table([html.Thead(header), html.Tbody(rows)],
                       className="daily-table problems")
    return html.Div([note, html.Div(table, className="table-wrap")])


def daily_table(d):
    place = d[d["mode"] == "place"]
    g = pd.DataFrame({
        "Jobs": d.groupby("date").size(),
        "Success %": d.groupby("date")["success"].mean() * 100,
        "Aborts": d.groupby("date").apply(
            lambda x: (~x["seq_completed"]).sum(), include_groups=False),
        "Cycle s (med)": d[d["seq_completed"]].groupby("date")["duration_s"].median(),
        "Land err mm (med)": place.groupby("date")["landing_err"].median(),
        "Skew (med)": place.groupby("date")["abs_retract_skew"].median(),
        "Moves/job": d.groupby("date")["total_moves"].mean(),
        "detector conf": d.groupby("date")["det_conf_mean"].mean(),
    }).reset_index()
    g["date"] = g["date"].dt.strftime("%d %b")
    header = html.Tr([html.Th(c) for c in g.columns])
    fmt = {"Jobs": "{:.0f}", "Success %": "{:.1f}", "Aborts": "{:.0f}",
           "Cycle s (med)": "{:.0f}", "Land err mm (med)": "{:.0f}",
           "Skew (med)": "{:.0f}", "Moves/job": "{:.2f}", "detector conf": "{:.2f}"}
    rows = []
    for _, r in g.iterrows():
        cells = [html.Td(r["date"])]
        for c in g.columns[1:]:
            v = r[c]
            cells.append(html.Td("–" if pd.isna(v) else fmt[c].format(v)))
        rows.append(html.Tr(cells))
    return html.Table([html.Thead(header), html.Tbody(rows)], className="daily-table")


# ---------------------------------------------------------- maintenance ------
def _cam_sums(d):
    return [int(d[f"invalid_cam{i}"].sum()) if f"invalid_cam{i}" in d.columns
            else 0 for i in range(4)]


def maintenance_checklist(df, det):
    """Rule engine: rank concrete maintenance actions by expected impact."""
    items = []
    recent = df[df["date"] >= df["date"].max() - pd.Timedelta(days=7)]

    for crane, cj in df.groupby("crane"):
        cams = _cam_sums(cj)
        worst = int(np.argmax(cams))
        others = sorted(cams)[:-1]
        if cams[worst] < 50 or cams[worst] < 1.5 * max(1, max(others)):
            continue
        last_week = _cam_sums(recent[recent["crane"] == crane])[worst]
        items.append(dict(
            id=f"{crane}-cam{worst}", priority="HIGH", component=f"{crane} camera {worst}",
            action=f"Inspect camera {worst} on {crane}: clean lens, check mounting/aim, "
                   "verify the video stream is stable.",
            evidence=f"Voted invalid {cams[worst]}× over the full history "
                     f"({last_week}× in the last 7 days) vs "
                     f"{', '.join(map(str, others))} for the crane's other cameras.",
            impact="Fewer rejected camera votes → fewer detection retries and "
                   "aborted jobs; directly lifts completion rate."))

    if det is not None and len(det):
        stale = int(det["frame_age_warn"].sum())
        fails = int(det["stream_open_fail"].sum())
        if stale > 1000 or fails > 50:
            per_day = det.groupby(det["hour"].dt.normalize())["frame_age_warn"].sum()
            worst_day = f" (worst day {per_day.idxmax():%d %b}: {int(per_day.max()):,})" \
                if len(per_day) and per_day.max() > 0 else ""
            items.append(dict(
                id="cam-network", priority="HIGH", component="Camera network / encoders",
                action="Check the camera network switch, cabling and video "
                       "encoders — frames are arriving stale or streams fail "
                       "to open.",
                evidence=f"{stale:,} stale-frame warnings and {fails} stream-open "
                         f"failures in the detector service logs{worst_day}.",
                impact="Stale frames make every detection unreliable; fixing "
                       "this improves all vision KPIs at once."))

    days = df.groupby("date")["first_err_mag"].median().dropna()
    if len(days) >= 6:
        early, late = days.iloc[:3].mean(), days.iloc[-3:].mean()
        if late > early * 1.25:
            items.append(dict(
                id="positioning", priority="HIGH", component="Crane positioning system",
                action="Check gantry/trolley position encoders and the PLC "
                       "target-position feed — the crane arrives progressively "
                       "more misaligned and the vision system must correct more.",
                evidence=f"Median first-shot offset rose from ~{early:.0f} mm to "
                         f"~{late:.0f} mm ({(late / early - 1) * 100:.0f}% worse).",
                impact="Lower first-shot offset → fewer correction moves → "
                       "faster cycles and fewer iteration-limit aborts."))

    p = df[df["mode"] == "place"].dropna(subset=["retract_skew"])
    if len(p) and p["abs_retract_skew"].quantile(0.9) > 300:
        items.append(dict(
            id="skew", priority="MEDIUM", component="Spreader skew control",
            action="Inspect the spreader skew actuators and headblock — residual "
                   "skew at landing is high.",
            evidence=f"p90 residual skew is "
                     f"{p['abs_retract_skew'].quantile(0.9):.0f} units "
                     "(90% of landings are twisted less than this, 10% more).",
            impact="Straighter landings, less twistlock wear, fewer re-seats."))

    twist = df.groupby("rail_car")["twistlock_warns"].sum().sort_values(
        ascending=False) if "rail_car" in df.columns else pd.Series(dtype=int)
    twist = twist[twist > 0].head(3)
    if len(twist):
        items.append(dict(
            id="twistlocks", priority="MEDIUM", component="Rail cars / twistlocks",
            action="Physically inspect twistlocks and corner castings on: "
                   + ", ".join(twist.index) + ".",
            evidence="Twistlock/corner mismatch warnings concentrate on these "
                     f"rail cars ({', '.join(str(int(v)) + '×' for v in twist.values)}).",
            impact="Removes a mechanical cause of detection mismatches and "
                   "aborted placements."))

    day = df[(df["hour"] >= 6) & (df["hour"] < 18)]["success"].mean()
    night = df[(df["hour"] < 6) | (df["hour"] >= 18)]["success"].mean()
    if pd.notna(day) and pd.notna(night) and (day - night) * 100 > 3:
        items.append(dict(
            id="lighting", priority="MEDIUM", component="Yard lighting",
            action="Check pad lighting on the night shift — completion rate "
                   "drops after dark.",
            evidence=f"Completion {day * 100:.1f}% by day vs {night * 100:.1f}% "
                     "at night.",
            impact="Better night imaging → detection quality equal around the "
                   "clock."))

    # judged per crane: pooled cranes would mix crane and version differences
    for crane, cj in df.groupby("crane"):
        vrows = version_stats(cj)
        if len(vrows) < 2:
            continue
        cur_v, prev_v = vrows[-1], vrows[-2]
        now, was = cur_v["kpis"].get("landing"), prev_v["kpis"].get("landing")
        if cur_v["jobs"] >= 100 and pd.notna(now) and pd.notna(was) and now > was * 1.15:
            items.append(dict(
                id=f"{crane}-version", priority="MEDIUM",
                component=f"{crane} software v{cur_v['version']}",
                action=f"Raise with the software team: landing error on {crane} grew after "
                       f"the upgrade from v{prev_v['version']} ({was:.0f} → {now:.0f} mm).",
                evidence=f"Based on {cur_v['jobs']} jobs on the new version.",
                impact="Recovers landing accuracy without hardware changes."))

    retries = int((df["retries_max"] >= 3).sum())
    if retries > 20:
        items.append(dict(
            id="targets", priority="LOW", component="Visual targets / lenses",
            action="Clean all camera lenses and repaint/renew the visual target "
                   "markings the detector looks for.",
            evidence=f"{retries} jobs needed 3+ detection retries.",
            impact="Cheap routine action that reduces retries and cycle time."))

    iters = int(df["iterations_exceeded"].sum())
    if iters > 10:
        items.append(dict(
            id="iterations", priority="LOW", component="Correction tuning",
            action="Review correction convergence parameters (gantry/micro-move "
                   "iteration limits) with the software team.",
            evidence=f"{iters} jobs hit the iteration limit before aligning.",
            impact="Fewer 'gave-up' jobs handed back to the operator."))

    order = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
    return sorted(items, key=lambda i: order[i["priority"]])


def fig_failure_causes(df):
    probs = df[df["is_problem"]]
    counts = {}
    for reasons in probs["problem_reasons"].dropna():
        for r in reasons.split("; "):
            counts[r] = counts.get(r, 0) + 1
    top = sorted(counts.items(), key=lambda kv: kv[1])[-10:]
    fig = go.Figure(layout=base_layout(
        "What goes wrong most often (occurrences across flagged jobs)",
        height=360))
    fig.add_bar(x=[v for _k, v in top], y=[k for k, _v in top],
                orientation="h", marker=dict(color=C["blue"], line=dict(width=0)))
    fig.update_layout(margin=dict(l=310), bargap=0.35, hovermode="closest")
    return fig


# -------------------------------------------------------- stability charts ----
def fig_stability_timeline(stab_hr, crane_sel="all"):
    """Hourly stacked-area chart of OPC UA reconnections + protocol errors."""
    if stab_hr is None or stab_hr.empty:
        return empty_fig("System stability timeline")
    d = stab_hr if crane_sel == "all" else stab_hr[stab_hr["crane"] == crane_sel]
    if d.empty:
        return empty_fig("System stability timeline")
    g = d.groupby("hour")[["reconnections", "protocol_errors", "job_gaps"]].sum()
    g = g.sort_index()
    fig = go.Figure(layout=base_layout("System stability — events per hour",
                                       height=300))
    fig.add_scatter(x=g.index, y=g["protocol_errors"], name="Protocol errors",
                    mode="lines", fill="tozeroy",
                    line=dict(width=1, color=C["red"]),
                    fillcolor="rgba(227,73,72,0.25)")
    fig.add_scatter(x=g.index, y=g["reconnections"], name="OPC UA reconnections",
                    mode="lines", fill="tozeroy",
                    line=dict(width=1, color=C["yellow"]),
                    fillcolor="rgba(237,161,0,0.20)")
    fig.add_scatter(x=g.index, y=g["job_gaps"], name="Job gaps (>10 min)",
                    mode="lines+markers",
                    line=dict(width=2, color=C["violet"]),
                    marker=dict(size=5, color=C["violet"]))
    return fig


def stability_health_summary(stab, stab_hr, crane_sel="all"):
    """Build a summary card showing system health metrics."""
    if stab is None or stab.empty:
        return html.Div("No stability data available yet.",
                        className="muted-note")
    d = stab if crane_sel == "all" else stab[stab["crane"] == crane_sel]
    if d.empty:
        return html.Div("No stability events for this crane.", className="muted-note")

    total_reconn = (d["event"] == "opcua_reconnected").sum()
    total_proto = (d["event"] == "protocol_error").sum()
    total_gaps = (d["event"] == "job_gap").sum()
    total = len(d)

    ts_min, ts_max = d["ts"].min(), d["ts"].max()
    span_hours = max((ts_max - ts_min).total_seconds() / 3600, 1)
    reconn_per_hr = total_reconn / span_hours
    proto_per_hr = total_proto / span_hours

    # Worst hour
    dh = stab_hr if crane_sel == "all" else stab_hr[stab_hr["crane"] == crane_sel]
    worst_hr = ""
    if not dh.empty:
        w = dh.loc[dh["total_events"].idxmax()]
        worst_hr = (f"{w['hour']:%d %b %H:00} "
                    f"({w['total_events']:.0f} events, "
                    f"{w['reconnections']:.0f} reconnections, "
                    f"{w['protocol_errors']:.0f} protocol errors)")

    # Gap analysis
    gap_events = d[d["event"] == "job_gap"].copy()
    gap_detail = ""
    if not gap_events.empty:
        import re as _re
        gap_mins = gap_events["detail"].str.extract(r"(\d+)").astype(float)
        max_gap = gap_mins[0].max()
        gap_detail = (f"{total_gaps} gaps detected (longest: {max_gap:.0f} min). "
                      "Gaps over 10 min may indicate software restart, "
                      "PLC lockout, or crane maintenance.")

    # Health verdict
    if reconn_per_hr > 8:
        verdict_cls = "bad"
        verdict = "UNSTABLE"
        verdict_msg = (f"The OPC UA connection is dropping {reconn_per_hr:.1f}× "
                       "per hour on average — the application is struggling.")
    elif reconn_per_hr > 3:
        verdict_cls = "warn"
        verdict = "DEGRADED"
        verdict_msg = (f"OPC UA reconnections are elevated ({reconn_per_hr:.1f}/hr). "
                       "The system is recovering but wasting time reconnecting.")
    else:
        verdict_cls = "good"
        verdict = "STABLE"
        verdict_msg = (f"Connection stability is acceptable "
                       f"({reconn_per_hr:.1f} reconnections/hr).")

    tiles = [
        ("OPC UA reconnections", f"{total_reconn:,}", f"{reconn_per_hr:.1f}/hr"),
        ("Protocol errors", f"{total_proto:,}", f"{proto_per_hr:.1f}/hr"),
        ("Job gaps (>10 min)", f"{total_gaps}", "may indicate restarts"),
        ("Total events", f"{total:,}", f"over {span_hours:.0f} hours"),
    ]
    tile_divs = []
    for label, value, sub in tiles:
        tile_divs.append(html.Div([
            html.Div(label, className="kpi-label"),
            html.Div(value, className="kpi-value"),
            html.Div(sub, className="kpi-change"),
        ], className="kpi-tile"))

    parts = [
        html.Div([
            html.Div([
                html.Span(f"System health: ", className=""),
                html.Span(verdict, className=f"badge big {verdict_cls}"),
            ], className="verdict-head"),
            html.Div(verdict_msg, className="muted-note"),
        ], className=f"verdict {verdict_cls}"),
        html.Div(tile_divs, className="kpi-row"),
    ]
    if worst_hr:
        parts.append(html.Div([
            html.Strong("Worst hour: "),
            html.Span(worst_hr),
        ], className="muted-note"))
    if gap_detail:
        parts.append(html.Div([
            html.Strong("Job gaps: "),
            html.Span(gap_detail),
        ], className="muted-note"))
    return html.Div(parts)


# ------------------------------------------------------------ action panel ----
_STATUS_BADGE = {"bad": "NEEDS ACTION", "warn": "WATCH", "good": "OK",
                 "neutral": "NO DATA"}


def _action_card(title, status, headline, evidence, action):
    return html.Div([
        html.Div([
            html.Span(title, className="action-title"),
            html.Span(_STATUS_BADGE[status], className=f"badge {status}"),
        ], className="action-head"),
        html.Div(headline, className="action-headline"),
        html.Ul([html.Li(e) for e in evidence], className="action-evidence")
        if evidence else None,
        html.Div([html.Strong("→ Do this: "), action], className="action-do")
        if action else None,
    ], className=f"action-card {status}")


def camera_health_card(ranged, det):
    cols = [f"invalid_cam{i}" for i in range(4)
            if f"invalid_cam{i}" in ranged.columns]
    if not cols:
        return _action_card("Camera health", "neutral",
                            "No per-camera data in this period.", [], None)
    counts = {i: int(ranged[f"invalid_cam{i}"].sum())
              for i in range(4) if f"invalid_cam{i}" in ranged.columns}
    total = sum(counts.values())
    if total == 0:
        return _action_card("Camera health", "good",
                            "No camera was voted invalid in this period.", [], None)
    worst = max(counts, key=counts.get)
    others = [v for k, v in counts.items() if k != worst]
    others_avg = (sum(others) / len(others)) if others else 0
    ratio = counts[worst] / others_avg if others_avg else float("inf")
    stale = int(det["frame_age_warn"].sum()) if len(det) and "frame_age_warn" in det else 0
    evidence = [f"Invalid votes per camera: " +
                " · ".join(f"cam {k}: {v}" for k, v in sorted(counts.items()))]
    if stale:
        evidence.append(f"{stale} stale-frame warnings in the camera service logs")
    if ratio >= 1.8 and counts[worst] >= 20:
        return _action_card(
            "Camera health", "bad",
            f"Camera {worst} is voted invalid {ratio:.1f}× more than the others "
            "— it is dragging detection quality down.",
            evidence,
            f"Clean camera {worst}'s lens, check its mounting/aim and RTSP "
            "stream, and verify its view is unobstructed.")
    if ratio >= 1.3 and counts[worst] >= 10:
        return _action_card(
            "Camera health", "warn",
            f"Camera {worst} is somewhat worse than the others ({ratio:.1f}×).",
            evidence,
            f"Include camera {worst} in the next routine cleaning round.")
    return _action_card("Camera health", "good",
                        "Invalid votes are spread evenly — no single bad camera.",
                        evidence, None)


def incidents_card(ranged, crane_sel):
    inc = get_incidents()
    if inc.empty:
        return _action_card(
            "Crashes & restarts", "neutral",
            "No camera-service (detector) logs retained for this period — incident "
            "detection needs them.", [
                "Detector logs may not cover this period."],
            "Keep detector logs as long as guidance logs so crashes and restarts "
            "stay visible.")
    if crane_sel != "all":
        inc = inc[inc["crane"] == crane_sel]
    dmin, dmax = ranged["date"].min(), ranged["date"].max() + pd.Timedelta(days=1)
    inc = inc[(inc["start"] >= dmin) & (inc["start"] < dmax)]
    if inc.empty:
        return _action_card("Crashes & restarts", "good",
                            "No fault incidents detected in this period "
                            "(where detector logs exist).", [], None)
    total_delay = round(inc["duration_min"].sum(), 1)  # durations are 0.1-min; drop float noise
    total_failed = int(inc["jobs_failed"].sum())
    manual = int((inc["resolution"] == "manual restart").sum())
    evidence = []
    for _, r in inc.sort_values("start").iterrows():
        how = {"manual restart":
               f"{r['auto_restarts']} auto-restarts did NOT fix it — "
               "a manual service restart did",
               "auto-restart":
               f"software auto-restarted {r['auto_restarts']}× and recovered",
               "self-cleared": "cleared on its own (no restart logged)"}[
                   r["resolution"]]
        evidence.append(
            f"{r['start']:%d %b %H:%M} · {r['duration_min']:.0f} min · "
            f"cameras {r['cameras']} stale/dead · {how} · "
            f"{r['jobs_failed']}/{r['jobs_during']} jobs failed during it")
    status = "bad" if total_failed else "warn"
    action = ("Investigate the camera network/encoder fault behind these "
              "incidents. Auto-restart could not recover — "
              "until the root cause is fixed, a prompt manual restart is what "
              "limits the damage, so alarm on stale frames early."
              if manual else
              "Auto-restart handled recovery; monitor whether incidents recur.")
    return _action_card(
        "Crashes & restarts", status,
        f"{len(inc)} incident(s): operation degraded for "
        f"~{total_delay:.0f} min total, {total_failed} jobs failed during them.",
        evidence, action)


def railcar_card(ranged):
    d = ranged.dropna(subset=["rail_car"]) if "rail_car" in ranged.columns else \
        pd.DataFrame()
    if d.empty:
        return _action_card("Rail cars", "neutral",
                            "No rail-car IDs in this period.", [], None)
    g = d.groupby("rail_car").agg(jobs=("is_problem", "size"),
                                  probs=("is_problem", "sum"))
    g = g[g["jobs"] >= 3]
    g["rate"] = g["probs"] / g["jobs"]
    # stable sort on the name-ordered groups: ties list the most-evidenced first
    offenders = g[g["rate"] >= 0.5].sort_values(
        ["rate", "probs"], ascending=False, kind="stable")
    if offenders.empty:
        return _action_card("Rail cars", "good",
                            "No repeat-offender rail cars in this period.", [], None)
    top = offenders.head(3)
    evidence = [f"{car}: {int(r['probs'])}/{int(r['jobs'])} jobs problematic "
                f"({r['rate']:.0%})" for car, r in top.iterrows()]
    return _action_card(
        "Rail cars", "warn",
        f"{len(offenders)} rail car(s) with ≥50 % problem rate — likely "
        "physical issues, not software.",
        evidence,
        f"Physically inspect twistlocks and corner castings on "
        f"{', '.join(top.index[:3])} (full watchlist in the detail section).")


def action_panel(ranged, det, crane_sel):
    if det is not None and len(det) and len(ranged):
        start = ranged["date"].min()
        end = ranged["date"].max() + pd.Timedelta(days=1)
        det = det[(det["hour"] >= start) & (det["hour"] < end)]
        if crane_sel != "all":
            det = det[det["crane"] == crane_sel]
    return html.Div([
        camera_health_card(ranged, det),
        incidents_card(ranged, crane_sel),
        railcar_card(ranged),
    ], className="action-grid")


def maintenance_page():
    df, det = refresh_data()
    if df is None or df.empty:
        return html.Div("No data parsed yet", className="muted-note")
    items = maintenance_checklist(df, det)
    prio_cls = {"HIGH": "bad", "MEDIUM": "warn", "LOW": "neutral"}
    rows = []
    for it in items:
        rows.append(html.Tr([
            html.Td(dcc.Checklist(
                id={"type": "maint-check", "item": it["id"]},
                options=[{"label": "", "value": "done"}], value=[],
                persistence=True, persistence_type="local",
                className="maint-tick")),
            html.Td(html.Span(it["priority"],
                              className=f"badge {prio_cls[it['priority']]}")),
            html.Td(it["component"], className="score-kpi"),
            html.Td(it["action"], className="score-desc"),
            html.Td(it["evidence"], className="score-desc"),
            html.Td(it["impact"], className="score-desc"),
        ]))
    header = html.Tr([html.Th("Done"), html.Th("Priority"), html.Th("Component"),
                      html.Th("What to do"), html.Th("Evidence from the logs"),
                      html.Th("Expected impact")])
    return html.Div([
        html.H2("Maintenance checklist — what to fix to raise performance"),
        html.Div(
            f"{len(items)} actions generated from {len(df):,} jobs and the "
            "camera-service logs, ranked by expected impact. Ticks are saved in "
            "your browser, so you can work through the list across visits. The "
            "list is rebuilt as new logs arrive.",
            className="muted-note"),
        html.Div(html.Table([html.Thead(header), html.Tbody(rows)],
                            className="daily-table maint"),
                 className="table-wrap"),
        html.H2("Failure causes"),
        html.Div(chart(fig_failure_causes(df), "failure_causes"), className="panel"),
        html.Div("Tip: open any flagged job from the dashboard's problem list — "
                 "the viewer shows a 'Why this job likely failed' "
                 "diagnosis read from the job's own log.",
                 className="muted-note"),
    ])


# -------------------------------------------------------------------- app ----
app = Dash(__name__, title="Crane Vision Performance",
           suppress_callback_exceptions=True)
overview.register(app, get_ops, dict(chart=chart, chart_head=chart_head, help_tip=help_tip,
                                     base_layout=base_layout, empty_fig=empty_fig),
                  lambda p: crane_from_path(p))

RANGES = {"all": None, "14d": 14, "7d": 7}
GRAPH_IDS = ["g-throughput", "g-success", "g-landing", "g-skew", "g-cycle",
             "g-first", "g-moves", "g-close", "g-issues", "g-quality",
             "g-cams", "g-det"]


@app.server.route("/recimg/<jobdir>/<fname>")
def serve_rec_image(jobdir, fname):
    # _SAFE_NAME alone admits "." / ".." segments — reject anything that
    # resolves outside the recordings cache.
    if not (_SAFE_NAME.match(jobdir) and _SAFE_NAME.match(fname)):
        abort(404)
    d = (REC_CACHE / jobdir).resolve()
    if not (d.is_dir() and d.parent == REC_CACHE.resolve()):
        abort(404)
    return send_from_directory(d, fname, max_age=3600)


def dashboard_page():
    df, _det = refresh_data()
    dmin = dmax = None
    if df is not None and len(df):
        dmin, dmax = df["date"].min().date(), df["date"].max().date()
    return html.Div([
        html.Div([
            dcc.RadioItems(
                id="range", value="all",
                options=[{"label": "All data", "value": "all"},
                         {"label": "Last 14 days", "value": "14d"},
                         {"label": "Last 7 days", "value": "7d"}],
                className="seg", inputClassName="seg-input",
                labelClassName="seg-label"),
            dcc.RadioItems(
                id="jobtype", value="all",
                options=[{"label": "All jobs", "value": "all"},
                         {"label": "Place", "value": "place"},
                         {"label": "Pick", "value": "pick"}],
                className="seg", inputClassName="seg-input",
                labelClassName="seg-label"),
            html.Div([
                dcc.DatePickerRange(
                    id="daterange", min_date_allowed=dmin, max_date_allowed=dmax,
                    start_date_placeholder_text="from", clearable=True,
                    end_date_placeholder_text="to (or same day)",
                    display_format="DD MMM YYYY", minimum_nights=0),
            ], className="datepick", title="Pick one day or a span — verdicts "
               "compare it against the equal period right before it. Clear to "
               "go back to the presets."),
            html.Div([
                html.Button("⬇ Problem jobs CSV", id="btn-csv", className="btn"),
            ], className="btn-row"),
            dcc.Download(id="dl-csv"),
        ], className="controls controls-row"),

        html.Div(id="verdict-wrap"),
        html.Div(id="alerts-wrap"),
        html.Div(id="kpi-row", className="kpi-row"),

        html.H2("Did the upgrade help?"),
        html.Div(id="version-wrap"),
        html.Div([chart_head("KPI timeline — full history (version upgrades marked)",
                             "timeline"),
                  dcc.Graph(id="g-timeline", config={"displayModeBar": False})],
                 className="panel"),

        html.H2("What to fix — actionable indicators"),
        html.Div(id="actions-wrap"),

        html.Button("▾ Hide detail charts & tables", id="btn-details",
                    className="btn details-btn"),
        dcc.Store(id="details-open", data=True),
        html.Div(id="details-wrap"),

        # Charts and tables come first; the long job list stays folded away.
        html.Details([
            html.Summary([html.Span("Problematic jobs — for review"),
                          html.Span(id="problems-count", className="summary-count")],
                         className="section-summary"),
            html.Div([
                html.Button("🛟 Archive recordings of flagged jobs", id="btn-archive",
                            className="btn"),
                html.Span(id="archive-status", className="muted-note"),
            ], className="btn-row archive-row"),
            html.Div(id="problems-wrap"),
        ], className="problems-details"),

        html.Div(
            "All dates and times are site time · "
            "Source: guidance-log & detector-log archives per crane, stored in DuckDB · "
            "completion = full inference sequence ran to the end · landing error = "
            "residual at spreader retract · x/y in mm, skew in system "
            "units · KPI targets are editable in "
            "dashboard/targets.json · data auto-refreshes when the parser finds "
            "new files",
            className="footnote"),
        dcc.Interval(id="refresh", interval=60_000),
    ])


def review_page(preselect: str | None):
    df, _det = refresh_data()
    options = []
    if df is not None and len(df):
        probs = df[df["is_problem"]].sort_values(
            ["severity", "start_ts"], ascending=[False, False]).head(400)
        for _, r in probs.iterrows():
            if find_recording(r["recording"]) is None:
                continue
            options.append({
                "label": (f"{r['start_ts']:%d %b %H:%M:%S} · {r['crane']} · "
                          f"{r['job_id']} · sev {r['severity']} · "
                          f"{r['problem_reasons'][:70]}"),
                "value": r["recording"],
            })
    value = preselect if preselect in {o["value"] for o in options} else (
        preselect if preselect else None)
    return html.Div([
        html.H2("Recordings viewer — problematic jobs"),
        html.Div(
            f"{len(options)} flagged jobs have their camera recording on disk "
            "(older recordings may have been removed — use the archive button on "
            "the dashboard to keep them). "
            "Pick a job, then scrub or play through the 4-camera frames.",
            className="muted-note"),
        dcc.Dropdown(id="rec-select", options=options, value=value,
                     placeholder="Select a problematic job…",
                     className="rec-dropdown"),
        html.Div(id="rec-meta"),
        html.Div([
            html.Button("▶ Play", id="rec-play", className="btn"),
            html.Div(dcc.Slider(id="rec-slider", min=0, max=0, step=1, value=0,
                                marks=None,
                                tooltip={"placement": "bottom",
                                         "always_visible": False}),
                     className="rec-slider-wrap"),
        ], className="rec-controls"),
        html.Div(id="rec-grid", className="rec-grid"),
        dcc.Store(id="rec-store"),
        dcc.Interval(id="rec-interval", interval=700, disabled=True),
    ])


app.layout = html.Div([
    dcc.Location(id="url"),
    html.Div([
        html.Div([
            html.Div("CRANE VISION GUIDANCE", className="eyebrow"),
            html.H1("Crane Automation Performance"),
            html.Div(id="subtitle", className="subtitle"),
        ]),
        html.Div(id="nav", className="seg nav"),
    ], className="header"),
    html.Div(id="page-content"),
], className="page")


@app.callback([Output("nav", "children"), Output("page-content", "children"),
               Output("subtitle", "children")],
              [Input("url", "pathname")], [State("url", "search")])
def route(pathname, search):
    path = (pathname or "/").rstrip("/") or "/"
    is_review = path.lower() == "/review"
    is_maint = path.lower() == "/maintenance"
    eng = is_engineering(path) or is_review or is_maint
    crane_sel = crane_from_path(pathname)
    base = "/engineering" if eng else ""

    def link(label, href, active):
        return dcc.Link(label, href=href, className="seg-label" + (" active" if active else ""))

    plain = not (is_review or is_maint)
    links = [link("All cranes", base or "/", plain and crane_sel == "all")]
    links += [link(O.crane_label(c), f"{base}/{O.SHORT[c]}", plain and crane_sel == c) for c in CRANES]
    if eng:
        links += [link("🎞 Review", "/review", is_review), link("🔧 Maintenance", "/maintenance", is_maint),
                  link("← Overview", "/", False)]
    else:
        links.append(link("⚙ Engineering", "/engineering", False))

    if is_maint:
        return (links, maintenance_page(),
                "Engineering · ranked maintenance actions derived from the logs")
    if is_review:
        pre = None
        if search:
            q = urllib.parse.parse_qs(search.lstrip("?"))
            pre = q.get("rec", [None])[0]
        return links, review_page(pre), "Engineering · camera recordings of failed jobs"
    scope_name = "All cranes" if crane_sel == "all" else O.crane_label(crane_sel)
    if eng:
        df, _det = refresh_data()
        scoped_df = df if crane_sel == "all" else df[df["crane"] == crane_sel]
        if scoped_df is None or scoped_df.empty:
            sub = f"Engineering · no data yet for {scope_name}"
        else:
            versions = scoped_df.dropna(subset=["version"]).sort_values("start_ts")["version"]
            running = f"v{versions.iloc[-1]}" if len(versions) else "unknown"
            sub = (f"Engineering · {scope_name} · {len(scoped_df):,} jobs from crane logs · "
                   f"{scoped_df['date'].min():%d %b} – {scoped_df['date'].max():%d %b %Y} · running {running}")
        return links, dashboard_page(), sub
    ops = get_ops()
    d = ops["daily"]
    d = d if crane_sel == "all" else d[d["crane"] == crane_sel]
    sub = (f"{scope_name} · data {d['date'].min():%d %b %Y} – {d['date'].max():%d %b %Y}" if len(d)
           else f"No data yet for {scope_name}")
    return links, overview.layout(*O.data_range(ops)), sub


def slice_periods(df, range_key, dstart=None, dend=None):
    # A picked date range wins over the presets; compare vs the equal-length
    # period immediately before it.
    if dstart or dend:
        ds = pd.Timestamp(dstart).normalize() if dstart else df["date"].min()
        de = pd.Timestamp(dend).normalize() if dend else ds
        if de < ds:
            ds, de = de, ds
        cur = df[(df["date"] >= ds) & (df["date"] <= de)]
        span = max((de - ds).days + 1, 1)
        prev = df[(df["date"] < ds)
                  & (df["date"] >= ds - pd.Timedelta(days=span))]
        label = (f"vs {span} d before" if span > 1
                 else f"vs {ds - pd.Timedelta(days=1):%d %b}")
        return cur, cur, prev, label
    dmin, dmax = df["date"].min(), df["date"].max()
    days = RANGES[range_key]
    if days is None:
        mid = dmin + (dmax - dmin) / 2
        cur, prev = df[df["date"] > mid], df[df["date"] <= mid]
        if cur.empty:  # single-day span: everything lands on the midpoint
            cur, prev = df, df.iloc[0:0]
        return df, cur, prev, "vs first half"
    cut = dmax - pd.Timedelta(days=days - 1)
    ranged = df[df["date"] >= cut]
    prev = df[(df["date"] < cut) & (df["date"] >= cut - pd.Timedelta(days=days))]
    return ranged, ranged, prev, f"vs prior {days} d"


def scoped(df, crane_sel, jobtype):
    d = df
    if crane_sel != "all":
        d = d[d["crane"] == crane_sel]
    if jobtype != "all":
        d = d[d["mode"] == jobtype]
    return d


@app.callback(
    [Output("verdict-wrap", "children"), Output("alerts-wrap", "children"),
     Output("kpi-row", "children"), Output("version-wrap", "children"),
     Output("g-timeline", "figure"), Output("actions-wrap", "children"),
     Output("problems-wrap", "children"), Output("problems-count", "children")],
    [Input("url", "pathname"), Input("range", "value"),
     Input("jobtype", "value"), Input("daterange", "start_date"),
     Input("daterange", "end_date"), Input("refresh", "n_intervals")],
)
def update(pathname, range_key, jobtype, dstart, dend, _n):
    crane_sel = crane_from_path(pathname)
    df, det = refresh_data()
    targets = load_targets()
    scope_name = "All cranes" if crane_sel == "all" else crane_sel
    e = empty_fig("No data")

    if df is None or df.empty:
        return (html.Div("No jobs parsed yet", className="verdict neutral"),
                html.Div(), [], html.Div(), e, html.Div(), html.Div(), "")

    full_scope = scoped(df, crane_sel, jobtype)
    if full_scope.empty:
        return (html.Div(f"No data for {scope_name}", className="verdict neutral"),
                html.Div(), [], html.Div("No version information",
                                         className="muted-note"),
                e, html.Div(), html.Div(), "")

    ranged, cur_slice, prev_slice, prev_label = slice_periods(
        full_scope, range_key, dstart, dend)
    kc, kp = kpi_values(cur_slice), kpi_values(prev_slice)

    if ranged.empty:
        return (html.Div("No data in this date range",
                         className="verdict neutral"),
                html.Div(), kpi_tiles(kc, kp, prev_label, targets),
                version_section(full_scope), fig_timeline(full_scope),
                html.Div(), html.Div(), "")

    flagged = int(ranged["is_problem"].sum())
    return (
        verdict_banner(kc, kp, prev_label),
        alerts_section(kc, ranged, targets),
        kpi_tiles(kc, kp, prev_label, targets),
        version_section(full_scope),
        fig_timeline(full_scope),
        action_panel(ranged, det, crane_sel),
        problem_section(ranged),
        f"{flagged:,} of {len(ranged):,} jobs flagged",
    )


# ------------------------------------------------------ detail charts toggle --
@app.callback(
    [Output("details-open", "data"), Output("btn-details", "children")],
    Input("btn-details", "n_clicks"), State("details-open", "data"),
    prevent_initial_call=True)
def toggle_details(_n, is_open):
    now_open = not is_open
    return now_open, ("▾ Hide detail charts & tables" if now_open
                      else "▸ Show all detail charts & tables")


@app.callback(
    Output("details-wrap", "children"),
    [Input("details-open", "data"), Input("url", "pathname"),
     Input("range", "value"), Input("jobtype", "value"),
     Input("daterange", "start_date"), Input("daterange", "end_date")],
)
def render_details(is_open, pathname, range_key, jobtype, dstart, dend):
    if not is_open:
        return None
    crane_sel = crane_from_path(pathname)
    df, det = refresh_data()
    stab, stab_hr = get_stability()
    if df is None or df.empty:
        return html.Div("No data", className="muted-note")
    full_scope = scoped(df, crane_sel, jobtype)
    if full_scope.empty:
        return html.Div("No data for this selection", className="muted-note")
    ranged, cur_slice, prev_slice, prev_label = slice_periods(
        full_scope, range_key, dstart, dend)
    if ranged.empty:
        return html.Div("No data in this date range", className="muted-note")
    kc, kp = kpi_values(cur_slice), kpi_values(prev_slice)
    ranged_all_cranes, *_ = slice_periods(
        df if jobtype == "all" else df[df["mode"] == jobtype],
        range_key, dstart, dend)
    scope_name = "All cranes" if crane_sel == "all" else crane_sel

    parts = [
        html.H2("Performance scorecard"),
        html.Div(scorecard(kc, kp, prev_label), className="table-wrap"),
    ]
    if crane_sel == "all":
        parts += [
            html.H2("Crane comparison"),
            html.Div([chart(fig_crane_completion(ranged_all_cranes), "crane_completion"),
                      chart(fig_crane_landing(ranged_all_cranes), "crane_landing")],
                     className="grid"),
        ]
    parts += [
        html.H2("Shift analysis — day vs night"),
        html.Div([chart(fig_hourly_completion(ranged), "hourly_completion"),
                  chart(fig_hourly_problems(ranged), "hourly_problems")], className="grid"),
        html.Div(day_night_table(ranged), className="table-wrap slim"),

        html.H2(f"Detail — {scope_name}"),
        html.Div([chart(f, key) for f, key in (
            (fig_throughput(ranged), "throughput"), (fig_success(ranged), "success"),
            (fig_landing(ranged), "landing"), (fig_skew(ranged), "skew"),
            (fig_cycle(ranged), "cycle"), (fig_first_shot(ranged), "first_shot"),
            (fig_moves(ranged), "moves"), (fig_close_mix(ranged), "close_mix"),
            (fig_issues(ranged), "issues"), (fig_quality(ranged), "quality"),
            (fig_cameras(ranged), "cameras"), (fig_det_health(det, crane_sel), "det_health"),
        )], className="grid"),

        html.H2("Connection stability (OPC UA)"),
        stability_health_summary(stab, stab_hr, crane_sel),
        html.Div(chart(fig_stability_timeline(stab_hr, crane_sel), "stability"),
                 className="panel"),

        html.H2("Rail car watchlist — repeat offenders"),
        railcar_section(ranged),

        html.H2("Daily summary"),
        html.Div(daily_table(ranged), className="table-wrap"),
    ]
    return html.Div(parts, className="details-section")


# ------------------------------------------------- clickable problem rows ----
@app.callback(Output("url", "href"),
              Input({"type": "prob-row", "rec": ALL}, "n_clicks"),
              prevent_initial_call=True)
def open_recording_from_row(_clicks):
    trig = callback_context.triggered
    if not trig or not trig[0]["value"]:
        raise PreventUpdate
    rec = callback_context.triggered_id.get("rec")
    if not rec:
        raise PreventUpdate
    return f"/review?rec={urllib.parse.quote(rec)}"


# ------------------------------------------------------- archive callback ----
@app.callback(Output("archive-status", "children"),
              Input("btn-archive", "n_clicks"),
              [State("url", "pathname"), State("range", "value"),
               State("jobtype", "value"), State("daterange", "start_date"),
               State("daterange", "end_date")], prevent_initial_call=True)
def archive_recordings(_clicks, pathname, range_key, jobtype, dstart, dend):
    df, _det = refresh_data()
    full_scope = scoped(df, crane_from_path(pathname), jobtype)
    if full_scope.empty:
        return " nothing to archive"
    ranged, *_ = slice_periods(full_scope, range_key, dstart, dend)
    probs = ranged[ranged["is_problem"]]
    ARCHIVE_DIR.mkdir(exist_ok=True)
    copied = existed = missing = 0
    for rec in probs["recording"].dropna():
        dest = ARCHIVE_DIR / rec
        if dest.exists():
            existed += 1
            continue
        src = find_recording(rec)
        if src is None:
            missing += 1
            continue
        shutil.copy2(src, dest)
        copied += 1
    return (f" copied {copied} · already archived {existed} · "
            f"rotated out (lost) {missing} → {ARCHIVE_DIR.name}/")


# --------------------------------------------------------- review callbacks --
@app.callback(
    [Output("rec-store", "data"), Output("rec-slider", "max"),
     Output("rec-slider", "value"), Output("rec-meta", "children")],
    Input("rec-select", "value"))
def select_recording(recname):
    if not recname:
        return None, 0, 0, html.Div("Select a job above to load its camera "
                                    "recording.", className="muted-note")
    data = extract_recording(recname)
    if data is None:
        return None, 0, 0, html.Div(
            "Recording could not be loaded (file rotated out or unreadable).",
            className="muted-note")
    df, _det = refresh_data()
    row = df[df["recording"] == recname]
    meta_parts = []
    if len(row):
        r = row.iloc[0]
        meta_parts.append(html.Div([
            html.Span(f"{r['start_ts']:%d %b %Y %H:%M:%S}", className="mono"),
            html.Span(f" · {r['crane']} · {r['job_id']} · {r['mode']} · "),
            html.Span(f"severity {r['severity']}",
                      className="badge " + ("bad" if r["severity"] >= 4 else "warn")),
            html.Div(r["problem_reasons"], className="muted-note"),
            html.Div(f"{len(data['times'])} frames × 4 cameras",
                     className="muted-note"),
        ], className="rec-meta-card"))
    diag = job_diagnosis(data["dir"])
    if diag is not None:
        meta_parts.append(diag)
    return data, len(data["times"]) - 1, 0, html.Div(meta_parts)


@app.callback(Output("rec-grid", "children"),
              [Input("rec-slider", "value"), Input("rec-store", "data")])
def render_frames(idx, data):
    if not data or not data.get("times"):
        return html.Div()
    idx = max(0, min(int(idx or 0), len(data["times"]) - 1))
    t = data["times"][idx]
    files = data["frames"].get(str(t), [None] * 4)
    t0 = data["times"][0]
    offset = (t - t0) / 1000.0
    cells = []
    for i, f in enumerate(files):
        if f:
            cells.append(html.Div([
                html.Img(src=f"/recimg/{data['dir']}/{f}", className="rec-img"),
                html.Div(f"Camera {i}", className="rec-cam-label"),
            ], className="rec-cell"))
        else:
            cells.append(html.Div([html.Div("no frame", className="muted-note"),
                                   html.Div(f"Camera {i}",
                                            className="rec-cam-label")],
                                  className="rec-cell empty"))
    caption = html.Div(
        f"Frame {idx + 1} / {len(data['times'])} · t+{offset:.1f} s",
        className="rec-caption")
    return [caption, html.Div(cells, className="rec-cells")]


@app.callback([Output("rec-interval", "disabled"), Output("rec-play", "children")],
              Input("rec-play", "n_clicks"), State("rec-interval", "disabled"),
              prevent_initial_call=True)
def toggle_play(_clicks, disabled):
    return (not disabled), ("▶ Play" if not disabled else "⏸ Pause")


@app.callback(Output("rec-slider", "value", allow_duplicate=True),
              Input("rec-interval", "n_intervals"),
              [State("rec-slider", "value"), State("rec-slider", "max")],
              prevent_initial_call=True)
def advance_frame(_n, value, vmax):
    if not vmax:
        return 0
    return (int(value or 0) + 1) % (int(vmax) + 1)


# ------------------------------------------------------------- downloads -----
def make_snapshot(now=None):
    """The overview for every crane and period preset, as one offline HTML file."""
    return build_snapshot(get_ops(), dict(chart=chart, chart_head=chart_head, help_tip=help_tip,
                                          base_layout=base_layout, empty_fig=empty_fig), now)


@app.callback(Output("dl-report", "data"), Input("btn-report", "n_clicks"),
              prevent_initial_call=True)
def download_snapshot(_clicks):
    now = dt.datetime.now()
    return dict(content=make_snapshot(now), filename=snapshot_filename(now))


@app.callback(Output("dl-csv", "data"), Input("btn-csv", "n_clicks"),
              [State("url", "pathname"), State("range", "value"),
               State("jobtype", "value"), State("daterange", "start_date"),
               State("daterange", "end_date")], prevent_initial_call=True)
def download_problems(_clicks, pathname, range_key, jobtype, dstart, dend):
    crane_sel = crane_from_path(pathname)
    df, _det = refresh_data()
    scope = "all-cranes" if crane_sel == "all" else crane_sel
    full_scope = scoped(df, crane_sel, jobtype)
    if full_scope.empty:
        return dict(content="no data", filename="problem_jobs.csv")
    ranged, *_ = slice_periods(full_scope, range_key, dstart, dend)
    probs = ranged[ranged["is_problem"]].sort_values(
        ["severity", "start_ts"], ascending=[False, False])[PROBLEM_COLS]
    fname = f"problem_jobs_{scope}_{dt.date.today():%Y%m%d}.csv"
    return dict(content=probs.to_csv(index=False), filename=fname)


if __name__ == "__main__":
    app.run(debug=False, port=int(os.environ.get("PORT", "8050")))
