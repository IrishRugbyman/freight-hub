# Roadmap: ETA

Forward-looking only. What was built, tried and decided is in `docs/CHANGELOG.md`.

Phases A-G (ground truth, sea routes, physics, ML, serving, scoreboard, gated retrain) [COMPLETE 2026-09-10]

## Goal

An ETA whose claims hold up against observed arrivals: right about where a vessel is going,
right about when it gets there, and measured live against the baselines a sceptic would ask for.

## Where it stands (audit of 2026-11-09)

- **Labels were wrong at ports.** An arrival was any closest approach inside the ring, so ships
  passing a port counted. At Le Havre 83% of "arrivals" were doing over 8 kn at closest approach.
  Fixed in code: a port call now needs a stop of at least 2 h inside the ring.
- **The first live record is void.** Of 7,818 settled calls, 6,522 expired, 2,466 of them on
  targets outside AIS coverage (35 of 96 targets can never yield an arrival). The rows stay in
  the immutable ledger, and the published record restarts at `_LEDGER_EPOCH`.
- **Live, on the calls that did arrive, the model lost to naive at every lead above 6 h** (median
  error at 24-48 h: 16.7 h against 7.7 h). This was on the old labels, and arrival-only scoring may
  favour naive, so the comparison has to be redone (E1, E3) before concluding anything.
- **The ledger holds only guesses.** It logs the nearest targets ahead of each vessel. Calls to
  the destination the crew reported are never logged, because those targets are not in `eta_targets`.
- **ETAs are issued once a day**, in the 03:20 derived pass, not hourly.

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
- Ledger rows are never edited. A definition change restarts the published record.
- The API writes nothing. New tables come from the batch job.

## Phase E1 - Clean ground truth (in progress)

*Goal: every model, backtest and score rests on arrivals that really happened.*

Port-call rule, ledger coverage filter, record restart and page text are in place. Remaining:

- [ ] After the next derived pass, compare arrivals per target with the prototype (2 h stop kept
      Rotterdam 85%, Antwerp 88%, Zeebrugge 25%, Dunkerque LNG 14%, Le Havre 9%) and confirm the
      job stays inside its 5 GB cap.
- [ ] Run `freight-eta-retrain` and `freight-dest-retrain` on the new labels, then a derived pass
      so the new models serve. `destination_labels` reads `eta_arrivals` too.
- [ ] Confirm `_LEDGER_EPOCH` is at or after the first pass serving the new models; move it if not.
- [ ] Re-run `analytics.eta_oot` and regenerate `analytics/baselines/*.csv`, then replace every
      quoted figure, including the 12.0 h against 29.3 h headline.
- [ ] CHANGELOG entry and commit.

**Done when:** a sample of 50 mined port calls, checked by hand against the tracks, shows real stops,
and no public figure predates the new labels.

## Phase E2 - Separate what is being forecast

*Goal: a guess and a destination call are never scored together.*

- [ ] Add `call_kind` to the ledger prediction: `reported_destination`, `candidate` or `passage`.
- [ ] Mine port calls at resolved reported destinations, using the same stop rule, and log those
      calls. Only ports with observed arrivals qualify.
- [ ] Stop serving ETAs to targets with no observed arrivals, or label them "not validated"
      (decision needed: inbound cards currently show them).
- [ ] Split `/api/analytics/eta-ledger` by `call_kind`, with the arrival rate per kind.
- [ ] Lead the `/eta` page with reported-destination calls.

**Done when:** each kind has its own arrival rate and error figures once it passes the 30-arrival floor.

## Phase E3 - Baselines and honest scoring

*Goal: know whether the model adds anything, on terms a reviewer would accept.*

- [ ] Log the crew's reported ETA at issue, read from `live_positions.eta`. Parse month-day-hour
      with year rollover and keep it null when invalid. Tests cover the rollover and bad values.
