"""Import the legacy report workbook (.xlsx export) as dashboard history.

The crane logs only reach back a few weeks; this report holds a few months of jobs
plus weekly/monthly totals going back much further. The dashboard uses it for
any date before each crane's logs begin.

Usage:
    python history_import.py path/to/legacy_report.xlsx

Re-run with a newer export to replace the stored history.
"""

from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

import pandas as pd

BASE = Path(__file__).resolve().parent
HIST_DIR = BASE / "data" / "report_history"

DAILY_COLS = ["jobs", "picks", "places", "ok", "reseats", "fail_hoisting", "fail_move_limit", "fail_detection_error",
              "fail_uncertain_targets", "fail_ccs_timeout", "fail_other"]
PERIOD_COLS = {"Period": "period", "Jobs": "jobs", "Picks": "picks", "Places": "places",
               "Reseats": "reseats", "C1": "reseats_C1", "C2": "reseats_C2",
               "C3": "reseats_C3", "C4": "reseats_C4",
               "C5": "reseats_C5", "Other faults": "other_faults"}


def _jobs(xl: pd.ExcelFile) -> pd.DataFrame:
    raw = xl.parse("Jobs")
    raw = raw[raw["id"].notna() & raw["crane"].notna() & raw["started"].notna()]
    return pd.DataFrame({
        "job_id": raw["id"].astype(str),
        "crane": raw["crane"].astype(str),
        "start_ts": pd.to_datetime(raw["started"]),
        "mode": raw["type"].astype(str),
        "container_length": pd.to_numeric(raw["length_mm"], errors="coerce"),
        "result_coarse": raw["coarse_stage"],
        "result_fine": raw["fine_stage"],
        "report_outcome": raw["result"],
        "rail_car": raw["wagon"].where(raw["wagon"].notna(), None),
    }).reset_index(drop=True)


def _daily(xl: pd.ExcelFile) -> pd.DataFrame:
    d = xl.parse("Daily")
    d = d[d["date"].notna() & d["crane"].notna()].copy()
    d["date"] = pd.to_datetime(d["date"]).dt.normalize()
    for c in DAILY_COLS:
        d[c] = pd.to_numeric(d.get(c, 0), errors="coerce").fillna(0).astype(int)
    return d[["date", "crane"] + DAILY_COLS].reset_index(drop=True)


def _periods(xl: pd.ExcelFile, sheet: str) -> pd.DataFrame:
    p = xl.parse(sheet).rename(columns=PERIOD_COLS)
    p = p[p["period"].notna()]
    p["period"] = pd.to_datetime(p["period"]).dt.normalize()
    for c in PERIOD_COLS.values():
        if c != "period":
            p[c] = pd.to_numeric(p.get(c, 0), errors="coerce").fillna(0).astype(int)
    return p[list(PERIOD_COLS.values())].sort_values("period").reset_index(drop=True)


def import_report(path: Path) -> dict:
    xl = pd.ExcelFile(path)
    tables = {"jobs": _jobs(xl), "daily": _daily(xl),
              "weekly": _periods(xl, "Weekly"), "monthly": _periods(xl, "Monthly")}
    HIST_DIR.mkdir(parents=True, exist_ok=True)
    for name, df in tables.items():
        df.to_parquet(HIST_DIR / f"{name}.parquet", index=False)
    meta = {
        "source": Path(path).name,
        "imported_at": dt.datetime.now().isoformat(timespec="seconds"),
        "jobs": len(tables["jobs"]),
        "jobs_from": str(tables["jobs"]["start_ts"].min()),
        "jobs_to": str(tables["jobs"]["start_ts"].max()),
        "daily_from": str(tables["daily"]["date"].min().date()),
        "monthly_from": str(tables["monthly"]["period"].min().date()),
    }
    (HIST_DIR / "meta.json").write_text(json.dumps(meta, indent=2))
    return meta


def load_history() -> dict:
    """Stored history tables (empty frames when nothing was imported)."""
    out = {}
    for name in ("jobs", "daily", "weekly", "monthly"):
        f = HIST_DIR / f"{name}.parquet"
        out[name] = pd.read_parquet(f) if f.exists() else pd.DataFrame()
    meta = HIST_DIR / "meta.json"
    out["meta"] = json.loads(meta.read_text()) if meta.exists() else {}
    return out


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    print(json.dumps(import_report(Path(sys.argv[1])), indent=2))
