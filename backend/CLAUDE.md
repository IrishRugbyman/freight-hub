# CLAUDE.md - freight backend

Layer 5 of the hierarchy. Assumes `~/quant/freight/CLAUDE.md` (data flow, deploy, crawler
cautions, cycle board rules) has already been read; this file covers only what is specific to
`backend/`.

## Shape of the tree

```
app/          FastAPI service. main.py builds the app (middleware + router registration only);
              routers/ holds the 87 GET endpoints, one module per page or analytics area;
              schemas.py (~1.7k lines of pydantic response models); shared helpers in
              common.py / live.py / ports.py; per-domain modules (cycle, fleet, feed, equasis,
              myshiptracking) + runner_*.py bridges into research/ projects.
analytics/    Hourly batch job (build.py) and the True ETA / destination-predictor stack.
              Writes freight_analytics.duckdb. Not imported by the API except via serving modules.
registry/     Daily crawlers (Equasis, MyShipTracking, ITU MARS, OFAC) + risk scoring.
              Write vessel_registry.duckdb / mst.duckdb / PG vessels.
tests/        pytest, TestClient + seeded temp DuckDB. conftest.py owns every fixture.
scripts/pipelines/  One-shot pipeline-route ingest scripts (run by hand, not services); see its README.
data/         DuckDB files owned by the batch jobs. Never commit, never hand-edit.
```

### Where code goes

| Module | Holds |
|---|---|
| `app/main.py` | The `FastAPI` app, limiter, GZip, CORS, and the `include_router` list. No endpoints. |
| `app/routers/tracker.py` | `/api/vessels` (and `/search`, `/{mmsi}`), `/api/map/vessels` (what the page polls), `/api/chokepoints`, `/api/meta`, `/api/health`, `/api/stream` |
| `app/routers/replay.py` | `/api/replay`: the last 24 h of snapshots as changes only |
| `app/routers/vessels.py` | `/api/vessels/{id}/...` detail endpoints (track, state, voyages, Equasis, MST) |
| `app/routers/fleet.py`, `events.py`, `pipelines.py`, `cycle.py`, `research.py`, `brief.py` | one page each |
| `app/event_noise.py` | serve-time noise filters for stored `ais_events` rows (gap restart cohorts, loiters at ports, fake reroutes), shared by `/events` and the brief. Pure: no DB handle |
| `app/routers/analytics_*.py` | `/api/analytics/*`, split `fleet` / `risk` / `chokepoints` / `ports` / `cargo` / `eta`, mirroring the frontend's `routes/analytics/-*Cards.tsx` |
| `app/common.py` | freshness cutoffs, `valid_imo` / `str_or_none` / `iso` coercion, `haversine_nm`, `write_atomic` |
| `app/live.py` | the cached `live_positions` frame (`live_all`, `live_visible`, `query_live`), `covered_regions`, `feed_status` |
| `app/ports.py` | port + terminal reference data and destination canonicalisation. Pure: no FastAPI, no DB, so the batch job imports it too (`analytics/eta_labels.py`) |

A new endpoint goes in the router for its page, with its response model in `schemas.py`. A
helper used by one router stays private (`_name`) in that router; it moves to a shared module,
public, only once a second module needs it. Routers import shared modules, never each other.
`GET /openapi.json` is the contract: a refactor that moves code must leave it byte-identical.

## Hard rules

1. **The API never writes.** Every DuckDB handle opened from `app/` is `read_only=True`. The
   sole writers are the collector (market-data), `analytics/build.py`, and `registry/crawl*.py`.
   If an endpoint needs derived data, compute it in the batch job and read the table.
2. **All DB access goes through `app/db.py`.** `query()` for DuckDB (with the collector
   lock-retry), `pg_query()` for PostgreSQL `market_data`. Never `duckdb.connect` or
   `psycopg2.connect` inside an endpoint - `db.py` is what makes the paths env-overridable,
   which is what makes the tests possible.
3. **Market data is read through the market-data `loaders/` package**, not raw SQL against
   PG (quant-wide rule). `from loaders.freight import load_ais_dispersion` is the pattern.
4. **Placeholder parameter styles differ**: DuckDB uses `?`, PostgreSQL uses `%s` and
   `= ANY(%s)` with a Python list. Mixing them is the most common bug here.
