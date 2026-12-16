# Freight Hub Roadmap

Forward-looking only. Completed work is in `docs/CHANGELOG.md`.

**Active initiative:** ETA - see [`docs/eta/ROADMAP.md`](eta/ROADMAP.md), phases E1-E7 (clean arrival labels, call kinds, baselines, destination + ETA).

**Cycle board:** see [`docs/cycle/ROADMAP.md`](cycle/ROADMAP.md).

**Rules that apply to every phase:**
- No synthetic data. All series from real AIS messages.
- No `Co-Authored-By` or AI attribution in commits.
- DuckDB single-writer: collector owns `ais_positions.duckdb`, analytics job owns `freight_analytics.duckdb`, crawler owns `vessel_registry.duckdb`. The API writes nothing.
- Backend tests: pytest + TestClient + seeded temp DuckDB. Frontend logic: vitest.
- Pre-commit hooks run ruff/format automatically.

---

## Next arc: from display to decisions (priority, ahead of Phases 4-6)

Audit of 2026-10-29: 9 pages, ~34k LOC, 716 backend tests, but almost all of it displays
positions and counts. The one real model (ETA: at 24-48 h to ports, 13.7 h median error vs 26.9 h
naive, out of time, on the labels of 2026-11-09) is buried in `/analytics`, two pages are frozen, and the supply nowcast is not on the site.
Same arc as energy ROADMAP Phases 90-93, sharing its forecast ledger.

## Phase 10 - Derived job footprint (priority: next, before any new ETA phase)

10.1 (per-stage memory tracing) and 10.2 (scoring copies) done 2026-12-10, see CHANGELOG. What
they showed: 7c's process peaks at ~2.3 GB on its own; the nightly cgroup reaching its 5 GiB cap
(2026-12-10: peak = cap, 209 MB swapped) is mostly page cache from re-reading the whole 5 GB AIS
history in 7b (~35 min) and 7c (~16 min) every night. Both re-reads grow with calendar time
(7c 860 s on 11-30, 1038 s on 12-09), so the remaining work is to stop re-reading what has not changed.

- [ ] **10.3 Incremental label mining (7b).** `mine_arrivals` deletes every arrival and re-mines
      from `_HISTORY_FLOOR` nightly (`eta_labels.py:648`), though it takes `history_since`. Re-mine
      only from the last mined day minus a lookback that covers the longest open episode, deleting
      arrivals from that point on. Three traps: open stop episodes span slice edges (the miner already
      carries them across chunks; seed its state from the lookback), the laden flag uses each vessel's
      all-history max draught, which moves (decide: freeze at mining time, or re-flag cheaply in SQL),
      and any change to the arrival rules needs a full re-mine: keep `--full-remine`, and store a
      label-rules version in `meta_watermark` that forces one when it changes. Test: incremental output
      frame-identical to a full re-mine over a seeded multi-day world (the `test_eta_mine_chunking.py`
      pattern).
- [ ] **10.4 Incremental samples (7c).** Same shape: rebuild `eta_samples` only for arrivals that
      10.3 added or changed, keep the rest. The two whole-table finalisers (`_backfill_route_methods`,
      `_refresh_dest_queue`) already run in SQL on persisted rows and stay global. Scoring still reads
      the full table; with 10.2 done it is the only full-size frame.
- [ ] **10.5 Verify and document.** Two nights of journal after 10.3-10.4: the per-stage
      `peak RSS` lines and `MemoryPeak`, against the 2026-12-10 CHANGELOG figures. Then CHANGELOG
      and the batch-jobs section of `backend/CLAUDE.md`.
- [ ] **Read the first traced night (2026-12-11 03:20).** Confirm the 7b peak RSS and that 7c's
      matches the scratch measurement (~2.3 GB); if 7b dominates, its fix comes before 10.4.

## Phase 7 - Credibility fixes [COMPLETE 2026-10-29]

## Phase 8 - ETA as the headline, scored live

Moved to [`eta/ROADMAP.md`](eta/ROADMAP.md), phases E1-E7. If the API's ledger read gets
slow at volume, add a SQL aggregate loader in market-data instead of pulling every scored row.

## Live map: real position age

- [ ] The map, fleet and port pages age vessels by `live_positions.updated_ts`, which is the collector's
      write time, so a silent ship reads as current for hours. On 2026-12-12 at 11:11, 1,112 of 5,154
      vessels had not been heard for over an hour. Add `pos_ts` to `live_positions` (market-data
      collector) and base `fresh_cutoff` / `stale` / `age_minutes` on it.

