# Amendments to the ETA gate pre-registration

[`PREREG-gate.md`](PREREG-gate.md) is hash-locked and stays as written. Changes that touch the calls it
covers are recorded here, each before the first call it affects. Read both on 2027-02-08.

## 2026-12-14 - Reported ports follow the crew's message at once

Written 2026-12-14 about 05:05 UTC, after one night of covered calls (issued 04:15 UTC) and before the
next. No outcome of any covered call had been looked at.

**What changed.** A call for a port the crew reported now goes to the port in their latest message, or the
last one they named within 6 hours. Before, a new port had to show up in three nightly runs in a row.
Why, with numbers on calls issued up to 2026-12-11: `docs/CHANGELOG.md`, same date.

**What it touches.** Which reported-port calls are issued, so H4 (reported port, 12-24 h) and the
reported-port share of H5. H1 to H3 cover guessed ports, whose targets and ETAs are made as before.

**What does not change.** Data window, hypotheses, test, seed, thresholds, date, and what each result does.

**The first night.** Its 545 calls, 101 of them for reported ports (16 at 12-24 h), were issued under
the old rule. They stay in the test, as registered. H4 and H5 are also published without that night's
reported-port calls, for information only: the registered version decides.

## 2026-12-22 - Known scoring flaws, left as they are

An audit of calls issued up to 2026-12-13 found three flaws in how outcomes are settled (`docs/CHANGELOG.md`, same
date): strait passages settled while the ship is still approaching (6% of them), ships that stop inside a strait's ring
(9%), and later port calls missed when a ship never leaves the ring (1.5% to 4.4% of expired calls).

**What changes.** Nothing. The registered test scores by the ledger's own rules, so these stay until it has run.
They touch H5 and the strait cases most. H1 to H4 are port cases: a missed call is left out of them, not misjudged.

**What had been seen.** The audit read no outcome of a covered call. The public record, which pools covered and earlier
calls, was read the day before.

## 2026-12-22 - A second port list runs in shadow

**What changes.** Nothing covered by the test. From this date a nightly job lists likely next ports for each ship in its own
database. It issues no ledger call, and no page shows it.

**What it sees.** Its weekly refit reads where ships stopped, covered nights included, and prints how often the port was right.
It computes no error of a time and reads no outcome of a call, so H1 to H5 stay unseen.

## 2026-12-24 - The ship feed changes in the middle of the test

Written 2026-12-24, about 04:00 UTC. No outcome of a covered call has been looked at for this note.

**What changes.** aisstream.io has sent about 220 to 245 ships an hour since 2026-12-23 07:56 UTC, against 4,300, and closes for good on
2026-12-31. The collector moves to Open Waters, which hears other places: more of Singapore, less than half of Rotterdam and Antwerp, and in
the first samples nothing at Suez, Panama or the Cape. The switch time goes in `docs/CHANGELOG.md`. The model, trained on the old feed, is used as it is
until the weekly retrains learn from the new one.

**What it touches.** Which calls are issued and which arrivals are seen, in every case. A call whose ship is no longer heard is left out
of H1 to H4, not misjudged, but the calls that remain are the ones near a receiver of the new feed.

**What does not change.** Data window, hypotheses, test, seed, thresholds, date. The registered test runs once on all covered calls.

**What is added, fixed now.** The same figures are published for two parts: calls issued before 2026-12-23 07:56 UTC, and calls issued after the
switch. Calls in between belong to neither part. The parts can only make the result stricter:

- A case that passes the registered test but whose mean difference (model minus distance / speed) is above zero in the second part, on 30
  arrivals or more, is served distance / speed. What is served from February on runs on the new feed.
- With fewer than 30 arrivals in the second part, the registered result stands and is published as not checked on the new feed.
- A case that fails the registered test is never rescued by a part.
- H5 is also published by part. If the second part alone is outside 76% to 84%, the interval is redesigned as if H5 had failed.

## 2026-12-30 - The site recomputes its ETAs every hour

No outcome of a covered call has been looked at for this note.

**What changes.** Between two nightly runs, an hourly job recomputes the ETAs that the site shows. It logs nothing: the forecast ledger
still receives one set of calls a night, from the 03:20 run, or from the first hour after a feed outage as before.

**What it touches.** Nothing covered by the test. The nightly run itself became faster; on the same ships at the same instant (820 calls)
the old and new code gave the same values, column by column. The shadow port list of 04:12 copies the time shown for a port, which is now
the one of 04:00 rather than 03:20; its registered tests ran on earlier nights.

**What does not change.** Data window, hypotheses, test, seed, thresholds, date.

## 2026-12-30 - The site shows a new model, the nightly record does not

Written 2026-12-30, before the first call it touches. No outcome of a covered call has been looked at for this note.

**What changes.** For ports under 48 h, and for the ranges of ports and straits, the site shows a new model
(`analytics.eta_recent`) instead of what the gate serves. Each nightly call carries its time and range as extra fields, `recent_p50_h`,
`recent_low_h` and `recent_high_h`.

**What it touches.** Nothing covered by the test. `p50_h`, `low_h`, `high_h`, `model_p50_h` and `naive_h` are made and logged as before, on the same
ships. The shadow port list of 04:12 copies the time shown for a port, which is now the new model's.

**What it sees.** It was designed on calls issued up to 2026-12-11. Its nightly refit learns from arrivals of covered nights, as the weekly
retrain does, and logs its own error and that of distance / speed on replayed approaches. Those lines are not used to change anything before 2027-02-08. One was seen on 2026-12-30, in a
rehearsal on a private copy: on the newest 20% of replayed port voyages, median 2.7 h against 4.0 h for distance / speed. It was not used to change anything: the change of
2026-12-31 (learning from the ports crews report) was decided on calls issued before 2026-11-26.

**What does not change.** Data window, hypotheses, test, seed, thresholds, date. On that day, and outside the registered test, the new model is
compared with the gate and with distance / speed on the same calls, before and after the change of feed.
