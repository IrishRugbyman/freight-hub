# Pre-registration: does a ranked list name a ship's next port better than today's?

Written 2026-12-22, before the ranker was scored on any night it covers.

## Why

The ETA page lists the port the crew reports and the three nearest watched ports ahead. The ship's next stop is among
them on 54% of ship-nights, and the likeliest one is right on 51% (CHANGELOG 2026-12-22). `analytics.port_list` adds
what earlier ships did (same message, same waters and course, same last port, the ship's own past ports) and ranks the
candidates with a LightGBM classifier.

## Development

Nights of 2026-09-21 to 10-25, with history from 2026-06-08. Seven sources of ports were measured, and six ways to rank
compared week by week, each week scored by a fit on nights at least 7 days older. Kept: 15 leaves, 250 rounds. On those
weeks its first port is right on 83% of ship-nights, against 63% for the crew's port, else the nearest.
The ranker under test is fitted on all the development nights and does not change afterwards.

## Data

- The 6,116 ship-nights behind the published score: 25 nights, 2026-11-14 to 12-11. They come before the calls that
  `PREREG-gate.md` covers. Their next stops run to 12-18, as in the published score.
- Truth: `eta_arrival_prob.port_stops` and `next_port_call`, unchanged. Ship-nights with no stop within 7 days are left
  out, as in the published score.
- The new list uses what was known at 04:00 UTC, before the calls were issued. A ship it did not hold then keeps today's
  list.

What had been seen of these nights: the published figures and the audit's. No source, candidate or rank of the new list
has been compared with a next stop on them.

## Hypotheses

- **H1**: the ranker's first port is right more often than the likeliest port published.
- **H2**: it is right more often than today's rule without the ledger's thinning: the crew's port, else the nearest
  watched port ahead. No port counts as wrong.
- **H3**: the true port is listed more often, with each list cut to the number of ports published for that ship-night.
- **H4**: the time given for the first port has a lower mean absolute error. A port that is on today's list keeps the
  time served there, any other gets distance / speed. Times stop at 336 h.

## Test

`python -m analytics.port_list_judge`, once. Paired differences per ship-night, 10,000 bootstrap resamples of ships, seed
20261222, one-sided, Holm over the four, 5%. Right means within 20 nm, as published.

Also published, without a test: the same figures where the next stop is over 20 nm away, by hours to the stop, and for
lists of 1, 2, 3 and 5 ports.

## What each result does

- H1, H2 and H3 pass: the list is built for serving and goes live after 2027-02-08, once the locked test of the gate has
  run. It is scored again on live nights before the page quotes a figure for it.
- H1 or H2 fails: the ranker is dropped. If H3 alone passes, only the longer list is considered.
- H4 decides only whether the page may say that the time is better too.

## Files

1c8cc93777b2b6d279f765a147b2de58b664dc8ac92e20cfd4f3e296b5cea5ac  ../../backend/analytics/port_list.py
a9c7c82f347e42e21613eb3dca7092e101d68e4242b63c218b952b9aab71d3c8  ../../backend/analytics/port_list_judge.py
c848fc2664300d1a26c187e0bc697a4a4f57f55ab3f7447248aa6d22d9335444  ../../backend/data/port_list/ranker.txt
