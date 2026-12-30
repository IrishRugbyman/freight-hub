# Roadmap: ETA

Forward-looking only. What was built, tried and decided is in `docs/CHANGELOG.md`.

Phases A-G (ground truth, sea routes, physics, ML, serving, scoreboard, gated retrain) [COMPLETE 2026-09-10]

## Goal

An ETA whose claims hold up against observed arrivals: right about where a vessel is going,
right about when it gets there, and measured live against the baselines a sceptic would ask for.

## Where it stands (2026-11-09)

- **Port labels are clean but incomplete.** Against MyShipTracking, precision rose at nearly every
  port (Rotterdam 90%, Zeebrugge 96%), and recall is limited by what AIS hears in port (Le Havre
  12%). Dunkerque LNG (25%) and Algeciras (36%) stay weak: stops there may be waiting, not calls.
- **Out of time, the model wins beyond 24 h and loses below 12 h.** At 24-48 h to ports it is 13.7 h
  against 26.9 h naive, at 6-12 h 5.2 h against 3.7 h.
- **The published live record restarted at `_LEDGER_EPOCH`** and needs weeks of arrivals.
- **The published record counts only calls for ships heard within the hour at issue.** The
  2026-12-12 signal rule was applied to the earlier calls instead of restarting the record.
- **ETAs are logged and scored once a day**, by the 03:20 derived pass. The site shows an hourly
  recomputation that is not logged, until the locked test of 2027-02-08 has run.

## What the literature and vendors allow us to claim

Reviewed 2026-11-09, 10 papers (7 in full text) and the main vendors. Vendor figures are self-reported.

- Known destination, port approach: about 3-7 h mean error, mostly using port-call or pilotage data
  that we do not have.
- The usual baseline is the crew's reported ETA. Learned models beat it by 17-55%, mainly at long
  lead. In one global study the captain was better in the last 3 days.
- No paper found compares learned models with speed/distance by lead time, reports error when the
  destination is inferred end to end, or evaluates vessels that never arrive.
- Free terrestrial AIS will not match vendors at 5+ days out. That is not a goal here.

## Rules for every phase

- No synthetic data. Fixtures inside tests only.
- Out-of-time splits only, grouped by voyage. A random split is never quoted.
- Every accuracy figure sits beside its baseline on the same calls and the share of calls that arrived.
- Ledger rows are never edited. A definition change restarts the published record, unless the new
  definition reads only what was known at issue: then it is applied to the earlier calls.
- The API writes nothing. New tables come from the batch job.

Phase E1 - Clean ground truth [COMPLETE 2026-11-09]

## Phase E2 - Separate what is being forecast (awaiting live arrivals)

*Goal: a guess and a destination call are never scored together.*

Built: call kinds, reported-destination mining and logging, the `/eta` split. Remaining:

- [ ] Confirm from the 03:20 passes that reported-destination calls log, score and expire sensibly,
      and that the derived job stays inside its 5 GB cap.

**Done when:** each kind has its own arrival rate and error figures once it passes the 30-arrival floor.

## Phase E3 - Baselines and honest scoring

*Goal: know whether the model adds anything, on terms a reviewer would accept.*

- [ ] Score the crew's reported ETA beside the model: for each call, the last `ais_snapshots.eta` at or before issue
      (stored from 2026-12-22, `analytics.reported_eta` gives it a year). Calls the gate's locked test covers wait until
      it has run on 2027-02-08. Decide first what to do with times already past at issue.
- [ ] Log a route-aware baseline, sea-route distance over trailing speed, beside great-circle naive.
- [ ] Publish a paired comparison on identical calls: model minus each baseline, with a bootstrap
      interval resampled by voyage.
- [ ] Report by true lead and by one shared predicted lead (physics), so every model is compared
      on the same calls. `eta_oot` today buckets each model on its own prediction, so its
      by-predicted rows are not comparable across models.
- [ ] Report out-of-time error on vessels never seen in training beside the current split, with distance / speed on
      the same calls (arXiv 2609.25827: shared vessels made some trajectory models look 23-30% better).
- [ ] Quantify the arrival-only bias: compare model and naive error across arrival-rate strata.

**Decision gate taken 2026-12-13** (`backend/app/static/eta_gate.json`): the model is served in four
cases and distance / speed in the rest, with no time given from 48 h. Both its numbers and its
choice of statistic were settled on the same calls, so the test that counts is the locked one in
[`PREREG-gate.md`](PREREG-gate.md):

- [ ] **On 2027-02-08, once:** run that test on calls issued 2026-12-14 to 2027-01-31 and apply it.
      Read [`PREREG-gate-amendments.md`](PREREG-gate-amendments.md) first.

## Phase E4 - Serve what wins

*Goal: every served cell is the best measured option.*

- [ ] Promotion in `eta_champion_map` requires beating the best baseline out of time, not physics alone.
      Since 2026-12-13 `eta_gate` overrides it where the chain lost to distance / speed live.
- [ ] **On 2027-02-08, after the registered test:** score `recent_p50_h` and its range on the logged calls beside the gate and
      distance / speed, by part (old feed, new feed). Where it wins on the new feed, it becomes what the ledger logs as served.