## Phase 9 - Daily brief and live signals

Remaining: tune `analytics/brief_alerts.yaml` from the first weeks of digests, plus the two items below.
- [ ] Coverage from `pos_ts`: the brief measures coverage from the hourly fleet density (vessel-snapshots).
      Carried-forward rows before 2026-11-02 count as heard, so a thin hour is detected by the restart's
      refill, not by the vessels it never heard. Once `pos_ts` history is long enough, have the build
      write a per-hour fresh-vessel count and gate on that.
- [ ] Supply nowcast (`research/supply-nowcast`): finish Phases 2-5, then wire it in as a tab
      only once its history is long enough to score, logging each reading to the ledger.
      Current blockers to fix first: latest reading unreliable (panel ends at each vessel's
      last observed day), DWT coverage 15.1%, 63% blank destinations.

## Phase 4 - Stretch: deck.gl WebGL layer, density heatmap, live push (OPTIONAL)

Only worth doing if the Leaflet map feels like the performance bottleneck. Everything renders on the visitor's GPU.

- [ ] `deck.gl-leaflet` `ScatterplotLayer` replacing the marker rendering path in `VesselLayer.tsx` (keep Leaflet basemap + popups via picking). `HeatmapLayer` density toggle. Keep the old canvas path behind a flag until clustering + heading arrows reach parity.
- [ ] Trails as a `PathLayer`; optionally `TripsLayer` animation for the selected vessel's last 24h.
- [ ] Optional SSE: `GET /api/stream` (`StreamingResponse`, changed vessels every 15s). `proxy_buffering off` in `nginx-freight.conf`. Only if dead-reckoning feels insufficient.
- [ ] Bundle check: deck.gl is heavy - confirm `npm run build` chunk sizes stay reasonable.

---

## Phase 5 - Global Fishing Watch data: fill the gaps our terrestrial AIS cannot see

Access is in place and probed (CHANGELOG 2026-10-29). Rules specific to this source:
token backend-only, GFW data cached in its own DuckDB (`gfw.duckdb`, owned by its
fetcher, read-only from the API), "Powered by Global Fishing Watch" on every surface
that shows it, and GFW numbers labelled as GFW, never merged into our own AIS counts.
They come from a different receiver network and a 3-5 day lag.

- [ ] **5.1 Fetcher.** `registry/fetch_gfw.py`: daily timer after the MST crawl, with
      `OnFailure=alert-email@%N.service`. Pulls `/4wings/report` per configured
      polygon (start with Hormuz, then Bab-el-Mandeb and Suez), for AIS presence
      (`cargo`, daily distinct MMSI) and radar presence (per pass, matched vs
      unmatched). Re-pull the trailing 10 days each run, because GFW backfills late
      passes. Serialise requests (one concurrent report), retry on 524 via the
      last-report endpoint. Tests: response parsing, pass grouping, idempotent upsert.
- [ ] **5.2 Hormuz on `/cycle`.** A `live` signal in `cycle_signals.yaml` from GFW AIS
      presence (daily cargo count, 7-day mean), with a threshold and falsifier like
      every other tile. The radar count is shown only for full-coverage passes on the
      6-day orbit repeat, never as a daily line. This replaces the "no AIS coverage"
      gap note with a stated-lag reading.
- [ ] **5.3 Tanker/bulk split.** Classify the GFW MMSIs that GFW calls `cargo`:
      join to PG `vessels` first, then GFW vessel identity (`/v3/vessels/search`,
      cached once per MMSI, a few hundred requests). Ship the split only if more than
      80% of daily presence gets classified. Otherwise it stays `cargo` with that
      reason stated.
- [ ] **5.4 History for baselines.** Backfill GFW AIS presence for the Suez and Hormuz
      polygons from 2023 to give the transit tiles a pre-2026-06-09 baseline, charted
      next to our own index, never spliced into it.
- [ ] **5.5 Vessel panel: AIS-off events.** `public-global-gaps-events` (12h+ gaps
      starting 50+ nm offshore) per vessel, fetched on demand through the backend and
      cached, shown next to the Equasis/OFAC facts as an observed event, not a risk
      score.