- [ ] Log a route-aware baseline, sea-route distance over trailing speed, beside great-circle naive.
- [ ] Add `eta` to `ais_snapshots` so the baseline exists for backtests from then on.
- [ ] Publish a paired comparison on identical calls: model minus each baseline, with a bootstrap
      interval resampled by voyage.
- [ ] Report by true lead as well as by the model's own P50 bucket, which sorts calls using the
      model's forecast.
- [ ] Quantify the arrival-only bias: compare model and naive error across arrival-rate strata.

**Decision gate, 30 days after the E1 epoch:** a model cell that does not beat the best baseline,
with an interval excluding zero, is switched to that baseline. A retired cell can return only by
passing the same test.

## Phase E4 - Serve what wins

*Goal: every served cell is the best measured option.*

- [ ] Promotion in `eta_champion_map` requires beating the best baseline out of time, not physics alone.
- [ ] Short lead: test a physics/naive blend below 12 h.
- [ ] Fix the days-wide P90 at 0-6 h, and re-calibrate conformal bands on the new labels.
- [ ] Issue ETAs more often than daily if the hourly pass can afford a serving-only stage, measured
      against its 3 GB cap.

**Done when:** no served cell loses to a baseline on the live ledger.

## Phase E5 - Destination and ETA together

*Goal: a usable answer when the destination is unknown or wrong. The literature has no end-to-end
figure, so this is where the project can contribute something new.*

- [ ] Calibrate destination probabilities from the predictor (reliability curve, Brier score).
- [ ] Publish a P(arrives at target) next to each candidate ETA.
- [ ] Measure end-to-end error against a true-destination arm on the same voyages, which separates
      the cost of the wrong port from the cost of the wrong time.

**Done when:** the end-to-end error and the known-destination error are both published out of time.

## Phase E6 - Independent labels and coverage

*Goal: measure label quality with data the miner did not produce.*

- [ ] Cross-check mined port calls with MyShipTracking port calls (`mst.duckdb`), publishing
      precision and recall per target.
- [ ] Do the same with GFW port visits once Phase 5 of `docs/ROADMAP.md` has the fetcher.
- [ ] Add coverage boxes for the highest-value unobservable ports (Hamburg, Wilhelmshaven, Milford
      Haven), if the collector's subscription allows it.

## Phase E7 - Congestion features

*Goal: model the wait, the part speed and distance cannot see.*

- [ ] Point-in-time anchorage queue depth per target as a feature, with an ablation out of time.
- [ ] Weather (ERA5) only if queue features earn their place first.

## Build order

| Phase | Depends on | Sessions | New data |
|---|---|---|---|
| E1 Clean ground truth | - | 1, mostly batch runtime | none |
| E2 Separate calls | E1 | 1-2 | `call_kind` in ledger JSON |
| E3 Baselines, scoring | E2 | 2, then 30 days of live data | reported ETA, route baseline, `ais_snapshots.eta` |
| E4 Serve what wins | E3 gate | 1-2 | none |
| E5 Destination + ETA | E2, E3 | 2-3 | none |
| E6 Independent labels | E1 | 1-2 | none (MST), GFW later |
| E7 Congestion | E4 | 1-2 | queue feature in `eta_samples` |

## API changes

| Route | Phase | Change |
|---|---|---|
| GET /api/analytics/eta-ledger | E2, E3 | slices by `call_kind`, baseline columns, paired comparison |
| GET /api/analytics/eta | E5 | P(arrives at target) on candidate calls |

## Deliberately not building

- **Paid or satellite AIS.** Coverage gaps are stated, not bought around.
- **Matching vendors at 5+ days out.** Not achievable on this feed.
- **Berth scheduling.** Needs terminal data we do not have. The arrival is the first stop.
- **Backfilling the ledger or editing its rows.**
- **Trajectory deep learning** before E3 shows where a better model would pay.
- **Trusting raw destination text.** Only resolved ports with observed arrivals are ETA targets.
