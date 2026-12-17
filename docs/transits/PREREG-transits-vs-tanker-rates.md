# Pre-registration: do strait transits lead tanker rates? (Phase 15)

Written 2026-12-17, before any transit was put next to a freight rate. Code:
`backend/scripts/transits_vs_rates_test.py`, which refuses to score without the lock.

## Question

Once PortWatch has published a week of transits, do they help forecast the next four weeks of the
tanker indices, beyond what the index's own recent moves already say? Four weeks because our notes
quote a lag of 2 to 6 weeks (`docs/reference/kimi-shipping-cycles-2026-07.md`, unverified).

## Data

- **Transits:** `loaders.load_portwatch_transits("tanker", "capacity")`, deadweight of tankers per
  day, both directions, 2019-01-01 to 2026-12-13.
- **Rates:** `loaders.load_baltic_indices`, BDTI (crude) and BCTI (products).

## Timing

Weeks end on Sunday and are published on Tuesday at 9:00 ET. The forecast is made on the
**Wednesday** after. Its starting rate is the first index fixing on or after that Wednesday, the end
rate the first on or after the Wednesday four weeks later; a fixing more than 6 days late drops the
week. Target: log end rate less log starting rate.

## Two signals

Each is the mean of the last 28 days less the mean of the 91 days before those, to the Sunday.

- **Gulf:** tanker deadweight through Hormuz, million tonnes a day. Loadings in the largest exporter.
- **Detour:** Cape of Good Hope / (Cape + Suez), share of tanker deadweight. Longer voyages tie up ships.

## Models

Least squares, refitted every week on past weeks only: at least 104, and only those whose end rate
was already known on the forecast day.

- **Own moves:** constant, the index's log change over the past week and over the past four.
- **With signal:** the same plus one signal.
- **No change:** forecast zero.

## Family and pass rule

Two signals x two indices = **4 tests**, Clark-West, "with signal" against "own moves", one-sided,
Newey-West 8 lags, Holm at 0.05. A pair passes only if all hold:

1. Holm-adjusted p below 0.05;
2. its mean squared error is at least 2% below that of "own moves", and below that of "no change";
3. it is also below that of "own moves" in each half of the forecast weeks, and on the weeks whose
   end rate falls before 2026-02-28 (the Hormuz closure), with an unadjusted p below 0.05 there.

Either sign counts: more Gulf loadings should raise rates, and a closed Gulf has raised them too.

A fail of all four closes Phase 15. A pass is **not** a trading signal yet: the history is today's
revised version, the indices cannot be traded directly, and it would first have to hold on new weeks
from our own stored releases. Commercial use also needs the IMF's permission.

## What this test can and cannot see

About 277 forecast weeks, so some 70 separate four-week windows. Only an effect worth several per
cent of the variance can pass. A fail means "nothing large enough to use", not "no link".

## Reported, deciding nothing

Horizons of 1, 2 and 8 weeks; the release one week later than it was; Bab el-Mandeb in place of Suez;
forecast errors without 2020 in the training weeks; the slope on all weeks, with its sign; the
Clark-West statistic with the signal shifted in time (circular, at least 26 weeks), as a check on p.

## Seen before writing

Yearly means and 2026 weekly counts of tanker transits at Hormuz, Suez, the Cape and Bab el-Mandeb,
which show the 2024 Red Sea detour and the collapse at Hormuz from 2026-03-02. Number and dates of
index fixings. From our notes: BDTI 2,532 and BCTI 1,352 in summer 2026, BDTI up 186% on the year,
so rates rose after the closure.