5. Both `query()` and `pg_query()` **return an empty DataFrame on failure** rather than
   raising. Endpoints must handle `df.empty` explicitly and return an empty-but-valid
   response body; a missing DB is a normal state (fresh machine, collector not yet run).

## Freshness contract

`db.STALE_HOURS` (3, `FREIGHT_STALE_HOURS`) and `db.VISIBLE_HOURS` (24, `FREIGHT_VISIBLE_HOURS`)
are the two cutoffs. Beyond stale a vessel is "dark" and greyed; beyond visible it disappears.
Use `fresh_cutoff()` / `visible_cutoff()` from `app/common.py` rather than re-deriving a timedelta.

Both cutoffs apply to the time a ship was last **heard**. A query that filters on or shows recency reads
`FROM {LIVE_HEARD}` (`app/live.py`), which is `live_positions` with `updated_ts` replaced by `ais_snapshots.pos_ts`;
plain `live_positions` is only for looking up a name or an IMO. A basin counts as covered (`covered_regions`) when
ships were heard there on most days of the week, not when one was heard once. A strait in `common.TRANSITS_WITHHELD`
can have live ships but no published transit count, on the site and in the brief: the site shows IMF PortWatch
there (`app/portwatch.py`).

**Sanctions flags** (`registry/ofac.py`): an unreadable or near-empty OFAC list raises, the stored flags stay, and the
nightly crawl exits 1 after its fetches so the alert goes out. Never turn that into an empty set, which reads as
"all clear". By hand, without touching Equasis: `python -m registry.crawl --sanctions-only`.

**Risk scores** are recomputed for every registry ship at the end of each nightly crawl (`registry/rescore.py`), whatever
the crawl did: the 90-day events move every day, an Equasis page is read once in months. By hand, without touching
Equasis: `python -m registry.crawl --rescore-only` (3 s). GPS jumps are not scored (artefact of the old feed, 2,500 a
week in November and December 2026), a ship-to-ship transfer counts once per partner, and a single-ship owner is no
indicator (70% of the registry). Each night at most half of the fetches go to sanctioned ships without a page.

**Fleet page** (`app/fleet.py`): one SQL statement per answer over registry ships plus every sanctioned one; the live
ships go in as one JSON text (as arrays, psycopg2 alone took 0.15 s). A new filter is a field of `FleetFilters` and a
line of `_CONDITIONS`; the list, its menus, its CSV and their counts follow.

## Middleware and serving conventions

- `slowapi` limiter, 240/minute per IP, 429 JSON body.
- GZip above 2048 bytes (the vessels payload is 1.5 MB+ raw).
- CORS is an explicit allow-list: `https://freight.lbzgiu.xyz` + `http://localhost:5173`, GET only.
- **The API serves frozen results and imports no research code** (a test pins it).
  `/api/routes` reads `data/routes.json`, written every 6 h by `analytics/snapshot_routes.py`
  (`freight-routes.timer`); missing file = 503. `/api/dispersion` reads the committed
  `app/static/dispersion_default.json`: its inputs are a one-off licensed extract ending
  2025-12-15, so rerun `python -m analytics.snapshot_dispersion` only after a schema change.
- **A PostgreSQL outage is an error, not an empty registry.** `db.pg_query()` raises
  `PgUnavailable` (503 through `app.main`) when the server is unreachable, and lets any other
  SQL error through as a 500. The one endpoint family that survives an outage is the map:
  `live_visible()` catches it and serves dark vessels unnamed.
- **Lock fallbacks are age-capped.** `live_all()` / `live_visible()` substitute a cached
  frame for a locked read only while it is under `_LIVE_STALE_MAX_S` (300 s) old; past
  that they return empty, so a long lock reads as no data, never as old data.
  `/api/health` reads with `HEALTH_RETRIES` (10 x 0.3 s) and `feed_status()` caches a
  known answer for 30 s. Before 2026-10-29 health made three reads at the default 9 s
  budget each, so a held collector lock cost 27 s. The lock itself was the collector's
  per-row `executemany` writes (58 s per snapshot, 44 s per 90 s live cycle), made bulk
  the same day in market-data (`ais/collector.py`, ~0.2 s); a "gave up" warning in this
  journal now means a genuinely stuck writer, not routine contention.
