# Pre-registration: does the ETA gate hold on new calls?

Written 2026-12-13, before any call it covers was issued.

## Why

On 2026-12-13 the model chain was kept in four cases and retired in the others
(`backend/app/static/eta_gate.json`). Two things about that decision need a test on new data.

1. The cases were chosen on the calls that measure them, so their gains are flattered.
2. The rule in `docs/eta/ROADMAP.md` did not name a statistic, and the two reasonable readings
   disagree. The difference of median errors, which `eta_oot` uses, keeps **no** case after
   Holm's correction (smallest adjusted p 0.33). The paired mean of per-call differences keeps
   **four**. The second was used, because it compares the two estimates call by call, and the
   median was kept as a veto. That choice was made after seeing both.

## Data

- Freight ETA calls in `market_data.forecast_ledger` issued from 2026-12-14 00:00 UTC to
  2027-01-31 24:00 UTC. Scored by the ledger's own rules, unchanged.
- The model is `prediction.model_p50_h`, logged whether or not it was served. The baseline is
  `prediction.naive_h`.
- Cases are (call kind, lead by distance / speed), as in `analytics.eta_gate`.

## Hypotheses

- **H1 to H4**: the model has a lower mean absolute error than distance / speed on the same calls,
  for a port guessed from the course at 0-6 h, 6-12 h and 12-24 h, and for a port the crew
  reported at 12-24 h.
- **H5**: the served 80% intervals hold between 76% and 84% of arrivals, over all calls with a
  lead under 48 h.

## Test

`analytics.eta_gate.decide` as committed on this date: 10,000 bootstrap resamples of vessels, seed
20261213, one-sided, Holm over every case tested, at least 30 arrivals, median error not above the
baseline's. The difference of medians is published beside it.

## What each result does

- A kept case that fails is switched to distance / speed.
- A retired case that passes goes back to the model.
- If H5 fails, the coverage is published as measured and the interval is redesigned.

## When

Once, on 2027-02-08. Calls still pending that day are left out and counted. No look before then
changes anything served.
