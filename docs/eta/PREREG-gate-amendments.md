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