- Writing any file at runtime uses `common.write_atomic()` (tempfile + `os.replace`).

## Batch jobs (systemd, unit files live in this directory)

| Unit | Cadence | Writes | MemoryMax |
|---|---|---|---|
| `freight-api.service` | always on, `:8003`, `Restart=always` | nothing | - |
| `freight-analytics.timer` | hourly, `--skip-derived`, then `--serve` | `data/freight_analytics.duckdb` | 3G |
| `freight-analytics-derived.timer` | 03:20 daily, full pass, then `analytics.eta_recent` | `data/freight_analytics.duckdb`, `analytics/models/eta_recent.json` | 5G |
| `freight-registry.timer` | 04:30 daily | `data/vessel_registry.duckdb` + PG `vessels` | - |
| `freight-mst.timer` | **off since 2026-12-12**: the site answers 403, no data since 2026-09-26. Back on: `sudo systemctl enable --now ~/quant/freight/backend/freight-mst.timer` | `data/mst.duckdb` | - |
| `freight-routes.timer` | every 6 h at :40 | `data/routes.json` | 1G |
| `freight-eta-retrain.timer` | Sun 01:10, gated | `analytics/models/eta_*` | 4G |
| `freight-dest-retrain.timer` | Sat 02:20, gated | `analytics/models/dest_*` | 6G |
| `freight-api-errors.timer` | every 5 min | `/var/lib/freight-api-errors/state.json` | - |
| `freight-port-list.timer` | 04:12 daily, in shadow; refits weekly | `data/port_list.duckdb`, `data/port_list/live.json` | 3G |
| `freight-gfw.timer` | 01:40 daily, port visits of Global Fishing Watch, newest 14 days | `data/gfw.duckdb` | 2G |
| `freight-brief.timer` | 06:30 UTC daily, `analytics.brief_email --send` | `data/brief_email_state.json` (reads the DB read-only) | 512M |

The four analytics/retrain jobs serialise on `flock data/.analytics.lock` (1 h wait). Every
batch unit alerts on failure through `OnFailure=alert-email@%N.service`: in the unit file for
`analytics-derived` and both retrains, via an `onfailure.conf` drop-in in
`/etc/systemd/system/<unit>.service.d/` for the other three (see `~/ops/README.md`). The
installed unit files are copies, except `freight-mst`, which is symlinked here: after editing
one, `sudo cp` it into `/etc/systemd/system/` and `daemon-reload`.

**5xx alerting.** `/api/health` reports on the process, not its endpoints, so UptimeRobot stays
green while an endpoint 500s (it did, for `/api/vessels`, on 2026-09-28). `freight-api-errors`
scans this service's journal every 5 min (`scripts/api_error_watch.py`) and exits 1 on a new
5xx signature (normalised path + status), which emails the failing requests and traceback
through `alert-email`. One email per signature per 6 h. Replay a window to test the chain:
write an older journal cursor into its `state.json` and `systemctl start` it.

**The analytics job is split hourly/daily and the split is load-bearing.** The hourly pass
runs the incremental detectors only (6m31s, 962 MB); the daily one adds the
ETA/destination stages 7b-7g (19 to 26 min on 2026-12-18 to 12-21, of which 12 to 18 min were ML scoring,
since cut to about 3 min; process peak 3.5 to 3.9 GB. Each stage logs its own `peak RSS` line through
`analytics/memtrace.py`). Run as one job
on an hourly timer it ran back to back and the box was never idle. Do not fold them back
together, and do not move the derived stages onto a shorter cadence without re-measuring:
each run overwrites the last, so only their final state matters.

**When the AIS feed is down at 03:20** (under `eta_serving.FEED_MIN_HEARD` vessels heard in the
hour), the pass keeps the last ETAs (48 h at most), sets `eta_serving_deferred` in
`meta_watermark`, and `--serve` issues new ones after the first hourly pass that finds the
feed back. It must stay its own process: inside the hourly pass it ran past the 3 GB cap.

**On an ordinary hour `--serve` recomputes the ETAs the site shows** (`run_hourly_serving`, with
`refresh=True` down to `eta_serving.run_in_conn`). It reuses the two slow inputs the nightly pass
stores in `eta_serving_inputs` (`analytics/eta_inputs.py`, 36 h at most) and **must never log to the
forecast ledger**: the locked test of `docs/eta/PREREG-gate.md` is defined on one set of calls a night.