- [ ] After the locked test of 2027-02-08: log the hourly ETAs too, or a sample of them. Several calls
      for one arrival are not independent, so the score must count ships, not calls.

**Done when:** no served cell loses to a baseline on the live ledger.

## Phase E5 - Destination and ETA together

*Goal: a usable answer when the destination is unknown or wrong.*

Chance of arrival beside each ETA, its calibration, and the end-to-end error are published
[COMPLETE 2026-12-14]. Remaining:

- [ ] Publish the calibration of the logged `p_arrive` on live calls beside the walk-forward, once 30
      calls per band have passed their deadline (from about 2026-12-28). Then refit
      (`python -m analytics.eta_arrival_prob`) if it has drifted.
- [ ] **Switch on the ranked port list**, after the gate's locked test has run on 2027-02-08. It has run nightly in shadow since
      2026-12-22, with satellite port visits since 12-24 (`analytics.port_list_nightly`). Before `SERVE_PORT_LIST = True` and an API restart:
      `python -m analytics.port_list_nightly --score` on the saved lists (first port right near 80%, chances that come
      true); show chances with `formatChance` in `VesselDetail.tsx`, and "not heard by our AIS" where a port has none; check that
      "reroute?" still means something when the next stop is only for bunkers. Any figure on the page comes from the saved
      nights.
- [ ] Measure how fast the ranker ages: score the frozen fit week by week on nights from 2026-12-14, after 2027-02-08.
- [ ] The time from 24 h out: with the right port known, the median error is still about 20 h at 24 to 48 h.

## Phase E6 - Independent labels and coverage

*Goal: measure label quality with data the miner did not produce.*

- [ ] **Blocked:** MyShipTracking answers 403, no data since 2026-09-26, timer off. Labels after that date need another
      source (GFW port visits below), so settle that before the next item.
- [ ] Publish the MyShipTracking precision and recall per target as a recurring check, and use it to
      separate anchorage from berth and flag weak ports (Dunkerque LNG, Algeciras).
- [ ] **Port visits from Global Fishing Watch** for the ports AIS does not hear (tested 2026-12-22, CHANGELOG: 77% of the ships
      that reported such a port are found there, about 4 days late).
      The nightly fetch and the next-port list with visits run in shadow since 2026-12-24 (locked test passed, CHANGELOG). Remaining:
      - [ ] Once the list is served: a "Powered by Global Fishing Watch" link wherever it shows (CC BY-NC 4.0, non-commercial only). Use on this free
        public site is allowed, confirmed by the owner on 2026-12-24.
      - [ ] The stated chances are too low from 50 to 80%, so none is shown for ports we cannot hear. Recalibrate, then judge that under a new lock.
      Never use a visit's start as an arrival time, and keep the visits apart from our own stops wherever they are shown.
- [ ] Add coverage boxes for the highest-value unobservable ports (Hamburg, Wilhelmshaven, Milford
      Haven), if the collector's subscription allows it.

- [ ] **After 2027-02-08, not before** (it changes which ETAs are issued): the collector should remember each ship's
      type, length, destination and ETA across a restart. The nightly backup stops it at about 02:30, and a ship is only
      saved again once its next static message is heard: 6,084 ships before, 1,505 at 02:45, about 3,400 when the
      03:20 ETAs were issued, 5,710 at 13:45 (2026-12-21).
- [ ] **After 2027-02-08, not before** (the locked test scores by today's rules), from the audit of 2026-12-22:
      settle a strait passage only once the ship has left the ring; leave out ships that stop inside it; let a ship
      that stays around a port have more than one arrival.

## Phase E7 - Congestion features

*Goal: model the wait, the part speed and distance cannot see.*

- [ ] Point-in-time anchorage queue depth per target as a feature, with an ablation out of time.
- [ ] Weather (ERA5) only if queue features earn their place first.

## Build order

| Phase | Depends on | Sessions | New data |
|---|---|---|---|
| E2 Separate calls | - | 1, then live data | `call_kind` in ledger JSON |
| E3 Baselines, scoring | E2 | 2, then 30 days of live data | route baseline |
| E4 Serve what wins | E3 gate | 1-2 | none |
| E5 Destination + ETA, what remains | live calls | 1 | none |
| E6 Independent labels | - | 1-2 | none (MST), GFW later |
| E7 Congestion | E4 | 1-2 | queue feature in `eta_samples` |

## API changes

| Route | Phase | Change |
|---|---|---|
| GET /api/analytics/eta-ledger | E2, E3 | slices by `call_kind`, baseline columns, paired comparison |

## Deliberately not building

- **Paid or satellite AIS.** Coverage gaps are stated, not bought around.
- **Matching vendors at 5+ days out.** Not achievable on this feed.
- **Berth scheduling.** Needs terminal data we do not have. The arrival is the first stop.
- **Backfilling the ledger or editing its rows.**
- **Trajectory deep learning** before E3 shows where a better model would pay.
- **Trusting raw destination text.** Only resolved ports with observed arrivals are ETA targets.
