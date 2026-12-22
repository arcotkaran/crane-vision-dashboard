# Architecture

All figures and names below refer to the synthetic demo.

## Data flow

1. **Collect.** Log bundles (`sync/bundles/crane_logs_*.zip`) are unpacked into
   `cranes/<crane>/`. A file is written only if the bundle's copy is newer, so an
   old bundle cannot overwrite a newer log. A bundle that is still being copied is
   skipped until its size stops changing.
2. **Parse.** `parser.py` reads the text logs into tables. In `--watch` mode it
   checks every 10 seconds and does nothing if no file size or timestamp changed.
3. **Store.** Tables are replaced in one DuckDB transaction, so a reader never sees
   half a refresh. Writers and readers retry if the file is locked.
4. **Combine.** `ops.build()` joins the logs with the imported legacy report.
5. **Serve.** The overview and engineering pages refresh by themselves when the
   database changes. Review and Maintenance read the latest data when opened.

## Modules

| File | Responsibility |
|---|---|
| `parser.py` | Bundle import, log parsing, incident detection, database writes |
| `history_import.py` | Legacy `.xlsx` report to Parquet |
| `ops.py` | Metric definitions, version comparison, recommendations |
| `overview.py` | Draws the overview from `ops.view()` |
| `app.py` | Dash app, engineering pages, recordings viewer, maintenance rules |
| `snapshot.py`, `snapshot_*.js` | Offline HTML export |
| `help_text.py` | The explanations behind each ⓘ icon |

## Parsing a job

```mermaid
stateDiagram-v2
    [*] --> Coarse: trigger received
    Coarse --> Coarse: gantry correction
    Coarse --> Fine: aligned, spreader lowered
    Fine --> Fine: micro correction
    Fine --> Completed: sequence completed
    Coarse --> Failed
    Fine --> Failed
    Completed --> Archived
    Failed --> Archived
    Archived --> [*]
    note right of Archived
        A later warning can still
        turn a completed job
        into a reseat
    end note
```

A failed job often logs several problems. Only signals from the stage where the job
ended count, and the last AI failure signal there decides the cause.

## Database tables

| Table | One row per |
|---|---|
| `jobs` | Crane move: outcome, version, timings, accuracy, rail car |
| `det_health` | Crane and hour: stale frames, stream failures |
| `incidents` | Cluster of camera faults, with jobs failed during it |
| `camera_stale` | Period when a camera went stale, and how it ended |
| `stability_events`, `stability_hourly` | Connection drops and gaps between jobs |

## Decisions and trade-offs

**DuckDB instead of a server.** One machine writes and a few pages read. A file
needs no administration, and the tables can always be rebuilt from the logs. The
cost is a single writer.

**Full re-parse instead of incremental.** A reseat warning can arrive hours after
its job and in a different file. Re-reading everything keeps that simple. It takes
about 3 s for the demo's 269,000 lines; much larger archives would need a
different approach.

**Two sources with a clear cut-off.** Logs win from the first day a crane has
them. Before that, the report's daily totals are the count of record.

**One view function, two languages.** Porting `ops.view()` to JavaScript gives a
file anyone can open and filter offline. Duplicated logic can drift, so the
[parity test](../dashboard/test_snapshot_parity.py) compares both across 561
combinations of crane, period and granularity, including daylight-saving days,
reversed dates and empty ranges. It covers the calculations, not the page text.

**UTC in, site time out.** Matching happens in UTC. Times are converted once, just
before storage.

## Safety checks

- Log bundles: only known file names in known folders are extracted, so an entry with
  `..` or a drive letter is ignored.
- Recordings: only images and the job log are kept, written by base name into one
  cache folder.
- The image route rejects anything that resolves outside the recordings cache.
- The snapshot escapes text from the data before putting it in the page.
- Logs, databases, reports and keys are excluded by `.gitignore`.
