"""Hover explanations for charts and KPI tiles, shared by the dashboard and
the offline snapshot. Each entry: what it shows / good looks like / if bad, check.
"""

HELP = {
    # ---------------------------------------------------------- KPI tiles ----
    "kpi_jobs": (
        "Number of crane moves (place + pick) the vision system guided in the period.",
        "Follows demand — it is volume, not quality.",
        "A sudden drop on a day that still has logs usually means the crane was idle or the system was down.",
    ),
    "kpi_success": (
        "Share of jobs where the AI guidance sequence ran to the end instead of being aborted.",
        "At or above the target and steady.",
        "The 'Job outcomes' chart shows who aborted (crane, operator or vision); then camera health and night-shift performance.",
    ),
    "kpi_cycle": (
        "Median time from job trigger to close, for jobs that completed.",
        "At or below the target and not creeping up.",
        "Detection retries, extra correction moves, and camera or network stalls in the health cards.",
    ),
    "kpi_landing": (
        "Median distance between where the container should land and where it landed (place jobs, at spreader retract).",
        "At or below the target and flat.",
        "Spreader and crane positioning, a recent software upgrade, and repeat-offender rail cars.",
    ),
    "kpi_first": (
        "Median offset the AI measured on its first look, before any correction — how well the crane positioned itself.",
        "At or below the target and flat.",
        "Gantry/trolley position encoders and the PLC target-position feed.",
    ),
    "kpi_moves": (
        "Average number of extra gantry and micro movements per job to get aligned.",
        "At or below the target.",
        "If it rises with first-shot offset, crane positioning; if it rises alone, correction tuning.",
    ),
    # -------------------------------------------------------------- charts ----
    "timeline": (
        "Each KPI per day over the full history, with dashed lines where a new software version first appeared.",
        "Lines flat or improving after each upgrade line.",
        "A step change right after an upgrade points to the new version; compare it in the version table above.",
    ),
    "crane_completion": (
        "Completion rate per day for each crane.",
        "All cranes at or above target and close together.",
        "A crane that stays below the others — its cameras, lighting or positioning.",
    ),
    "crane_landing": (
        "Median landing error per day for each crane (place jobs).",
        "All cranes at or below target.",
        "A crane that stays above the others — its spreader or positioning.",
    ),
    "hourly_completion": (
        "Completion rate by hour of day, across all days in the period.",
        "Flat across the 24 hours.",
        "A dip after dark means lighting; a dip at shift change means handover or operator habits.",
    ),
    "hourly_problems": (
        "Share of jobs flagged as problematic, by hour of day.",
        "Low and flat.",
        "Night-time peaks point to lighting; busy-hour peaks to pressure on the crane.",
    ),
    "throughput": (
        "Jobs per day, split into place and pick.",
        "Follows demand — used as context for the other charts.",
        "Days with zero jobs but logs present: crane idle or system down.",
    ),
    "success": (
        "Completion rate per day, separately for place and pick jobs.",
        "At or above target, place and pick close together.",
        "If only one job type drops, look at that type's outcomes in the 'Job outcomes' chart.",
    ),
    "landing": (
        "Residual error at spreader retract for place jobs: median trolley (x) and gantry (y) error, and the 90th-percentile total error.",
        "Medians low and flat; the p90 line shows the worst 10 % of landings.",
        "Spreader and crane positioning; a rising p90 with steady medians means occasional bad landings, often specific rail cars.",
    ),
    "skew": (
        "Leftover rotation (skew) at spreader retract for place jobs, in system units.",
        "Low and flat.",
        "Spreader skew actuators and headblock.",
    ),
    "cycle": (
        "Time from trigger to close for completed jobs: median and 90th percentile.",
        "Median at or below target and the p90 not drifting up.",
        "Detection retries, correction moves and camera or network stalls.",
    ),
    "first_shot": (
        "Median offset the AI measured before any correction — crane positioning quality.",
        "At or below target and flat.",
        "Gantry/trolley encoders and the PLC target-position feed.",
    ),
    "moves": (
        "Average gantry and micro correction movements per job.",
        "Low and steady.",
        "Rising with first-shot offset: crane positioning. Rising alone: correction tuning with the software team.",
    ),
    "close_mix": (
        "How jobs ended each day: completed, closed early by the crane (CCS), aborted by the operator (remote desk), or other.",
        "'Completed' fills almost the whole bar.",
        "Crane-closed aborts: the crane moved on before vision finished. Operator aborts: the operator stepped in. Other: vision failures.",
    ),
    "issues": (
        "Jobs per day that needed target-find retries, had a camera voted invalid, or hit the correction iteration limit.",
        "Low, with no spikes.",
        "A spike on one day: weather, lighting or a camera problem — cross-check the incidents card.",
    ),
    "quality": (
        "Average detection confidence of the camera service per job.",
        "Steady; a sudden drop means worse images.",
        "Lens cleanliness, lighting and camera focus.",
    ),
    "cameras": (
        "How often each of the 4 cameras was outvoted as invalid in the period.",
        "Roughly equal bars.",
        "One bar far above the others: clean that camera, check its aim, mounting and stream.",
    ),
    "det_health": (
        "Hourly stale-frame warnings and stream-open failures from the camera service.",
        "Near zero.",
        "Camera network switch, cabling and video encoders; compare the times with the incidents card.",
    ),
    "stability": (
        "Hourly OPC UA reconnections and protocol errors between the vision system and the crane, and gaps of more than 10 minutes between jobs.",
        "Near zero.",
        "The network link to the crane PLC; job gaps can also be restarts or crane maintenance.",
    ),
    "place_daily": (
        "For one crane, how each day's place jobs ended: ok, the AI failed at gantry height "
        "or at fine-positioning height, or the container later needed a reseat. Hoisting "
        "interruptions are left out. Number under the date = jobs counted.",
        "'ok' bar high, failure bars near zero.",
        "fail_coarse: targets not found or the crane could not get aligned — cameras, lighting, crane "
        "positioning. fail_fine: fine alignment failed. fail_reseat: landing accepted but wrong — "
        "spreader, twistlocks, rail car.",
    ),
    "place_weekly": (
        "Place jobs per week (Monday start) by why they failed: "
        "detection error, uncertain targets, timeout (move limit + CCS timeout), reseat, other. "
        "Hoisting interruptions are left out; '(partial)' weeks are not fully in the period.",
        "'ok' high and the failure bars shrinking week to week.",
        "detection error / uncertain targets: lens cleaning, lighting, camera aim. Timeout: crane "
        "positioning and correction tuning. Reseat: spreader, twistlocks and repeat-offender rail cars.",
    ),
    # -------------------------------------------------------- overview ----
    "ov_jobs": ("All crane moves (picks + places) the vision system handled in the period.",
                "Follows demand — volume, not quality.",
                "A drop on a working day can mean missing logs — see the recommendations."),
    "ov_picks": ("Pick jobs (container lifted off a rail car).", "Follows demand.", "—"),
    "ov_places": ("Place jobs (container landed on a rail car). Reseat % is measured against these.",
                  "Follows demand.", "—"),
    "ov_reseats": ("Place jobs that completed but were later flagged for a reseat — the container "
                   "had to be put down again.", "Low.",
                   "Landing alignment, twistlocks/castings, and repeat-offender rail cars."),
    "ov_reseat_pct": ("Reseats ÷ places — the report's headline quality number.",
                      "Low and falling; compare cranes in the table below.",
                      "The recommendations point at the crane, rail cars, container size or hours driving it."),
    "ov_other_faults": ("Jobs that neither completed ok nor ended as a reseat: hoisting interruptions, "
                        "move limit, detection errors, uncertain targets, CCS timeouts, other.", "Low.",
                        "The summary table splits them by cause."),
    "ov_other_fault_pct": ("Other faults ÷ jobs.", "Low and stable.",
                           "Which cause grew — see the trend chart and summary table."),
    "ov_trend_reseat": ("Reseat % per day/week/month, per crane (coloured) and for the cranes in view "
                        "(black). Weeks start Sunday as in the legacy report.",
                        "Lines low and close together.",
                        "A crane drifting above the others — compare with the software timeline."),
    "ov_trend_faults": ("Other faults per period, stacked by cause, from the job-level data.",
                        "Short bars.", "The tallest colour is the cause to work on first."),
    "ov_hourly_bar": ("Reseat % for each hour of the day across the whole period.",
                      "Flat across the day.",
                      "A peak at night or at shift change — lighting, weather, handover."),
    "ov_versions": ("Which software version each crane ran, from the crane logs.",
                    "Upgrades followed by equal or lower reseat % and other fault %.",
                    "See 'Upgrades — same crane, before vs after' under 'More detail': each upgrade is judged on "
                    "its own crane, against what the other cranes did over the same weeks."),
    "failure_causes": (
        "The most frequent reasons among all flagged jobs.",
        "Short bars.",
        "Tackle the longest bar first — it removes the most problem jobs.",
    ),
}

LABELS = ("What it shows", "Good looks like", "If it's bad, check")