- [ ] **5.6 Dark-vessel indicator (research first).** Unmatched radar detections at
      Hormuz/Bab-el-Mandeb, with a length cut if the per-detection data carries one
      (unconfirmed). Do not publish until the small-craft share is measured; until
      then it is a research note, not a tile.
- [ ] Revisit after 5.1-5.2: whether GFW port visits (all vessel types) can serve as
      arrival labels for `research/supply-nowcast` and as a cross-check on MST port calls.

---

## Phase 6 - Waterway drought: Panama Canal and Rhine draught constraints

Low water cuts what a ship or barge can load. That is a freight-supply shock: Panama
transit caps in 2023-24, and Rhine barge surcharges for coal and oil products to
Germany/Switzerland. It belongs on `/cycle` as a watched signal with a threshold and a
falsifier.

- [ ] **6.1 Rhine at Kaub.** Daily discharge and gauge level from PEGELONLINE (WSV,
      open REST, no key; station `KAUB` answered 2026-10-29). The REST API serves recent
      data only, so store daily from day one. Find the long history (BfG/GRDC) before
      stating any percentile, and leave the percentile out until it exists.
- [ ] **6.2 Gatun Lake level.** The Panama Canal Authority's published daily lake level and
      draft restrictions. Verify the source is machine-readable before committing. If it
      is not, it becomes a `registered` tile, not a scraped one.
- [ ] **6.3 Leading indicator.** SPI-3/SPI-6 over the Rhine and Gatun catchments via
      `climate-indices`, on ERA5 precipitation. This shares the precipitation ingest and SPI
      module with energy ROADMAP Phase 89, so build it once in market-data. Publish only if
      it measurably leads the level series.

---

## Phase 11 - Transit counts after the merge

Duplicates fixed 2026-12-14 (CHANGELOG). Against PortWatch, only Dover tracks real tanker traffic.

- [ ] Decide, strait by strait, whether our own count stays on the site. Candidates to withhold or
      replace with PortWatch (Phase 12): Singapore, Cape of Good Hope, Panama, Suez. Suez is already
      withheld on `/cycle` (2026-12-14), not yet on the analytics pages.
- [ ] "Bulk" covers every AIS cargo code, container ships included. Relabel it across the site, or
      separate real bulk carriers with the vessel registry.
- [ ] Check whether `anchored_episodes` readers count fragments too (same sliding window).

## Phase 12 - PortWatch chokepoint history

IMF PortWatch: daily transits for 28 chokepoints since 2019-01-01, tankers and dry bulk apart,
about a week late. Covers Hormuz. Overlaps Phase 5.1 to 5.4: decide which source does what first.

- [ ] **Blocker: licence.** Read PortWatch's own terms in a browser. The general IMF terms ask for
      attribution, and for permission for automated bulk download and commercial use. If unclear, ask.
- [ ] Repeat the 2026-12-14 comparison (CHANGELOG) with container ships removed from our cargo count.
- [ ] Fetcher and loader in market-data. Use the published CSV file: the query API shares a
      per-minute quota between all users and often answers 429.
- [ ] Hormuz and a pre-2026 baseline on `/cycle`, labelled PortWatch, never spliced into our AIS.
      State that ships with AIS off may be missing.

## Phase 13 - Rhine barge loading against the Kaub gauge

Uses the barges now filtered out as noise. No published AIS study found. In the month to
2026-12-14, 40% of 2,412 small vessels around Rotterdam changed their reported draught.

- [ ] **Kill test first:** do barges bound for the upper Rhine report shallower draughts when Kaub is
      low? Compare with barges that stay in the delta. No difference: stop.
- [ ] Separate inland barges from small sea-going ships before any figure.
- [ ] Limits to state: coverage ends at 5.5 E, and the August 2026 outage falls in the low-water season.
- [ ] If it passes: a loading index beside the gauge from Phase 6.1.

## Phase 14 - LNG arrivals checked against terminal stocks

Daily stocks for 35 European terminals (ALSI) are a truth series for detected LNG arrivals.

Kill test run 2026-12-16 (CHANGELOG): failed as locked, because Gate's stock rows run about two days
late; passes with that lag. Usable terminals: Gate and Zeebrugge.

- [ ] **Confirm on new calls only**, locked in `docs/lng/PREREG-arrivals-confirm.md`: calls
      from 2026-12-17 on, one look at 40 calls (about two months). Nothing below starts on a fail.
