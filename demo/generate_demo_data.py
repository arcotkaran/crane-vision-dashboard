"""Generate a synthetic crane fleet so the dashboard can be run without real data.

Everything here is invented: the cranes, jobs, rail cars, fault rates, software
versions, camera images and the log format itself. The random seed is fixed, so
every run produces the same data.

    python demo/generate_demo_data.py            # write logs, import, parse
    python demo/generate_demo_data.py --clean    # delete the demo data again

Writes:
    cranes/GC0x/guidance-log_archive/*.log   guidance controller logs (UTC)
    cranes/GC0x/detector-log_archive/*.log   camera / detector service logs (UTC)
    cranes/GC0x/recordings/*.tar.gz          camera frames of some failed jobs
    demo/legacy_report.xlsx                  the older report the logs replaced
"""

from __future__ import annotations

import datetime as dt
import io
import json
import random
import shutil
import struct
import sys
import tarfile
import zlib
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "dashboard"))

import history_import  # noqa: E402
import ops as O  # noqa: E402
import parser as P  # noqa: E402

MARKER = P.CRANE_ROOT / ".demo-data"
REPORT = ROOT / "demo" / "legacy_report.xlsx"
SEED = 42

HISTORY_FROM = dt.datetime(2026, 3, 15)
LOGS_FROM = dt.datetime(2026, 6, 1)
LOGS_TO = dt.datetime(2026, 6, 28, 20)
COARSE_MM, FINE_MM = 10500, 6500          # spreader height of the two alignment stages
TYPE_CODE = {"pick": 100, "place": 200}

# Invented behaviour, not modelled on any site. Cranes differ from each other more than
# versions do: the release candidate runs only on the worst crane, so its raw rate looks
# bad although it helped. That is the trap the same-crane comparison is built to avoid.
RESEAT = {"GC01": 0.19, "GC02": 0.15, "GC03": 0.05, "GC04": 0.24, "GC05": 0.11}
FAULT = {"GC01": 0.05, "GC02": 0.04, "GC03": 0.06, "GC04": 0.07, "GC05": 0.03}
VERSION_EFFECT = {"2.4.0": (1.0, 1.0), "2.5.0rc1": (0.6, 0.9), "2.5.0": (0.5, 0.8)}   # reseats, faults
BAD_CAMERA = ("GC01", 0)                   # one camera that is often outvoted
UPGRADES = {
    "GC01": [(dt.datetime(2026, 6, 11, 7), "2.5.0")],
    "GC02": [(dt.datetime(2026, 6, 27, 7), "2.5.0")],      # too recent to be judged
    "GC03": [(dt.datetime(2026, 6, 16, 7), "2.5.0")],
    "GC04": [(dt.datetime(2026, 6, 9, 7), "2.5.0rc1"), (dt.datetime(2026, 6, 19, 7), "2.5.0")],
    "GC05": [(dt.datetime(2026, 6, 8, 7), "2.5.0")],
}
CAUSES = {"exceed": 0.38, "timeout": 0.2, "hoisting": 0.18, "detection": 0.1, "other": 0.1, "uncertain": 0.04}
OUTCOME = {"hoisting": "fail_hoisting", "exceed": "fail_move_limit", "detection": "fail_detection_error",
           "uncertain": "fail_uncertain_targets", "timeout": "fail_ccs_timeout", "other": "fail_other"}
RAIL_CARS = [f"WAGON-{i:04d}" for i in range(1, 401)]
BAD_CARS = set(RAIL_CARS[7:400:80])        # a few wagons with "bent castings"


def version_at(crane: str, ts: dt.datetime) -> str:
    version = O.SHEET_VERSION
    for start, new in UPGRADES[crane]:
        if ts >= start:
            version = new
    return version


