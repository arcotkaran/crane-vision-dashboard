# Case study

The project in STAR form: situation, task, action, result. Numbers come from the
synthetic demo in this repository, not from a live site.

## The project in one paragraph

I built a dashboard that turns logs from AI-guided cranes into a clear answer on
whether a software upgrade helped. It parses raw logs into DuckDB, compares each
crane with itself before and after an upgrade, and says when there is too little
data to decide. The results can be shared as one offline HTML file.

## 1. Making upgrade decisions trustworthy

**Situation.** Vision-guided cranes received software upgrades at different times.
Comparing average fault rates per version was misleading, because the cranes
themselves perform differently.

**Task.** Show which version works best in a way a non-statistician can act on,
without overstating what the data supports.

**Action.** I compared each crane before and after its own upgrade and subtracted
the change seen on the other cranes over the same weeks. I set minimum sample
sizes and durations, added a "too early" state, and reduced the page to a verdict,
three KPIs and a few tables.

**Result.** In the demo, a release candidate seems to have barely helped: 15.4 %
reseats against 16.7 % before. It ran only on the worst crane, and the same-crane
comparison shows that it cut reseats there from 27.1 %. The dashboard then recommends the final release, which is
better by design, and labels the result tentative.

## 2. Turning raw logs into reliable data

**Situation.** The evidence was spread over rotating text logs, a camera-service
log and an older spreadsheet. Some outcomes appeared hours after the job ended.

**Task.** Produce one consistent record per job and keep it up to date without
manual work.

**Action.** I wrote a parser that follows each job from trigger to close and
decides the cause from the stage where it ended. A watcher imports new log bundles
safely and refreshes the database in one transaction. Imported history fills the
period before the logs begin.

**Result.** The demo's 268,822 log lines become 8,509 job records in about 3
seconds. Together with imported history, the dashboard covers 32,607 jobs.

## 3. Sharing results without a server

**Situation.** People who needed the results could not all reach the machine
running the dashboard, and screenshots cannot be filtered.

**Task.** Give them the same numbers and the same filters, offline.

**Action.** I ported the calculation to JavaScript and packed it with the data into
one HTML file. To stop the two versions drifting apart, I wrote a test that runs
both and compares every calculated field.

**Result.** One 5.8 MB file opens in any modern browser. All 561 tested views match
between Python and JavaScript, including daylight-saving days and empty ranges.
