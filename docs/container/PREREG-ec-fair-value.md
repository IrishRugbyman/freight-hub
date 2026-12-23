# Pre-registration: can a simple fair value beat the container freight futures curve? (Phase 17)

Written 2026-12-23, before any forecast, position or P&L was computed. Code:
`backend/scripts/ec_fair_value_test.py`, which refuses to score without the lock.

## Question

The Shanghai-Europe container freight future (INE: EC) settles in cash on the mean of the last three
weekly SCFIS Europe prints. Between 60 and 20 sessions before expiry, does a simple fair value know
something the futures price does not, after costs? This is a **kill test**: it decides whether a
fair-value desk (model, paper book, page) is worth building.

## Data

- **Futures:** `loaders.china_futures.load_china_futures("EC")`, settlements to 2026-12-23. Expired
  contracts only.
- **Spot:** Drewry's Shanghai-Rotterdam weekly rate (USD per 40 ft), 2016-03-10 to 2026-12-17, from its
  public chart. The SCFIS history itself is behind a login and is not used.
  Kept local, not committed (Drewry's copyright): `backend/data/container/wci_shanghai_rotterdam_20261223.csv`,
  sha256 `072c6d72053ac08e1c31674ebfccd5778793db025c6c94e6f1dc9022d0d10f74`.
- **Red Sea:** `loaders.load_portwatch_transits("container", "n")`, Suez Canal and Cape of Good Hope, to
  2026-12-13.

## Timing

One decision a week, at the close of the last session of each calendar week. Known then: spot rates dated
before that day; transits up to the last Sunday at least 5 days earlier; contracts already settled. The
trade is filled at the **next session's settlement** and held until the next fill.

A contract is eligible at a decision if 20 to 60 sessions remain to its last trading day and its mean
volume over the last 5 sessions is at least 500 lots. No eligible contract means no position.

## Spot in contract units

Scale = median, over all contracts already settled, of (final settlement / mean spot of the last three
Thursdays before its last Monday). Spot level S = latest spot x scale. The first settlement is EC2404 on
2024-04-29, so no decision is possible before that date.

## Three rules

- **A, no change:** fair value = S.
- **B, season and momentum:** fair value = S x exp(season + b x m). With h weeks to the last Thursday
  before expiry, season is the median log change from a week to the mean of weeks h-2 to h, over starting weeks
  within 2 calendar weeks of this one; m is the log change over the past 4 weeks; b is least
  squares through zero on what season leaves. Season and b use spot **up to 2023-07-31 only**, before the future
  existed.
- **C, Red Sea:** x = Suez share of (Suez + Cape) container transits, mean of 28 days less mean of the 91
  days before; z = x / its standard deviation to date. Position = -z, capped at 1 either way: ships back in
  Suez free capacity, so short.

For A and B, position = log(fair value / futures) / 0.20, capped at 1 either way (0.20 is the market's own
typical miss at 40 sessions). At each decision every eligible contract gets an equal share of the book.

**Costs:** 0.15% of the notional traded, each side.

## Family and verdicts

Three tests. One-sided p that mean daily net P&L is above zero: stationary bootstrap, mean block 20
sessions, 10,000 draws, seed 42, over all sessions from the first fill to the last exit. Holm across the three.

A rule **survives** only if all hold:

1. Holm-adjusted p below 0.10;
2. net Sharpe at least 0.5;
3. net P&L above zero in each half of the sessions;
4. net P&L above zero without its best contract;
5. A and B only: mean absolute log error against the final settlement below the futures price's own,
   averaged by contract, at the same decisions.

A rule is **killed** if its net P&L is zero or below, or (A and B) it fails 5. Anything else is
**inconclusive**. The desk gets built only if a rule survives. Inconclusive is not a pass: nothing is built, and the
most it can justify is a silent forward log of the frozen rule.

## What this test can and cannot see

About 19 contracts and 2.6 years. For p below 0.033 (the smallest of three) the Sharpe must be near 1.15 or
more, so a real edge of 0.5 would usually end as inconclusive. The test can kill, it can hardly prove.

## Reported, deciding nothing

Costs doubled; fill one session later; the newest scale in place of the median; always long and always short;
P&L by contract; for C, the share of time-shifted signals that do as well.

## Seen before writing

- The final settlement of every expired contract, and today's curve (Jan 3,832.5, Mar 2,538.5, Apr 2,142.5).
- The futures price's own absolute error by sessions to expiry, without its direction: median 20.4% at 40 sessions,
  2.7% at 20. This is why the window is 20 to 60 and the scale 0.20.
- Final settlement over spot, by contract: about 0.61 to 0.76.
- Weekly Suez and Cape container transits from September to December 2026, and quarterly means since 2023.
- General knowledge: rates jumped in January 2024 and mid-2024 on the Red Sea detour, then fell. Rules A and C
  were chosen by someone who knew this.
- The spot chart is today's version. Whether past values were ever revised is unknown.