def plan_jobs(rng: random.Random, crane: str, start: dt.datetime, end: dt.datetime) -> list[dict]:
    """The jobs one crane does between two times, with how each of them ends."""
    jobs, ts, seq = [], start + dt.timedelta(minutes=rng.uniform(0, 20)), rng.randint(1000, 5000)
    while ts < end:
        version = version_at(crane, ts)
        reseat_x, fault_x = VERSION_EFFECT[version]
        mode = "place" if rng.random() < 0.55 else "pick"
        length = rng.choice([6096, 12192, 12192])
        car = rng.choice(RAIL_CARS)
        cause = None
        if rng.random() < FAULT[crane] * fault_x:
            cause = rng.choices(list(CAUSES), CAUSES.values())[0]
        p = RESEAT[crane] * reseat_x * (1.5 if length == 6096 else 0.85) * (1.8 if 1 <= ts.hour < 4 else 1)
        reseat = cause is None and mode == "place" and rng.random() < (0.6 if car in BAD_CARS else p)
        seq += 1
        jobs.append(dict(crane=crane, ts=ts, version=version, mode=mode, length=length, car=car, cause=cause,
                         reseat=reseat, fine=rng.random() < 0.45,
                         job_id=f"AUTO_{crane[-1]}{seq}_{rng.randint(1, 999)}"))
        busy = 1.0 if 6 <= ts.hour < 22 else 2.0
        ts += dt.timedelta(minutes=2.5 + rng.expovariate(1 / (17 * busy)))
    return jobs


# ------------------------------------------------------------------- logs ---
class LogWriter:
    """Collects log lines and writes them as weekly rotated files."""

    def __init__(self, folder: Path, name: str):
        self.folder, self.name, self.lines = folder, name, []

    def add(self, ts: dt.datetime, msg: str, level: str = "INFO") -> None:
        self.lines.append((ts, len(self.lines), f"{ts:%Y-%m-%d %H:%M:%S},{ts.microsecond // 1000:03d} - {level} - {msg}"))

    def write(self) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        weeks = defaultdict(list)
        for ts, _i, line in sorted(self.lines):
            weeks[ts.isocalendar()[:2]].append((ts, line))
        for rows in weeks.values():
            epoch = int(rows[-1][0].replace(tzinfo=dt.timezone.utc).timestamp())
            (self.folder / f"{self.name}-{epoch}.log").write_text(
                "\n".join(line for _t, line in rows) + "\n", encoding="utf-8")


