# Pre-registration: LNG arrivals against stocks, confirmation on new calls

Written 2026-12-16. Follows `PREREG-arrivals-vs-stocks.md`, which failed as locked; the two-day lag
below was found on the same data (CHANGELOG 2026-12-16), so only calls not yet made can confirm it.

- **Unchanged:** data, terminals (Gate and Zeebrugge), definition of a call, gas day, the rise, the
  null, and the four pass conditions (share A at least 80%, 20 points above share B, p < 0.01, A above
  B at each terminal).
- **Changed:** Gate's stock and send-out rows are read two days later (the row dated D+2 is taken
  for day D). Zeebrugge is read as dated.
- **Calls:** gas days from 2026-12-17 on. Nothing earlier counts, in share A, share B or the null.
- **One look:** the first time 40 pooled calls have their stocks known. Counting calls before that is
  allowed, reading their stocks is not. An AIS outage is excluded the same way as the first one.
- **Command:** `python -m scripts.lng_arrival_test --gate-lag 2 --from 2026-12-17 --to <day of the look>`

Pass: the send-out forecast of Phase 14 may start. Fail: Phase 14 closes.
