"""Report metrics for the dashboard: crane logs + imported report history.

One job table in the report's terms (job type, result at coarse / fine alignment, outcome),
built from the crane logs where they exist and from the imported legacy report
before that, plus the aggregations and rule-based recommendations the
overview page shows. Definitions follow that report:
    reseat %      = reseats / places
    other faults  = jobs - ok - reseats
    other fault % = other faults / jobs
    weeks start on Sunday
"""

from __future__ import annotations

import math
import re

import numpy as np
import pandas as pd

SHORT = {"GC01": "C1", "GC02": "C2", "GC03": "C3", "GC04": "C4", "GC05": "C5"}
BY_SHORT = {v: k for k, v in SHORT.items()}
CRANES = list(SHORT)

CAUSES = [("fail_hoisting", "Hoisting"), ("fail_move_limit", "Move limit"),
          ("fail_detection_error", "Detection Error"), ("fail_uncertain_targets", "Uncertain Targets"),
          ("fail_ccs_timeout", "CCS Timeout"), ("fail_other", "Other")]
COUNTS = ["jobs", "picks", "places", "ok", "reseats"] + [c for c, _ in CAUSES]
# the place-outcome charts: place jobs, hoisting excluded
PLACE_DAILY = ["p_ok", "p_fail_coarse", "p_fail_fine", "p_reseat", "p_unknown"]
PLACE_WEEKLY = ["p_ok", "p_det", "p_uncertain", "p_timeout", "p_reseat", "p_other"]
PLACE_COLS = ["p_n"] + PLACE_DAILY + [c for c in PLACE_WEEKLY if c not in PLACE_DAILY]

# the legacy report has no version column; its days (before the crane logs) ran this one
SHEET_VERSION = "2.4.0"

JOB_COLS = ["job_id", "crane", "start_ts", "mode", "container_length", "result_coarse", "result_fine",
            "report_outcome", "rail_car", "version", "recording", "source"]


def crane_label(crane: str) -> str:
    return f"{SHORT.get(crane, crane)} ({crane})"


def sheet_job_id(job_id: pd.Series, type_code: pd.Series) -> pd.Series:
    """Manual jobs reuse one id for pick+place; the report appends the type code."""
    plain = job_id.str.startswith("AUTO_")
    return job_id.where(plain, job_id + "_" + type_code.astype(str))


# ----------------------------------------------------------------- build ----
def build(log_jobs: pd.DataFrame, hist: dict) -> dict:
    parts = []
    if log_jobs is not None and len(log_jobs) and "report_outcome" in log_jobs:
        lj = log_jobs.assign(job_id=sheet_job_id(log_jobs["job_id"], log_jobs["type_code"]),
                             source="logs")
        # the report keeps one row per job id (the first): a re-triggered job or the
        # pick and place halves of one move can share an id
        lj = lj.sort_values("start_ts").drop_duplicates("job_id", keep="first")
        parts.append(lj.reindex(columns=JOB_COLS))
    cutoff = parts[0].groupby("crane")["start_ts"].min() if parts else pd.Series(dtype="datetime64[ns]")
    hj = hist.get("jobs", pd.DataFrame())
    if len(hj):
        keep = [ts < cutoff.get(c, pd.Timestamp.max) for c, ts in zip(hj["crane"], hj["start_ts"])]
        parts.append(hj[keep].assign(version=SHEET_VERSION, recording=None, source="report").reindex(columns=JOB_COLS))
    jobs = (pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=JOB_COLS))
    jobs = jobs[jobs["crane"].isin(CRANES)].sort_values("start_ts").reset_index(drop=True)
    jobs["start_ts"] = pd.to_datetime(jobs["start_ts"])
    jobs["date"] = jobs["start_ts"].dt.normalize()
    jobs["hour"] = jobs["start_ts"].dt.hour

    daily = job_counts(jobs, ["date", "crane"])
    hd = hist.get("daily", pd.DataFrame())
    if len(hd):
        # Before a crane's logs start, the report's own Daily is the count of
        # record, because its job rows can have gaps. Job-level detail (place
        # charts) is kept only on days where the job rows are complete.
        log_day = {c: ts.normalize() for c, ts in cutoff.items()}
        hd = hd[[d < log_day.get(c, pd.Timestamp.max) for c, d in zip(hd["crane"], hd["date"])]]
        key = ["date", "crane"]
        merged = hd.reindex(columns=key + COUNTS).merge(
            daily[key + ["jobs"] + PLACE_COLS].rename(columns={"jobs": "raw_jobs"}), on=key, how="left")
        incomplete = merged["raw_jobs"].fillna(0) < merged["jobs"]
        merged.loc[incomplete, PLACE_COLS] = np.nan
        merged = merged.drop(columns="raw_jobs")
        rest = daily.merge(hd[key], on=key, how="left", indicator=True)
        rest = rest[rest["_merge"] == "left_only"].drop(columns="_merge")
        daily = pd.concat([rest, merged], ignore_index=True)
    daily = daily.sort_values(["date", "crane"]).reset_index(drop=True)

    first_day = daily["date"].min() if len(daily) else None
    hist_periods = {g: (p[p["period"] < first_day] if len(p) and first_day is not None else p)
                    for g, p in (("weekly", hist.get("weekly", pd.DataFrame())),
                                 ("monthly", hist.get("monthly", pd.DataFrame())))}
    return {"jobs": jobs, "daily": daily, "hist": hist_periods, "meta": hist.get("meta", {}),
            "log_from": cutoff.to_dict()}