- [ ] Review the LNG-T3 dataset (2020-2024, CC BY 4.0, doi 10.5281/zenodo.17273526) for its
      draught and geofence method. Its cargo sizes assume full ships.
- [ ] If it is confirmed: forecast next-day send-out, against persistence.

## Phase 15 - Do strait transits lead tanker rates? (research)

PortWatch from 2019 against BDTI and BCTI. No study found. Needs Phase 12.

- [ ] Pre-register lags, test and baseline (random walk) before looking, and log it in `TRIALS.md`.
- [ ] Report with and without the 2026 Hormuz collapse, which could drive the whole result.

## Phase 16 - GPS interference alerts (research)

Several ships jumping from one area to almost the same point at once (arXiv 2602.16257, which uses
aisstream and gives no accuracy figures). We already detect single-ship jumps.

- [ ] Test it on our 10-minute snapshots, which no source covers. Publish nothing until
      false alarms are counted, and never name a cause: AIS alone cannot attribute one.

## Research still to do

- [ ] Searches lost on 2026-12-14: Panama transit queues and booking slots, Rhine barge freight rates,
      cargo size from draught, open-source AIS freight tools.

---

## Backlog (not yet phased)

Promote to a phase only with a written plan:

- **Owner/fleet dashboards:** aggregate analytics by owner (which owners' VLCCs are laden vs ballast right now); needs the registry join. Constraint: Equasis owner data is currently filled for only ~1,925 of 15,235 IMOs (~13%), so an owner view would be sparse until the crawler covers more of the live fleet.

- **A second AIS source (redundancy):** aisstream is a single point of failure and it
  has now failed twice - zero vessels from 2026-08-05 13:31 UTC for over a day, then
  again from 2026-08-06 02:28 UTC for several days. The collector no longer
  *fabricates* data during an outage (CHANGELOG 2026-08-07) and the site now says so
  out loud (2026-08-09), but it still has nothing to fall back on.

  **Both free candidates are now ruled out, verified against their own terms**
  (2026-08-09, detail in [`docs/reference/landscape.md`](reference/landscape.md)):
  AISHub is contributor-only with no consumer tier and explicitly bans re-feeding
  public sources, and a receiver is not viable from Geneva anyway; Data Docked is
  credit-metered REST at roughly 42k credits/day for our basin coverage against a
  20-credit free tier, and does not return vessel type inline with positions.

  The requirement that eliminates most providers, and the first thing to check on any
  new one: **the feed must carry `ship_type` and dimensions**, or `classify()` cannot
  produce a segment and every segment-keyed surface breaks.

  What remains, in order of realism: (a) scope redundancy to the 13 chokepoints only
  and price a fixed-area plan (VesselFinder LiveData), rather than replacing a global
  firehose like-for-like; (b) a receiver hosted by someone within VHF range of real
  traffic, which unlocks AISHub legitimately for ~EUR 60 plus a standing favour;
  (c) national open feeds (Norway, Denmark, Finland) as an honest partial - about 3% of
  our rows, so a supplement and nothing more.


---

## Deliberately Not Building

- **Global AIS coverage:** terrestrial receivers make mid-ocean subscription useless; the 24 curated basins cover every chokepoint that matters.
- **Satellite AIS / paid data:** out of budget and against the free-source ethos. The exception is GFW's free, delayed, aggregated satellite AIS (Phase 5): it fills gaps on the board, and the live map stays terrestrial.
- **Destination-string geocoding:** the free-text destination field is garbage-in and stays an untrusted ETA target. (ETA *itself* is now a planned initiative, computed only to resolved chokepoint/port targets - see `docs/eta/ROADMAP.md`. ML gated on accumulated clean history; physics ships first.)
- **WebSocket bidirectional streaming:** SSE (Phase 4, optional) is sufficient for a read-only feed.
- **Backfilling history:** impossible for our own AIS; charts of our own data honestly start at their collection date. GFW history (Phase 5.4) is a separate, labelled series beside them, never spliced in.
- **Per-visitor accounts/auth:** public showcase.
- **External sanctions lists ingestion:** risk scoring uses only owned data and public registry facts; matching named sanctioned entities is a legal-grade exercise this project should not pretend to do.
- **Aggressive Equasis crawling:** one request per 6-10s with a per-run cap, full stop. Do not rotate accounts or evade blocks.
