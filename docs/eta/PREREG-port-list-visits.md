# Pre-registration: do port visits make the next-port list better?

Written 2026-12-23, before either list was scored on a judged night with the port visits of Global Fishing Watch.

## Why

The next-port list (`PREREG-port-list.md`) learned from stops our own receivers heard. In September and October that gives a
next stop for 51% of ship-nights. With GFW's visits it is 76%, and 16% of the next stops we had learned from were wrong: the
ship had stopped before that where we hear nothing. About 3 ships in 10 are bound for such a port, and the list gives those
no chance at all.

## The two lists

Both are `analytics.port_list_nightly` as it runs at night, with the same candidates, features and ranker settings.

- **Without**: what runs in shadow today. Learns from our stops. A crew's port where we hear no ship stop is put first, with
  no chance.
- **With**: the visits we did not hear count as stops (`analytics.port_visits`): complete ones only, 2 h or more, known 5 days
  after they end. An anchorage at a river mouth stands for the port the crews name. The rule for ports we cannot hear is
  dropped.

## Development

Nights of 2026-08-24 to 10-25. On the three weeks to 10-25, 5,110 ship-nights, the first port was right on 79.2% with the visits and
75.4% without. With the visits and the old rule for unheard ports it was 78.8%, so the rule was dropped. Where our own
receivers heard the next stop: 83.7% against 83.4%. No other setting was tried. The code was tried on the week of 11-05.

## Data

- The 17 nights of 2026-11-19 to 12-05, 04:00 UTC, before the calls that `PREREG-gate.md` covers. Each list is made from what
  was known that night, with a refit at the start of each week (11-19, 11-26, 12-03), as it would have run.
- Truth: the ship's next stop within 7 days, ours or a complete GFW visit we did not hear, as in `port_visits`. GFW was
  complete to 12-18. Ship-nights with no known stop are left out, and so are ships that were moving during a visit of their
  own, since coming in cannot be told from leaving.
- Right means within 20 nm. A ship-night without a list counts as wrong.

What had been seen of these nights: the first list was judged on them against our own stops only (80.6%). For ships that sent
an unheard port from 11-05 to 11-18, 77% had a GFW visit there. Neither list has been compared with a GFW visit from 11-19 on.

The truth is partly the source the new list learns from. That is the point, since it is the only record of those stops, but a
GFW error shared by many ships would help the new list. H3 is the check on our own stops.

## Hypotheses

- **H1**: the first port is right more often with the visits.
- **H2**: the true port is among the five more often with the visits.
- **H3**: where our own receivers heard the next stop, the first port with the visits is not worse by 2 points or more.
- **H4**: for ships whose crew names a port we cannot hear, the first port is right more often with the visits.

## Test

`python -m analytics.port_list_visits_judge judge`, once. Paired differences per ship-night, 10,000 bootstrap resamples of
ships, seed 20261222, one-sided, Holm over the four, 5%.

Also published, without a test: the same figures with river mouths left as they are, by who saw the next stop, and the chance
stated against what happened, for all ships and for those bound for a port we cannot hear.

## What each result does

- H1 and H3 pass: the list with visits replaces the other in the nightly shadow run, and is the one considered for the site
  after 2027-02-08.
- H1 or H3 fails: the list stays as it is. The visits are still fetched.
- A chance is shown for ports we cannot hear only if, on these nights, every tenth with 100 ports or more is within 10 points
  of what happened.

## Files

`analytics/port_list_nightly.py` is as in commit 9b17aa5 (sha256 c1f5b192ff45d82c...). It changes afterwards: the result turns the visits on or not.

81f54b76651ac60a5abb949cbd478b40a2ff033f0d974db7fe986d9a6bd2456b  ../../backend/analytics/port_visits.py
ecade3325cf0baae2a955ba6f13f779c95a5ff13797cb0a8aa380028eca26dce  ../../backend/analytics/port_list_visits_judge.py