def job_counts(jobs: pd.DataFrame, keys: list) -> pd.DataFrame:
    """Report counts (+ the place-chart counts) per group of `keys`."""
    if jobs.empty:
        return pd.DataFrame(columns=keys + COUNTS + PLACE_COLS)
    o, r_coarse, r_fine = jobs["report_outcome"], jobs["result_coarse"], jobs["result_fine"]
    place = jobs["mode"] == "place"
    pc = place & (o != "fail_hoisting")
    f_coarse = pc & r_coarse.notna() & (r_coarse != "ok")
    f_fine = pc & (r_coarse == "ok") & r_fine.notna() & ~r_fine.isin(["ok", "fail_reseat"])
    flags = pd.DataFrame({
        "jobs": 1, "picks": jobs["mode"] == "pick", "places": place, "ok": o == "ok",
        "reseats": o == "fail_reseat",
        **{c: o == c for c, _ in CAUSES},
        "p_n": pc, "p_ok": pc & (o == "ok"), "p_reseat": pc & (o == "fail_reseat"),
        "p_fail_coarse": f_coarse, "p_fail_fine": f_fine,
        "p_det": pc & (o == "fail_detection_error"),
        "p_uncertain": pc & (o == "fail_uncertain_targets"),
        "p_timeout": pc & o.isin(["fail_move_limit", "fail_ccs_timeout"]),
        "p_other": pc & (o == "fail_other"),
    }, index=jobs.index).astype(int)
    flags["p_unknown"] = flags["p_n"] - flags[["p_ok", "p_reseat", "p_fail_coarse", "p_fail_fine"]].sum(axis=1)
    out = flags.groupby([jobs[k] for k in keys]).sum().reset_index()
    return out[keys + COUNTS + PLACE_COLS]


def add_rates(t: pd.DataFrame) -> pd.DataFrame:
    t = t.copy()
    t["other_faults"] = t["jobs"] - t["ok"] - t["reseats"]
    t["reseat_pct"] = np.where(t["places"] > 0, t["reseats"] / t["places"].where(t["places"] > 0) * 100, np.nan)
    t["other_fault_pct"] = np.where(t["jobs"] > 0, t["other_faults"] / t["jobs"].where(t["jobs"] > 0) * 100, np.nan)
    return t


# ---------------------------------------------------------------- periods ---
def week_start(dates: pd.Series) -> pd.Series:
    return dates - pd.to_timedelta((dates.dt.weekday + 1) % 7, unit="D")


def period_end(p: pd.Timestamp, gran: str) -> pd.Timestamp:
    if gran == "weekly":
        return p + pd.Timedelta(days=6)
    if gran == "monthly":
        return p + pd.offsets.MonthEnd(0)
    return p


def range_label(s: pd.Timestamp, e: pd.Timestamp) -> str:
    if s == e:
        return f"{s:%d %b %Y}"
    if s.year != e.year:
        return f"{s:%d %b %Y} – {e:%d %b %Y}"
    return f"{s:%d %b} – {e:%d %b %Y}"


def period_of(dates: pd.Series, gran: str) -> pd.Series:
    if gran == "weekly":
        return week_start(dates)
    if gran == "monthly":
        return dates.dt.to_period("M").dt.start_time
    return dates


def summary(ops: dict, cranes: list, start, end, gran: str, all_history: bool = False) -> pd.DataFrame:
    """Report-style summary table (newest first) for the cranes and period.
    all_history adds every earlier weekly/monthly total the report has."""
    d = ops["daily"]
    d = d[d["crane"].isin(cranes) & (d["date"] >= start) & (d["date"] <= end)]
    t = d.assign(period=period_of(d["date"], gran)).groupby("period")[COUNTS + PLACE_COLS].sum(min_count=1)
    t = add_rates(t.reset_index())
    t["source"] = "computed"
    # a week/month only partly inside the chosen range is marked, not passed off as whole
    t["partial"] = [p < start or period_end(p, gran) > end for p in t["period"]]
    h = ops["hist"].get(gran)
    if gran != "daily" and h is not None and len(h) and set(cranes) == set(CRANES):
        lo = pd.Timestamp.min if all_history else period_of(pd.Series([start]), gran).iloc[0]
        h = h[(h["period"] >= lo) & (h["period"] <= end)]
        # a period that began before the daily data is only partly covered by it:
        # the report's own total for that period wins
        t = t[~t["period"].isin(h["period"])]
        if len(h):
            hh = h.assign(source="report history", partial=False)
            hh["reseat_pct"] = np.where(hh["places"] > 0, hh["reseats"] / hh["places"].where(hh["places"] > 0) * 100, np.nan)
            hh["other_fault_pct"] = np.where(hh["jobs"] > 0, hh["other_faults"] / hh["jobs"].where(hh["jobs"] > 0) * 100, np.nan)
            t = pd.concat([t, hh[["period", "jobs", "picks", "places", "reseats", "other_faults",
                                  "reseat_pct", "other_fault_pct", "source", "partial"]]], ignore_index=True)
    return t.sort_values("period", ascending=False).reset_index(drop=True)


def totals(ops: dict, cranes: list, start, end) -> dict:
    d = ops["daily"]
    d = d[d["crane"].isin(cranes) & (d["date"] >= start) & (d["date"] <= end)]
    s = add_rates(pd.DataFrame([d[COUNTS].sum()])).iloc[0]
    return s.to_dict()


def per_crane(ops: dict, start, end) -> pd.DataFrame:
    d = ops["daily"]
    d = d[(d["date"] >= start) & (d["date"] <= end)]
    t = add_rates(d.groupby("crane")[COUNTS].sum().reindex(CRANES, fill_value=0).reset_index())
    return t


