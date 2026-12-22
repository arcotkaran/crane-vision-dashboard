"""Parse crane vision-guidance logs (guidance-log + detector-log) into per-job records.

Supports multiple cranes. Expected layout (folders are created automatically):

    <project root>/
        cranes/
            GC01/guidance-log_archive/*.log , detector-log_archive/*.log
            GC02/...  up to  GC05/...

Drop new log files into the matching crane folder; the crane id is also read
from each job's own "Job archived" line, so mislabelled folders
still attribute jobs correctly.

Usage:
    python parser.py            # parse once (skipped if nothing changed)
    python parser.py --force    # parse even if nothing changed
    python parser.py --watch    # keep running, re-parse when files change
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import time
import zipfile
from pathlib import Path
from statistics import fmean

import duckdb
import numpy as np
import pandas as pd

BASE = Path(__file__).resolve().parent
ROOT = BASE.parent
DATA_DIR = BASE / "data"
STATE_FILE = DATA_DIR / "parse_state.json"
DB_FILE = DATA_DIR / "crane_vision.duckdb"

CRANES = ["GC01", "GC02", "GC03", "GC04", "GC05"]
CRANE_ROOT = ROOT / "cranes"

TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3}) - (\w+) - (.*)$")
RE_PROTOCOL_ERR = re.compile(r"OPC UA protocol error")
RE_RECONNECT_OK = re.compile(r"OPC UA reconnected")
RE_OPC_READ_ERR = re.compile(r"OPC UA value unavailable")
RE_TRYING_RECONN = re.compile(r"OPC UA reconnecting")

# Greedy job id + underscore-free crane: job sequence numbers can be 3 digits
# (AUTO_21043_415_200_GC02), which a lazy job id misreads as type 415 and
# crane "200_GC02".
RE_CLOSE = re.compile(
    r"Job archived: rec_(\d+)_(.+)_(\d{3})_([^_/.]+)\.tar\.gz"
)
RE_RAILCAR = re.compile(r"Job (\S+) assigned to rail car (\S+)")
RE_VERSION = re.compile(r"Controller version (\S+)")
RE_MODEL = re.compile(r"Loaded model for (pick|place) job")
RE_GANTRY = re.compile(r"Gantry corrections so far: (\d+)")
RE_MICRO = re.compile(r"Micro corrections so far: (\d+)")
RE_RETRACT = re.compile(
    r"Residual at retract: x=(-?\d+) y=(-?\d+) skew=(-?\d+)"
)
RE_PRED = re.compile(r"Predicted offset: dx=(-?[\d.]+) dy=(-?[\d.]+) dskew=(-?[\d.]+)")
RE_VALID_CAMS = re.compile(r"Camera votes: \[([^\]]*)\]")
RE_RETRIES = re.compile(r"Target search retry (\d)/4")
RE_DET_INFO = re.compile(r"Detector result: (\{.*\})")
RE_INIT = re.compile(r"Cycle start pose: height=(\d+)(?: length=(\d+))?")
RE_POS_HEIGHT = re.compile(r"Spreader pose: height=(-?\d+)")
RE_RESEAT = re.compile(r"Reseat requested for jobs: \[(.*)\]")
RE_QUOTED = re.compile(r"'([^']+)'")
RE_ALARM_ID = re.compile(r"Alarm (\d+) raised")

# Logs are written in UTC; everything stored and shown is the site's wall-clock time.
LOCAL_TZ = os.environ.get("SITE_TZ", "Europe/Amsterdam")

# Job outcome in the legacy report's terms, so both sources count the same way.
GANTRY_HEIGHT_MIN = 8000    # mm: coarse alignment happens above this, fine alignment below
ALARM_EVENTS = {501: "A_DETECT", 502: "A_UNCERTAIN", 503: "A_HOIST"}
AI_EVENTS = {"ITER": "fail_move_limit", "A_DETECT": "fail_detection_error",
             "A_UNCERTAIN": "fail_uncertain_targets"}
NOT_A_FAILURE_ERRORS = ("OPC UA",)


# ------------------------------------------------------------- discovery ----
def ensure_crane_folders() -> None:
    for crane in CRANES:
        for sub in ("guidance-log_archive", "detector-log_archive", "recordings"):
            (CRANE_ROOT / crane / sub).mkdir(parents=True, exist_ok=True)


def log_sources() -> list[tuple[str, str, Path]]:
    """Return (crane, kind, path) for every log file found."""
    sources = []

    def collect(folder: Path, crane: str):
        for kind, sub, active in (
            ("guidance", "guidance-log_archive", "guidance-log.log"),
            ("det", "detector-log_archive", "detector-log.log"),
        ):
            d = folder / sub
            if d.is_dir():
                for p in sorted(d.glob("*.log")):
                    sources.append((crane, kind, p))
            # Also read the current, not-yet-rotated log at the crane root so
            # the dashboard stays live instead of lagging a full rotation. It
            # sorts after "<name>-<epoch>.log", so it is parsed last (newest).
            live = folder / active
            if live.is_file():
                sources.append((crane, kind, live))

    for crane in CRANES:
        collect(CRANE_ROOT / crane, crane)
    return sources


def snapshot(sources) -> dict:
    return {
        str(p): [os.path.getsize(p), os.path.getmtime(p)] for _c, _k, p in sources
    }


# --------------------------------------------------------------- guidance log ---
def _new_job(start_ts):
    return {
        "start_ts": start_ts,
        "version": None,
        "mode": None,
        "n_inferences": 0,
        "gantry_moves": 0,
        "micro_moves": 0,
        "retract_x": None,
        "retract_y": None,
        "retract_skew": None,
        "seq_completed": False,
        "ccs_abort": False,
        "remote_desk": False,
        "iterations_exceeded": False,
        "retries_max": 0,
        "twistlock_warns": 0,
        "discard_warns": 0,
        "invalid_cam_events": 0,
        "invalid_cam0": 0,
        "invalid_cam1": 0,
        "invalid_cam2": 0,
        "invalid_cam3": 0,
        "fallback_corner": 0,
        "target_miss_events": 0,
        "alarms_raised": 0,
        "first_dx": None,
        "first_dy": None,
        "first_dskew": None,
        "det_confidences": [],
        "infer_height": None,   # height of the inference currently running
        "pos_height": None,     # last reported spreader height (fallback)
        "max_height": 0,
        "container_length": None,
        "retry_no": 0,          # latest "Target search retry N/4"
        "events": [],           # (kind, height) in log order, for report_outcome()
    }


def _event(job, kind):
    h = job["infer_height"] if job["infer_height"] is not None else job["pos_height"]
    job["events"].append((kind, h))


def report_outcome(completed: bool, reseat: bool, events: list, max_height: int) -> tuple:
    """(result_coarse, result_fine, outcome) the way the legacy report classifies a job.

    Completed jobs are ok, or fail_reseat when a later warning asks for a reseat.
    Otherwise only the stage the job ended in counts, and the last AI failure
    signal there decides (iteration limit, detection-error alarm, uncertain-
    targets alarm); without one, a crane/AI stop is fail_hoisting.
    """
    if completed:
        return "ok", ("fail_reseat" if reseat else "ok"), ("fail_reseat" if reseat else "ok")
    ev = list(events)
    heights = [h for _k, h in ev if h is not None]
    if heights:
        low_end = heights[-1] < GANTRY_HEIGHT_MIN
        ev = [(k, h) for k, h in ev if h is None or (h < GANTRY_HEIGHT_MIN) == low_end]
    ai = [(k, h) for k, h in ev if k in AI_EVENTS]
    hit = None
    if ai:
        hit = (AI_EVENTS[ai[-1][0]], ai[-1][1])
    else:
        for kind, cat in (("CCS_TIMEOUT", "fail_ccs_timeout"), ("A_HOIST", "fail_hoisting"),
                          ("ABORTED", "fail_other"), ("HOIST", "fail_hoisting")):
            found = next(((k, h) for k, h in ev if k == kind), None)
            if found:
                hit = (cat, found[1])
                break
    if hit is None:
        hit = ("fail_other", ev[-1][1] if ev else None)
    cat, h = hit
    # a failure counts as fine-stage only once the job has been through gantry height
    if h is None or h >= GANTRY_HEIGHT_MIN or max_height < GANTRY_HEIGHT_MIN:
        return cat, None, cat
    return "ok", cat, cat


def parse_guidance_logs(files: list[Path], default_crane: str) -> list[dict]:
    jobs = []
    job = None
    last_closed = None
    reseat_ids: set[str] = set()

    for path in files:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                m = TS_RE.match(line)
                if not m:
                    continue
                ts_str, level, msg = m.groups()

                # Raised for earlier jobs, often hours later and outside any job.
                mm = RE_RESEAT.search(msg)
                if mm:
                    reseat_ids.update(RE_QUOTED.findall(mm.group(1)))
                    continue

                if msg.startswith("Job trigger received"):
                    if job is not None:
                        job["close_reason"] = "unclosed"
                        jobs.append(job)
                    job = _new_job(ts_str)
                    continue

                mm = RE_RAILCAR.match(msg)
                if mm:
                    if last_closed is not None and last_closed["job_id"] == mm.group(1):
                        last_closed["rail_car"] = mm.group(2)
                    continue

                if job is None:
                    continue

                mm = RE_CLOSE.match(msg)
                if mm:
                    job["end_ts"] = ts_str
                    job["job_epoch_ms"] = int(mm.group(1))
                    job["job_id"] = mm.group(2)
                    job["type_code"] = mm.group(3)
                    job["crane"] = mm.group(4) or default_crane
                    job["close_reason"] = (
                        "ccs_abort" if job["ccs_abort"]
                        else ("remote_desk" if job["remote_desk"] else "normal")
                    )
                    jobs.append(job)
                    last_closed = job
                    job = None
                    continue

                if msg.startswith("Spreader pose"):
                    mo = RE_POS_HEIGHT.search(msg)
                    if mo:
                        job["pos_height"] = int(mo.group(1))
                elif msg.startswith("Inference cycle started"):
                    job["n_inferences"] += 1
                elif msg.startswith("Cycle start pose"):
                    mo = RE_INIT.search(msg)
                    if mo:
                        job["infer_height"] = int(mo.group(1))
                        job["max_height"] = max(job["max_height"], job["infer_height"])
                        if mo.group(2):
                            job["container_length"] = int(mo.group(2))
                elif msg.startswith(("Job cancelled by guidance", "Collision risk")):
                    _event(job, "HOIST")
                elif msg.startswith("CCS wait timeout"):
                    _event(job, "CCS_TIMEOUT")
                elif msg.startswith("Job trigger released"):
                    _event(job, "MARK")
                elif msg.startswith("Controller version"):
                    job["version"] = RE_VERSION.match(msg).group(1)
                elif msg.startswith("Loaded model"):
                    mo = RE_MODEL.match(msg)
                    if mo:
                        job["mode"] = mo.group(1)
                elif msg.startswith("Gantry corrections"):
                    job["gantry_moves"] = max(
                        job["gantry_moves"], int(RE_GANTRY.search(msg).group(1))
                    )
                elif msg.startswith("Micro corrections"):
                    job["micro_moves"] = max(
                        job["micro_moves"], int(RE_MICRO.search(msg).group(1))
                    )
                elif msg.startswith("Residual at retract"):
                    mo = RE_RETRACT.match(msg)
                    if mo:
                        job["retract_x"] = int(mo.group(1))
                        job["retract_y"] = int(mo.group(2))
                        job["retract_skew"] = int(mo.group(3))
                elif msg.startswith("Guidance sequence completed"):
                    job["seq_completed"] = True
                    _event(job, "MARK")
                elif level == "ERROR" and msg.startswith("CCS status: closing job"):
                    job["ccs_abort"] = True
                    _event(job, "HOIST")
                elif msg.startswith("Job state: ABORTED"):
                    _event(job, "ABORTED")
                elif msg.startswith("Job state: REMOTE_DESK"):
                    job["remote_desk"] = True
                    _event(job, "MARK")
                elif msg.startswith("Correction limit reached"):
                    job["iterations_exceeded"] = True
                    _event(job, "ITER")
                elif msg.startswith("Target search retry"):
                    job["retry_no"] = int(RE_RETRIES.search(msg).group(1))
                    job["retries_max"] = max(job["retries_max"], job["retry_no"])
                elif msg.startswith("Twistlock mismatch"):
                    job["twistlock_warns"] += 1
                elif msg.startswith("Discarded "):
                    job["discard_warns"] += 1
                elif msg.startswith("Camera votes:"):
                    mo = RE_VALID_CAMS.match(msg)
                    if mo and "False" in mo.group(1):
                        job["invalid_cam_events"] += 1
                        flags = [s.strip() == "True"
                                 for s in mo.group(1).split(",")]
                        for i, ok in enumerate(flags[:4]):
                            if not ok:
                                job[f"invalid_cam{i}"] += 1
                elif msg.startswith("Using fallback corner detection"):
                    job["fallback_corner"] += 1
                elif msg.startswith("Insufficient targets"):
                    job["target_miss_events"] += 1
                    if job["retry_no"] >= 4:   # all retries used, still not enough targets
                        _event(job, "MARK")
                elif msg.startswith("Alarm ") and msg.endswith("raised"):
                    job["alarms_raised"] += 1
                    mo = RE_ALARM_ID.search(msg)
                    _event(job, ALARM_EVENTS.get(int(mo.group(1)), "MARK") if mo else "MARK")
                elif msg.startswith("Predicted offset") and job["first_dx"] is None:
                    mo = RE_PRED.match(msg)
                    if mo:
                        job["first_dx"] = float(mo.group(1))
                        job["first_dy"] = float(mo.group(2))
                        job["first_dskew"] = float(mo.group(3))
                elif msg.startswith("Detector result"):
                    mo = RE_DET_INFO.match(msg)
                    if mo:
                        try:
                            det = json.loads(mo.group(1))
                            confs = [
                                d["confidence"]
                                for lst in det.values()
                                for d in lst
                                if "confidence" in d
                            ]
                            if confs:
                                job["det_confidences"].append(fmean(confs))
                        except (json.JSONDecodeError, TypeError):
                            pass
                elif level == "ERROR" and not msg.startswith(NOT_A_FAILURE_ERRORS):
                    _event(job, "MARK")

    if job is not None:
        job["close_reason"] = "unclosed"
        jobs.append(job)
    for j in jobs:
        j["reseat"] = j.get("job_id") in reseat_ids
    return jobs


def jobs_to_frame(jobs: list[dict]) -> pd.DataFrame:
    df = pd.DataFrame(jobs)
    if df.empty:
        return df
    df = df[df["close_reason"] != "unclosed"].copy()
    df["start_ts"] = pd.to_datetime(df["start_ts"], format="%Y-%m-%d %H:%M:%S,%f")
    df["end_ts"] = pd.to_datetime(df["end_ts"], format="%Y-%m-%d %H:%M:%S,%f")
    df["duration_s"] = (df["end_ts"] - df["start_ts"]).dt.total_seconds()
    df["date"] = df["start_ts"].dt.date
    df["det_conf_mean"] = df["det_confidences"].apply(
        lambda v: fmean(v) if isinstance(v, list) and v else None
    )
    df = df.drop(columns=["det_confidences"])
    for c in ("retract_x", "retract_y", "retract_skew"):
        df[f"abs_{c}"] = df[c].abs()
    df["first_err_mag"] = (df["first_dx"].pow(2) + df["first_dy"].pow(2)).pow(0.5)
    df["total_moves"] = df["gantry_moves"] + df["micro_moves"]

    # Derived analysis columns (kept in the DB so the app stays simple).
    # a remote-desk request only counts as an operator abort when the sequence
    # never completed
    df["success"] = df["seq_completed"]
    df["outcome"] = np.select(
        [df["seq_completed"],
         ~df["seq_completed"] & df["ccs_abort"],
         ~df["seq_completed"] & df["remote_desk"]],
        ["completed", "abort_ccs", "abort_desk"],
        default="abort_other",
    )
    df["landing_err"] = np.hypot(df["retract_x"], df["retract_y"])
    df["result_coarse"], df["result_fine"], df["report_outcome"] = zip(*[
        report_outcome(r.seq_completed, r.reseat, r.events, r.max_height)
        for r in df[["seq_completed", "reseat", "events", "max_height"]].itertuples(index=False)])
    df = df.drop(columns=["infer_height", "pos_height", "retry_no", "events", "max_height"])
    df["recording"] = (
        "rec_" + df["job_epoch_ms"].astype("Int64").astype(str) + "_" + df["job_id"]
        + "_" + df["type_code"].astype(str) + "_" + df["crane"] + ".tar.gz"
    )
    df = flag_problems(df)
    df = df.drop_duplicates(subset=["crane", "job_id", "job_epoch_ms"], keep="last")
    return df.sort_values("start_ts").reset_index(drop=True)


# Problem rules: (condition, severity weight, reason label). Thresholds are
# illustrative; tune them to the distributions of your own site.
def flag_problems(df: pd.DataFrame) -> pd.DataFrame:
    rules = [
        (~df["seq_completed"] & df["remote_desk"] & ~df["ccs_abort"], 3,
         "aborted — operator took over (remote desk)"),
        (~df["seq_completed"] & df["ccs_abort"], 2,
         "aborted — crane closed the job early"),
        (~df["seq_completed"] & ~df["ccs_abort"] & ~df["remote_desk"], 2,
         "aborted — not by crane or operator"),
        (df["iterations_exceeded"].fillna(False), 2,
         "correction iteration limit exceeded"),
        (df["retries_max"].fillna(0) >= 3, 2, "target detection needed 3+ retries"),
        (df["landing_err"] > 120, 2, "landing error > 120 mm"),
        (df["abs_retract_skew"] > 300, 1, "high residual skew (> 300)"),
        (df["invalid_cam_events"].fillna(0) > 0, 1, "a camera was voted invalid"),
        (df["twistlock_warns"].fillna(0) > 0, 1, "twistlock/corner mismatch warning"),
        (df["alarms_raised"].fillna(0) > 0, 1, "alarm raised during job"),
        (df["duration_s"] > 240, 1, "unusually long job (> 4 min)"),
    ]
    severity = pd.Series(0, index=df.index)
    reasons = pd.Series("", index=df.index, dtype=object)
    for cond, weight, label in rules:
        cond = cond.fillna(False)
        severity = severity + cond.astype(int) * weight
        reasons = reasons.where(~cond, reasons + label + "; ")
    df["severity"] = severity
    df["problem_reasons"] = reasons.str.rstrip("; ")
    df["is_problem"] = severity > 0
    return df


# --------------------------------------------------------- stability parse ---
def parse_stability_events(files: list[Path], crane: str) -> pd.DataFrame:
    """Extract OPC UA reconnections, protocol errors, and job gaps from guidance logs."""
    events = []
    last_job_end = None

    for path in files:
        file_first_ts = None
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                m = TS_RE.match(line)
                if not m:
                    continue
                ts_str, level, msg = m.groups()
                if file_first_ts is None:
                    file_first_ts = ts_str

                if RE_OPC_READ_ERR.search(msg):
                    events.append({"ts": ts_str, "crane": crane,
                                   "event": "opcua_read_error",
                                   "severity": "warning",
                                   "detail": "OPC UA value unavailable"})
                elif RE_TRYING_RECONN.search(msg):
                    events.append({"ts": ts_str, "crane": crane,
                                   "event": "opcua_reconnect_attempt",
                                   "severity": "warning",
                                   "detail": "Attempting OPC UA reconnection"})
                elif RE_RECONNECT_OK.search(msg):
                    events.append({"ts": ts_str, "crane": crane,
                                   "event": "opcua_reconnected",
                                   "severity": "info",
                                   "detail": "OPC UA reconnected successfully"})
                elif RE_PROTOCOL_ERR.search(msg):
                    events.append({"ts": ts_str, "crane": crane,
                                   "event": "protocol_error",
                                   "severity": "error",
                                   "detail": "OPC UA protocol error (token timeout or sequence mismatch)"})
                elif msg.startswith("Job trigger received"):
                    if last_job_end is not None:
                        try:
                            gap = (pd.Timestamp(ts_str.replace(",", "."))
                                   - pd.Timestamp(last_job_end.replace(",", ".")))
                            if gap.total_seconds() > 600:
                                events.append({
                                    "ts": ts_str, "crane": crane,
                                    "event": "job_gap",
                                    "severity": "warning",
                                    "detail": f"No jobs for {gap.total_seconds()/60:.0f} min"
                                })
                        except Exception:
                            pass
                elif msg.startswith("Job archived"):
                    last_job_end = ts_str

    df = pd.DataFrame(events)
    if not df.empty:
        df["ts"] = pd.to_datetime(df["ts"], format="%Y-%m-%d %H:%M:%S,%f")
    return df


def stability_hourly(events_df: pd.DataFrame) -> pd.DataFrame:
    """Aggregate stability events into hourly buckets for charting."""
    if events_df.empty:
        return pd.DataFrame(columns=["hour", "crane", "reconnections",
                                     "protocol_errors", "job_gaps", "total_events"])
    df = events_df.copy()
    df["hour"] = df["ts"].dt.floor("h")
    rows = []
    for (hour, crane), g in df.groupby(["hour", "crane"]):
        rows.append({
            "hour": hour,
            "crane": crane,
            "reconnections": (g["event"] == "opcua_reconnected").sum(),
            "protocol_errors": (g["event"] == "protocol_error").sum(),
            "job_gaps": (g["event"] == "job_gap").sum(),
            "total_events": len(g),
        })
    return pd.DataFrame(rows)


# ----------------------------------------------------------- detector log ---
DET_PATTERNS = {
    "stream_open_fail": "stream open failed",
    "frame_age_warn": "stale frame",
    "detection_req": "Detection request received",
}


def parse_det_logs(files: list[Path], crane: str) -> pd.DataFrame:
    rows = {}
    for path in files:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                m = TS_RE.match(line)
                if not m:
                    continue
                ts_str, _level, msg = m.groups()
                hour = ts_str[:13]
                bucket = rows.setdefault(hour, {k: 0 for k in DET_PATTERNS})
                for key, pat in DET_PATTERNS.items():
                    if pat in msg:
                        bucket[key] += 1
                        break
    df = pd.DataFrame([{"hour": h, **c} for h, c in sorted(rows.items())])
    if not df.empty:
        df["hour"] = pd.to_datetime(df["hour"], format="%Y-%m-%d %H")
        df["crane"] = crane
    return df


# --------------------------------------------------------------- incidents ---
# Restart / fault signatures in the camera-service (detector) logs:
#   "Detector service started"    -> full service boot (auto-restart if no stop)
#   "Stop command received"       -> external stop command (manual restart)
#   "Camera N feed lost"          -> camera stream dead
#   "Camera N stale frame"        -> stale frames
#   "Camera N stream open failed" -> stream open failure
RE_DET_CAM_DEAD = re.compile(r"Camera (\d+) feed lost")
RE_DET_STALE = re.compile(r"Camera (\d+) stale frame")
RE_DET_STREAM_FAIL = re.compile(r"Camera (\d+) stream open failed")
# automatic recoveries: the detector restarts itself when a camera's image stops changing
RE_DET_FROZEN_RESTART = re.compile(r"Supervisor: frozen feed on cam (\d+), detector restarted")
RE_DET_STALE_RESTART = re.compile(r"Supervisor: stale feed on cam (\d+), detector restarted")
RE_DET_PROC_DEAD = re.compile(r"Supervisor: detector exited")
INCIDENT_KINDS = ["service_boot", "stop_command", "camera_dead", "stale_frames", "stream_fail"]
RESTART_KINDS = {"frozen_restart": "frozen camera", "stale_restart": "camera stopped sending",
                 "process_dead": "detector process stopped"}
# a camera is stale when it stops sending, sends nothing usable, or its detections stop
RE_DET_NO_DETECTION = re.compile(r"Supervisor: nothing detected on cam (\d+)")
STALE_KINDS = ["camera_dead", "stale_frames", "stream_fail", "no_detection"]
STALE_GAP_MIN = 30        # stale signals closer together than this are one stale period
STALE_MIN_MINUTES = 3     # shorter blips are treated as dropped frames
STOP_WINDOW_MIN = 2       # a stop command up to this long after the last stale line ended it
RECOVER_MIN = 5           # stale lines stopping this soon after a restart = the restart fixed it

INCIDENT_GAP_MIN = 30  # a quiet gap this long closes the incident


def parse_det_events(files: list[Path], crane: str) -> pd.DataFrame:
    events = []
    for path in files:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                m = TS_RE.match(line)
                if not m:
                    continue
                ts_str, _level, msg = m.groups()
                if "Detector service started" in msg:
                    events.append((ts_str, "service_boot", None))
                elif "Stop command received" in msg:
                    events.append((ts_str, "stop_command", None))
                else:
                    mo = RE_DET_FROZEN_RESTART.search(msg)
                    if mo:
                        events.append((ts_str, "frozen_restart", int(mo.group(1))))
                        continue
                    mo = RE_DET_STALE_RESTART.search(msg)
                    if mo:
                        events.append((ts_str, "stale_restart", int(mo.group(1))))
                        continue
                    mo = RE_DET_PROC_DEAD.search(msg)
                    if mo:
                        events.append((ts_str, "process_dead", None))
                        continue
                    mo = RE_DET_NO_DETECTION.search(msg)
                    if mo:
                        events.append((ts_str, "no_detection", int(mo.group(1))))
                        continue
                    mo = RE_DET_CAM_DEAD.search(msg)
                    if mo:
                        events.append((ts_str, "camera_dead", int(mo.group(1))))
                        continue
                    mo = RE_DET_STALE.search(msg)
                    if mo:
                        events.append((ts_str, "stale_frames", int(mo.group(1))))
                        continue
                    mo = RE_DET_STREAM_FAIL.search(msg)
                    if mo:
                        events.append((ts_str, "stream_fail", int(mo.group(1))))
    if not events:
        return pd.DataFrame(columns=["ts", "crane", "event", "camera"])
    df = pd.DataFrame(events, columns=["ts", "event", "camera"])
    df["ts"] = pd.to_datetime(df["ts"], format="%Y-%m-%d %H:%M:%S,%f")
    df["crane"] = crane
    return df.sort_values("ts").drop_duplicates().reset_index(drop=True)


def build_incidents(det_events: pd.DataFrame, jobs: pd.DataFrame) -> pd.DataFrame:
    """Cluster det fault events into incidents; classify how each was resolved
    (auto-restart vs manual stop) and measure the operational damage."""
    if det_events.empty:
        return pd.DataFrame()
    det_events = det_events[det_events["event"].isin(INCIDENT_KINDS)]
    incidents = []
    for crane, ev in det_events.groupby("crane"):
        ev = ev.sort_values("ts").reset_index(drop=True)
        gap = ev["ts"].diff() > pd.Timedelta(minutes=INCIDENT_GAP_MIN)
        cluster_id = gap.cumsum()
        for _cid, g in ev.groupby(cluster_id):
            start, end = g["ts"].iloc[0], g["ts"].iloc[-1]
            boots = int((g["event"] == "service_boot").sum())
            stops = int((g["event"] == "stop_command").sum())
            cams = sorted(g.loc[g["event"].isin(
                ["camera_dead", "stale_frames", "stream_fail"]),
                "camera"].dropna().astype(int).unique().tolist())
            n_stale = int((g["event"] == "stale_frames").sum())
            n_dead = int((g["event"] == "camera_dead").sum())
            n_streamfail = int((g["event"] == "stream_fail").sum())
            if not (n_stale or n_dead or n_streamfail):
                continue  # boots/stops alone (e.g. clean redeploys) are not faults
            if stops:
                resolution = "manual restart"
            elif boots:
                resolution = "auto-restart"
            else:
                resolution = "self-cleared"
            # operational damage: jobs inside the incident window
            n_jobs = failed = 0
            completion = None
            if jobs is not None and len(jobs):
                jj = jobs[(jobs["crane"] == crane)
                          & (jobs["start_ts"] >= start)
                          & (jobs["start_ts"] <= end)]
                n_jobs = len(jj)
                if n_jobs:
                    failed = int((~jj["seq_completed"]).sum())
                    completion = round(jj["seq_completed"].mean() * 100, 1)
            incidents.append({
                "crane": crane, "start": start, "end": end,
                "duration_min": round((end - start).total_seconds() / 60, 1),
                "cameras": ",".join(map(str, cams)),
                "auto_restarts": boots, "manual_stops": stops,
                "stale_warns": n_stale, "camera_dead_events": n_dead,
                "stream_failures": n_streamfail,
                "resolution": resolution,
                "jobs_during": n_jobs, "jobs_failed": failed,
                "completion_during": completion,
            })
    return pd.DataFrame(incidents)


def build_stale_episodes(det_events: pd.DataFrame, jobs: pd.DataFrame) -> pd.DataFrame:
    """Periods when a camera went stale (stopped sending or froze) and how each ended,
    using only what the camera log says:
      fixed by automatic restart  - a restart line, then the stale lines stop within
                                    RECOVER_MIN, with no stop command meanwhile
      restart did not fix it      - a restart line, but the camera stayed stale
      service stop                - a stop command during the stale period
      cleared without a restart   - none of the above
    Only periods of STALE_MIN_MINUTES or more, or with a restart, count. The version is the one the crane's job log shows at the start;
    empty when there is no job log yet."""
    cols = ["crane", "start", "end", "minutes", "cameras", "version", "ended", "auto_restarts"]
    if det_events.empty:
        return pd.DataFrame(columns=cols)
    out = []
    for crane, ev in det_events.groupby("crane"):
        ev = ev.sort_values("ts")
        st = ev[ev["event"].isin(STALE_KINDS + list(RESTART_KINDS))]
        stops = ev.loc[ev["event"] == "stop_command", "ts"]
        jv = (jobs[(jobs["crane"] == crane) & jobs["version"].notna()].sort_values("start_ts")
              if jobs is not None and len(jobs) and "version" in jobs else pd.DataFrame())
        cid = (st["ts"].diff() > pd.Timedelta(minutes=STALE_GAP_MIN)).cumsum()
        for _c, g in st.groupby(cid):
            start, end = g["ts"].iloc[0], g["ts"].iloc[-1]
            minutes = (end - start).total_seconds() / 60
            restarts = g.loc[g["event"].isin(list(RESTART_KINDS)), "ts"]
            if minutes < STALE_MIN_MINUTES and restarts.empty:
                continue
            stopped = stops[(stops >= start) & (stops <= end + pd.Timedelta(minutes=STOP_WINDOW_MIN))]
            if len(stopped):
                ended = "service stop"
            elif len(restarts) and end - restarts.max() <= pd.Timedelta(minutes=RECOVER_MIN):
                ended = "fixed by automatic restart"
            elif len(restarts):
                ended = "restart did not fix it"
            else:
                ended = "cleared without a restart"
            before = jv[jv["start_ts"] <= start] if len(jv) else jv
            out.append({"crane": crane, "start": start, "end": end, "minutes": round(minutes, 1),
                        "cameras": ", ".join(map(str, sorted(g["camera"].dropna().astype(int).unique()))),
                        "version": before["version"].iloc[-1] if len(before) else None,
                        "ended": ended, "auto_restarts": int(len(restarts))})
    return pd.DataFrame(out, columns=cols)


# ------------------------------------------------------------------ driver ---
def to_local(s: pd.Series) -> pd.Series:
    """UTC log timestamps -> naive site wall-clock time (see LOCAL_TZ)."""
    return (pd.to_datetime(s).dt.tz_localize("UTC").dt.tz_convert(LOCAL_TZ)
            .dt.tz_localize(None))


def localize(jobs, det_health, stab_raw, incidents, restarts=None):
    if len(jobs):
        jobs = jobs.assign(start_ts=to_local(jobs["start_ts"]),
                           end_ts=to_local(jobs["end_ts"]))
        jobs["date"] = jobs["start_ts"].dt.date
    if len(det_health):
        det_health = det_health.assign(hour=to_local(det_health["hour"]))
    if len(stab_raw):
        stab_raw = stab_raw.assign(ts=to_local(stab_raw["ts"]))
    if len(incidents):
        incidents = incidents.assign(start=to_local(incidents["start"]),
                                     end=to_local(incidents["end"]))
    if restarts is not None and len(restarts):
        restarts = restarts.assign(start=to_local(restarts["start"]), end=to_local(restarts["end"]))
    return jobs, det_health, stab_raw, incidents, restarts


def write_db(jobs: pd.DataFrame, det_health: pd.DataFrame,
             stability_raw: pd.DataFrame = None,
             stability_hr: pd.DataFrame = None,
             incidents: pd.DataFrame = None, restarts: pd.DataFrame = None) -> None:
    """Replace the DuckDB tables atomically; retry if a reader holds the lock."""
    if stability_raw is None:
        stability_raw = pd.DataFrame()
    if stability_hr is None:
        stability_hr = pd.DataFrame()
    if incidents is None:
        incidents = pd.DataFrame()
    last_err = None
    for attempt in range(10):
        try:
            con = duckdb.connect(str(DB_FILE))
            try:
                con.register("jobs_df", jobs)
                con.register("det_df", det_health)
                con.execute("BEGIN")
                con.execute("CREATE OR REPLACE TABLE jobs AS SELECT * FROM jobs_df")
                con.execute("CREATE OR REPLACE TABLE det_health AS SELECT * FROM det_df")
                if not stability_raw.empty:
                    con.register("stab_df", stability_raw)
                    con.execute("CREATE OR REPLACE TABLE stability_events "
                                "AS SELECT * FROM stab_df")
                if not stability_hr.empty:
                    con.register("stab_hr_df", stability_hr)
                    con.execute("CREATE OR REPLACE TABLE stability_hourly "
                                "AS SELECT * FROM stab_hr_df")
                if not incidents.empty:
                    con.register("inc_df", incidents)
                    con.execute("CREATE OR REPLACE TABLE incidents "
                                "AS SELECT * FROM inc_df")
                if restarts is not None:
                    con.register("stale_df", restarts)
                    con.execute("CREATE OR REPLACE TABLE camera_stale AS SELECT * FROM stale_df")
                con.execute("COMMIT")
            finally:
                con.close()
            return
        except duckdb.Error as exc:
            last_err = exc
            time.sleep(0.5 * (attempt + 1))
    raise RuntimeError(f"could not write {DB_FILE}: {last_err}")


def run_once(force: bool = False) -> bool:
    """Parse all sources. Returns True if outputs were (re)written."""
    DATA_DIR.mkdir(exist_ok=True)
    ensure_crane_folders()
    sources = log_sources()
    snap = snapshot(sources)

    if not force and STATE_FILE.exists() and DB_FILE.exists():
        old = json.loads(STATE_FILE.read_text())
        if old == snap:
            return False

    all_jobs: list[pd.DataFrame] = []
    all_det: list[pd.DataFrame] = []
    all_stab: list[pd.DataFrame] = []
    all_detev: list[pd.DataFrame] = []
    for crane in CRANES:
        guidance = [p for c, k, p in sources if c == crane and k == "guidance"]
        det = [p for c, k, p in sources if c == crane and k == "det"]
        guidance.sort(key=lambda p: p.name)
        if guidance:
            frame = jobs_to_frame(parse_guidance_logs(guidance, crane))
            if not frame.empty:
                all_jobs.append(frame)
                print(f"  {crane}: {len(frame)} jobs from {len(guidance)} guidance files")
            stab = parse_stability_events(guidance, crane)
            if not stab.empty:
                all_stab.append(stab)
                print(f"  {crane}: {len(stab)} stability events")
        if det:
            det_sorted = sorted(det, key=lambda p: p.name)
            detf = parse_det_logs(det_sorted, crane)
            if not detf.empty:
                all_det.append(detf)
            detev = parse_det_events(det_sorted, crane)
            if not detev.empty:
                all_detev.append(detev)

    jobs = (
        pd.concat(all_jobs, ignore_index=True)
        .drop_duplicates(subset=["crane", "job_id", "job_epoch_ms"], keep="last")
        .sort_values("start_ts")
        if all_jobs else pd.DataFrame(columns=["crane"])
    )
    det_health = (
        pd.concat(all_det, ignore_index=True) if all_det
        else pd.DataFrame(columns=["hour", "crane"])
    )
    stab_raw = (pd.concat(all_stab, ignore_index=True) if all_stab
                else pd.DataFrame())
    det_events = (pd.concat(all_detev, ignore_index=True) if all_detev
                 else pd.DataFrame())
    incidents = build_incidents(det_events, jobs)   # matched while both are still UTC
    if len(incidents):
        print(f"  {len(incidents)} incident(s) detected from detector logs")
    restarts = build_stale_episodes(det_events, jobs)
    if len(restarts):
        print(f"  {len(restarts)} stale-camera period(s), {int((restarts['ended'] == 'fixed by automatic restart').sum())} "
              "fixed by an automatic restart")

    jobs, det_health, stab_raw, incidents, restarts = localize(jobs, det_health, stab_raw, incidents, restarts)
    stab_hr = stability_hourly(stab_raw)

    write_db(jobs, det_health, stab_raw, stab_hr, incidents, restarts)
    STATE_FILE.write_text(json.dumps(snap))
    print(f"Parsed {len(jobs)} jobs total -> {DB_FILE.name}")
    return True


# ----------------------------------------------------------- bundle import ---
# Log bundles dropped into sync/bundles (crane_logs_*.zip, one top folder per crane) are unpacked into
# the crane folders automatically. A file is only written when the bundle's copy is newer
# than the one already there, so an older bundle can never overwrite a newer live log.
BUNDLE_DIR = ROOT / "sync" / "bundles"
BUNDLE_FILE = re.compile(r"(?:(?:guidance|detector)-log(?:_archive/[\w.-]+)?\.log|recordings/[\w.-]+\.tar\.gz)")
BUNDLE_STATE = DATA_DIR / "imported_bundles.json"
BUNDLE_MAP = {f"C{c[-1]}": c for c in CRANES}      # bundle folder -> crane
_bundle_sizes: dict[str, int] = {}     # size seen at the previous scan: unchanged = copy finished


def import_new_bundles() -> list[str]:
    """Unpack bundles not imported yet. Returns one line per bundle imported."""
    if not BUNDLE_DIR.exists():
        return []
    try:
        state = json.loads(BUNDLE_STATE.read_text())
    except (OSError, ValueError):
        state = {}
    done = []
    for zp in sorted(BUNDLE_DIR.glob("crane_logs_*.zip"), key=lambda p: p.name):
        st = zp.stat()
        sig = [st.st_size, int(st.st_mtime)]
        if state.get(zp.name) == sig:
            continue
        # wait until the file has stopped growing (still being pasted/copied)
        if _bundle_sizes.get(zp.name) != st.st_size:
            _bundle_sizes[zp.name] = st.st_size
            continue
        try:
            z = zipfile.ZipFile(zp)
        except (zipfile.BadZipFile, OSError):
            continue                     # incomplete or damaged: try again next scan
        written = 0
        with z:
            for info in z.infolist():
                top, _sep, rel = info.filename.replace("\\", "/").partition("/")
                crane = BUNDLE_MAP.get(top)
                if crane is None or not BUNDLE_FILE.fullmatch(rel):
                    continue             # only the log and recording files the parser knows
                dest = CRANE_ROOT / crane / rel
                ztime = time.mktime(info.date_time + (0, 0, -1))
                if dest.exists() and dest.stat().st_mtime >= ztime - 2:
                    continue             # this copy or a newer one is already here
                dest.parent.mkdir(parents=True, exist_ok=True)
                tmp = dest.with_name(dest.name + ".importing")
                with z.open(info) as src, open(tmp, "wb") as out:
                    shutil.copyfileobj(src, out)
                os.replace(tmp, dest)
                os.utime(dest, (ztime, ztime))
                written += 1
        state[zp.name] = sig
        DATA_DIR.mkdir(exist_ok=True)
        BUNDLE_STATE.write_text(json.dumps(state, indent=1))
        done.append(f"{zp.name}: {written} new/updated file(s)")
    return done


def watch(interval_s: int = 10) -> None:
    print(f"Watching {BUNDLE_DIR} for new bundles and the crane log folders every {interval_s}s "
          "(Ctrl+C to stop) ...")
    while True:
        try:
            for line in import_new_bundles():
                print(time.strftime("%H:%M:%S"), "- imported", line)
            if run_once():
                print(time.strftime("%H:%M:%S"), "- data refreshed")
        except Exception as exc:  # keep the watcher alive on bad files
            print("error:", exc)
        time.sleep(interval_s)


def main():
    if "--watch" in sys.argv:
        run_once(force="--force" in sys.argv)
        watch()
    else:
        changed = run_once(force="--force" in sys.argv)
        if not changed:
            print("No new or changed log files - nothing to do.")


if __name__ == "__main__":
    main()