**Check `systemctl list-timers 'freight-*'`, never only the service status.** Until
2026-08-16 each timer carried `Requires=` on its service, so stopping a hand-run job also stopped
its timer, and three sessions left the timer inactive without noticing. `~/ops/fix-timer-requires.sh`
removed those lines (verified 2026-09-28: no freight timer requires its service); keep them out,
since `Unit=` already defaults to the same-named service.

`analytics/build.py` is incremental off a `meta_watermark` row with a 6 h overlap, idempotent
(`INSERT OR REPLACE`), and writes to `freight_analytics.new.duckdb` before an atomic rename, so
the API keeps reading the live file through the whole ~5-10 min build. `--reset` wipes the
watermark and reprocesses all history. Preserve all three of those properties in any change.

**The snapshot window is loaded into one DataFrame**, so window width is the job's memory
driver. It was OOM-killed three times in Jul 2026 (4.0-5.0 GB on a 7.6 GB box) and could not
self-recover: a dead run stops advancing the watermark, so the next run reads a larger window
and dies sooner. Recover a backlog with bounded passes, then one full run:

```bash
.venv/bin/python -m analytics.build --max-window-hours 48 --skip-derived   # repeat until clear
.venv/bin/python -m analytics.build                                        # final, with 7b-7e
```

`--skip-derived` skips `_run_derived_stages()` (7b-7e: ETA labels/samples/serving, destination,
drift). Those ignore the watermark: 7b and 7c resume from their own saved state (below) and
scoring reads the whole sample table, so they dominate the footprint; only their final state matters, so intermediate passes skip them. It is now also the
hourly unit's normal mode - see the split above.

**7b and 7c resume from a saved state (2026-12-17).** 7b keeps each target's open approaches and
last positions as of the last midnight in `eta_mine_state`; 7c records built arrivals in
`eta_samples_built`. Never replace this with a lookback window: approaches stay open for up to 94
days. Both hash the source of the functions they depend on, so editing one triggers a full rebuild
on the next night (~50 min); **a new helper or constant that changes the output must be added to
`_rules_id` or `_sample_rules`**, or old rows keep the old rule. `--full-remine` forces a rebuild.
AIS reads here go through `eta_labels.read_ais`, which raises on a locked store: an empty answer
taken at face value would lose those ships for good. Equality with a full build is pinned by
`tests/test_eta_mine_resume.py`.

**Watch for the ratchet, because it has appeared twice in different places.** A window whose
lower bound is a *minimum over accumulated history* grows by a day for every day the collector
runs, even when the work per item is bounded. It killed the watermark loop in Aug 2026, and it
was independently sitting in `eta_backtest.build_samples`, which took `min(arrival_ts) - 72h`
over every arrival as its scan bound and so loaded all 25.2M snapshot rows to use 72-hour
slices of them. That one is fixed by chunking (`_TRACK_CHUNK_DAYS`), with a test asserting the
chunked output is frame-identical to the unchunked. A third instance was `eta_labels.mine_arrivals`
(whole-history bbox load per target, OOM-killed the daily job on 2026-10-31 and 2026-11-01 after
`zone:rotterdam`); it now reads `_MINE_CHUNK_DAYS` slices with the ring cut in SQL and carries
open episodes across slice edges (`tests/test_eta_mine_chunking.py`). If a stage's memory grows with calendar
time rather than with workload, look for this shape first.

Stage 7c (`eta_samples`) had a fourth kind of growth, plain over-holding: the whole ~6.6M-row
table was built as one frame, `copy()`-ed for route enrichment and persisted from a third copy
(4.88 GB peak, 2406 s on 2026-11-02). It now streams: `eta_backtest.iter_sample_chunks` yields
one `_TRACK_CHUNK_DAYS` slice at a time (built columnar, not a dict and six `.iloc` per row),
`eta_samples._stream_samples` enriches it against one shared `RouteCache` and inserts it at
once, and only `_SCORE_COLS` (label columns categorical) stay resident for the scorers. Two
values need the whole table and are finalised in SQL on the persisted rows afterwards:
`route_method` of unrouted rows (`_backfill_route_methods`) and canal `dest_queue_h`
(`_refresh_dest_queue`, after the staging is measured). Pinned frame-identical to the old
whole-frame pipeline, mutations included, by `tests/test_eta_sample_streaming.py`.