def resolve_period(ops: dict, preset: str, dfrom=None, dto=None):
    """(start, end, label, prev_start, prev_end) as normalized Timestamps."""
    d = ops["daily"]
    last = d["date"].max() if len(d) else pd.Timestamp.today().normalize()
    first = d["date"].min() if len(d) else last
    if dfrom or dto:
        # the picker may send "YYYY-MM-DD" or a full timestamp; only the day counts
        s = pd.Timestamp(dfrom).normalize() if dfrom else first
        e = pd.Timestamp(dto).normalize() if dto else s
        if e < s:
            s, e = e, s
        span = (e - s).days + 1
        return s, e, range_label(s, e), s - pd.Timedelta(days=span), s - pd.Timedelta(days=1)
    if preset == "this_week":
        s = week_start(pd.Series([last])).iloc[0]
        return s, last, f"week of {s:%d %b %Y}", s - pd.Timedelta(days=7), s - pd.Timedelta(days=1)
    if preset == "last_week":
        s = week_start(pd.Series([last])).iloc[0] - pd.Timedelta(days=7)
        e = s + pd.Timedelta(days=6)
        return s, e, f"week of {s:%d %b %Y}", s - pd.Timedelta(days=7), s - pd.Timedelta(days=1)
    if preset == "4_weeks":
        e = last
        s = week_start(pd.Series([last])).iloc[0] - pd.Timedelta(days=21)
        span = (e - s).days + 1
        return s, e, range_label(s, e), s - pd.Timedelta(days=span), s - pd.Timedelta(days=1)
    if preset == "this_month":
        s = last.replace(day=1)
        ps = (s - pd.Timedelta(days=1)).replace(day=1)
        return s, last, f"{s:%B %Y}", ps, s - pd.Timedelta(days=1)
    if preset == "last_month":
        e = last.replace(day=1) - pd.Timedelta(days=1)
        s = e.replace(day=1)
        ps = (s - pd.Timedelta(days=1)).replace(day=1)
        return s, e, f"{s:%B %Y}", ps, s - pd.Timedelta(days=1)
    return first, last, range_label(first, last), None, None


def jobs_in(ops: dict, cranes: list, start, end) -> pd.DataFrame:
    j = ops["jobs"]
    return j[j["crane"].isin(cranes) & (j["date"] >= start) & (j["date"] <= end)]


def hourly(jobs: pd.DataFrame) -> pd.DataFrame:
    """Per date x hour: places and reseats."""
    p = jobs[jobs["mode"] == "place"]
    g = p.groupby(["date", "hour"]).agg(places=("job_id", "size"),
                                        reseats=("report_outcome", lambda s: int((s == "fail_reseat").sum())))
    return g.reset_index()


def missing_days(ops: dict, cranes: list, start, end) -> dict:
    """Days with no jobs for a crane while the other cranes worked (likely missing logs)."""
    d = ops["daily"]
    d = d[(d["date"] >= start) & (d["date"] <= end)]
    active = set(d.loc[d["jobs"] > 0, "date"])
    out = {}
    for c in cranes:
        have = set(d.loc[(d["crane"] == c) & (d["jobs"] > 0), "date"])
        gap = sorted(active - have)
        if gap:
            out[c] = gap
    return out


# --------------------------------------------------------------- versions ---
# Everything here works on the jobs of the selected period. Versions come from the
# crane logs only (the report has no version column).
def version_key(v):
    """Release order: 2.5.0rc1 < 2.5.0 < 2.6.0rc1."""
    m = re.match(r"^(\d+(?:\.\d+)*)(?:[.\-]?([A-Za-z]+)\.?(\d*))?", str(v))
    if not m:
        return ((), 0, str(v), 0)
    rel = tuple(int(x) for x in m.group(1).split("."))
    return (rel, 0, m.group(2).lower(), int(m.group(3) or 0)) if m.group(2) else (rel, 1, "", 0)


def _ts(ts) -> str:
    return f"{ts:%Y-%m-%d %H:%M:%S}"


def _tally(j: pd.DataFrame) -> dict:
    """The report's measures for a set of jobs."""
    o = j["report_outcome"]
    jobs, places = int(len(j)), int((j["mode"] == "place").sum())
    ok, reseats = int((o == "ok").sum()), int((o == "fail_reseat").sum())
    return _rates({"jobs": jobs, "places": places, "ok": ok, "reseats": reseats})


def _rates(t: dict) -> dict:
    other = t["jobs"] - t["ok"] - t["reseats"]
    return {"jobs": t["jobs"], "places": t["places"], "reseats": t["reseats"],
            "reseat_pct": t["reseats"] / t["places"] * 100 if t["places"] > 0 else None,
            "other_faults": other, "other_fault_pct": other / t["jobs"] * 100 if t["jobs"] > 0 else None}


def crane_stretches(cj: pd.DataFrame, tot: dict, running, run_from) -> list:
    """One crane's period split into its software-version stretches (in time order),
    plus a row for days known only from the report, so the rows add up to the crane.
    `now` marks a stretch that is part of the version the crane still runs (which it
    has run since `run_from`)."""
    v = cj[cj["version"].notna()]
    out, used = [], dict.fromkeys(["jobs", "places", "ok", "reseats"], 0)
    if len(v):
        run = (v["version"] != v["version"].shift()).cumsum()
        for _r, g in v.groupby(run, sort=True):
            t = _tally(g)
            ver = g["version"].iloc[0]
            out.append({"version": ver, "start": _ts(g["start_ts"].min()), "end": _ts(g["start_ts"].max()),
                        "now": bool(ver == running and g["start_ts"].min() >= run_from), **t})
            used["jobs"] += t["jobs"]
            used["places"] += t["places"]
            used["reseats"] += t["reseats"]
            used["ok"] += t["jobs"] - t["reseats"] - t["other_faults"]
    rest = {k: int(tot[k]) - used[k] for k in used}
    if rest["jobs"] > 0:
        out.append({"version": None, "start": None, "end": None, "now": False, **_rates(rest)})
    return out


# ------------------------------------------------------ version decision ---
# Which software version performs best, judged on the crane where it was installed:
# each upgrade is "before vs after" on that crane, minus whatever the other cranes did
# over the same weeks (so a good or bad spell for the whole site is not blamed on
# the software).
VERSION_MIN = 40       # jobs (or places / failed jobs) needed on both sides of a comparison
SAME_PTS = 1.0         # a difference smaller than this (pts) counts as "about the same"
MIN_DAYS = 3           # a version stretch shorter than this is shown but not used to decide
Z95, Z80, Z99 = 1.959963984540054, 1.2815515655446004, 2.5758293035489004   # two-sided 5 %, 20 %, 1 %
AI_FAULTS = ["fail_move_limit", "fail_detection_error", "fail_uncertain_targets",
             "fail_ccs_timeout"]
