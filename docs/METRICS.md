# Metrics

What is measured, how versions are judged, and what the demo shows. **Every
operational number here is synthetic.**

## Core metrics

| Metric | Definition | Better |
|---|---|---|
| Jobs | Picks + places | context only |
| **Reseat %** | Placed containers that had to be lifted and set down again ÷ places | lower |
| **Other fault %** | (Jobs − ok − reseats) ÷ jobs | lower |
| Completion % | Jobs whose guidance sequence finished ÷ jobs | higher |
| AI fault % | Jobs failed on the correction limit, detection, uncertain targets or a control-system timeout ÷ jobs | lower |
| Unexplained % | Failed jobs with no stated reason ÷ failed jobs | lower |
| Landing error | Median √(x² + y²) left at release, in mm | lower |
| First-shot offset | Median offset before any correction, in mm | lower |
| Cycle time | Median seconds from trigger to close, completed jobs | lower |
| Corrections per job | Mean gantry + micro movements | lower |
| Time stale | Total time cameras sent no usable picture | lower |

Reseats are divided by places because a pick cannot be reseated. *Unexplained %*
is there so that a version cannot look good by hiding its faults.

## Judging an upgrade

Each upgrade is judged on the crane where it was installed:

```
effect = (after − before on this crane) − (after − before on the other cranes)
```

This is a difference-in-differences. A bad week for the whole site cancels out
instead of being blamed on the software. The standard error comes from the
binomial variance of each rate. If the other cranes have fewer than 40 observations
in either window, the comparison falls back to before and after on this crane only.

| Rule | Value |
|---|---|
| Observations needed on each side | 40 |
| Days needed on each side | 3 |
| Smallest difference that counts | 1 percentage point |
| "Better" or "worse" | 95 % confidence |
| "Leaning" better or worse | 80 % confidence |

The crane itself must also have moved in that direction. Cranes are never pooled:
each one votes, and the recommendation at the top of the overview is marked
*Clear result* or *Tentative*. Clear needs a statistically significant win on at
least two cranes, or on one if only one could be judged, with nothing worse.

**Known limits.** Four criteria are tested per upgrade with no multiple-comparison
correction. Jobs are treated as independent. The "other cranes" may be upgraded
during the same weeks, which weakens the control.

## Demo results

32,607 jobs: 8,509 parsed from logs and 24,098 from the legacy report.

| Version | Jobs | Reseat % | Other fault % |
|---|---|---|---|
| 2.4.0 | 28,202 | 16.7 | 4.9 |
| 2.5.0rc1 | 575 | **15.4** | 4.3 |
| 2.5.0 | 3,830 | 8.3 | 4.0 |

On reseats, this table says the release candidate barely helped. It ran only on C4,
the worst crane. The same-crane view tells a different story:

| Crane | Upgrade | Reseat % | Reseat verdict | Overall |
|---|---|---|---|---|
| C1 | 2.4.0 → 2.5.0 | 19.6 → 9.7 | **better** | 2.5.0 ahead |
| C2 | 2.4.0 → 2.5.0 | 18.3 → 4.9 | leaning better | under 3 days, not judged |
| C3 | 2.4.0 → 2.5.0 | 6.0 → 4.0 | mixed signals | no clear winner |
| C4 | 2.4.0 → 2.5.0rc1 | 27.1 → 15.4 | **better** | 2.5.0rc1 ahead |
| C4 | 2.5.0rc1 → 2.5.0 | 15.4 → 11.7 | not clear yet | no clear winner |
| C5 | 2.4.0 → 2.5.0 | 12.8 → 8.4 | not clear yet | no clear winner |

Result: **2.5.0 recommended, marked Tentative.** The generator halves the reseat rate
for 2.5.0 and cuts it by 40 % for 2.5.0rc1, except on a few deliberately faulty rail
cars. So the direction is right, and the caution fits the sample size: only one crane
shows a significant win for 2.5.0 so far.

## Engineering measurements

Measured once on a Windows 11 laptop with Python 3.12:

| Measurement | Result |
|---|---|
| Full parse: 268,822 log lines, 8,509 jobs | 2.8 s |
| Check when nothing has changed | 5 ms |
| Build the all-data overview | 0.74 s |
| Offline snapshot, including the chart library | 5.8 MB |
| Views identical in Python and JavaScript | 561 of 561 |
