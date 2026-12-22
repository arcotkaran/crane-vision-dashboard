"""Check the snapshot's JavaScript (snapshot_calc.js) against ops.view().

Runs every crane x preset x granularity plus custom date ranges (single days,
start only, end only, reversed, outside the data, across the DST change, across
the report-history/log boundary, random spans) through both and compares the
results field by field. Needs Node.js.

    python test_snapshot_parity.py            # uses the dashboard's data
    python test_snapshot_parity.py --shard 1/4   # every 4th case, to run parts side by side
"""

from __future__ import annotations

import json
import math
import os
import random
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pandas as pd

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

import ops as O  # noqa: E402
from snapshot import snapshot_data  # noqa: E402

PRESETS = ["this_week", "last_week", "4_weeks", "this_month", "last_month", "all"]
GRANS = ["daily", "weekly", "monthly"]
SELS = ["all"] + O.CRANES
NODE = shutil.which("node") or r"C:\Program Files\nodejs\node.exe"

RUNNER = r"""
const fs = require('fs');
const C = require(process.argv[2]);
const raw = JSON.parse(fs.readFileSync(process.argv[3], 'utf8'));
const cases = JSON.parse(fs.readFileSync(process.argv[4], 'utf8'));
const D = C.decode(raw);
const out = cases.map(c => C.view(D, c.sel, c.preset, c.from, c.to, c.gran));
fs.writeFileSync(process.argv[5], JSON.stringify(out));
"""


def custom_ranges(ops: dict, n_random: int = 25) -> list:
    first, last = O.data_range(ops)
    f, l = f"{first:%Y-%m-%d}", f"{last:%Y-%m-%d}"
    log_day = min(ops["log_from"].values()).normalize() if ops["log_from"] else last
    day = lambda ts: f"{ts:%Y-%m-%d}"
    fixed = [
        (f, f), (l, l), (f, l), (f, None), (None, l), (l, f),                    # edges, reversed
        (day(log_day - pd.Timedelta(days=3)), day(log_day + pd.Timedelta(days=3))),  # report -> logs
        (day(log_day - pd.Timedelta(days=1)), day(log_day - pd.Timedelta(days=1))),
        ("2026-06-01", "2026-06-30"), ("2026-05-15", "2026-06-15"),               # month edges
        ("2026-03-29", "2026-03-29"), ("2026-03-28", "2026-03-30"),              # DST starts 29 Mar
        ("2026-06-08T00:00:00", "2026-06-14T00:00:00"),                          # timestamp form
        ("2020-01-01", "2020-02-01"), ("2030-01-01", "2030-01-05"),              # no data
        (day(first - pd.Timedelta(days=10)), day(first + pd.Timedelta(days=2))),  # straddles the start
        ("2026-05-01", None), (None, "2026-05-01"),
        ("2026-06-07", "2026-06-11"), ("2026-06-12", "2026-06-20"), ("2026-06-01", "2026-06-28"),  # upgrades
    ]
    rng = random.Random(7)
    span = (last - first).days
    for _ in range(n_random):
        a = first + pd.Timedelta(days=rng.randint(0, span))
        b = a + pd.Timedelta(days=rng.choice([0, 1, 3, 6, 7, 13, 20, 30, 45, 90]))
        fixed.append((day(a), day(b)) if rng.random() < 0.8 else (day(b), day(a)))
    return fixed


def cases_for(ops: dict) -> list:
    cases = [dict(sel=s, preset=p, gran=g, **{"from": None, "to": None})
             for s in SELS for p in PRESETS for g in GRANS]
    rng = random.Random(11)
    for i, (a, b) in enumerate(custom_ranges(ops)):
        for g in GRANS:
            sels = SELS if i < 21 else [rng.choice(SELS)]
            for s in sels:
                cases.append(dict(sel=s, preset=None if i % 2 else "4_weeks", gran=g, **{"from": a, "to": b}))
    return cases


def diff(a, b, path="", out=None):
    out = [] if out is None else out
    if len(out) > 20:
        return out
    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b)):
            if k == "recording":       # recordings stay on the dashboard PC
                continue
            if k not in a or k not in b:
                out.append(f"{path}.{k}: missing on {'python' if k not in a else 'js'} side")
            else:
                diff(a[k], b[k], f"{path}.{k}", out)
    elif isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            out.append(f"{path}: {len(a)} vs {len(b)} items")
        for i, (x, y) in enumerate(zip(a, b)):
            diff(x, y, f"{path}[{i}]", out)
    elif isinstance(a, bool) or isinstance(b, bool):
        if a is not b:
            out.append(f"{path}: {a!r} vs {b!r}")
    elif isinstance(a, (int, float)) and isinstance(b, (int, float)):
        if not math.isclose(a, b, rel_tol=1e-12, abs_tol=1e-12):
            out.append(f"{path}: {a!r} vs {b!r}")
    elif a != b:
        out.append(f"{path}: {a!r} vs {b!r}")
    return out


def run(ops: dict, shard: str = "1/1") -> int:
    k, n = map(int, shard.split("/"))
    cases = cases_for(ops)[k - 1::n]
    with tempfile.TemporaryDirectory() as tmp:
        t = Path(tmp)
        (t / "raw.json").write_text(json.dumps(snapshot_data(ops)), encoding="utf-8")
        (t / "cases.json").write_text(json.dumps(cases), encoding="utf-8")
        (t / "run.js").write_text(RUNNER, encoding="utf-8")
        subprocess.run([NODE, str(t / "run.js"), str(BASE / "snapshot_calc.js"), str(t / "raw.json"),
                        str(t / "cases.json"), str(t / "out.json")], check=True)
        js = json.loads((t / "out.json").read_text(encoding="utf-8"))
    bad = 0
    for c, j in zip(cases, js):
        py = json.loads(json.dumps(O.view(ops, c["sel"], c["preset"], c["from"], c["to"], c["gran"])))
        d = diff(py, j)
        if d:
            bad += 1
            if bad <= 5:
                print("MISMATCH", c)
                print("   " + "\n   ".join(d[:12]))
    print(f"{len(cases) - bad}/{len(cases)} views identical")
    return 1 if bad else 0


if __name__ == "__main__":
    os.chdir(BASE)
    import app  # noqa: E402  (loads the dashboard's data the same way the dashboard does)
    sys.exit(run(app.get_ops(), sys.argv[sys.argv.index("--shard") + 1] if "--shard" in sys.argv else "1/1"))