# key, name, higher is better, what the % is of
CRITERIA = [("reseats", "Reseat %", False, "places"),
            ("completion", "Completion %", True, "jobs"),
            ("ai_faults", "AI fault %", False, "jobs"),
            ("unexplained", "Unexplained %", False, "failed jobs")]
VERDICT_SCORE = {"better": 1.0, "leaning better": 0.5, "worse": -1.0, "leaning worse": -0.5}


def _crit_counts(j: pd.DataFrame, key: str) -> list:
    """[hits, base] for one criterion (report definitions)."""
    o = j["report_outcome"]
    done = o.isin(["ok", "fail_reseat"])
    if key == "reseats":
        return [int((o == "fail_reseat").sum()), int((j["mode"] == "place").sum())]
    if key == "completion":
        return [int(done.sum()), int(len(j))]
    if key == "ai_faults":
        return [int(o.isin(AI_FAULTS).sum()), int(len(j))]
    return [int((o == "fail_other").sum()), int((~done).sum())]


def _pct(c: list):
    return c[0] / c[1] * 100 if c[1] > 0 else None


def version_scorecard(scope: pd.DataFrame) -> list:
    """Every version in the period: where it ran and its raw rates (cranes mixed)."""
    out = []
    for ver in sorted(scope["version"].unique(), key=version_key):
        g = scope[scope["version"] == ver]
        row = {"version": ver, "cranes": ", ".join(SHORT[c] for c in sorted(g["crane"].unique())),
               "start": _ts(g["start_ts"].min()), "end": _ts(g["start_ts"].max()),
               "jobs": int(len(g)), "places": int((g["mode"] == "place").sum())}
        for key, _n, _h, _u in CRITERIA:
            row[key] = _pct(_crit_counts(g, key))
        o = g["report_outcome"]
        other = int((~o.isin(["ok", "fail_reseat"])).sum())
        row["other_fault_pct"] = other / len(g) * 100
        # counts for the fault-type table
        row["counts"] = {"reseats": int((o == "fail_reseat").sum()), "other_faults": other,
                         **{c: int((o == c).sum()) for c, _l in CAUSES}}
        out.append(row)
    return out


def _effect(parts, with_trend: bool):
    """(effect, standard error) of a - b, or (a - b) - (ca - cb) when with_trend;
    parts = [[hits, base]] for a, b[, ca, cb]."""
    r = [k / n for k, n in parts]
    eff = (r[0] - r[1]) - ((r[2] - r[3]) if with_trend else 0)
    var = 0.0
    for x, (_k, n) in zip(r, parts):
        var += x * (1 - x) / n
    return eff, math.sqrt(var)


def _judge(vj, cset, old_j, new_j, key, higher) -> dict:
    """One criterion, before (old_j) vs after (new_j) on the cranes in cset."""
    a, b = _crit_counts(new_j, key), _crit_counts(old_j, key)
    out = {"key": key, "before": _pct(b), "after": _pct(a), "a": a, "b": b,
           "trend": None, "effect": None, "range": None}
    if a[1] < VERSION_MIN or b[1] < VERSION_MIN:
        out["verdict"] = "too few jobs"
        return out
    ctrl = vj[~vj["crane"].isin(cset)]
    ta, tb = new_j["start_ts"], old_j["start_ts"]
    ca = _crit_counts(ctrl[(ctrl["start_ts"] >= ta.min()) & (ctrl["start_ts"] <= ta.max())], key)
    cb = _crit_counts(ctrl[(ctrl["start_ts"] >= tb.min()) & (ctrl["start_ts"] <= tb.max())], key)
    if ca[1] >= VERSION_MIN and cb[1] >= VERSION_MIN:
        trend = ca[0] / ca[1] - cb[0] / cb[1]
        effect, se = _effect([a, b, ca, cb], True)
    else:
        trend = None
        effect, se = _effect([a, b], False)
    z = abs(effect) / se if se > 0 else 0.0
    lo, hi = effect - 1.96 * se, effect + 1.96 * se
    same = SAME_PTS / 100
    good = effect > 0 if higher else effect < 0
    if -same < lo and hi < same:
        verdict = "about the same"
    elif abs(effect) < same:          # too small to matter, however certain
        verdict = "no difference seen"
    elif z > Z95:
        verdict = "better" if good else "worse"
    elif z > Z80:
        verdict = "leaning better" if good else "leaning worse"
    else:
        verdict = "not clear yet"
    # the crane itself must have moved that way: a version is not better or worse only
    # because the other cranes changed while this one stayed put
    raw = (a[0] / a[1]) - (b[0] / b[1])
    if verdict in ("better", "worse", "leaning better", "leaning worse") and trend is not None:
        raw_good = raw > 0 if higher else raw < 0
        if abs(raw) < same:
            verdict = "unchanged on the crane"
        elif raw_good != verdict.endswith("better"):
            verdict = "mixed signals"
    out.update(trend=None if trend is None else trend * 100, effect=effect * 100,
               range=[lo * 100, hi * 100], verdict=verdict)
    return out


def _days(j: pd.DataFrame) -> float:
    return (j["start_ts"].max() - j["start_ts"].min()).total_seconds() / 86400


def _compare(vj, cset, old_j, new_j) -> dict:
    crit = [_judge(vj, cset, old_j, new_j, key, higher) for key, _n, higher, _u in CRITERIA]
    score = 0.0
    for c in crit:
        score += VERDICT_SCORE.get(c["verdict"], 0.0)
    # a day or two can be weather or the wagon mix rather than the software
    return {"criteria": crit, "score": score, "short": min(_days(old_j), _days(new_j)) < MIN_DAYS}