`MemoryMax` keeps an overrun a contained cgroup OOM rather than a global one that could pick
postgres or the collector as its victim: 3G hourly, 5G daily. Do not raise either without
fixing the underlying footprint - and note systemd's cgroup accounting reads roughly 1.17x
above `/usr/bin/time` RSS here, because it counts the page cache for the ~516 MB scratch copy,
so size caps against `MemoryPeak` rather than against an RSS measurement.

**Event noise.** What counts as a real `reroute` lives in `app/reroutes.py` (canonical port key,
AIS `@` padding cut, A->B->A flap window), shared by the detector, the risk scores and
`analytics/cleanup_noise.py`. `position_jump` (`spoof`) drops stale carry-forward catch-ups and
common-vector feed artifacts. Rows stored before the fix are purged by hand (dry run by default;
it also re-judges stored `gap` and `loiter` rows, see the next paragraph):
`flock -w 3600 data/.analytics.lock .venv/bin/python -m analytics.cleanup_noise [--days N] [--apply]`.

**Gap and loiter noise (2026-11-02).** `ais_snapshots` is the collector's in-memory vessel dict
written every 10 min and *never pruned*: a vessel that stops being heard is carried forward
bit-identical (same lat/lon/sog) until the collector restarts and empties the dict. So the last
snapshot row is not the last time a vessel was heard, and a restart (daily ~02:30 plus every
deploy) makes every not-yet-re-heard vessel vanish in one snapshot. Judged by last row, 99.5% of
stored gaps were those restart cohorts (thousands sharing one `start_ts` equal to a restart) and
`loiter` was stored once an hour per ongoing episode (the sliding 48 h window gives each pass a
new clipped start, hence a new id). The rules now, all in `analytics/detect.py`:

- **Fresh fix** (`mark_fresh`): a row whose position differs from the vessel's previous row.
  Last *heard* = the last fresh row; the carried-forward tail is ignored.
- **Gap** (`_assess_gap`): tracked (>= 6 fresh fixes in 48 h), silent >= 6 h since last heard,
  underway (>= 2 kn), inside its region box, well heard before (>= 50% fresh rows in the 6 h
  before), and the empirical coverage map agrees (`CoverageIndex`: >= 5 other vessels freshly
  heard within one 0.25 deg cell of the last fix **and** of where it would be 6 h on along its
  last leg, so a ship steaming out of range is not a gap). Same vessel quiet again within 24 h
  and 0.5 deg of the last silence is folded into the earlier event (`merge_refired_gaps`,
  `interruptions` in details), unless an STS/loiter of that vessel lies between (dark voyage
  needs both gaps). Open gaps close on a fresh fix only (`reappeared_gap_updates`), every pass.
- **Loiter** (`judge_loiter`): as before plus no waiting at a known port/anchorage
  (`analytics/waiting_zones.py`, the ETA target list + 10 nm), no episode where >= half the fixes
  declare moored/at anchor, no frozen single position. Ongoing episodes are one row
  (`merge_ongoing_events`: earliest id kept, span stretched, `merged` counts detections).
- `app/routers/events.py` applies the cheap parts at serve time to rows stored earlier (gap
  restart cohorts, loiters at ports, loiter re-detections); `cleanup_noise` removes them for good.
  Gaps already stored with the old definition have `start_ts` = the restart snapshot, not the
  last-heard time; new rows are marked by `others_heard` in details.

