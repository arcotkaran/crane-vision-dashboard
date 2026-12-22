# Crane Vision Dashboard

Turns raw logs from AI-guided container cranes into one decision: **is the new
software version better, and can we trust that answer yet?**

![Overview page, synthetic data](docs/overview.png)

> **All data here is synthetic.** The cranes, jobs, fault rates, versions, camera
> images and log format are invented by [`demo/generate_demo_data.py`](demo/generate_demo_data.py).
> This is an anonymised version of a tool I built for an industrial setting. It
> contains no operational data, and site-specific parts such as log transfer are left out.

## The problem

A crane fitted with a vision system aligns a container using four cameras, then
lowers it onto a rail car. Every job writes a block of log lines. Those logs can
say whether a software upgrade helped, but not easily:

- **Cranes differ more than versions do.** A release tried on the worst crane looks weak, even if it helped a lot.
- **Logs rotate away.** Older history survives only in a legacy spreadsheet.
- **A few days of data proves little**, yet that is when people ask.

In the demo data, `v2.5.0rc1` has a reseat rate of 15.4 %, against 16.7 % for the
version before it, so it looks like it barely helped. It ran only on the worst crane,
and there it cut reseats from 27.1 % to 15.4 %. The dashboard compares each crane with itself, so it
sees the improvement.

## What it does

| Page | Purpose |
|---|---|
| **Overview** `/` | Version verdict, three KPIs, version / crane / fault tables, trend with upgrade markers |
| **Per crane** `/C1` … `/C5` | The same view for one crane |
| **Engineering** `/engineering` | Accuracy, cycle time, camera health, connection stability, shift analysis |
| **Review** `/review` | Four-camera playback of a failed job, with a likely cause read from its log |
| **Maintenance** `/maintenance` | Ranked checklist that a rule engine derives from the logs |

The overview also exports as **one offline HTML file** in which the filters still work.

<details>
<summary>More screenshots (synthetic data)</summary>

**Engineering**
![Engineering page](docs/engineering.png)

**Review**
![Review page with drawn camera frames](docs/review.png)

**Maintenance**
![Maintenance checklist](docs/maintenance.png)

</details>

## Architecture

```mermaid
flowchart LR
    subgraph Sources
        G[Guidance logs]
        D[Detector logs]
        R[Camera recordings]
        X[Legacy report .xlsx]
    end
    B[Log bundles .zip] -->|import if newer| G
    B --> D
    B --> R
    G --> P[parser.py]
    D --> P
    P -->|one transaction| DB[(DuckDB)]
    X --> H[history_import.py] --> PQ[(Parquet)]
    DB --> O[ops.py<br/>metrics and verdicts]
    PQ --> O
    O --> V[overview.py] --> W[Dash app]
    DB --> W
    R --> W
    O --> S[snapshot.py] --> F[Offline HTML]
    O -.->|parity test| J[snapshot_calc.js]
    J --> F
```

`ops.view()` returns the overview's metrics, tables and upgrade verdicts as plain
JSON-ready data. The page adds only the layout and the summary sentences. The offline
file runs a JavaScript port of the same
function, and a test checks that the two agree field by field (except the recording
links, which the offline file leaves out).

More detail: [Architecture](docs/ARCHITECTURE.md) · [Metrics](docs/METRICS.md) · [Case study (STAR)](docs/STAR.md)

## Run it

Needs Python 3.12. Node.js is needed only for the parity test.

```
pip install -r requirements.txt
python demo/generate_demo_data.py
python dashboard/app.py
```

Open http://127.0.0.1:8050. On Windows, `run.bat` also starts the log watcher.

```
python dashboard/test_snapshot_parity.py        # Python and JavaScript agree on 561 views
python demo/generate_demo_data.py --clean       # remove the demo data
```

Settings: `PORT` (default 8050), `SITE_TZ` (default `Europe/Amsterdam`, an arbitrary example), and KPI
targets in `dashboard/targets.json`.

## Built with

Python · pandas · DuckDB · Dash / Plotly · Parquet · plain JavaScript

## Limits

- It is a local, single-user tool: no login, and it listens on localhost only.
- The parser reads the demo's log format. Real logs need their own patterns in `parser.py`.
- Verdicts come from observed upgrades, not a randomised trial.
- The parity test is the only automated test.