def version_decision(vj: pd.DataFrame, cranes: list, running: dict) -> dict:
    """Upgrades in the period, each judged on its own crane, and the final recommendation
    (a vote over cranes: cranes are never pooled, because they differ more than versions
    do). `vj` = the period's jobs with a version, all cranes."""
    scope = vj[vj["crane"].isin(cranes)]
    upgrades, pairs, index = [], [], {}
    for c in cranes:
        cj = scope[scope["crane"] == c]
        if cj.empty:
            continue
        run = (cj["version"] != cj["version"].shift()).cumsum()
        stretches = [g for _r, g in cj.groupby(run, sort=True)]
        for old_j, new_j in zip(stretches, stretches[1:]):
            old, new = old_j["version"].iloc[0], new_j["version"].iloc[0]
            r = _compare(vj, [c], old_j, new_j)
            winner = None if r["short"] else new if r["score"] > 0 else old if r["score"] < 0 else None
            upgrades.append({"crane": c, "old": old, "new": new, "at": _ts(new_j["start_ts"].min()),
                             "winner": winner, **r})
            if (old, new) not in index:
                index[(old, new)] = len(pairs)
                pairs.append({"old": old, "new": new, "cranes": [], "votes_new": 0, "votes_old": 0, "short": True})
            p = pairs[index[(old, new)]]
            p["cranes"].append(c)
            p["short"] = p["short"] and r["short"]
            p["votes_new"] += winner == new
            p["votes_old"] += winner == old
    for p in pairs:
        p["winner"] = (p["new"] if p["votes_new"] > p["votes_old"] else
                       p["old"] if p["votes_old"] > p["votes_new"] else None)
    return {"upgrades": upgrades, "pairs": pairs, "final": _final(upgrades, pairs, cranes, running)}


def _final(upgrades, pairs, cranes, running) -> dict:
    names = {k: n for k, n, _h, _u in CRITERIA}
    evidence = []
    for u in upgrades:
        parts = []
        for c in u["criteria"]:
            txt = f"{names[c['key']]} {c['verdict']}"
            if c["before"] is not None and c["after"] is not None and c["verdict"] != "too few jobs":
                txt += f" ({c['before']:.1f}% → {c['after']:.1f}%)"
            parts.append(txt)
        verdict = (f"v{u['winner']} comes out ahead" if u["winner"] is not None
                   else f"not counted: under {MIN_DAYS} days on one side" if u["short"] else "no clear winner")
        evidence.append(f"{SHORT[u['crane']]}: v{u['old']} → v{u['new']}: {'; '.join(parts)} → {verdict}")
    if not upgrades:
        return {"best": None, "priority": "LOW", "confidence": "",
                "title": "No crane changed software version in this period",
                "evidence": [], "action": "Pick a period that includes an upgrade (for example 'All data') to "
                                          "compare versions."}
    wins, losses, order = {}, {}, []
    for p in pairs:
        for v in (p["old"], p["new"]):
            if v not in order:
                order.append(v)
            wins.setdefault(v, 0)
            losses.setdefault(v, 0)
        if p["winner"] is not None:
            loser = p["old"] if p["winner"] == p["new"] else p["new"]
            wins[p["winner"]] += 1
            losses[loser] += 1
    unbeaten = sorted([v for v in order if wins[v] > 0 and losses[v] == 0], key=version_key)
    if not unbeaten:
        return {"best": None, "priority": "LOW", "confidence": "",
                "title": "No software version is clearly better yet",
                "evidence": evidence,
                "action": "Keep the current versions and check again as more data comes in."}
    best = unbeaten[-1]
    # clear needs a win on two cranes, unless only one could be judged
    judged = sum(not u["short"] and best in (u["old"], u["new"]) for u in upgrades)
    clear = sum(u["winner"] == best for u in upgrades) >= min(2, judged)
    for u in upgrades:
        if u["winner"] != best:
            continue
        pro, con = ("better", "worse") if u["new"] == best else ("worse", "better")   # verdicts are the new side's
        if not any(c["verdict"] == pro for c in u["criteria"]) or any(c["verdict"] == con for c in u["criteria"]):
            clear = False
    # a newer version that performs the same as the best one is just as good: keep the newer
    tied, seen = None, {best}
    for _ in range(len(pairs)):
        nxt = next((p for p in pairs if p["old"] == best and p["winner"] is None and not p["short"]
                    and p["new"] not in seen), None)
        if nxt is None:
            break
        tied, best = best, nxt["new"]
        clear = False          # it inherits the win, it has not shown one itself
        seen.add(best)
    others = [f"{SHORT[c]} (now on v{running[c]})" for c in cranes if running.get(c) not in (None, best)]
    return {"best": best, "priority": "GOOD" if clear else "MEDIUM",
            "confidence": "Clear result" if clear else "Tentative — few cranes, or leaning or mixed results; "
                                                       "check again with more data",
            "title": f"Recommended: v{best} — the best performing software so far"
                     + (f" (no clear difference from v{tied})" if tied else ""),
            "evidence": evidence,
            "action": (f"Run v{best} on {', '.join(others)}." if others else f"Keep v{best} on {'all cranes' if len(cranes) > 1 else SHORT[cranes[0]]}.")}


# --------------------------------------------------------- recommendations --
MIN_PLACES = 40          # per crane/period before a reseat rate is judged
CAUSE_ACTIONS = {
    "fail_detection_error": ("Detection errors",
        "The camera service could not detect the container. Clean the camera lenses, check camera aim "
        "and image quality on this crane, and review a few of these jobs' images."),
    "fail_uncertain_targets": ("Uncertain targets",
        "The AI could not trust the corner targets it found. Check target visibility (dirt, glare, "
        "lighting) and camera aim, and review images of these jobs."),
    "fail_move_limit": ("Move limit",
        "The crane needed more correction moves than allowed. Check crane positioning (gantry/trolley "
        "encoders, PLC target position) and the correction limits with the software team."),
    "fail_hoisting": ("Hoisting interruptions",
        "Jobs were stopped before the AI finished (crane hoisted or closed the job, or guidance "
        "cancelled it). Review with operators and check the crane interlocks."),
}


def _rate(n, d):
    return n / d * 100 if d else np.nan