def write_job(rng: random.Random, log: LogWriter, job: dict) -> None:
    """One job's log block: trigger -> coarse cycles -> fine cycles -> close."""
    t = job["ts"]

    def add(msg, level="INFO", wait=0.4):
        nonlocal t
        t += dt.timedelta(seconds=wait * rng.uniform(0.6, 1.4))
        log.add(t, msg, level)

    def cycle(height, dx, dy, skew):
        add(f"Cycle start pose: height={height} length={job['length']}", wait=1.5)
        add("Inference cycle started")
        conf = {str(c): [{"confidence": round(rng.uniform(0.72, 0.95), 3)}] for c in range(4)}
        add(f"Detector result: {json.dumps(conf)}")
        if rng.random() < 0.05:
            bad = rng.choices(range(4), [6 if (job["crane"], c) == BAD_CAMERA else 1 for c in range(4)])[0]
            add(f"Camera votes: {[c != bad for c in range(4)]}", "WARNING")
        else:
            add("Camera votes: [True, True, True, True]")
        if rng.random() < 0.03:
            add(f"Discarded {rng.randint(1, 3)} overlapping detections", "WARNING")
        if rng.random() < 0.015:
            add("Using fallback corner detection", "WARNING")
        add(f"Predicted offset: dx={dx:.2f} dy={dy:.2f} dskew={skew:.2f}")
        add(f"Correction command: x={dx:.0f} y={dy:.0f} skew={skew:.0f}")

    def fail(cause):
        if cause == "exceed":
            add("Correction limit reached", "WARNING")
        elif cause == "detection":
            for n in range(1, 5):
                add(f"Target search retry {n}/4", "WARNING", 1)
                add(f"Insufficient targets: {rng.randint(0, 2)}", "WARNING")
            add("Alarm 501 raised", "ERROR")
        elif cause == "uncertain":
            add("Alarm 502 raised", "ERROR")
        elif cause == "timeout":
            add("CCS wait timeout", "ERROR", 20)
        elif cause == "hoisting":
            how = rng.choices(("remote", "crane", "Collision risk", "Job cancelled by guidance", "Alarm 503 raised"),
                              (3, 4, 1, 1, 1))[0]
            if how == "remote":
                add("Job state: REMOTE_DESK", "WARNING")
            add("CCS status: closing job" if how in ("remote", "crane") else how, "ERROR", 3)
        else:
            add("Job state: ABORTED", "ERROR")

    log.add(t, "Job trigger received")
    add(f"Controller version {job['version']}", wait=0.01)
    add(f"Loaded model for {job['mode']} job")
    first = rng.gauss(0, 72), rng.gauss(0, 56), rng.gauss(0, 85)
    moves = rng.choices((0, 1, 2), (3, 5, 2))[0]
    done = False
    cycle(COARSE_MM, *first)
    for n in range(1, moves + 1):
        add(f"Gantry corrections so far: {n}")
        add(f"Spreader pose: height={COARSE_MM}", wait=5)
        cycle(COARSE_MM, *(v * 0.4 ** n for v in first))
    if job["cause"] and not job["fine"]:
        fail(job["cause"])
    else:
        add(f"Spreader pose: height={FINE_MM}", wait=11)
        cycle(FINE_MM, *(v * 0.3 for v in first))
        if rng.random() < 0.35:
            add("Micro corrections so far: 1")
            cycle(FINE_MM, *(v * 0.1 for v in first))
        if rng.random() < (0.2 if job["car"] in BAD_CARS else 0.01):
            add("Twistlock mismatch", "WARNING")
        if job["cause"]:
            fail(job["cause"])
        else:
            done = True
            add("Guidance sequence completed", wait=2)
            if job["mode"] == "place":
                s = 2.2 if job["reseat"] else 1.0
                add(f"Residual at retract: x={rng.gauss(0, 41 * s):.0f} y={rng.gauss(0, 34 * s):.0f} "
                    f"skew={rng.gauss(0, 190 * s):.0f}", wait=9)
    add("Job trigger released")
    ms = int(job["ts"].replace(tzinfo=dt.timezone.utc).timestamp() * 1000)
    job["recording"] = f"rec_{ms}_{job['job_id']}_{TYPE_CODE[job['mode']]}_{job['crane']}.tar.gz"
    add(f"Job archived: {job['recording']}")
    add(f"Job {job['job_id']} assigned to rail car {job['car']}")
    job["end"], job["done"] = t, done


def write_crane_logs(rng: random.Random, crane: str, jobs: list[dict]) -> None:
    log = LogWriter(P.CRANE_ROOT / crane / "guidance-log_archive", "guidance-log")
    reseats = []
    for i, job in enumerate(jobs):
        write_job(rng, log, job)
        free = jobs[i + 1]["ts"] if i + 1 < len(jobs) else job["end"] + dt.timedelta(minutes=5)
        gap = (free - job["end"]).total_seconds()
        if job["reseat"]:
            reseats.append(job["job_id"])
        if reseats and gap > 60 and rng.random() < 0.5 or i == len(jobs) - 1 and reseats:
            log.add(job["end"] + dt.timedelta(seconds=30), f"Reseat requested for jobs: {reseats}", "WARNING")
            reseats = []
        if gap > 120 and rng.random() < 0.06:
            t = job["end"] + dt.timedelta(seconds=60)
            if rng.random() < 0.3:
                log.add(t, "OPC UA value unavailable", "ERROR")
            log.add(t, "OPC UA protocol error", "ERROR")
            log.add(t + dt.timedelta(seconds=2), "OPC UA reconnecting", "WARNING")
            log.add(t + dt.timedelta(seconds=9), "OPC UA reconnected")
    log.write()

    det = LogWriter(P.CRANE_ROOT / crane / "detector-log_archive", "detector-log")
    for job in jobs:
        det.add(job["ts"] + dt.timedelta(seconds=1), "Detection request received")
    # stale cameras: some periods end with an automatic restart, others need a service stop
    t = LOGS_FROM + dt.timedelta(hours=rng.uniform(10, 60))
    while t < LOGS_TO - dt.timedelta(hours=4):
        cam = rng.randrange(4)
        fault = rng.choices(("Camera {} stale frame", "Camera {} feed lost", "Camera {} stream open failed",
                             "Supervisor: nothing detected on cam {}"), (6, 1, 1, 1))[0].format(cam)
        fixed_itself = rng.random() < 0.45
        minutes = rng.uniform(3.5, 6) if fixed_itself else rng.uniform(12, 90)
        for k in range(int(minutes * 2)):
            det.add(t + dt.timedelta(seconds=30 * k), fault, "WARNING")
        t += dt.timedelta(minutes=minutes)
        if fixed_itself:
            det.add(t, f"Supervisor: {rng.choice(('stale', 'frozen'))} feed on cam {cam}, detector restarted", "WARNING")
        elif rng.random() < 0.7:
            det.add(t, "Stop command received")
        elif rng.random() < 0.5:
            det.add(t, "Supervisor: detector exited", "ERROR")
        det.add(t + dt.timedelta(seconds=20), "Detector service started")
        t += dt.timedelta(hours=rng.uniform(40, 130))
    det.write()