**Daily brief (2026-11-02).** `analytics/brief.py` is stage 7a of the build (every pass, guarded, ~1.5 s):
"what changed in 24 h" per chokepoint (transits), anchorage zone (mean vessels at anchor), region
(laden share) and event type, as a robust z against the same 24 h window on each of the previous 28
days (median + scaled MAD, floored sigma), written to `brief_runs` / `brief_items` and served by
`GET /api/brief`. **Coverage gates every item before any z-score**: it reads only `fleet_density`
(rows are per vessel per snapshot, so hourly totals are snapshots x vessels) for cadence and
vessel-snapshots, so a collector outage, restart or receiver gap is published as `coverage`, never
as a move; thin baseline windows are dropped; a region heard at < 0.25x or > 3x its usual level is
`coverage`; a series is only judged from the first date its definition is comparable (gaps: rows
with `others_heard`; `sts`: `COMPARABLE_SINCE`). Days on the ship feed before
`common.FEED_SINCE` are no baseline for a window on the current one (`drop_other_feed`). All thresholds are constants at the top of
`brief.py`. `analytics/brief_email.py` (+ `brief_alerts.yaml`, `freight-brief.service/.timer`) mails the
digest and once-per-episode alerts through Resend; dry run by default, `--send` to mail, sent-state in
`data/brief_email_state.json`. Not yet using `ais_snapshots.pos_ts` (ROADMAP Phase 9). Add a new brief
item by writing a `_*_series` function returning `ItemSeries` and a `MIN_DELTA` entry; tests seed
`tests/brief_world.py`, whose per-day counts wobble so the baseline MAD is never degenerate.

Per-account quotas on the crawlers are not tuning knobs: raising the Equasis rate locks the
account for 7 days, and MyShipTracking is anonymous but IP-rate-limited. See the root CLAUDE.md.

## The True ETA / destination stack

`analytics/eta_*.py` is a lettered pipeline and the letters are load-bearing (see
`docs/eta/ROADMAP.md`): `eta_labels` (A, ground-truth arrivals) -> `eta_routing` (B,
searoute distance with a persistent cache) + `eta_samples` (B, training table) -> `eta_physics`
(C, deterministic ETA + intervals) -> `eta_ml` (D, LightGBM quantiles) -> `eta_serving` (E, live
scorer) -> `eta_backtest` (scoring harness) and `eta_drift` (G, drift watch). Trained artifacts
and the champion map live under `analytics/models/`, which is **gitignored and not backed up**:
the weekly retrains regenerate it, and serving falls back to physics (ETA) or the heuristic
(destination) when it is absent. `eta_champion_map.json` decides, per (target_type, lead) cell,
whether physics or which ML training target serves (`raw` hours or `logratio` to physics), so
a model swap is a data change, not a code change.

**Predict with the ETA heads through `eta_ml._predict_in_tree_blocks`, never `booster.predict` on many rows.** At
8,000 trees the one-pass call is about 7 times slower (CHANGELOG 2026-12-21).

**The site shows `eta_recent` for ports under 48 h, and its ranges for ports and straits** (2026-12-30). It is
a small model refitted every night on the last 60 days, applied to the frame after `eta_gate`. Approaches to ports only the crews name are not in
`eta_samples`: `reported_rows` finds them in the hourly positions of the last 30 days, most of the 3.5 min a refit takes. The nightly
ledger call keeps the gate's numbers, with this model's beside them as `recent_*`: **never let them reach
`p50_h`, `low_h` or `high_h` before the locked test of 2027-02-08**. Without a model file, or with one older
than 7 days, the gate's ETAs are shown. `runner_eta.listed_twice` drops a port guessed from the course
when the crew reports the same one.

**`eta_gate` has the last word on what is logged** (2026-12-13). That chain is served only in the
(call kind, distance / speed lead) cases where it beat distance / speed on live calls; elsewhere
distance / speed is. The decision is committed in `app/static/eta_gate.json` (`python -m
analytics.eta_gate` rewrites it: do not, before the locked test of `docs/eta/PREREG-gate.md`
on 2027-02-08). Intervals are the 10-90% range of actual / served time over the last 200 arrivals
of the case. The chain's own estimate stays in the ledger as `model_p50_h`. From 48 h by
distance / speed (`eta_naive_h`) the site gives no time.

**A reported port is the one in the crew's latest message**, or the last they named within 6 h
(`eta_serving._reported_ports`, no saved state). Do not add a wait: the new port beat the old one however
recent the change (CHANGELOG 2026-12-14). Changing which calls are issued before 2027-02-01 needs a note in
`docs/eta/PREREG-gate-amendments.md`; never edit the hash-locked `PREREG-gate.md`.