def recommendations(ops: dict, cranes: list, start, end, prev_start, prev_end) -> list:
    """Rule-based advice from the report metrics. Each item: priority, scope, title,
    evidence (list), action. Priorities: HIGH, MEDIUM, LOW, GOOD."""
    recs = []
    pc = per_crane(ops, start, end).set_index("crane")
    in_scope = [c for c in cranes if pc.loc[c, "jobs"] > 0]
    if not in_scope:
        return [dict(priority="LOW", scope="No data", title="No jobs recorded in this period",
                     evidence=[], action="Pick dates inside the data range shown at the top of the page.")]

    # 1. a crane's reseat rate well above the other cranes
    for c in in_scope:
        others = pc.drop(index=c)
        r_c, r_o = pc.loc[c, "reseat_pct"], _rate(others["reseats"].sum(), others["places"].sum())
        if pc.loc[c, "places"] >= MIN_PLACES and others["places"].sum() >= MIN_PLACES \
                and r_c >= r_o + 3 and r_c >= 1.3 * r_o:
            recs.append(dict(
                priority="HIGH" if r_c >= 1.6 * r_o else "MEDIUM", scope=crane_label(c),
                title=f"{SHORT[c]} reseats {r_c:.1f}% of places — {r_c - r_o:.1f} pts above the other cranes ({r_o:.1f}%)",
                evidence=[f"{int(pc.loc[c, 'reseats'])} reseats out of {int(pc.loc[c, 'places'])} places"],
                action="Look at this crane's reseated jobs below (rail cars, container sizes, hours) and check its "
                       "landing alignment: spreader and target calibration."))

    # 2. change against the previous period
    if prev_start is not None:
        pp = per_crane(ops, prev_start, prev_end).set_index("crane")
        for c in in_scope:
            if pc.loc[c, "places"] >= MIN_PLACES and pp.loc[c, "places"] >= MIN_PLACES:
                now, before = pc.loc[c, "reseat_pct"], pp.loc[c, "reseat_pct"]
                if now - before >= 3:
                    recs.append(dict(priority="MEDIUM", scope=crane_label(c),
                        title=f"{SHORT[c]} reseat rate rose from {before:.1f}% to {now:.1f}%",
                        evidence=[f"previous period {int(pp.loc[c, 'reseats'])}/{int(pp.loc[c, 'places'])} places, "
                                  f"this period {int(pc.loc[c, 'reseats'])}/{int(pc.loc[c, 'places'])}"],
                        action="Find what changed: software version (see the timeline), maintenance work, or a "
                               "different mix of rail cars and container sizes."))
                elif before - now >= 3:
                    recs.append(dict(priority="GOOD", scope=crane_label(c),
                        title=f"{SHORT[c]} reseat rate improved from {before:.1f}% to {now:.1f}%",
                        evidence=[], action="Note what changed so it can be repeated on the other cranes."))
            if pc.loc[c, "jobs"] >= 100 and pp.loc[c, "jobs"] >= 100:
                now, before = pc.loc[c, "other_fault_pct"], pp.loc[c, "other_fault_pct"]
                if now - before >= 2:
                    recs.append(dict(priority="MEDIUM", scope=crane_label(c),
                        title=f"{SHORT[c]} other faults rose from {before:.1f}% to {now:.1f}% of jobs",
                        evidence=[f"{int(pc.loc[c, 'other_faults'])} of {int(pc.loc[c, 'jobs'])} jobs"],
                        action="See the failure-cause columns in the table below for which fault grew."))

    # 3. one failure cause concentrated on a crane
    for cause, (name, action) in CAUSE_ACTIONS.items():
        for c in in_scope:
            others = pc.drop(index=c)
            n = pc.loc[c, cause]
            r_c = _rate(n, pc.loc[c, "jobs"])
            r_o = _rate(others[cause].sum(), others["jobs"].sum())
            if n >= 5 and r_c >= 0.5 and (r_o == 0 or r_c >= 2 * r_o) and r_c - (r_o or 0) >= 0.5:
                recs.append(dict(priority="MEDIUM", scope=crane_label(c),
                    title=f"{name} concentrated on {SHORT[c]}: {int(n)} jobs ({r_c:.1f}% vs {r_o:.1f}% on the other cranes)",
                    evidence=[], action=action))

    jobs = jobs_in(ops, cranes, start, end)
    places = jobs[jobs["mode"] == "place"]
    rs = places["report_outcome"] == "fail_reseat"

    # 4. rail cars with repeated reseats
    rc = places[places["rail_car"].notna()].groupby("rail_car").agg(
        places=("job_id", "size"), reseats=("report_outcome", lambda s: int((s == "fail_reseat").sum())),
        cranes=("crane", lambda s: ", ".join(sorted(SHORT[c] for c in s.unique()))))
    # groupby leaves the cars in name order; a stable sort keeps it for ties
    rc = rc[(rc["reseats"] >= 3) & (rc["reseats"] / rc["places"] >= 0.3)].sort_values(
        ["reseats", "places"], ascending=[False, True], kind="stable")
    if len(rc):
        recs.append(dict(priority="MEDIUM", scope="Rail cars",
            title=f"{len(rc)} rail car(s) reseated 3+ times in this period",
            evidence=[f"{car}: {int(r.reseats)} reseats in {int(r.places)} places (cranes {r.cranes})"
                      for car, r in rc.head(5).iterrows()],
            action="Inspect these wagons' corner castings, pins and deck. Repeated reseats on the same wagon "
                   "across cranes point to the wagon rather than the crane."))

    # 5. container size
    by_len = places.groupby("container_length").agg(places=("job_id", "size"),
                                                    reseats=("report_outcome", lambda s: int((s == "fail_reseat").sum())))
    if {6096.0, 12192.0} <= set(by_len.index) and (by_len["places"] >= MIN_PLACES).all():
        r20 = _rate(by_len.loc[6096.0, "reseats"], by_len.loc[6096.0, "places"])
        r40 = _rate(by_len.loc[12192.0, "reseats"], by_len.loc[12192.0, "places"])
        hi, lo, hn, ln = (r20, r40, "20 ft", "40 ft") if r20 > r40 else (r40, r20, "40 ft", "20 ft")
        if hi >= 1.5 * lo and hi - lo >= 3:
            times = f"{hi / lo:.1f}× as often as {ln}" if lo > 0 else f"far more often than {ln}"
            recs.append(dict(priority="MEDIUM", scope="Container size",
                title=f"{hn} containers are reseated {times} ({hi:.1f}% vs {lo:.1f}%)",
                evidence=[f"20 ft: {int(by_len.loc[6096.0, 'reseats'])}/{int(by_len.loc[6096.0, 'places'])} places, "
                          f"40 ft: {int(by_len.loc[12192.0, 'reseats'])}/{int(by_len.loc[12192.0, 'places'])}"],
                action=f"Check the landing target offsets and twistlock positions used for {hn} containers."))

    # 6. hours of the day with a reseat spike
    if len(places) >= 200:
        overall = _rate(rs.sum(), len(places))
        h = places.assign(r=rs).groupby("hour").agg(places=("job_id", "size"), reseats=("r", "sum"))
        h["rate"] = h["reseats"] / h["places"] * 100
        hot = h[(h["places"] >= 15) & (h["rate"] >= 1.5 * overall) & (h["rate"] >= overall + 4)]
        if len(hot):
            spans, cur = [], [hot.index[0]]
            for x in hot.index[1:]:
                if x == cur[-1] + 1:
                    cur.append(x)
                else:
                    spans.append(cur)
                    cur = [x]
            spans.append(cur)
            text = ", ".join(f"{s[0]:02d}:00–{s[-1] + 1:02d}:00" for s in spans)
            recs.append(dict(priority="LOW", scope="Time of day",
                title=f"Reseats peak at {text} ({_rate(hot['reseats'].sum(), hot['places'].sum()):.1f}% vs {overall:.1f}% overall)",
                evidence=[f"{int(r.reseats)}/{int(r.places)} places at {hr:02d}:00" for hr, r in hot.iterrows()][:6],
                action="Compare lighting, weather and shift handover in those hours with the rest of the day."))

    # 7. missing data
    gaps = missing_days(ops, cranes, start, end)
    for c, days in gaps.items():
        recs.append(dict(priority="LOW", scope=crane_label(c),
            title=f"No jobs recorded for {SHORT[c]} on {len(days)} day(s) when other cranes were working",
            evidence=[", ".join(f"{d:%d %b}" for d in days[:10]) + (" …" if len(days) > 10 else "")],
            action="Likely missing logs — collect this crane's logs again for those dates."))

    if not any(r["priority"] in ("HIGH", "MEDIUM") for r in recs):
        recs.append(dict(priority="GOOD", scope="All cranes in view",
            title="No crane stands out — reseat and fault rates are within the normal range",
            evidence=[], action="No action needed this period."))
    order = {"HIGH": 0, "MEDIUM": 1, "LOW": 2, "GOOD": 3}
    return sorted(recs, key=lambda r: order[r["priority"]])