# ------------------------------------------------------------- recordings ---
def png(pixels: np.ndarray) -> bytes:
    """Encode an (h, w, 3) uint8 array as PNG."""
    h, w, _ = pixels.shape
    raw = b"".join(b"\0" + row.tobytes() for row in pixels)

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def frame(camera: int, progress: float) -> bytes:
    """A drawn stand-in for a camera image: a container corner closing in on its target."""
    img = np.zeros((240, 320, 3), np.uint8)
    img[:] = np.linspace(38, 62, 240, dtype=np.uint8)[:, None, None]
    img[::24, :] += 8
    off = int((1 - progress) * 34)
    x, y = 90 + off * (1 if camera % 2 else -1), 70 + off * (1 if camera > 1 else -1)
    img[y:y + 110, x:x + 150] = (176, 88, 52)
    img[y:y + 110, x:x + 150:12] = (148, 72, 42)
    for cx, cy in ((90, 70), (239, 70), (90, 179), (239, 179)):      # targets
        img[cy - 1:cy + 2, cx - 10:cx + 11] = (70, 220, 140)
        img[cy - 10:cy + 11, cx - 1:cx + 2] = (70, 220, 140)
    return png(img)


def write_recordings(crane: str, jobs: list[dict], keep: int = 6) -> None:
    folder = P.CRANE_ROOT / crane / "recordings"
    folder.mkdir(parents=True, exist_ok=True)
    text = "\n".join(p.read_text(encoding="utf-8") for p in
                     sorted((P.CRANE_ROOT / crane / "guidance-log_archive").glob("*.log"))[-1:]).splitlines()
    failed = [j for j in jobs if not j["done"] and j["ts"].isocalendar()[1] == LOGS_TO.isocalendar()[1]]
    for job in failed[-keep:]:
        lo, hi = f"{job['ts']:%Y-%m-%d %H:%M:%S}", f"{job['end']:%Y-%m-%d %H:%M:%S}~"
        base = job["recording"].removesuffix(".tar.gz")
        start = int(base.split("_")[1])
        files = {f"{base}/guidance_log.log": "\n".join(x for x in text if lo <= x[:19] <= hi).encode()}
        for n in range(8):
            for cam in range(4):
                files[f"{base}/images/time_{start + n * 1500}_index{cam}.png"] = frame(cam, n / 9)
        with tarfile.open(folder / job["recording"], "w:gz") as tf:
            for name, data in files.items():
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))