**`eta_arrival_prob` says how likely the ship is to go there** (`p_arrive`, 2026-12-14): the chance that
AIS sees it arrive before the call expires. Added after the gate, it never changes or drops an ETA. A
ridge logistic fit committed in `app/static/eta_arrival_prob.json`, rewritten only by hand. Training and
serving share `features`, which may read only what was known at issue. `--end-to-end-only` rewrites the wrong-port
score and leaves the fit alone; its truth is `port_stops` (raw tracks), never the mined arrival tables. Not the destination predictor's
`prob`, which assumes the right port is on the shortlist.

**`port_list` ranks a ship's likely next ports, offline** (2026-12-22). Its tables may hold only stops and voyages known
at issue: a voyage still open at issue must never enter them (pinned in `tests/test_port_list.py`). `port_list_judge` was
run once under the hash-locked `docs/eta/PREREG-port-list.md`: do not edit either file, not even its formatting.
`port_list_nightly` imports them and runs in shadow (`data/port_list.duckdb`, own timer, no analytics lock); nothing serves it
until `runner_destination.SERVE_PORT_LIST` is on, after 2027-02-08. Since 2026-12-24 (`USE_VISITS`) it also learns from port visits
that only Global Fishing Watch saw (`port_visits`, hash-locked too), and needs `data/gfw.duckdb`. Where AIS hears no ship stop
(`next_ports.heard` false) `runner_destination` gives no chance: that condition of the locked test was missed.

**A cached route is only valid for the coordinates it was routed to** (`eta_route_cache.target_lat`,
`target_lon`). A rebuilt port table used to leave old distances behind. Baselines in
`analytics/baselines/*.csv` exist to be beaten - regenerate them only deliberately.

**What counts as an arrival.** A chokepoint arrival is the closest approach inside the capture ring.
A port arrival (`requires_stop`, `_ArrivalMiner`) needs a stopped spell in the ring: SOG at most 1 kn,
at least 2 h, at least 2 heard fixes, and is dated at the first stopped fix, so it can be an anchorage
before the berth. Fixes whose position did not change are ignored (carried forward by the collector).
Do not retune the 2 h without re-running the MyShipTracking comparison: 1 h and 3 h were tried on
2026-11-09 (CHANGELOG). Reported destinations (`eta_destinations.py`, table `eta_destination_arrivals`)
use the same miner, only for vessels with an open ledger call, and qualify only where AIS hears 10+
stopped vessels in the ring over 60 days. Their coordinates come from `analytics/data/unlocode_seaports.csv`,
built by `scripts/build_gazetteer.py`: never fill a missing coordinate from a same-name port.

**Forecast ledger.** `eta_predictions` is a snapshot; the history lives in PG
`market_data.forecast_ledger` (market-data `loaders/ledger.py`, guard in
`sql/forecast_ledger.sql`). `eta_ledger.py` logs each issued ETA (end of `eta_serving.run_in_conn`,
once per mmsi/target/approach/lead bucket) and scores it on arrival (stage 7g). Never raises, so a
PG outage cannot fail the batch. Rows are immutable once scored: fix a scorer bug by changing the
scorer, not by editing rows. Tests must never reach the live ledger: `conftest._no_live_ledger`
patches `eta_ledger._loader`.