# ------------------------------------------------------------------- view ---
KPI_KEYS = ["jobs", "picks", "places", "reseats", "reseat_pct", "other_faults", "other_fault_pct"]
FAILED_LIMIT = 300


def _num(v):
    """JSON-safe number (None for NaN)."""
    if v is None or v is pd.NA or (isinstance(v, float) and np.isnan(v)) or (hasattr(v, "dtype") and pd.isna(v)):
        return None
    return int(v) if float(v).is_integer() else float(v)


def _day(ts) -> str:
    return f"{ts:%Y-%m-%d}"


def _rows(t: pd.DataFrame, cols: list) -> list:
    return [{c: (_day(r[c]) if isinstance(r[c], pd.Timestamp) else
                 (bool(r[c]) if isinstance(r[c], (bool, np.bool_)) else
                  (r[c] if isinstance(r[c], str) else _num(r[c]))))
             for c in cols} for _, r in t.iterrows()]


def view(ops: dict, sel: str, preset: str, dfrom=None, dto=None, gran: str = "weekly") -> dict:
    """Everything one overview view shows, as plain JSON-ready data. The dashboard
    renders this, and the snapshot's JavaScript reproduces it (test_snapshot_parity.py)."""
    cranes = CRANES if sel == "all" else [sel]
    custom = bool(dfrom or dto)
    all_hist = preset == "all" and not custom
    s, e, label, ps, pe = resolve_period(ops, preset, dfrom, dto)
    cur = totals(ops, cranes, s, e)
    prev = totals(ops, cranes, ps, pe) if ps is not None else None
    if prev is not None and not prev.get("jobs"):
        prev = None
    note = f"Showing {label}" + (f", compared with {range_label(ps, pe)}" if prev else "") + "."
    if all_hist and gran != "daily" and sel == "all":
        note += (" The weekly/monthly table and trend also include the legacy report's earlier totals "
                 "(fleet only, without the fault breakdown).")

    pc = per_crane(ops, s, e)
    judged = pc.loc[pc["places"] >= MIN_PLACES, "reseat_pct"]
    worst = judged.max() if len(judged) else None
    crane_rows = []
    for _, r in pc.iterrows():
        if len(cranes) == 1 and r["crane"] not in cranes:
            continue
        causes = [(label_, r[c]) for c, label_ in CAUSES]
        top = max(causes, key=lambda x: x[1]) if any(v for _l, v in causes) else None
        crane_rows.append({"crane": r["crane"], **{k: _num(r[k]) for k in
                           ["jobs", "places", "reseats", "reseat_pct", "other_faults", "other_fault_pct"]},
                           "top_cause": top[0] if top else None, "top_n": _num(top[1]) if top else None,
                           "flag": bool(len(cranes) > 1 and worst is not None and r["places"] >= MIN_PLACES
                                        and r["reseat_pct"] == worst)})
    fleet = add_rates(pd.DataFrame([pc.loc[pc["crane"].isin(cranes), COUNTS].sum()])).iloc[0]
    jobs = jobs_in(ops, cranes, s, e)
    # software version: what each crane runs now, and its version stretches in this period
    allv = ops["jobs"][ops["jobs"]["version"].notna()]
    running = allv.groupby("crane")["version"].last().to_dict()
    # when each crane's current version took over (start of its last stretch)
    run_from = {}
    for c, g in allv.groupby("crane"):
        r = (g["version"] != g["version"].shift()).cumsum()
        run_from[c] = g.loc[r == r.max(), "start_ts"].min()
    for row in crane_rows:
        c = row["crane"]
        row["running"] = running.get(c)
        row["stretches"] = crane_stretches(jobs[jobs["crane"] == c], pc.loc[pc["crane"] == c].iloc[0],
                                           running.get(c), run_from.get(c))
    vj = ops["jobs"]
    vj = vj[vj["version"].notna() & (vj["date"] >= s) & (vj["date"] <= e)]
    scope = vj[vj["crane"].isin(cranes)]
    versions = {"all": sorted(allv["version"].unique(), key=version_key),   # fixed colour order
                "scorecard": version_scorecard(scope), **version_decision(vj, cranes, running)}

    scols = ["period", "source", "partial", "jobs", "picks", "places", "reseats", "reseat_pct",
             "other_faults", "other_fault_pct"] + [c for c, _ in CAUSES]
    summ = summary(ops, cranes, s, e, gran, all_hist)
    trend_cols = ["period", "source", "reseat_pct", "other_fault_pct"] + [c for c, _ in CAUSES]
    trend = {"fleet": _rows(summ.sort_values("period").reindex(columns=trend_cols), trend_cols)}
    if len(cranes) > 1:
        trend["per_crane"] = {c: _rows(summary(ops, [c], s, e, gran, all_hist).sort_values("period")
                                       .reindex(columns=trend_cols), trend_cols) for c in cranes}

    h = hourly(jobs)
    by_hour = h.groupby("hour")[["places", "reseats"]].sum().reindex(range(24), fill_value=0)
    dd = ops["daily"]
    dd = dd[dd["crane"].isin(cranes) & (dd["date"] >= s) & (dd["date"] <= e) & dd["p_n"].notna()]
    place = {"weekly": [], "daily": {}}
    if len(dd) and dd["p_n"].sum() > 0:
        # weeks start on Monday in this chart
        wk = (dd.assign(week=dd["date"] - pd.to_timedelta(dd["date"].dt.weekday, unit="D"))
              .groupby("week")[PLACE_COLS].sum().reset_index())
        wk["partial"] = [w < s or w + pd.Timedelta(days=6) > e for w in wk["week"]]
        place["weekly"] = _rows(wk, ["week", "partial"] + PLACE_COLS)
        for c in cranes:
            g = dd[dd["crane"] == c].groupby("date")[PLACE_COLS].sum().reset_index()
            if len(g):
                place["daily"][c] = _rows(g, ["date"] + PLACE_COLS)

    f = jobs[jobs["report_outcome"] != "ok"].sort_values(["start_ts", "job_id"], ascending=[False, True])
    failed = []
    for _, r in f.head(FAILED_LIMIT).iterrows():
        failed.append({"ts": f"{r['start_ts']:%Y-%m-%d %H:%M:%S}", "crane": r["crane"], "job_id": r["job_id"],
                       "mode": r["mode"], "length": _num(r["container_length"]),
                       "r_coarse": r["result_coarse"] if isinstance(r["result_coarse"], str) else None,
                       "r_fine": r["result_fine"] if isinstance(r["result_fine"], str) else None,
                       "outcome": r["report_outcome"],
                       "rail_car": r["rail_car"] if isinstance(r["rail_car"], str) else None,
                       "recording": r["recording"] if isinstance(r["recording"], str) else None})

    return {
        "sel": sel, "gran": gran, "all_hist": all_hist, "label": label, "note": note,
        "start": _day(s), "end": _day(e),
        "prev_start": _day(ps) if prev else None, "prev_end": _day(pe) if prev else None,
        "kpis": {"cur": {k: _num(cur.get(k)) for k in KPI_KEYS},
                 "prev": {k: _num(prev.get(k)) for k in KPI_KEYS} if prev else None},
        "recs": recommendations(ops, cranes, s, e, ps, pe),
        "cranes": crane_rows,
        "fleet": {k: _num(fleet[k]) for k in ["jobs", "places", "reseats", "reseat_pct",
                                               "other_faults", "other_fault_pct"]},
        "summary": _rows(summ.reindex(columns=scols), scols),
        # the daily table shown under a weekly/monthly one (the same table when gran is daily)
        "summary_daily": [] if gran == "daily" else
                         _rows(summary(ops, cranes, s, e, "daily").reindex(columns=scols), scols),
        "summary_total": {k: _num(cur[k]) for k in COUNTS + ["reseat_pct", "other_faults", "other_fault_pct"]},
        "stale": stale_cameras(ops, cranes, s, e),
        "versions": versions,
        "trend": trend,
        "hourly": {"by_hour": [{"hour": int(hr), "places": _num(v.places), "reseats": _num(v.reseats)}
                               for hr, v in by_hour.iterrows()]},
        "place": place,
        "failed": {"total": int(len(f)), "rows": failed},
    }


STALE_COLS = ["crane", "start", "end", "minutes", "cameras", "version", "ended", "auto_restarts"]


def stale_cameras(ops: dict, cranes: list, s, e) -> list:
    """Stale-camera periods (camera stopped sending or froze, 2 min or more) that started in
    the period, newest first, with how each ended (automatic restart, manual, by itself)."""
    r = ops.get("stale")
    if r is None or not len(r):
        return []
    r = r[r["crane"].isin(cranes) & (r["start"].dt.normalize() >= s) & (r["start"].dt.normalize() <= e)]
    r = r.sort_values("start", ascending=False)
    return [{c: (_ts(x[c]) if c in ("start", "end") else x[c] if isinstance(x[c], str) else _num(x[c]))
             for c in STALE_COLS} for _, x in r.iterrows()]


def data_range(ops: dict):
    d = ops["daily"]
    return (d["date"].min(), d["date"].max()) if len(d) else (None, None)