# ---------------------------------------------------------- legacy report ---
def write_report(jobs: list[dict], rng: random.Random) -> None:
    """The workbook history_import.py reads: job rows plus daily/weekly/monthly totals."""
    rows = []
    for j in sorted(jobs, key=lambda x: x["ts"]):
        out = OUTCOME[j["cause"]] if j["cause"] else "fail_reseat" if j["reseat"] else "ok"
        failed_coarse = bool(j["cause"]) and not j["fine"]
        rows.append({"id": j["job_id"], "crane": j["crane"], "started": j["ts"].replace(microsecond=0),
                     "type": j["mode"], "length_mm": j["length"],
                     "coarse_stage": out if failed_coarse else "ok", "fine_stage": None if failed_coarse else out,
                     "result": out, "wagon": j["car"]})
    raw = pd.DataFrame(rows)
    counts = pd.DataFrame({"date": raw["started"].dt.normalize(), "crane": raw["crane"], "jobs": 1,
                           "picks": raw["type"] == "pick", "places": raw["type"] == "place", "ok": raw["result"] == "ok",
                           "reseats": raw["result"] == "fail_reseat",
                           **{c: raw["result"] == c for c, _label in O.CAUSES}})
    cols = [c for c in counts.columns if c not in ("date", "crane")]
    daily = counts.groupby(["date", "crane"])[cols].sum().astype(int).reset_index()

    def periods(gran, starts):
        d = daily.assign(Period=O.period_of(daily["date"], gran))
        out = []
        for p, g in d.groupby("Period"):
            out.append({"Period": p, "Jobs": g["jobs"].sum(), "Picks": g["picks"].sum(), "Places": g["places"].sum(),
                        "Reseats": g["reseats"].sum(),
                        **{O.SHORT[c]: g.loc[g["crane"] == c, "reseats"].sum() for c in O.CRANES},
                        "Other faults": (g["jobs"] - g["ok"] - g["reseats"]).sum()})
        for p in starts:                       # older periods survive only as totals
            days = (O.period_end(p, gran) - p).days + 1
            n = int(days * rng.uniform(260, 310))
            places = int(n * 0.55)
            per = [int(places / len(O.CRANES) * rng.uniform(0.12, 0.18)) for _ in O.CRANES]
            out.append({"Period": p, "Jobs": n, "Picks": n - places, "Places": places, "Reseats": sum(per),
                        **dict(zip(O.SHORT.values(), per)), "Other faults": int(n * rng.uniform(0.04, 0.07))})
        return pd.DataFrame(out).sort_values("Period")

    with pd.ExcelWriter(REPORT) as xl:
        raw.to_excel(xl, sheet_name="Jobs", index=False)
        daily.to_excel(xl, sheet_name="Daily", index=False)
        periods("weekly", pd.date_range("2025-10-05", "2026-03-08", freq="7D")).to_excel(
            xl, sheet_name="Weekly", index=False)
        periods("monthly", pd.date_range("2025-10-01", "2026-02-01", freq="MS")).to_excel(
            xl, sheet_name="Monthly", index=False)


# ------------------------------------------------------------------- main ---
def clean() -> None:
    if P.CRANE_ROOT.exists() and any(P.CRANE_ROOT.rglob("*.log")) and not MARKER.exists():
        sys.exit(f"{P.CRANE_ROOT} holds logs this script did not write - not touching them.")
    if MARKER.exists():
        shutil.rmtree(P.CRANE_ROOT)
        shutil.rmtree(P.DATA_DIR, ignore_errors=True)
        shutil.rmtree(ROOT / "problem_recordings", ignore_errors=True)    # demo jobs archived from the app
        REPORT.unlink(missing_ok=True)


def main() -> None:
    clean()
    if "--clean" in sys.argv:
        print("Demo data removed.")
        return
    P.CRANE_ROOT.mkdir(exist_ok=True)
    MARKER.write_text("Synthetic data written by demo/generate_demo_data.py\n")
    rng = random.Random(SEED)
    history = []
    for crane in O.CRANES:
        jobs = plan_jobs(rng, crane, LOGS_FROM, LOGS_TO)
        write_crane_logs(rng, crane, jobs)
        write_recordings(crane, jobs)
        history += plan_jobs(rng, crane, HISTORY_FROM, LOGS_FROM + dt.timedelta(hours=2))
        print(f"{crane}: {len(jobs)} jobs")
    write_report(history, rng)
    history_import.import_report(REPORT)
    P.run_once(force=True)


if __name__ == "__main__":
    main()
