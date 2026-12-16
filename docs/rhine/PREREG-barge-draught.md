# Pre-registration: do Rhine barges load less when the river is low? (Phase 13 kill test)

Written 2026-12-16, before any draught was compared with the river.

Seen before writing: the flow series; port names; trip counts (1,492 trips, 528 barges bound above
Kaub); that 40% of small vessels around Rotterdam changed their reported draught in a month.

## Data

- `ais_snapshots`, region `ara` (to 5.5 E), from 2026-06-10, without 2026-08-05 to 2026-09-08 (feed
  stale, then silent).
- River: measured flow at Lobith (Rijkswaterstaat, `lobith.bovenrijn.tolkamer`, Q), daily median.
  Kaub's own level is free for the last 31 days only; over those, Lobith's log flow correlates 0.94
  with Kaub's level one day earlier.

## Who and what

- **Barge:** 60 to 140 m, MMSI country NL, BE, DE, LU, FR or CH, never heard in another region
  (removes most sea-going ships).
- **Upper-Rhine trip:** days on which a barge declares a port above Kaub (list in the script; "BASELL",
  a company at Godorf, is not Basel). More than 5 days without one starts a new trip.
- **Delta trip (control):** days with one unchanged destination, same 5-day rule, by barges that never
  declare a German Rhine, Ruhr, Main, Neckar or upper-Rhine port. Barges returning from the Rhine
  carry its limit into the delta, so they are in neither group.
- **Draught:** the largest reported on the trip's last day, 0.5 to 5 m. Flow: that day's.

## Test

Each barge against itself: draught less the barge's mean, on log flow less the barge's mean (barges
with two trips or more), a separate slope for each group. Effect = (upper slope - delta slope) x
ln(2): the extra draught when flow doubles, 600 to 1,200 m3/s. Standard errors clustered by
calendar week, since all barges share one river; t with weeks - 1 degrees of freedom, one-sided.

## Pass rule, all of

1. effect at least 0.20 m;
2. p < 0.01;
3. effect at least 0.10 m in each period alone (to 2026-08-04; from 2026-09-09).

Known bias: a barge that never updates its draught pulls the effect towards zero.

## Reported, deciding nothing

Barges bound for the lower Rhine and Ruhr; tankers and dry cargo apart; mean draught change by flow
band; share of barges that never change their draught; the same effect with the flow series shifted in
time (circular), as a check on the p-value.

No value above is changed after the run. A fail closes Phase 13.