**Out-of-time validation.** `analytics/eta_oot.py` (`ANALYTICS_DB=... python -m analytics.eta_oot
[--cutoff DATE] [--dry-run]`, run it with `MemoryMax=4G`, ~50 min) trains the weekly-retrain pipeline
(`eta_ml.train_and_evaluate(None, persist=False, samples=<pre-cutoff slice>)`, so nothing is saved
and `analytics/models/` is untouched) on arrivals before a cutoff and scores arrivals after it once:
naive, naive+route, physics (interval fitted pre-cutoff), `ml_routed` (the scoreboard's `ml` row) and
`served` (ML only in promoted cells). The AIS outage is detected as the largest observation gap and every
sample whose `[obs - 6 h, arrival + 24 h]` window touches it is dropped and counted; the canal staging
prior is re-measured from pre-cutoff transits. Result: `app/static/eta_oot.json` (committed, dated),
served by `GET /api/analytics/eta-oot`. Buckets under 1000 samples or 200 voyages are published as
withheld. The nightly scoreboard is not out of time (random half of the voyages for the baselines,
newest quarter for `ml`); do not quote it as such.

The destination predictor mirrors this: `destination_labels` (transition graph) ->
`destination_features` (candidates) -> `destination_predict` (heuristic + LightGBM reranker) ->
`destination_serving`, with `destination_resolver` mapping free-text AIS destination strings to
UN/LOCODE seaports.

## Tests

```bash
cd backend && uv sync --extra dev
.venv/bin/python -m pytest -q
.venv/bin/python -m pytest tests/test_eta.py -q          # single module
```

Fixtures all live in `tests/conftest.py`; add to it rather than seeding a DuckDB inside a test:

- `client` - temp `ais_positions.duckdb` with 5 known vessels (1001-1005, one deliberately stale)
- `empty_client` - points at a missing DB, for the "collector never ran" path
- `client_with_snaps` - adds `ais_snapshots` history
- `analytics_client` - adds a seeded `freight_analytics.duckdb` (transits, anchorages, density,
  vessel_state, events, eta targets/arrivals)
- `routes_snapshot` - points `ROUTES_SNAPSHOT` at a temp route matrix
- `static_dispersion_json` - seeds and restores the committed dispersion JSON
- `fleet` - builds collector-shaped `ais_snapshots` frames (heard tracks, carried-forward tails,
  bystander crowds) for the gap / loiter detector tests
- `single_threaded_lightgbm` (autouse for `test_eta*` / `test_destination*`) - patches
  `LGB_PARAMS["num_threads"]` to 1 per test; production stays `-1`. On a loaded box OpenMP
  workers waiting on each other made the two ETA modules take 712 s instead of ~15 s.
  `FREIGHT_TEST_LGBM_THREADS=-1` restores the production setting
- `tests/brief_world.py` (a plain module, not a fixture) - `new_db`, `seed_feed` / `seed_transits` /
  `seed_queue` / `seed_events` lay a deterministic AIS world around one `AS_OF` for the brief tests
- `setup_pg_vessels(monkeypatch, rows)` - serves registry reads from a PG **temp table** named
  `vessels`, which shadows `public.vessels` via search_path precedence

**Every new endpoint gets a test** (quant-wide convention: FastAPI services always get
integration coverage). Assert the empty-DB path too, not just the happy path. Pure logic in
`analytics/` (detectors, physics, resolvers) gets ordinary unit tests - that is what
`test_detect.py`, `test_eta.py`, `test_destination_*.py` already are.

The seeded fixtures make the suite real without touching live data; the no-synthetic-data rule
governs production analysis inputs, not test fixtures.

## Gotchas

- `scripts/pipelines/*.py` are one-shot scripts, not part of the service. They are run by
  hand and some hit slow external sources. **Any script that writes `freight_analytics.duckdb` must hold
  `.analytics.lock`** (`_analytics_db.connect_for_write`): the hourly job swaps in its own copy of the file and
  a write made meanwhile is lost without an error.
- `/api/pipelines`: twins in the registry are folded together by the hand-made list in `app/pipeline_catalogue.py`
  (never merge a system with its sections), and `routes_loaded: false` means the route file or the GEM table could not be read.
  Global Energy Monitor lines come from `loaders.gem_pipelines`; `app/pipeline_matches.json` (kept by hand) says which are ours:
  `gem` = the same pipeline, shown once; `sections` = only lends its route. An old route is drawn only if `pipeline_gem.plausible`.
  The body is kept gzipped: change `_send`, not the middleware.
- `data/*.duckdb` and `.env` are local state. Nothing in `data/` is reproducible from git alone -
  it comes back by running the batch jobs.
- `analytics/snapshot_*.py` reach into `research/` projects through `project_paths.project_dir(slug)`, which
  validates the slug against a fixed set. Add new research projects to `_SLUGS` there.
- **`live_positions.updated_ts` is the collector's write time, not the age of the position.** It
  re-stamps every vessel in memory on each write, and a restart (nightly at 02:30, for the
  backup) leaves the rows of vessels it has forgotten. The true time is `ais_snapshots.pos_ts`.
  Anything that extrapolates from a position must check `pos_ts`, as `eta_serving._load_live` does.
- **The crew's own ETA** is `ais_snapshots.eta`, raw "MM-DD HH:MM" UTC, from 2026-12-22. Read it with
  `analytics.reported_eta.parse_reported_eta`; over a quarter of those of ships under way are already past.
- Great-circle distance comes from `quant_lib.freight` (`haversine_nm`, `haversine_km`, `_vec`).
