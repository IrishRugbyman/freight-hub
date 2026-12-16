# Pre-registration: do detected LNG arrivals show up in terminal stocks? (Phase 14 kill test)

Written 2026-12-16, before any stock level or change was read next to an arrival.

Seen before writing: the number, dates, positions and durations of the calls below; which days ALSI
has rows for; the mean tank capacity per terminal.

## Data

- Arrivals: `ais_snapshots`, 2026-06-10 onward. Excluded: 2026-08-05 to 2026-09-08 (feed stale from
  08-05 13:31 UTC, nothing stored from 08-07 to 09-07) and the first day. Corrected from "gap 2026-08-09
  to 2026-09-08" and locked again, still before any stock was read.
- Stocks: `loaders.load_lng_regas_facility` (ALSI, daily, GWh, end of gas day).

## A call

A vessel AIS types as a tanker, 200 m or longer, heard at 1 kn or less within 300 m of an LNG jetty
for at least 6 hours. Silence of more than 24 hours starts a new call. Registry type must be LNG or
unknown. Jetties were located from the calls of registry-confirmed LNG tankers:

| Terminal | Jetties (lat, lon) | ALSI EIC |
|---|---|---|
| Gate | 51.9710, 4.0765 and 51.9680, 4.0790 | 21W0000000000079 |
| Zeebrugge | 51.3530, 3.2145 | 21W0000000001245 |

The call is dated at its first stopped fix, on the gas day D (06:00 to 06:00 local time).
Dropped: calls whose first fix is within 24 hours after recording starts or resumes (they may have
arrived earlier). Dunkerque (4 calls), Huelva (8) and Inkoo (2 or 3) are too few to decide anything.

## Test

- A day D counts as a rise if max(stock[D], stock[D+1]) > stock[D-1].
- Share A: rises among call days. Share B: rises among all eligible days of the same terminal (AIS
  recorded on D, stocks known from D-1 to D+1).
- Null: each terminal's call days shifted together by a random number of days around the eligible
  calendar (circular), which keeps their spacing. 10,000 draws, seed 0, one-sided.

## Pass rule (Gate and Zeebrugge pooled, one vote per call)

All of:

1. share A at least 80%;
2. share A at least 20 points above share B (B weighted by calls per terminal);
3. p < 0.01;
4. share A above share B at each terminal alone.

Known weakness: Gate receives a ship about every two days, so share B will be high there.

## Reported, deciding nothing

- Implied receipt over D and D+1: stock[D+1] - stock[D-1] + send-out[D] + send-out[D+1]. Share of call
  days and of all days at 600 GWh or more, with the same null. It removes the send-out that hides a rise.
- Calls per week against implied receipts per week, and GWh received per detected call: shows
  missed calls.
- The three small terminals.

No value above is changed after the run. If it fails, Phase 14 stops, unless the cause is a data
error, which is then stated with both results.
