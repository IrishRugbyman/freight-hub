# Freight Hub Changelog

## Archives

- [2026-Q2](changelog/2026-Q2.md) - 53 entries, 2026-06-10 to 2026-06-30

## 2027-01-01 - Cycle board: the five overdue recorded figures updated, dry bulk past its threshold

All five hand-recorded figures were past their review date. Each new one was read on a page that opened, not in a search result.

| Figure | Was | Now | Source |
|---|---|---|---|
| Container rates (CCFI) | 1876.27 (10-23) | **1977.70** (12-31) | Shanghai Shipping Exchange |
| Container orderbook | 38.3% (June) | **46%** (12-17) | BIMCO, published summary |
| Dry-bulk orderbook | 14.0% (July) | **16.1%** (11-30) | Xclusiv; BIMCO's full report had 15.4% at end September |
| Crude tanker orderbook | 27% (July) | **28%** (11-26) | BIMCO, two press reports |
| Tanker demolition | 11.6 ships a year | **3.9m dwt**, January to November | Xclusiv weekly report |

- **One state changed:** dry bulk goes from approaching to breached (threshold 15%). Its stage is now "Strong rates, supply discipline
  broken", and its falsifier, an ordering wave, had already happened, so it was replaced by cancellations or enough recycling.
- **The demolition tile measures something else now.** The old rate was our own arithmetic on 52 crude tankers over 4.5 years, and no free
  crude-only count for 2026 was found. The new figure covers all tankers, so the threshold moved too: from 52 ships to 13.7m dwt, the 2021
  level. It is the last recorded figure that was still unverified.
- BIMCO's container and tanker reports are for members: those two come from its summary as published by the trade press.
- The notes of the three cards were rewritten: the container one now mentions the return to Suez, the tanker one the fall in rates since October.

## 2026-12-31 - Port ETAs: the model also learns from the ports crews report

**The gap.** A quarter of the port ETAs under 48 h (292 of 1,086 real calls) go to a port the crew reports that is not one of the 45 in
`eta_samples`. The model of 2026-12-30 had never seen an approach to any of them.

**The fix** (`eta_recent.reported_rows`). Arrivals at those ports are found in the ships' hourly positions of the last 30 days, by the ledger's rule: the
first stop of 2 h within 15 nm. With one position an hour, the arrival is dated midway between the last moving position and the first stopped one.
Against the ledger's own miner, which reads every position, 83% of voyages agree within 1 h.

Same calls, model fitted on arrivals up to 11-09. The choice was made on the calls issued before 11-26. The later ones had already been read for the
2026-12-30 model and were read twice more here, so they are a weaker check than the first time:

| Median error, ports under 48 h | Calls | Gate | 2026-12-30 | Now |
|---|---|---|---|---|
| Issued 11-09 to 11-25 | 1,099 | 1.87 h | 1.23 h | **1.12 h** |
| Issued 11-26 to 12-11 | 708 | 1.95 h | 1.28 h | **1.17 h** |
| of which reported ports outside the 45, first part | 292 | - | 1.72 h | 1.30 h |
| of which reported ports outside the 45, second part | 188 | - | 1.45 h | 1.23 h |

- **Mean error hardly moves**: 3.89 to 3.85 h, then 4.27 to 4.25 h. On the reported ports it falls by 0.24 h (0.07 to 0.40), then by 0.14 h
  (-0.07 to 0.36). The other 45 ports are unchanged.
- **Still open: 12 to 24 h.** The mean stays worse than the gate's on the second part, 10.1 against 8.8 h (75 calls), and better on the first, 8.1 against 8.8 h.
- **Port ranges** hold 79% on the second part, with a median width of 9.3 h (gate 79%, 11.3 h). Their interval score stays worse, 22.0 against 20.4.
- **Tried and dropped, on arrivals of 10-10 to 11-09**: how long past ships took from the same spot, how late a port has been running for two weeks, the
  ship's own earlier calls there (each about 1% at best), weighting errors by hours (better past 24 h, worse under 6 h), eight other ways to set the
  ranges, and 60 days of reported ports instead of 30.
- The sea-route distance is no longer an input: without it the scores are the same.
- **The nightly refit takes 3.5 min and 1 GB** (was 70 s), most of it reading what crews typed. The hourly step is unchanged at 12.5 s.

## 2026-12-30 - A better ETA for ports under two days out, ranges that fit straits, each port listed once

**The model** (`analytics/eta_recent.py`). The served chain learns from every hour of every approach, ships not yet on their way
included. This one learns only from moments like the ones an ETA is issued at: under way, closing on the target, arrived before the call would expire.
It predicts log(actual / distance-over-speed) from the ship's last 24 h, its position, the target and how far the crew's port is from it.

**Test.** Fitted on arrivals of 2026-09-10 to 11-09, then run through the serving code on the pre-seal calls that arrived. Designed on
those issued before 11-26, read once on the rest (11-26 to 12-11, 708 port calls under 48 h, same calls):

| Median error | Calls | Gate | New |
|---|---|---|---|
| All ports | 708 | 1.95 h | **1.28 h** |
| 0-6 h | 474 | 1.49 h | 0.90 h |
| 6-12 h | 134 | 4.48 h | 2.74 h |
| 12-24 h | 75 | 5.63 h | 5.23 h |
| 24-48 h | 25 | 26.0 h | 12.9 h |

Mean error 4.95 to 4.27 h (difference -1.14 to -0.23, resampled by ship); within 3 h, 63% to 72%. At 12-24 h the mean is worse, 8.8 to
10.0 h. For 24 calls the ship had not been heard enough and the gate's time was kept.

| 80% ranges | Calls | Held, before / new | Median width | Interval score |
|---|---|---|---|---|
| Straits | 606 | 74% / 80% | 5.1 / 3.4 h | 23.3 / 12.8 |
| Ports | 660 | 79% / 81% | 11.3 / 11.5 h | 20.4 / 22.8 |

- **Why strait ranges were too wide.** When the crew's port is within 20 nm of the strait, 45% of ships arrive over 3 h late, against 0 to 6% when it is
  farther. One range for both had to cover the stops. Port ranges are no better than before.
- **Strait times stay distance / speed**: its typical error is lower (0.41 h against 0.45 h on the first half).
- **Tried and dropped: training on trips of 3 to 10 days.** From 48 h on it was worse than the chain by 16 h of mean error (5.7 to 26.6), under 48 h it changed nothing.
- **Each port once.** A ship had two rows when we guessed the port its crew reports, with two times. On 503 such pairs neither was reliably
  better, so the reported one stays. The "Ports" filter still shows the guess.
- **Every night** after the 03:20 pass it is refitted on the last 60 days, about 70 s. It is written only if it beats distance / speed on the newest 20%
  of voyages. The nightly ledger call is unchanged, with the new figures beside it (`docs/eta/PREREG-gate-amendments.md`).
- **Rehearsed on a private copy of the live data**: the hourly step took 12.5 s and gave 851 ETAs, all with a range around their time.
- **Not known: how it does on the new ship feed.** All of this is on the old one, and arrivals since 12-14 stay sealed until 2027-02-08.

## 2026-12-30 - ETA page: times recomputed every hour, likely arrivals first, no arrival the ship cannot make

**The list was up to a day old.** ETAs were computed once, at 03:20. At 01:23 UTC the page opened on ships with a 1 to 3% chance
of going there, in orange, and three likely arrivals were left out of 619 ETAs: 114 of the 118 likely ones had passed. The second command
of the hourly job (`analytics.build --serve`, was `--serve-deferred`) now recomputes what the page shows. It writes nothing to the forecast
ledger: the locked test of 2027-02-08 is defined on the nightly calls (`docs/eta/PREREG-gate-amendments.md`).

| | before | after |
|---|---|---|
| Computing the ETAs, nightly run | 30.2 s | 19.3 s |
| Computing the ETAs, hourly run | - | 10.1 s, 482 MB |
| Whole hourly refresh, database copy included | - | 33 s on a busy server, 548 MB |
| Rescoring the ML model in the nightly pass | 142 s | 0 |
| Likely arrivals (50% or more) listed at 01:55 UTC | 3 | 109 |

- **Same numbers.** On the same ships at the same instant, old and new code give the same 820 ETAs, every column, in both runs.
- **Where the time went.** The intervals (9.5 s) and the places where ships stop (1.3 s) hardly move in a day: the nightly run stores
  them (`analytics/eta_inputs.py`) and the hourly one reuses them. Past arrivals are now looked up for the ships being predicted, not
  for every ship that ever arrived.
- **ML rescoring is weekly.** The model changes only at the Sunday retrain, which already writes the scoreboard row. Scoring it again
  each night was 142 to 157 s of the pass.
- **An arrival the ship cannot make is left out** and counted above the list: over 20 knots in a straight line from where it was last
  heard, the time since then counted as sailing. A ship silent for long is therefore kept, until the next hourly run drops it.
- **The list** opens on chances of 50% or more, puts "2+ days" rows last, and colours a near time only when the arrival is likely. Filters
  are in the address, so Back, reload and a shared link keep them. "Show all" shows all, not the first 100. On a phone the chance and
  the arrival time are visible without scrolling sideways.
- **Names and wording.** Targets no longer show raw names in the by-target table and chart; the "hourly scoreboard" is nightly and says so. The axis labels of the scoreboard charts
  were black on black (a colour that does not exist) and are readable.
- The list request is about 0.1 s slower (0.39 to 0.48 s for 749 rows), for the position check.

## 2026-12-29 - Fleet: scores that hold, search by MMSI, every sanctioned ship, a card per ship

**Risk scores were wrong for a third of the registry.** Three faults: an insurer written another way ("The West of  England",
two Japanese and Luxembourg clubs) counted as a poor one on 2,660 ships; a month ("March 2019") was read as the class
society of 3,556; "single-vessel owner" was worth 8 points but looked at the ships stored before the one being read,
so it marked owners of two ships or more (1,107 of 1,110). Counted properly, 70% of ships have a single-ship owner, and they
are sanctioned less often (0.79%) than those of owners with four or more (2.23%), so it is no longer an indicator. A misread
class is now empty and scores nothing; the parser finds the table by its header, and logs the headers when there is none. The real layout of those pages is still unseen: the next
crawl's log will show it.

**Scores no longer freeze.** They dated from the day Equasis was read: 2,136 ships claimed events "in last 90 days" from a
reading over 90 days old. `registry/rescore.py` recomputes all of them every night in 3 s, without a request to Equasis. GPS
jumps are left out (2,500 a week from the old feed, 1 a day since 28 December) and a ship-to-ship transfer counts once per
partner (one ship had 1,904 rows).

| | before | after |
|---|---|---|
| Average score | 26.8 | 16.7 |
| 25 or more | 7,029 | 4,057 (270 of them sanctioned ships newly listed) |
| 50 or more | 2,934 | 1,740 (same) |
| 75 or more | 896 | 709 (same) |
| Sanctioned ships shown | 180 | 450 |

**Bugs, reproduced on the live site first.** MMSI search found nothing; the Fleet link in the menu cleared the address but not
the filter; a server failure or a page past the end said the registry was still being filled; Next opened a page scrolled
to its bottom; the flag menu said 2,358 for a list of 1,676; a space after a name lost ships.

**Speed.** Filtering and sorting moved from pandas to PostgreSQL (`app/fleet.py`). On the server: a page 0.41 to 0.17 s, with a
risk filter 0.22 to 0.11, menus 0.15 to 0.13 (now counted under the other filters), CSV 0.5 s.

**New.** A card per ship, with an address to share: reasons of the score, managers, owner's other ships, inspections, last
heard. "3 d ago" instead of "offline". Filters for DWT, year built, insurer and class. The 270 sanctioned ships without an
Equasis page are listed with what AIS says, and each night up to half of the crawl goes to them. On a phone the filters fold:
11 ships on the first screen instead of 2.

**Tests wrote to the live registry.** Two tests of the crawler inserted IMO 1234567 ("TEST VESSEL") and 9999999 in
`market_data.vessels` at every run, deploys included, and the page showed them. `tests/conftest.py` now points the crawler at
a database that does not exist.

## 2026-12-29 - Pipelines: every line of Global Energy Monitor, dated statuses

**5,426 pipelines, up from 662.** Global Energy Monitor (GEM, CC BY 4.0) publishes 5,362 gas and oil lines with a route (gas October 2026, oil June 2026), 1,786 of the rows now shown touching
Asia. Those we already had are matched in `app/pipeline_matches.json` (592 of ours) and shown once; the rest are added with their own state. In all: 297 being built, 559 planned, 505 closed or cancelled.

**Many of our old routes were wrong.** 432 were said to be mapped. 298 of the old routes can be compared with a well-drawn GEM line: 112 of them ran mostly (over half) more than 30 km away from it, and 40 more covered under half of it.
Now GEM's line comes first; an old one is kept only if it passes within 40 km of both recorded ends and is 0.6 to 1.6 times the recorded length, and a well-drawn line covering under 0.6 of the length counts
as rough (`app/pipeline_gem.py`). Of our 654: 380 have a real route, 188 a rough or partial one, 63 a straight line, 12 are storage sites drawn as a point, 11 have no position (all in the US). Over all rows:
2,695 real, 1,313 rough, 1,395 straight, 12 points. GEM itself has only the two ends of most lines still drawn straight. The card says which is which.

**Statuses.** "No newer than April 2026" was our mistake: the registry holds reports up to December 2026 and the page did not show them. The card now gives the date, the sentence and the link of the
report; without one, the state is GEM's, dated by its release. A report that could not tell gives way to GEM (Keystone XL is cancelled, not "unknown"). None of this is live; only the ENTSOG flows are.

**Twins.** Eight more pairs merged, among them Urengoy-Uzhhorod, listed both offline and flowing. The gas lost since 2021 stays at 115 bcm/yr: GEM gives Nord Stream 2 a start year though it never ran, so a
start year is not borrowed for a line with its own report.

**Weight.** 814 kB gzipped against 275 kB, for eight times the pipelines, compressed once and kept: 2 ms per request. On this server the built page opens in 0.8 s and a filter takes 0.1 to 0.45 s. The tracker draws only lines
in the ground.

## 2026-12-29 - Pipelines: the real routes are back, measured gas flows, links that work

**Found.** Since 2026-12-10 the page drew every pipeline as a straight line and showed no US owner. The move of `shared/market-data` to `market-data` shifted the path the loader used to find
`freight_analytics.duckdb`, and the loader hid the error. It now logs it, the API says `routes_loaded`, and the page shows a notice. A failed or partial load is retried after a minute
instead of being kept for an hour, and a registry failure is a 503 with a "Try again" button, no longer "0 pipelines".

**16 US routes, lost since 2026-06-22.** Two import scripts wrote between 00:02 and 00:07 while the hourly job worked on its copy of the file; the swap at the end dropped their rows. Every route
script now writes through `scripts/pipelines/_analytics_db.py`, which holds the job's lock. The five real routes (Acadian, Bridgeline, LIG, Oasis, SoCalGas) were imported again. The other 11 were
two-point straight lines, which the map draws anyway.

**Bugs, reproduced on the live site first.** Search found no country, operator or "nordstream"; a filter removed the open pipeline from the map; opening the same one again did not zoom; Esc did not
close; a reload lost everything; 0.024 mb/d read "0.0". "No disruption on record" was shown on 10 pipelines that had an open event: they now say "Event on record".

**Merged.** 37 pipelines were in the registry twice. `app/pipeline_catalogue.py` lists the pairs with the rule; the kept record names its twin, and links to the old id still work. A system and its
sections are not merged (Druzhba, Enbridge, ESPO, Keystone). 662 pipelines: 581 from World Monitor, 81 US ones from RexTag.

**New.** Card with operator, owner, length, year, contract, last evidence and whether the route is mapped. Events tab: 38 events on 34 pipelines, by year. "Lost since 2021, not back": 115 bcm/yr of gas
and 0.5 mb/d of oil, from five lines, sized by the event and not the nameplate; the 10 other offline lines are listed with why they are out. The old total counted lines closed since 1948.
Selection, search, filters and tab are in the address; Back closes the card.

**Measured flows** for 15 European gas pipelines, from ENTSOG border points that see one pipeline only, daily since 2022-01-05 (ENTSOG keeps five years). Pipelines sharing a point have none: no split is
estimated. New table `entsog_point_flows` in market-data, refreshed by its nightly run.

**Lighter.** Touching pieces of a route are joined and coordinates rounded to 110 m: 275 kB gzipped and 8,826 lines, where the routes sent unchanged were 542 kB and 20,839. It
is more than the 34 kB of the broken page, which had no routes to send. A filter shows and hides lines instead of redrawing them all: 24 to 76 ms per key typed, where the old
code took 122 to 391 ms with the routes on.

**Not done.** 190 pipelines still have only their two ends (China, Iran and India mostly) and 40 have no position (see the entry above, which also corrects the 432 mapped routes).

## 2026-12-28 - Tracker: ships that update, links that work, a 24 h replay

**Bugs, reproduced on the live site first.** Once drawn, a marker only ever moved: it never turned, stopped or went grey, and the open panel stayed frozen. Markers are now replaced when
their look changes (`lib/vesselLook.ts`) and the panel reads `/api/vessels/{mmsi}` every minute. Also fixed: a link to a small ship opened nothing; a link with only an MMSI did not move the
map; the panel ran off a phone screen; a filter matching no ship was taken for a feed failure and kept the old ships; WebGL mode drew silent ships as live and its ships could not be clicked; ship names went into the risk and
event labels unescaped. The panel's history merges the hourly `anchored_episodes` fragments: 18 of 20 sampled ships with port calls showed repeats (HMM JAKARTA: 49 rows, now one 77 h stay).

**New.** Name on hover, a ring on the open ship, legend rows that switch ship classes off, region shortcuts framed on the ships there, search on the server over every ship (IMO included,
arrow keys and Enter), Esc to close. Filters, view, open ship and hidden classes are in the address, so any view can be shared. "Dark" is now "not heard for 3 h": our feed misses many places,
so silence there says little about the ship.

**Lighter.** The map polls `/api/map/vessels` (drawn fields, ocean-going only): 82 kB gzipped a minute against 333 kB. `/api/vessels` is unchanged for other users.

**Replay.** `/api/replay` serves the last 24 h of 10-minute snapshots as changes only (144 frames, 2,156 ships, 216 kB gzipped). Nothing is interpolated, and a ship disappears while it is
not heard.

**Not done.** The deck.gl rewrite of roadmap Phase 4: on a desktop the idle map used under 1% of the main thread (8 s sample, headless Chrome), so drawing is not the bottleneck.

## 2026-12-28 - Straits we cannot hear show IMF PortWatch (Phases 11 and 12)

**Our counts against PortWatch**, ships a day. Old feed: 2026-06-10 to 12-13, without 08-05 to 09-09, weekly correlation over 20 weeks. New feed: 12-25 to 12-27, against
PortWatch's last four weeks to 12-13. Cargo is every AIS cargo code against container, dry bulk and general cargo ships together, which settles the open question on container ships.

| Strait | Tankers, old feed / PortWatch (r) | Cargo, old feed / PortWatch (r) | Tankers, new feed / PortWatch | Cargo, new feed / PortWatch |
|---|---|---|---|---|
| Dover | 47.9 / 54.7 (0.44) | 120.2 / 98.2 (0.53) | 27.7 / 55.7 | 51.7 / 99.6 |
| Gibraltar | 25.7 / 41.5 (0.24) | 55.6 / 84.1 (-0.05) | 26.3 / 39.2 | 69.0 / 88.0 |
| Singapore / Malacca | 10.4 / 74.0 (0.06) | 28.2 / 142.5 (0.00) | 83.0 / 74.5 | 210.0 / 139.6 |
| Cape of Good Hope | 9.2 / 18.1 (0.00) | 42.5 / 63.0 (-0.56) | 0 / 16.2 | 0 / 50.4 |
| Suez | 3.9 / 15.4 (0.29) | 8.1 / 25.5 (-0.41) | 0 / 14.0 | 0 / 28.9 |
| Panama | 1.9 / 12.9 (-0.11) | 5.0 / 13.6 (-0.30) | 0 / 12.3 | 0 / 13.0 |
| Bosphorus | 1.7 / 15.5 (0.78) | 3.3 / 42.1 (0.86) | 0 / 12.6 | 0 / 31.5 |
| Hormuz | 0.1 / 2.6 (-0.15) | 0.4 / 4.0 (-0.12) | 1.0 / 0.7 | 0 / 2.0 |

**Withheld** everywhere (`common.TRANSITS_WITHHELD`), the brief included: the last five, and Bab el-Mandeb, never heard. The new feed has about 230 ships in the Bosphorus box, all on the
Marmara side, so none is ever seen crossing. **Kept:** Dover, Gibraltar and Singapore. The new feed has only three full days, none of them covered by PortWatch yet, so they are unproven;
test planned in the roadmap.

**On the site.** `/cycle` has a chart of ten straits by ship type since 2019, and Hormuz and Suez are live tiles instead of gaps. Analytics shows the same chart for a withheld strait. Their
thresholds are halfway between the disrupted level and the year to October 2023: 29 tankers a day at Hormuz (0.8 now), 14 container ships at Suez (14.9 now, crossed). Set with the data in
view, so a marker and not a tested rule.

**Seen on the way.** Container ships through Suez rose from 9 a day in summer to 15 in December, and fell from 20 to 11 at the Cape. Bab el-Mandeb stays near 6: ships crossing the Red Sea
with AIS off are missing there.

## 2026-12-26 - The 2,000-ship minimum for forecasts holds on the new feed

`eta_serving.FEED_MIN_HEARD` stays at 2,000. The first two full nights on Open Waters clear it: 2,522 ships heard at 03:20 UTC on 12-25 and 2,611 on 12-26; hourly counts since the
change run from about 2,400 to 2,640. On 12-26: 940 ETAs for 307 ships, and a next-port list for 333 ships, 82 of them bound for a port AIS does not hear.

## 2026-12-26 - Nothing is compared with the old ship feed any more

**Found.** The brief of 00:51 UTC gave 14 moves, among them Osaka and Kobe's queue (z 10) and Singapore's transits (242 against 93): it compared the new feed with 23 days of
the old one. The congestion tables did the same (Singapore 2.45 times its usual level).

**Changed.**
- Brief: once the window is on the new feed, days from before `common.FEED_SINCE` are no baseline (`drop_other_feed`). The 14-day rule does the rest: every item reads
  "N usable baseline days on the new ship feed, 14 needed" until about 2027-01-08 04:00 UTC. On the same brief: 0 moves, 46 not judged, 8 held back.
- With nothing judged, the page and the 06:30 email said "nothing moved". They now say that nothing can be judged yet.
- Congestion of ports and straits: no baseline while the feed is under a week old (until 2026-12-31 04:00 UTC), then only its own days (`common.baseline_window`). A new feed
  takes a day or two to register ships at anchor: Santos 0 to 2 on 12-24, 19 the day after, about 50 before. With a 2-day average it read as 5.5 times its usual level.
  This replaces the filter on covered straits, which left Suez Roads and other silent anchorages in the port table.

**Cleanup of the same work.** One hook for the regions lost, fetched once instead of every minute; one text for "No ship data at"; one place for the provider's link and the date of
the change; `port_list_nightly.heard_at` instead of the same loop twice.

**Left as is.** The 7-day transit counts still span both feeds until 12-31.

## 2026-12-26 - The site says where the new feed no longer hears

**Found.** Coverage was judged on the last 7 days, so two days after the change of feed it still followed aisstream.io: Suez, Panama, the Cape and Taiwan
"covered" with 0 ships, West India "not covered" with 139. The strait congestion list showed Panama and the Cape as empty.

**Measured** (hours with a ship heard, of the 47 since the change): Suez, Panama, Taiwan, the Cape, the Arab Gulf and the Laconian Gulf 0, Tubarao 1, US East Coast 18.
New: West India and Hormuz 47. UK North Sea still counts as covered, at 3 ships an hour instead of 39.

**Changed.**
- `live.covered_regions` counts only days since `FEED_SINCE` (2026-12-24 03:58 UTC), and only ships heard since then.
- A strait that is not covered is left out of the congestion list.
- A notice on Analytics and Brief gives the change and the regions lost (`lib/feedChange.ts`). It goes away after 90 days, the longest chart window.
  The home page lists the lost regions under "Data sources", for as long as they are silent.
- Six daily charts mark 24 December with a "new feed" line. The speed chart's days read "12-24 00:00:00"; they now read "12-24".

**Left as is.** Baselines still mix the two feeds: the 7-day transit counts, the congestion factors and the brief, which on 12-26 reports Osaka and Kobe's queue (z 10)
and Singapore's transits (z 6.7) as moves. The notice says so; the figures are not corrected. (The brief and the congestion factors were, later the same day: entry above.)

## 2026-12-24 - Credits for the new ship feed

The ship positions come from Open Waters since 03:58 UTC (market-data CHANGELOG, same date), whose terms ask for a credit wherever the data
is shown. The ship map carries one in its attribution line, every page links to "data sources", and the home page lists each upstream feed
with its licence (`frontend/src/lib/aisSource.ts`, wording from openwaters.io/ais/faq/license). The banner and the "no coverage" notes
no longer name aisstream.io. On phones the ship-count box sat on top of the map credits; it is now above them.

**Left as is (decided 2026-12-24):** the volunteer data is under the ODbL. Open Waters reads it as asking a site that publishes a map made from a changed copy to offer that
copy under the same licence. `/api/vessels` is public, but nothing on the site states a licence for it. No line is added.

## 2026-12-24 - Satellite port visits make the next-port list better: the locked test passes

`docs/eta/PREREG-port-list-visits.md`, judged once on 15 nights of 2026-11-19 to 12-05 (3,304 ship-nights, two silent nights left out as amended). All
four hypotheses pass (Holm p 0.0004).

| | Our stops only | With GFW visits | Gain (95%) |
|---|---|---|---|
| H1 first port is right | 78.2% | **82.2%** | 3.0 to 5.1 points |
| H2 true port among the five | 89.0% | 94.0% | 4.0 to 6.0 points |
| H3 first port, next stop heard by us | 84.0% | 85.3% | 0.3 to 2.4 points (it had to be no more than 2 worse) |
| H4 first port, crew's port not heard by us | 77.7% | 82.0% | 2.7 to 6.1 points |

- Most of the gain is where only GFW saw the next stop: 69.4% to 77.5% (1,324 ship-nights). Part of the truth there is the source the new list learns from.
- Where we heard the next stop, the true port is among the five slightly less often: 96.4% against 97.3%.
- **No chance is shown for ports we cannot hear.** The condition was every band of 100 ports or more within 10 points. For those ports the 60-70% band is
  10.1 off (65.3% stated, 75.4% seen, 175 ports). Over all ships the same band is 12.1 off. The stated chances are too low there, not too high.

**What changed.** `port_list_nightly.USE_VISITS` is on: the shadow list learns from the visits and lists with them, and the first run refits. `next_ports.heard`
says whether AIS hears ships stop at a port; where it does not, `runner_destination` gives no chance. `--score` counts stops that only GFW saw and
waits 15 days instead of 7. Still in shadow: nothing is served before 2027-02-08. Use of the visits on this free public site is allowed (confirmed by the owner the same day).

The first run with visits (04:32 UTC, by hand through systemd) listed 273 ships, 71 of them bound first for a port we cannot hear: 5 min 40 s with the
refit, 2.0 GB peak under a 3 GB cap. That night therefore has two lists, the 04:12 one without visits.

The week of 11-26 was replayed with `scripts/port_list_visits_week.py`: the locked `week_lists` stops on a night without ships (11-30, 12-01), the script
goes past it and changes nothing else.

**Not known.** All of this is on the old ship feed. The list has not been judged on Open Waters.

## 2026-12-24 - Four forecasts tried on the ship data, none worth building

Question: what can the ship data predict that a plain average or the crew does not already say? Quick, exploratory tests on nights of 2026-10-05 to
11-08 (satellite: 08-16 to 11-04). Nothing was locked, no later night was looked at, nothing is served. The scripts are not in the repo.

| Forecast | Against | Result |
|---|---|---|
| Ships arriving per port, 1 to 7 days ahead (65 ports), from the next-port list | the port's recent mean | squared error 0.2% lower at 1 day (95%: 2.3% worse to 7.5% better), higher at 2 days and more |
| Ships arriving per country and type, 1 and 2 weeks ahead (141 cells), from ships known to have left port, GFW visits | the recent mean | 0.5% and 0.7% worse |
| Will a ship in port leave within 24 h | port and time already spent | Brier 0.206 to 0.200, 3% better (2 to 4%) |
| The reported port is wrong, the next-port list knows the right one | the crew | right about 1 time in 3, see below |

- **Most arrivals cannot be seen coming.** Of 17,044 next-day arrivals, 19% were under way and heard in the last hour, 10% heard but stopped, 17% heard
  1 to 6 h before, 55% not heard. With satellite visits and their 5-day delay, 33% of the next week's arrivals had a known departure.
- **Country totals hold little to forecast.** Around their recent mean they vary 1.2 times as much as pure counting noise.
- **This speaks against phases 2 to 5 of `research/supply-nowcast`**, which forecast arrivals per zone the same way. Longer horizons and
  tonnage were not tested. Whether to close them is still to be decided.

**Ships whose reported port looks wrong.** Built with tests, then taken out before anything was locked or scheduled. A first count looked good: with ports 40 nm
apart and a ranker score of 0.6 or more, the flagged port was right on 71% of voyages, the crew's on 23%. That left out ships with no stop
seen within 7 days, and they were half of the flags. Some were on ocean crossings: a ship leaving Seattle for Yokohama was flagged for Seattle, and
the crew could not be proven right within the week. Every flag counted, and followed for 30 days (28 nights):

| Rule | Cases | Next stop at the flagged port | At the crew's | Elsewhere | None seen |
|---|---|---|---|---|---|
| Score 0.6 or more | 74 | 31% | 24% | 9% | 35% |
| Chance 0.4 or more | 40 | 33% | 25% | 15% | 28% |
| Chance 0.5 or more, reported port within 120 h | 13 | 46% | 15% | 15% | 23% |

Six of the last row's 13 flags are ships that reported Ust-Luga and were flagged for a stop off Estonia, most of which then went on to Ust-Luga. **Do not judge
such flags only on ships whose stop was seen.** It could be tried again if port visits fill in the unseen third
(`docs/eta/PREREG-port-list-visits.md`). The nights from 2026-11-14 on have not been used for this question.

**Also.** `freight-gfw.timer` is installed (01:40 UTC): it had been written but never enabled. The ETA gate's locked test has an amendment for the change
of ship feed (`docs/eta/PREREG-gate-amendments.md`).

**The feed changed on 2026-12-24 at 03:58:37 UTC**, when `ais-collector` restarted on Open Waters. The amendment's second part starts there.

## 2026-12-24 - The site says when the ship feed is partial

From 2026-12-23 07:56 UTC aisstream.io sent about 220 ships an hour from 3 or 4 regions, against 4,300 from 22, and the site still said
"live": `feed_status` only looked at the age of the newest write. New state `partial`, with `partial_since`, and a banner that says so.
The verdict comes from the hourly check in market-data (`ais.feed_check.verdict()`, a small state file, no extra database read). It needs two bad
checks in a row and expires if the check stops running for 3 hours; `stale` and `down` still win when the feed is silent.

## 2026-12-23 - Container freight futures: three simple fair values, all killed (Phase 17)

Locked test (`docs/container/PREREG-ec-fair-value.md`, `backend/scripts/ec_fair_value_test.py`): 19 expired contracts of the Shanghai-Europe
future (INE: EC), 128 weekly decisions from 2024-04-30 to 2026-10-30, positions held 60 to 20 sessions before expiry, 0.15% cost a side.

| Rule | Net P&L | Sharpe | Mean absolute error (futures: 16.2%) | Verdict |
|---|---|---|---|---|
| A, rates do not change | +7.0% | 0.06 | 30.7% | killed (condition 5) |
| B, season and momentum | -70.3% | -0.67 | 25.3% | killed |
| C, ships returning to Suez | -7.4% | -0.20 | - | killed; 56 of 113 time-shifted signals do as well |

- **The curve already holds the season and the trend:** its error is far below both fair values. The 20% miss at 40 sessions is
  the market's uncertainty, not a mistake these rules can use.
- **Decision:** no fair-value desk, no paper book, no page. The rules are not tuned further on these contracts.
- **Seen, not tested:** always long made +131% of the book (Sharpe 0.99, p 0.11), so prices sat below the final settlement on average.
  It was a reference line, not one of the three rules. Only contracts expiring after today could test it, under a new lock.
- **Limits:** spot is Drewry's Shanghai-Rotterdam rate converted with past settlements, because the settlement index history (SCFIS) is behind a login.
  A model with that history, carrier capacity or announced price rises was not tested.
- Before the lock, eight deliberate faults were put in the code. One (positions reversed) passed every test, so a test was added.

## 2026-12-23 - Every Fleet tile opens the list it counts

Elevated (score 25 and over) opened the list for 50 and over, and all three risk tiles kept the page's default of tankers and bulk carriers
while counting every ship type. Each tile now drops the other filters and shows all types, so number and list agree (6,733 / 2,801 / 858 / 173).
The "High risk" button in the filter bar still adds to the filters already set. Reloading `/fleet` also keeps the page number: the search-box
effect ran on load and reset it to page 1.

## 2026-12-23 - The OFAC tile lists only sanctioned ships

On `/fleet` the tile opened the list of risk scores of 75 and over, which mixes the 173 sanctioned ships with others. `/api/fleet` and its CSV
export now take `ofac_only`, and the tile uses it. It also drops the other filters and shows every ship type, because the tile counts them all:
36 of the 173 are not tankers or bulk carriers, the page's default. An "OFAC only" box in the filter bar shows the filter and
combines with the rest. The High Risk and Critical tiles switch it off.

## 2026-12-23 - Browsers check for a new version on every visit

nginx sent no `Cache-Control`, so a browser guessed how long to keep a page and could show the old site after a deploy (seen while testing
the phone layout). Pages are now `no-cache` (a 304 when nothing changed); `/assets/`, whose names carry a content hash, is kept for a year, and
a missing asset is a 404 instead of the home page.

## 2026-12-23 - Phone layout

Four analytics tabs were 27 to 233 px wider than a phone screen. The two-column grids had no column rule below `lg`, so a card grew to its
content: every such grid now starts with `grid-cols-1`. List rows printed name, type and region with no break point between them, so once the
cards fitted, the text ran under the figures: the figures now drop to a second line when both do not fit. The site menu needs 948 px, so
the menu button now stays until 1024 px (it was 768). On a phone the pipelines map is above its list, no longer a 70 px strip beside it.

## 2026-12-23 - Four numbers on the site were wrong

| Shown before | Now (01:40 UTC) | Cause |
|---|---|---|
| OFAC sanctioned: 0 | 173 in the registry | The Treasury file changed its XML namespace, the parser found nothing, and an empty list was stored as "no ship is listed" |
| Laden tankers: 1,225 | 224 | Laden bulk carriers were counted too, and so were silent ships |
| 6,666 vessels reporting in the last 3 h | 4,969 | The collector's write time was read as the time a ship was heard |
| Hormuz: 0 ships, covered | No coverage | One ship heard there on 17-18 December was enough to count as coverage for a week |

- **Sanctions.** 1,541 listed ships, 443 known to us, 173 in the registry, 63 heard in the last 7 days. Each goes to a risk score of
  100. The check looks for ships only. A list that cannot be read, or holds under 500 ships, now fails the nightly
  crawl after its fetches and keeps the old flags. The flags in PostgreSQL, which the site reads, had never been refreshed
  for ships already stored: only the DuckDB copy was. `--sanctions-only` refreshes both without asking Equasis anything.
- **Age.** `LIVE_HEARD` (`app/live.py`) replaces the write time by `ais_snapshots.pos_ts` in every query about recency. The collector is
  unchanged, and so are the ETAs issued: `eta_serving` already read `pos_ts`. Ages can read up to 10 minutes high. Ocean-going ships went from
  2,549 to 1,776, and every analytics count that uses them fell too.
- **Coverage.** A basin is covered when ships were heard on more than half as many days as in the best basin over the week. Hormuz
  and the Arab Gulf drop out (2 and 3 days of 8); nothing else changes.
- **Suez transits** are withheld on the analytics pages and in the brief, as on `/cycle` since 2026-12-14. The brief's first item had been
  "Suez transits 18 against a usual 1". Ships now in the canal are still shown.

## 2026-12-22 - Global Fishing Watch port visits: good enough to learn from, four days late

Tested as a source of arrivals at ports our AIS does not hear. Sample: `public-global-port-visits-events:latest`, boxes around about 35
ports, November and early December. Nothing is built or shown.

- **It finds the stops we hear.** Of 5,488 stops of 6 h or more at nine ports, 16 to 29 November, about 92% have a visit by the same ship.
  Rotterdam is lowest at 84%, Singapore 96% once the box is wide enough.
- **It finds ships where we hear nothing.** Ships that reported one of 23 such ports from 5 to 18 November: 77% have a visit there
  within 15 days (Osaka 97%, Laem Chabang 95%, Nagoya and Gdansk 93%, Cork 89%, Vancouver 87%, Busan 73%, Fujairah 55%,
  Suez 23%). At Rotterdam and Zeebrugge, which we hear, 77% and 79%: the rest changed plan or were missed.
- **It is about four days late.** On 2026-12-22 at 23:00 UTC no visit was later than 12-18. Our stops of 12-18 were 72% there, of 12-17 83%,
  of a week or more before about 90%. Usable to learn and to score, not to say where a ship is now.
- **River ports are recorded at the river mouth.** Of 96 ships bound for Hamburg none has a visit at Hamburg, 86% have one between the Elbe and
  the Weser, mostly under the unnamed `deu-deu-611`. A port needs its own list of anchorages, not a circle.
- **A visit starts earlier than our stop**, by 1 to 10 h (median) at most ports, because it opens at the outer anchorage. Its start
  is not an arrival time in our sense.
- **Correction.** The note of 2026-10-29 said GFW files tankers under `cargo`. In these visits 523 of 536 Aframax, Suezmax,
  VLCC and ULCC are `other_non_fishing` and 8 are `cargo`. A `cargo` filter would leave the tankers out.
- **Licence.** Non-commercial use only (CC BY-NC 4.0). The API terms also say one may not "create any derivative products from the
  API". That sentence is about the API's software, but it could be read to cover a model trained on the visits, so it is a question
  for GFW before anything is built.

## 2026-12-22 - The crew's own arrival time is kept from today

The collector now writes it into every 10-minute snapshot (`ais_snapshots.eta`, market-data changelog of the same day), and
`analytics.reported_eta` gives it a year. Nothing is scored and no page changes. Earlier values were overwritten and are lost.

In the live table at about 03:30 UTC (6,987 ships; 2,661 moving faster than 3 kn):

| Crew's time | All ships | Under way |
|---|---|---|
| 0 to 30 days ahead | 33.8% | 65.5% |
| Already past | 53.6% | 28.5% |
| More than 30 days ahead | 3.3% | 1.9% |
| None sent, or not a time | 9.2% | 4.0% |

So the comparison with our ETAs will cover about two ships under way in three, and has to say what it does with the rest.

**Found on the way.** The nightly backup restarts the collector, which forgets every ship until its next static message. On
2026-12-21: 6,084 ships saved before, 1,505 at 02:45, about 3,400 when the 03:20 ETAs were issued. The fix changes which ETAs are
issued, so it waits for the locked test of 2027-02-08 (`docs/eta/ROADMAP.md`).

## 2026-12-22 - The next-port list runs every night, in shadow

`analytics.port_list_nightly` (`freight-port-list.timer`, 04:12 UTC) adds the day's tracks to its own store, lists five
ports for every ship under way and saves them in `data/port_list.duckdb`. It issues no ledger call and no page reads it.
The switch is `app/runner_destination.py: SERVE_PORT_LIST`, off: turned on, the vessel card's "Predicted destination"
shows this list. A normal night takes about 25 s and 0.4 GB, a weekly refit 2 min and 1.2 GB.

- **Same list as the replay.** For the nights of 11-20, 11-26 and 12-07, a store cut at the issue time and the full one
  give the same ports in the same order for all 903 ships.
- **Chance per port**: that AIS sees the ship stop there next within 7 days, for all ships under way and not only
  those that stop. Over four weeks out of sample, stated 65 / 75 / 85 / 94% came true 71 / 79 / 83 / 91%. In the newest week
  alone the top band was 94% stated, 84% seen (141 ports).
- **Weekly refit** on the newest 35 settled nights, refused if it no longer beats today's rule. First one: first port right
  82.1%, today's rule 63.2% (3,980 ship-nights, each week ranked by a fit on older nights).

**Found on the way: ports we cannot hear.** The ranker learns from stops AIS heard. A ship that had just left Rotterdam for
Cork was listed Rotterdam 57%, Cork 3%, because the next stop we hear is its return. 135 of 440 ships reported such a
port that night. The list now puts it first, with no chance. Among the ship-nights of the locked test:

| Port the crew reported | Ship-nights | Published | Crew's port, else nearest | New list |
|---|---|---|---|---|
| Heard by AIS (10 ships or more in 60 days) | 2,371 | 56.9% | 81.0% | 86.3% |
| Hardly heard (1 to 9) | 23 | 26.1% | 17.4% | 60.9% |
| Never heard | 311 | 27.3% | 1.3% | 61.1% |
| None we can read | 523 | 39.2% | 27.5% | 66.9% |

Without the 311 the list is right about 83% of the time and the published one 53%, so they do not flatter the test. But on
those 311 "right" means the next stop we hear, which may come after the real one. Where the crew's port is heard, most of the
gain over the published score is simply trusting the crew at once.

## 2026-12-22 - A ranked list names the next port 81% of the time, against 51%

**What it is.** `analytics.port_list` lists the ports a ship may stop at next and ranks them with a LightGBM classifier.
To the crew's port and the nearest ones ahead it adds what earlier ships did: where ships with the same message
stopped, where ships in the same waters on the same course stopped, the usual next port after the last one, and the
ship's own past ports. Offline only: nothing served reads it.

**Test**, locked before the look (`docs/eta/PREREG-port-list.md`), run once on the 3,228 ship-nights behind the published
score (2026-11-14 to 12-11). The ranker was fitted on 09-21 to 10-25. All four hypotheses pass (Holm p 0.0004).

| | Published | New list | Gain (95%) |
|---|---|---|---|
| First port is right | 51.0% | **80.6%** | 27.7 to 31.6 points |
| True port listed, same number of ports | 53.8% | 85.5% | 29.9 to 33.7 points |
| Right port and within 6 h | 35.3% | 51.6% | |
| Median error of the first port's time | 8.2 h | 4.1 h | |
| Mean error | 27.2 h | 22.3 h | 4.2 to 5.8 h |
| First port is right, next stop over 20 nm away | 47.9% | 75.1% | |

With 3 ports the true one is listed 89.8% of the time, with 5 ports 92.6%.

**The time is better only near the port.** Under 12 h the median error falls from 2.7 to 1.5 h. From 24 to 48 h it does not
improve (18.7 h, now 19.7 h) although the right port goes from 45% to 79%: that far out, ships stop later than
distance / speed says.

**Against today's rule itself** (the crew's port, else the nearest one ahead; 64.2%) the gain is 14.8 to 17.9 points. That
rule does better than the published score mostly because it keeps the crew's port under 10 nm, which serving drops as
"already there". Without those ports it is right 52.7% of the time (checked after the test).

**Limits.** One autumn, and stops our AIS hears. The ranker needs refitting as messages and trades change; how fast it
ages has not been measured.

## 2026-12-22 - The right-port score uses the ship's real next stop

`eta_arrival_prob.port_stops` finds every stop of 2 h or more from the positions received, at any port, and
`end_to_end` scores against those (why: next entry). Published figures, same calls:

| | Before | Now |
|---|---|---|
| Likeliest port is right | 58.5% | 51.0% (49 to 53) |
| Nearest port is right | 46.9% | 41.9% |
| True port on the list | 62.7% | 53.8% |
| Median error, likeliest port | 7.7 h | 8.2 h |
| Median error, had we known the port | 4.3 h | 3.3 h |
| Mean cost of a wrong port | 4.3 h | 7.0 h (6.0 to 7.9) |

`python -m analytics.eta_arrival_prob --end-to-end-only` rewrites that block of the committed file and nothing else:
the fit behind the chances shown on the site is unchanged, and so are the ETAs and the ledger.

## 2026-12-22 - Audit of the ETA scorer and arrival labels

**Method.** 17,427 live calls (5,391 ships) issued 2026-11-09 to 12-13, checked against the positions really received
(`pos_ts`): stops of 2 h or more were found again from the raw tracks, with the miner's thresholds but without its
rings. Nothing served and no ledger row was changed.

**Wrong: the right-port score is too high.** `end_to_end` looks for the ship's next port call in our arrival tables.
Those hold reported ports only for ships already called there, so a stop elsewhere was dropped, or replaced by a later
stop at a port we do watch. Same scorer, same calls (issued to 12-11), true next stop from the raw tracks:

| | Published | Today's tables | Raw next stop, near a seaport |
|---|---|---|---|
| Likeliest port is right | 58.5% | 57.6% | **51.0%** (49 to 53) |
| Nearest port is right | 46.9% | 45.7% | 41.9% |
| True port on the list | 62.7% | 61.8% | 53.8% |
| Right port and within 6 h | 39.2% | 37.8% | 35.3% |

Of 3,228 true next stops, 20% were missing from our truth and 5.5% were given another port. Ports left out because the
ledger had logged them on an earlier night explain 3% of the unlisted ones.

**Flawed, small effect:**

- **Strait passages scored too early.** An approach still open when the miner runs is stored as if it ended there, and
  the ledger settles it for good. 97 of 1,534 passages (6%) were scored on an arrival that later moved. Median error
  0.57 h, 0.58 h with the final times.
- **Ships that stop inside a strait's ring** are 9% of passages, with a median error of 9.6 h against 0.46 h for the rest.
  Closest approach means little for them.
- **One arrival per stay.** A ship that never leaves a ring for 24 h gets one arrival, so its later calls there expire.
  168 of 11,161 expired guessed calls (1.5%) and 86 of 1,964 reported ones (4.4%), a third of them at Durban. The
  arrival rate of reported ports would be 27.6%, not 24.3%.

**Holds up:**

- Port arrival times: 99% within an hour of the raw track.
- Stored errors and interval flags: all 3,657 recomputed, no difference.
- Position age at issue: median 5 minutes. Allowing for it changes no conclusion.
- Repeated positions are about 40% of backtest samples beyond 24 h, but distance / speed does as well on them.

**Read the 24-48 h backtest with care.** In 49% of its port samples (audited ships, fresh positions) the ship stopped
somewhere else first, so it was not yet on its way. That does not explain the model's lead: on live arrivals at 24-48 h
true lead without such a stop, the model is at 7.9 h against 18.8 h (94 arrivals, chosen after the fact).

## 2026-12-21 - ML scoring 6 times faster, and phase 10 closed

**Resumed nights read live (10.5).** 12-18 to 12-21: all 96 targets resumed every night, stage 7b takes 47 to 58 s
(1,991 to 2,143 s before), sample building 16 to 26 s (about 830 s). Process peak 3.5 to 3.9 GB, under the 5 GB
cap. Whole pass 19 to 26 min on the three nights it did not wait for a retrain.

**But stage 7c.5 (ML scoring) had slowed down**, from about 180 s to 731 to 1,067 s since 12-17.

**Cost.** LightGBM takes each row through all trees before the next row. The P50 heads have 8,000 trees, more than
the CPU cache holds, so every row reloaded the model from memory.

**Fix.** `eta_ml._predict_in_tree_blocks` runs all rows through 200 trees at a time and adds up the blocks. Live
serving and the retrain use it too. Same busy server, 8 threads, logratio P50 head: 0.62 to 0.08 ms per row. Blocks
of 50, 100, 400 and 800 were slower.

**Checked** on the whole table (5,365,945 rows): 174 s, where the 12-21 night took 1,067 s. All 82 stored metric rows
come out the same, to 1e-12.

**Not explained:** why the step slowed on 12-17 exactly. That night the samples began to be read back from the
table, in another row order, but order made no difference in a test on a busy server. Two of the slow nights were
otherwise quiet, so other jobs are not the main cause.

## 2026-12-17 - Phase 15 closed: strait transits do not help forecast tanker rates

**Question.** Once PortWatch has published a week, does it help forecast the next four weeks of BDTI (crude) and
BCTI (products), beyond the index's own recent moves? Rule locked first: `docs/transits/PREREG-transits-vs-tanker-rates.md`.
Four tests, 278 forecast weeks each, 2021-06 to 2026-11. Positive = squared error removed.

| Signal -> index | against own moves | against "no change" | Holm p | before the Hormuz closure |
|---|---|---|---|---|
| Hormuz deadweight -> BDTI | -4.4% | -5.7% | 1.00 | -0.7% |
| Hormuz deadweight -> BCTI | -7.4% | -9.7% | 1.00 | -6.4% |
| Cape share (detour) -> BDTI | +0.2% | -1.1% | 1.00 | -3.7% |
| Cape share (detour) -> BCTI | -2.1% | -4.3% | 1.00 | -4.1% |

All four fail. Nor does anything appear at 1, 2 or 8 weeks, with the release a week later, with Bab el-Mandeb in
place of Suez, or without 2020. Randomly shifted signals do as well as the real one in 17 to 57 cases of 84.

**One half looks good and is not a lead.** Cape share -> BDTI in the second half: +5.2%, p 0.004 unadjusted. The
first half is -5.2%, it is worse than nothing up to the closure, and its slope is negative: more detour, lower
rates, against the mechanism. Only a small effect could still hide here: the test sees several per cent at best.

**Found on the way.** PortWatch is published on Tuesday up to the Sunday before: two days late, not "about a week"
as the roadmap said. Its licence allows download, derived work and publication with attribution; commercial reuse
needs permission (copyright@imf.org). Daily transits for 28 straits since 2019 are now in
`market_data.portwatch_chokepoints` (`loaders.load_portwatch_transits`), refreshed by hand for now.

## 2026-12-17 - Phase 10.3 and 10.4: the nightly ETA stages resume instead of re-reading history

**Why.** Stages 7b (arrivals) and 7c (samples) re-read the whole 5 GB AIS store every night. Journal,
12-12 to 12-16: 7b 1,991 to 2,143 s, process peak about 3.0 GB; 7c 998 to 1,057 s, peak 2.6 to
3.6 GB; cgroup at its 5 GB cap. This also answers the open question on the traced nights: 7b takes
twice the time of 7c, and their memory peaks are close.

**7b.** Each target saves its open approaches and last positions as of the last midnight
(`eta_mine_state`, 53 MB in all) and carries on from there. The roadmap's lookback was dropped:
the longest approach lasts 94 days, so a safe lookback would re-read most of the store. The laden
flag is re-checked every night against each vessel's current deepest draught.

**7c.** `eta_samples_built` records which arrivals have samples; only new or changed ones are built.

**Full rebuild** happens by itself when the rules change (source hash, both stages) or past AIS rows
are rewritten (row count, 7b), and by hand with `python -m analytics.build --full-remine`.

**Behaviour change.** An unreadable AIS store used to pass for "no ships". Now the stage fails, is
logged and skipped, and the saved state stays as it was.

**Rehearsal on copies of the real databases:** full build as of 12-14, resumed to 12-15 and to 12-16
21:00, against a full rebuild by the old code as of 12-16 21:00.

| | Old code, full | New code, resumed | Differences |
|---|---|---|---|
| Arrivals | 250,996 | 250,996 | 0 |
| Samples | 5,214,492 | 5,214,492 | 0 in any column |
| Metric rows, ML included | 132 | 132 | 0 |
| 7b | 3,323 s | 57 s | |
| 7c, without ML scoring | - | 46 s | |

The old run shared a busy box: compare with the journal figures above. Stage peak on resumed nights
2.2 GB, without ML scoring (about 180 s more in production).

**Tests:** `tests/test_eta_mine_resume.py` replays six nights and compares each with a full build.
**Not seen live yet:** two resumed nights to read, ROADMAP 10.5.

## 2026-12-16 - Rhine barge draughts against the river: real, but the locked test fails on size

**Rule** fixed before any draught was compared with the river: `docs/rhine/PREREG-barge-draught.md`. Code:
`backend/scripts/rhine_barge_test.py`. Each barge is compared with itself, and barges bound above Kaub
with barges that stay in the delta. River: measured flow at Lobith.

**Locked result: FAIL**, on one condition of three. When flow doubles, barges bound above Kaub report
0.189 m more draught than delta barges (standard error 0.030). The rule asked for 0.20 m. 1,040 trips
by 262 barges.

| Condition | Asked | Found |
|---|---|---|
| Effect | 0.20 m | **0.189 m** |
| p, clustered by week | < 0.01 | 0.000001 |
| To 4 August alone | 0.10 m | 0.274 m |
| From 9 September alone | 0.10 m | 0.169 m |

**Reading.** The link is real: no time shift of the flow series (56 tried) gives as much, and delta
barges do not move (-0.008 m). It is too weak for a loading index: over
the last 31 days Kaub rose about 1.3 m when flow doubled, some seven times what the barges report. 42% of
these barges never change their reported draught.

**Deciding nothing:** lower Rhine and Ruhr 0.223 m (2,517 trips); tankers 0.223 m, dry cargo 0.105 m.

**Source found.** Rijkswaterstaat serves measured Lobith flow with history, free and without a key.
PEGELONLINE gives Kaub for 31 days only. Useful for Phase 6.1.

## 2026-12-16 - LNG arrivals against terminal stocks: the locked test fails, on Gate's dates

**Rule** fixed before any stock was read: `docs/lng/PREREG-arrivals-vs-stocks.md`. Code:
`backend/scripts/lng_arrival_test.py`. A call is a tanker of 200 m or more stopped within 300 m of an
LNG jetty for 6 hours or more. 107 calls since 2026-06-11.

**Locked result: FAIL.** Stock rose by the next day after 67.3% of calls against 56.1% of all days
(lift 11.2 points, p 0.019). The rule asked for 80%, 20 points and p < 0.01.

| Terminal | Calls | Rise after a call | Rise, all days | GWh received per call |
|---|---|---|---|---|
| Zeebrugge | 33 | 100% | 44.7% | 1,112 |
| Gate | 74 | 52.7% | 61.2% | 1,069 |

**Cause: Gate's stock rows run late.** One cargo is about 1,000 GWh, so at both terminals the number of
calls matches the gas received. But Gate's daily receipts follow the calls by exactly two days
(correlation 0.64, about 0 at zero and one day), in each of three periods, while a ship stays about 25
hours. Our rows equal ALSI's own answer. Likely, not proven: Gate reports the stock at the start of the
gas day, not the end.

**After the fact, with Gate read two days later:** June to 4 August, where the lag also comes out as two,
84.6% against 51.6%; 9 September on, 91.4% against 57.6% (81 calls, p 0.0001). Not a clean holdout: the
lag had been seen on the whole period first.

**Coverage.** Gate and Zeebrugge: close to every cargo. Huelva: 1,755 GWh per call, so about 6 in 10.
Dunkerque: 4 calls for about 50 cargoes, unusable.

**Traps.** `pos_ts` is empty before 2026-11-02: use `coalesce(pos_ts, snapshot_ts)`. About half the
registry has no ship type, so the jetty position identifies an LNG call better than the type.

## 2026-12-14 - One row per chokepoint passage, and what the corrected counts are worth

**Found.** The hourly job re-reads a 6 h overlap and stored a passage under way again on every pass,
with a later start: one Suez passage in November left nine rows. The brief and chokepoint congestion
merged the fragments when reading; `/cycle` Suez, transits, hourly timeline, heatmap, throughput
anomalies, chokepoint comparison, the 24 h count, transit risk and the vessel timeline did not.

**Fixed.** `detect.merge_transit_fragments` runs on every write (`build._store_transits`) and once over
the stored rows (`_compact_transits_once`, marked in `meta_watermark`). Rows of a ship in one strait that
overlap or sit within 2 h are one passage; a change of direction starts another. Dry run on the live
table: 455,310 rows to 75,251 passages, no vessel lost, a second merge changes nothing. The old rows are
in `backend/data/transit_events_before_merge_2026-12-14.parquet`.

**Checked against IMF PortWatch**, tankers per day on the same days, 2026-08-05 to 09-09 excluded:

| Strait | Stored | Merged | PortWatch | Weekly r |
|---|---|---|---|---|
| Dover | 401.1 | 49.1 | 54.9 | 0.64 |
| Gibraltar | 98.7 | 26.6 | 41.3 | 0.32 |
| Suez | 17.7 | 4.9 | 15.5 | 0.22 |
| Cape of Good Hope | 46.9 | 9.3 | 18.2 | 0.08 |
| Panama (7 weeks) | 17.1 | 3.7 | 12.4 | 0.07 |
| Singapore / Malacca | 36.7 | 10.2 | 73.5 | -0.18 |

Only Dover is usable as a tanker count. Suez looked right before because the duplicates made up for the
ships we miss. Elsewhere the week-to-week moves may be reception, not traffic.

**Also found.** `kind = 'bulk'` is every AIS cargo code (70 to 79), container ships included: Dover shows
123 a day against 24 dry bulk carriers in PortWatch. The Suez tile said "no container ships"; corrected.

**Suez withheld on `/cycle`.** After the merge the tile read 1.6 a day, from 9.1: three passages heard in seven
days. That is reception, not traffic, so the signal is now a published gap (`tier: missing`), like Hormuz.

## 2026-12-14 - A reported port follows the crew's message at once

**The bug.** A new reported port had to resolve the same way in 3 runs in a row before it replaced the old
one. The rule was set for hourly runs; the stage went nightly, so a change took 3 days. The entry below
has the cost: 43% of reported-port calls pointed elsewhere than the crew's message, and 4% of those arrived.

**Is any wait worth it?** No. Underway ships at 04:15 UTC on 27 nights (2026-11-14 to 12-10), 7,683
ship-nights, 1,393 with a new port in the last 24 h. Where both ports were over 10 nm away, the share that
came within 10 nm of each in the next 3 days:

| New port reported for | Ships | Went to the new port | Went to the old port |
|---|---|---|---|
| under 1 h | 52 | 12% | 4% |
| 1 to 3 h | 147 | 16% | 11% |
| 3 to 24 h | 962 | 26% | 7% |

**Message names no port we know** ("FOR ORDERS", a terminal), 19% of underway ships: the last port named was
reached 18% of the time when under 6 h old (57 ships), 6 to 10% when older. So it stands for 6 hours
(`_LAST_NAMED_H`), where it used to stand for up to 30 days.

**Now** (`eta_serving._reported_ports`): no saved state. `eta_destination_state` is no longer read or
written; the table is left in the database. Run read-only on live data at 05:04 UTC: 226 reported-port
ETAs, 222 for the port in the current message, 4 for one named in the last 6 h, none elsewhere. Of last
night's 197 for ships still under way, 94 were elsewhere.

**The locked test** covers calls issued from 2026-12-14, so this is recorded in
`docs/eta/PREREG-gate-amendments.md`. One night ran under the old rule.

## 2026-12-14 - Each ETA carries the chance that the ship goes there (E5)

**What it is.** `p_arrive`: the chance that our AIS sees the ship arrive at that target before the
call expires (`analytics/eta_arrival_prob.py`, fit in `app/static/eta_arrival_prob.json`). Shown on
`/eta` and in the vessel panel, filterable, logged with each call. It changes no ETA and drops none,
so the locked gate test is untouched. Targets where an arrival could not be seen get none.

**Why not the destination predictor's `prob`.** It is trained on voyages that arrived and sums to 1
over the shortlist, so it assumes the right port is listed. Its history was never logged either, so its
calibration on real calls cannot be measured.

**The crew's word carries it.** 15,946 calls issued 2026-11-09 to 12-11 whose deadline had passed:

| Guessed port, crew reports | Calls | Arrived |
|---|---|---|
| the same port | 1,566 | 59% |
| another port | 7,906 | 3% |
| nothing usable | 2,065 | 8% |

**Walked forward** over 12,675 calls (each night scored by a fit on calls already past their deadline),
Brier score against the past rate of the same kind and lead, vessel bootstrap:

| | Calls | Arrived | Model | Baseline | Difference (95%) | Calibration error |
|---|---|---|---|---|---|---|
| All | 12,675 | 21% | 0.081 | 0.119 | -0.042 to -0.034 | 1.2 pts |
| Guessed port | 9,136 | 12% | 0.057 | 0.098 | -0.046 to -0.037 | 1.3 pts |
| Reported port | 1,868 | 24% | 0.128 | 0.179 | -0.063 to -0.040 | 3.7 pts |
| Passage | 1,671 | 72% | 0.161 | 0.166 | -0.010 to +0.001 | 2.2 pts |

No gain on passages. Calls stated above 90% arrived 85% of the time, so the page shows ">90%" and
nothing higher.

**End to end.** 2,459 of 5,988 ship-nights had a port call seen within 7 days. Error of one ETA per
ship-night against that call, whichever port it was:

| ETA taken from | Right port | Median error |
|---|---|---|
| nearest port listed | 47% | 8.6 h |
| likeliest port listed | 58% (56 to 61) | 7.7 h |
| the right port, had it been known | - | 4.3 h |

A wrong pick costs 4.3 h of mean error (3.4 to 5.1). The right port was listed 63% of the time, which caps
what ranking can do. Reported ports are mined only for ships with an open call, so calls at other
ports are missed.

**Tried and dropped.** LightGBM: as good on ports, overstated passages (calibration error 16 pts). Rank among
the ship's guesses: the ledger logs only new calls, so it would not mean the same when serving.
Leave-one-out port rates: they leak (an arrival lowers its own rate), caught by a test; rates now come
from other ships.

**Found: reported ports go stale.** `_DEST_CONFIRM_STREAK` wants 3 consecutive runs before a new
reported destination replaces the old one. It was set for hourly runs; the stage is daily, so a change
takes about 3 days. 982 of 2,309 reported-port calls (43%) pointed to a port the crew no longer reported,
median 418 nm away. They arrived 4% of the time, against 44% for the rest. Fixed the same
day, entry above.

## 2026-12-13 - The model is served only where it beat distance / speed, with intervals from live arrivals

**The overdue decision gate, taken** (`analytics/eta_gate.py`, `app/static/eta_gate.json`). 3,417 live
arrivals, cases by call kind and the lead distance / speed gives. Mean of |model error| - |naive error|
on the same calls, one-sided vessel bootstrap, Holm over the 11 cases with 30 arrivals and a lead under 48 h:

| Kept on the model | Arrivals | Median, model / naive | Mean difference (95%) | Holm p |
|---|---|---|---|---|
| Guessed port, 0-6 h | 963 | 1.42 / 1.49 | -0.3 (-0.5 to -0.1) | 0.006 |
| Guessed port, 6-12 h | 233 | 3.81 / 4.47 | -3.1 (-4.5 to -1.8) | 0.001 |
| Guessed port, 12-24 h | 99 | 6.25 / 8.15 | -4.8 (-6.9 to -2.8) | 0.001 |
| Reported port, 12-24 h | 87 | 5.63 / 7.19 | -2.0 (-3.6 to -0.9) | 0.001 |

Every other case went to distance / speed, every passage included. From 48 h no time is shown.

**The statistic was chosen after seeing the results.** The roadmap's rule named none. The difference
of medians, as `eta_oot` uses, keeps no case after Holm (smallest p 0.33). The paired mean keeps
four. So the result that counts is the locked test on calls issued from 2026-12-14
(`docs/eta/PREREG-gate.md`), read once on 2027-02-08.

Under 48 h, on the same calls (so flattered): median 1.00 h and mean 3.41 h, against 1.15 and 4.07 for
the model everywhere and 1.05 and 3.87 for distance / speed everywhere.

**Intervals.** 10-90% range of actual / served time over the last 200 arrivals of the case. Walked
forward over 3,035 arrivals: 79% held (target 80%), and at 0-6 h the median width is 7 h. The old
band was 56 h wide there and held 86%; at 48 h+ it held about half. Absolute and signed residuals were also
tried: ratios had the best interval score. Adaptive conformal inference was tried on the sea-route
estimate and did no better than the plain rolling window. Intervals describe ships that arrive, 22%
of settled calls.

**Distances to reported ports could be routed to the wrong place.** `eta_route_cache` was keyed on the
port name, so the 2026-11-09 rebuild of the port table left old distances behind: a ship 16 nm from
Gibraltar was given 2,614 nm. In a sample, 5-13% of cached distances to reported ports were off by
more than 20 nm, none to the mined targets. Per-vessel saved destinations also kept old positions (14
ports had two at once). The cache now stores the coordinates it routed to, and a saved destination
follows the port table. On the live fleet, absurd routes went from 10 to 0.

## 2026-12-12 - The ETA record is filtered by the signal rule, and a feed outage no longer blanks the ETAs

**Filtered, not restarted.** The one-hour signal rule reads only what was known at issue, so it was
replayed on every call since the 2026-11-09 epoch: 16,988 of 58,625 met it
(`app/static/eta_ledger_heard.json`, written once by `analytics.eta_ledger_heard`). The API counts
those plus every call issued since the rule. The ledger is unchanged; the page states the 41,637
calls left out. On three nights (11-30, 12-01, 12-08) no ship had been heard, so all their calls go.

Fresh calls, median error in hours, 95% interval of the difference resampled by ship (400 draws):

| | Arrived | Model | Naive | Model minus naive |
|---|---|---|---|---|
| All | 3,417 | 1.30 | 1.21 | +0.02 to +0.17 |
| Guessed port | 1,326 | 1.78 | 1.92 | -0.28 to 0.00 |
| Guessed port, 24-48 h | 101 | 11.5 | 18.9 | -13.5 to -2.0 |
| Passage, 0-6 h | 1,045 | 0.40 | 0.31 | +0.05 to +0.13 |
| Reported destination | 578 | 3.82 | 3.67 | -0.34 to +0.68 |

Many cells were read at once, uncorrected. The entry below gave 1.3 h against 1.2 h for all fresh
calls; on guessed ports alone the model is level or better.

**Feed outages.** On those three nights aisstream refused the collector for 160 to 730 min after the
02:30 backup restart. With the signal rule, the 03:20 pass would then have emptied `eta_predictions`
and `destination_predictions` until the next night. Now it keeps them and defers (`backend/CLAUDE.md`,
batch jobs). First version ran the catch-up inside the hourly pass: killed at 3 GB in rehearsal,
because 7d loads all of `eta_samples` on top of the snapshot window. As its own process: 17 s,
1.8 GB peak. Rehearsed on a copy of the live DB with the ledger write stubbed; not yet seen on a
real outage.

**MyShipTracking timer off**, by decision: the site refuses every request. `mst.duckdb` cannot be
rebuilt while that lasts.

## 2026-12-12 - Cleanup after the quant reorg, and why 87% of live ETA calls expired

**ETAs were issued for ships nobody was hearing.** 46,998 of the 53,895 calls settled since the
2026-11-09 epoch expired without an arrival. `eta_serving` kept vessels whose `updated_ts` was
under 6 h old, but the collector re-stamps every vessel in memory at each write, and its nightly
02:30 restart (backup) leaves the rows of the vessels it forgot. Signal age at issue, from
`ais_snapshots.pos_ts`, over the whole record:

| Last heard before issue | Calls | Arrived | Median error | Naive |
|---|---|---|---|---|
| under 1 h | 15,629 | 21.9% | 1.3 h | 1.2 h |
| 1-6 h | 17,488 | 13.1% | 4.0 h | 3.1 h |
| over 6 h | 20,653 | 5.6% | 12.4 h | 11.3 h |

71% of calls came from positions over an hour old. Fix: a vessel needs a `pos_ts` within 1 h
(`_HEARD_WITHIN_H`) to get an ETA or a destination prediction. At 11:17 UTC that kept 3,976 of 5,172
listed vessels. Expired calls now say `signal_lost` when the vessel was not heard again before its
predicted arrival, apart from `none_mined`.

**What the fix does not change.** With a fresh signal, passages arrive 72% of the time, reported
destinations 25%, candidate ports 12%. A candidate is the nearest target ahead, up to a few per
ship, so most are wrong by construction (ETA roadmap E5). On fresh calls the model does not beat
naive overall (1.3 h against 1.2 h).

**The MyShipTracking crawl has stored nothing since 2026-09-26.** Every run still in the journal (from
2026-11-21) got only 403s, each counted as a skipped vessel, and the job exited 0. A 403 or 429 is now a block, three in a row stop
the run, and a run that stores nothing exits 1, so `OnFailure` emails. Checked live: 3 requests,
exit 1, alert fired. The block itself stands; `mst.duckdb` is frozen at 2026-09-26.

**Cleanup.**
- One great-circle distance, `quant_lib.freight.geo`, replaces 16 copies. Against the old functions
  on 7,698 live vessels and 5 targets: identical, except `detect` in metres (1e-8 m).
- `pg_query` raises instead of returning an empty frame: 503 on an outage, 500 on bad SQL.
- `/api/routes` serves `data/routes.json` from `freight-routes.timer` instead of running
  transport-arb in the API. The snapshot equalled the live computation field for field.
- `egg-info` untracked, transport-arb has a venv again, merged branch `eta-port-call-labels` deleted.

## 2026-12-10 - Derived job: per-stage memory tracing, stage 7c scores without full-frame copies (Phase 10.1-10.2)

**Why.** `freight-analytics-derived` reached its cap on the 03:20 run: `MemoryPeak` 5368709120 bytes
(= `MemoryMax=5G`), 209 MB swapped, success at 04:13:49. Sampled every 5 s against the log, the
cgroup was at 4.2 GB in label mining (7b, 03:21-03:56), 4.7-5.37 GB in the 7c build loop (cap at
04:08:23) and 5.1-5.2 GB in 7c scoring. Stage times keep growing with history: 7c 860 s on 11-30,
1038 s on 12-09; total CPU 1h34 to 1h55.

**10.1 Measure.** `analytics/memtrace.py`: `stage(name, log)` logs seconds and the block's own peak
RSS (`VmHWM`, reset through `/proc/self/clear_refs`), folding the mark into every open stage so a
nested stage does not erase its parent's peak. Every derived stage (7b to 7g) and the 7c sub-steps
(7c.1 build + persist, 7c.2 concat, 7c.3 interval fit, 7c.4 baseline scoring, 7c.5 ML scoring) log
one line.

**10.2 Scoring copies removed.** `score_baselines` held the train and test halves beside the full
scoring frame and kept them alive through ML scoring; `score_and_write_ml` copied all three parts
of `time_voyage_split` to use the test quarter; `score_vectorized` copied the whole test half per
model before filtering. Now: `eta_backtest.voyage_test_mask` and `eta_ml.time_voyage_parts` return
masks (the old split functions are kept unchanged, as the independent reference in tests), each half
is copied only while used, and `score_vectorized` keeps only the finite rows and the three columns
the metric tables read (`_METRIC_COLS`).

**Measured** (7c alone, scratch copy of the 04:13 DB, transient system unit with `MemoryMax=5G`,
same DuckDB tuning as production):

| | Old code (HEAD) | New code |
|---|---|---|
| 7c without ML scoring, process peak | 2695 MB | 2194 MB (set by the build loop) |
| Baseline scoring step, process peak | in the 2695 MB | 1881 MB |
| ML scoring step, process peak | not measured (the worktree has no model artifact, so it skipped) | 2331 MB |
| 7c wall time | 787 s without ML | 977 s, of which ML 198 s |

New-code scoreboard output equals the old code's on real data: all 132 `eta_model_metrics` and 156
`eta_metrics_by_target` rows of the 04:09 run, across naive, naive+route, physics_v1 and ml.
Tests: `tests/test_eta_scoring_memory.py` (row-by-row harness as the oracle for all three baseline
models with a live interval; masks against the old splits, null voyage ids included; memtrace
nesting); each was shown to fail under a mutation. Suite: 1118 passed.

**What this changed in the diagnosis.** In isolation 7c's process never exceeds ~2.3 GB; the 5 GB
the nightly cgroup shows is mostly page cache from reading the 5 GB AIS file through 7b and 7c, which
the cgroup counts. Hitting the cap means reclaim (and, tonight, 209 MB of swap), not an imminent
anonymous-memory OOM. The growth that matters is the full-history re-read in 7b and 7c: Phase
10.3-10.4.

## 2026-11-09 (later) - E1 finished on the new labels; port coordinates rebuilt; reported destinations enter the ledger

**E1 result.** The 03:20 pass rebuilt the labels, then both retrains, a derived pass and `eta_oot` ran
on them. Arrivals fell from 295,356 to 185,408: chokepoints 80,414 to 81,243 (101%), zones 147,030
to 81,991 (56%), ports 67,912 to 22,174 (33%). Four targets fell to no arrivals (Norfolk 584, Nagoya
43, Livorno 8, Cove Point 1), so 39 of 96 now have none. Norfolk is coverage: 78 slow fixes in five
months, all off the bay entrance. The restart at `_LEDGER_EPOCH` stands, the first new-model ETAs
having been issued at 18:24 UTC.

**Out-of-time, ports, by true lead** (cutoff 2026-10-12, previously quoted 12.0 h against 29.3 h):

| Lead | Naive | Physics | Served | Served vs naive (95% interval) |
|---|---|---|---|---|
| 0-6h | 1.0 | 1.8 | 1.3 | +0.3 (0.27 to 0.31) |
| 6-12h | 3.7 | 3.6 | 5.2 | +1.5 (1.44 to 1.64) |
| 12-24h | 8.2 | 5.7 | 7.4 | -0.8 (-1.09 to -0.62) |
| 24-48h | 26.9 | 21.9 | 13.7 | -13.2 (-13.46 to -12.87) |
| 48h+ | 51.6 | 47.5 | 39.9 | -11.7 (-12.09 to -11.18) |

The model earns its place beyond 24 h and loses to simple baselines below 12 h. Its 80% interval
covers 50% at 48h+. The table's by-predicted-lead rows put each model on different calls (at
24-48 h naive has 18,190 rows, served 91,741), so they must not be compared across models.

**Labels against MyShipTracking port calls** (independent, 4,095 calls on vessels of 100 m or more,
outage excluded; replaces the planned hand check of 50):

| Target | Precision, old to new | Recall, old to new |
|---|---|---|
| Rotterdam | 74% to 90% | 66% to 65% |
| Amsterdam | 71% to 90% | 60% to 65% |
| Zeebrugge | 28% to 96% | 94% to 88% |
| Antwerp | 57% to 69% | 83% to 56% |
| Houston | 47% to 82% | 96% to 59% |
| Le Havre | 53% to 85% | 72% to 12% |
| Algeciras | 17% to 36% | 47% to 18% |
| Dunkerque LNG | 5% to 25% | 67% to 33% |

Of the 665 calls missed at Antwerp, Le Havre, Algeciras, Houston and Dunkerque: stop heard for
under 2 h 200, stop criteria apparently met but no label in the window 163, no fix in range 121,
only seen moving 114, slow but position never changed 67. Le Havre is coverage (61 of 67 misses).
At Antwerp 233 of 456 misses have a label 2-14 days earlier, which fits one label for a long stay.

**Stop threshold, tested and kept.** Across eight targets and 4,034 calls: 1 h recall 63.8%,
precision 80.5%; 2 h 60.4%, 81.3%; 3 h 57.4%, 81.6%. A 1 h rule was not worth a retrain.

**Gazetteer rebuilt.** `unlocode_seaports.csv` had filled locations UN/LOCODE does not locate from any
port of the same name: 2,302 of 14,511 ports were in another country (Felixstowe in Norway, Barcelona
in Albania, Southampton in Bermuda), and 92 of 691 served destination ETAs used one. New
`scripts/build_gazetteer.py`: official coordinates, else the MIT sea-ports dataset (median 0.2 nm from
official where both exist), else the port is left out: 12,408 ports, 569 from sea-ports, with a
`coord_source` column. Fuzzy matching no longer accepts a name under 4 letters ("En", in Japan, took
every Dutch "-HAVEN"), or a substring inside another word ("GENT" in "Argenteau").

**E2 built.** Each ledger call now carries `call_kind`: `reported_destination`, `candidate` or
`passage`. `analytics/eta_destinations.py` qualifies a reported destination only when AIS hears 10+
stopped vessels in its ring over 60 days (277 of 903 currently resolved), and mines arrivals with the
same stop rule, only for vessels with an open call. `/api/analytics/eta-ledger` gains `by_call_kind`
and `arrival_rate`, and the `/eta` headline is reported destinations only. Destination rows now get
`target_observed`. New loader `ledger_counts_by_field`.

**Baselines** regenerated from the 18:20 scoreboard run (`analytics/baselines/*.csv`).

## 2026-11-09 - ETA audit: a port "arrival" was any pass through the ring; live record restarted

**Found.** Asked why 6,522 of 7,818 settled ledger calls had no score. Three separate things:

- *Unobservable targets.* 35 of 96 `eta_targets` lie outside the collector's boxes and have never
  had an arrival mined, yet `log_issued_etas` used every seeded target as "scorable". 2,466 of the
  6,522 expiries were these, and they were 1,304 of 4,101 served predictions.
- *Guesses.* The ledger logs the nearest targets ahead of each vessel; on observable targets 24.2%
  of calls arrived. Reported-destination rows are never logged (their targets are not in `eta_targets`).
- *Wrong labels, the root.* An arrival needed only a closest approach inside the ring. On 2026-11-01
  to 03, 83% of Le Havre and 77% of Dunkerque LNG "arrivals" were above 8 kn at closest approach
  (the Dunkerque ring covers the Dover lanes), and 6% of Le Havre's stopped within 12 h.

The live score on those labels had the model behind naive at every lead above 6 h (24-48 h: 16.7 h
against 7.7 h, 12-24 h: 9.0 h against 5.1 h), level at 0-6 h. Against the out-of-time headline
(12.0 h against 29.3 h), this is why the labels were checked before the model.

**Changed.**

- `_ArrivalMiner`: a target with `requires_stop` (every port from `build_targets`) needs a stopped
  spell inside the ring: SOG at most 1 kn, at least 2 h, at least 2 heard fixes. The arrival is the
  first stopped fix. Carried-forward rows are ignored. Chokepoints stay at closest approach.
  Prototype on 16 days and 10 targets kept 64% (10,718 of 16,653): Fawley 99%, Rotterdam 85%,
  Antwerp 88%, Zeebrugge 25%, Dunkerque LNG 14%, Le Havre 9%. Real calls had been dated late: the
  first stop came a median 8 h before the closest approach.
- `log_issued_etas`: only targets with an observed arrival are logged.
- `/api/analytics/eta-ledger` counts from `_LEDGER_EPOCH` (2026-11-09 06:00 UTC). The ledger is
  immutable, so earlier rows stay and are uncounted. `loaders.ledger.ledger_counts` gained `since`.
- `target_observed` on `/api/analytics/eta` and `/eta-live`: targets with no observed arrival are
  shown as "not validated" rather than removed.
- Docs: `docs/eta/ROADMAP.md` (E1-E7, replacing the finished True ETA plan), `docs/cycle/ROADMAP.md`.

**Literature and vendor review** (10 papers, 7 in full text; vendor figures self-reported): no paper
found benchmarks a speed/distance baseline by lead time, gives an end-to-end error with an inferred
destination, or evaluates vessels that never arrive. Summary in `docs/eta/ROADMAP.md`.

## 2026-11-02 - Phase 9: daily brief (`/brief`), email digest and threshold alerts

**What it is.** "What changed in the last 24 h", ranked by deviation from a robust trailing
baseline, computed in the hourly batch (`analytics/brief.py`, stage 7a of `analytics.build`, guarded
like every stage, ~1.5 s on the live DB) into `brief_runs` / `brief_items` in
`freight_analytics.duckdb`; served read-only by `GET /api/brief` (`app/routers/brief.py`, models in
`schemas.py`); page `frontend/src/routes/brief.tsx` (+ `brief/-Sections.tsx`, pure logic and tests in
`lib/brief.ts`). Items: transits per chokepoint (continuous spans, merged in DuckDB, not raw
fragments), mean vessels at anchor per anchorage zone, laden share per region (fleet density), and
reroute / sts / gap / loiter / spoof / dark_voyage counts.

**Baseline.** The same 24 h window shifted back 1..28 whole days, so each baseline value shares the
time of day (and the ~02:30 collector restart) with the current one. Median and scaled MAD
(1.4826 x MAD): an outage day or one event storm cannot drag either, where mean and standard
deviation would be wrecked. Sigma is floored (Poisson `sqrt(median)` for counts, 3 points for a
share) because a MAD of zero is normal for small counts. Deviation is the robust z and the raw
delta. A **signal** needs `|z| >= 3` and a per-metric minimum raw delta, and at least 14 usable
baseline days; otherwise the item is `normal`, `no_baseline` or `coverage`.

**Coverage gating (the point of the design).** Fleet density has one row per vessel per snapshot, so
its hourly total is snapshots heard x vessels in them. Per window: cadence (hourly buckets heard of
24) and total vessel-snapshots against the usable baseline median. Thin (cadence < 22/24, or < 0.8x
usual) -> every item is published as `coverage` with the reason, never as a move. Baseline windows
that are themselves thin are dropped (the 2026-08-05 to 2026-09-08 outage never enters a baseline),
via a two-pass reference so an outage does not drag the median it is judged against. Region items are
also gated on their own region: a baseline window counts only if the region was heard in it, and a
region heard at < 0.25x (cannot tell a dead receiver from a stop) or > 3x (a receiver came online:
baseline not comparable) its usual level is `coverage`. Event counts apply the `/events` serve-time
noise filters, now shared in `app/event_noise.py` (extracted from `routers/events.py`, behaviour
unchanged, openapi untouched), plus two comparability rules found on the live table: gaps count only
current-definition rows (`others_heard`), and `sts` is judged only from 2026-10-31 (its stored
level fell from ~290-660/day to 36-60/day between 10-30 and 10-31 with no change to
`sts_candidates` since June; cause not established, `COMPARABLE_SINCE` in `brief.py`).

**Real data, first run (watermark 2026-11-02 06:54).** Coverage ok (cadence 24/24, 1.39x usual,
23 of 28 baseline days usable). No signal. Rank 1 is Brazil (Tubarao) laden share, 18.7% vs 39.2%,
z -2.97 (just under the line). Seven items are held back as coverage: Hormuz transits and laden
share, Arab Gulf, East Kalimantan, Laconian Gulf and West Australia laden share are heard at 0.00x
their usual level (no receiver), Taiwan Strait at 0.20x. An earlier version of the gating showed three
false signals on the same data (Panama transits 7 vs 0, gaps 34 vs 5, sts 36 vs 518), all
artifacts of coverage growth or a definition change; the region-pool, surge and comparability rules
above are what removed them. Global vessel-snapshots are 1.39x the baseline: coverage has grown over
the baseline, which biases baselines low and reads as mild upward drift until it ages out.

**Email** (`analytics/brief_email.py`, thresholds `analytics/brief_alerts.yaml`, units
`freight-brief.service` / `.timer`, 06:30 UTC, not installed). Reads the DB read-only. Daily digest
plus one alert email for new alerts: a chokepoint's transits fell to <= 0.5x usual (usual >= 12/day,
|z| >= 4), an anchorage queue is >= 1.75x usual (>= 10 vessels, |z| >= 4), or the brief is older than
6 h. Items held back as coverage never alert. Each alert is mailed once per episode (state in
`data/brief_email_state.json`, written only by this job and only after a successful send), again after
72 h if it persists, and re-armed when a fresh, well-covered run no longer shows it; a thin run leaves
the state alone. Dry run is the default (`--send` mails; `--out` sets the path); sending follows
`~/ops/alert-email.sh` (Resend, `alerts@lbzgiu.xyz` to `irishrugbyman@gmail.com`, key from
`~/ops/.env`, caller env wins, retry on 429/5xx/no response, IPv4).

**Tests.** `test_brief.py`, `test_brief_api.py`, `test_brief_email.py` (+ `brief_world.py` seeding a
deterministic world with a non-zero baseline MAD). Ten mutations (gate off, outage days kept, region
test off, noise filters off, min-delta off, first_seen ignored, dedupe off, thin run clears alerts,
held items alert, dry run writes state) each fail at least one test. Not done: the brief's coverage
does not use `ais_snapshots.pos_ts` (see ROADMAP Phase 9).

## 2026-11-02 - Phase 8: out-of-time validation and the /eta page

**Out-of-time validation** (`analytics/eta_oot.py`, result `backend/app/static/eta_oot.json`). The
hourly scoreboard was never out of time: naive, route and physics are scored on a random 50% of
voyages (interleaved in time with the voyages the interval was fitted on), and the `ml` row on the
newest quarter of voyages, a window that moves every build. The new module runs the weekly-retrain
pipeline (`eta_ml.train_and_evaluate`, now accepting `samples=`; persists nothing, `analytics/models/`
untouched) on arrivals before 2026-10-12 and scores arrivals from then to 2026-11-02 once (455,358
samples, 41,954 voyages; trained on 181,113 voyages, 2026-06-10 to 2026-10-11). Models: naive,
naive+route, physics (interval fitted pre-cutoff), `ml_routed` (the scoreboard's ML row) and `served`
(ML only in promoted cells, as users get it). 95% intervals resample whole voyages; a bucket under 1000
samples or 200 voyages is withheld (none was). 2810 s, 2.4 GB peak RSS.

- **Outage.** Detected, not hard-coded: the largest observation gap in `eta_samples`, 2026-08-05 13:00
  to 2026-09-08 22:00. A sample is dropped when `[obs - 6 h, arrival + 24 h]` touches it (6 h of
  trailing speed, 24 h for the arrival episode to close): 39,400 of 2,243,914 samples, 4,610
  voyages (32,072 just before the gap, 4,745 just after). The test period starts after the gap closed.
  The canal staging prior (Suez 9 h, Panama 7 h) is re-measured from pre-cutoff transits; the stored
  `dest_queue_h` carries a whole-history figure.
- **Result, median |err| by TRUE lead** (the scoreboard's framing): 24-48 h served 12.7 h, ML row 11.5 h,
  physics 25.3 h, naive 28.6 h (in-sample scoreboard: ML 12.5 h, naive 29.1 h). The in-sample
  headline holds out of time. Overall served 10.7 h vs naive 15.2 h, paired difference -4.5 h
  (CI -4.8 to -4.3). Interval coverage overall 0.82 against 0.80 nominal.
- **But not at short lead.** By true lead, naive beats the model at 0-6 h (0.63 h vs served 2.18 h) and
  6-12 h (2.8 vs 4.8 h), CIs excluding zero; the in-sample ML row shows the same (8.6 h vs 0.6 h).
  Conditioning on the outcome flatters naive there. By the lead each model itself reports, which is
  all a user can condition on, naive's "under 6 h" misses by a median 14.7 h against served 1.3 h,
  but at 24-48 h served and naive are level (14.9 vs 14.7 h). Both bases are on the page.
- Champion gate on the pre-cutoff hold-out: ML in `port|0-6h`, `6-12h`, `12-24h`, `24-48h` and
  `chokepoint|12-24h` (all logratio); `chokepoint|24-48h` and `port|48h+` demoted on served coverage
  0.851 and 0.877. By true lead the 48 h+ cells are still 31.5 h off (naive 51.6 h).

**`/eta`** (`routes/eta.tsx`, nav after Tracker). Live predictions (`GET /api/analytics/eta-live`:
vessel, target, P50, interval, lead bucket, serving model), the live ledger score
(`/api/analytics/eta-ledger`: issued, arrived, expired, median error vs naive on the same calls, bias,
coverage vs 80%, by lead / target type / model; slices under 30 arrivals show counts only; empty
ledger and unreadable PG are stated states, never numbers), the out-of-time result
(`/api/analytics/eta-oot`) and the hourly scoreboard, now labelled in-sample. The scoreboard and
per-target cards moved from `/analytics` (which links here); the "ML unlock progress" bar was dropped
(ML has been live since 2026-07). Vessel panel: it already showed ETAs through `EtaChip`; it parsed the
naive-UTC arrival stamp in the viewer's zone (now `parseUtc`), showed negative bands for predictions
already past their P50 (now hidden), and links to `/eta`.
Tests: `test_eta_page.py` (16), `test_eta_oot.py` (12), one in `test_eta_ml.py`, `etaPage.test.ts`.

## 2026-11-02 - Phase 8: every issued ETA goes to the forecast ledger and is scored on arrival

`eta_predictions` is rewritten each run, so past ETAs were lost and nothing could be scored
live. They now go to the shared PG `market_data.forecast_ledger` (market-data branch
`forecast-ledger`: `sql/forecast_ledger.sql`, `loaders/ledger.py`; shared with energy Phase 91).
The table has a trigger guard: insert only, one outcome write per row, no delete or truncate,
`issued_at` strictly before `target_observable_after`, no future or back-filled (>6 h) issue time.

- `analytics/eta_ledger.py`. Logging runs at the end of `eta_serving.run_in_conn` (the daily
  03:20 derived pass, not the hourly one): one call per (mmsi, target, approach, lead bucket),
  buckets being the scoreboard's 0-6/6-12/12-24/24-48/48h+ on the issued P50. The approach is
  the previous mined arrival (`series_id = "after:<ts>"` or `"first"`), so a repeat visit is a
  new call and a re-run is skipped by the natural key. The champion is recorded as `model`
  (`eta-physics`, `eta-ml-raw`, `eta-ml-logratio`, `eta-naive`) with `model_version` (the ML
  artifact's `trained_ts`, or `physics_v1`) and the P10/P90 interval in `prediction`.
- Only targets that `eta_arrivals` can mine are logged: the 431 resolved-destination rows
  whose port is not an ETA target would only ever expire, so they stay out of the ledger.
- Scoring is stage 7g of the derived pass, after the arrivals are mined: the first arrival at
  or after issue + 5 min settles the call (absolute and signed error in hours, predicted minus
  actual, and interval coverage). No arrival by `issued + p50 + max(p50, 24 h)` is scored
  `{"status": "no_arrival"}` and kept, but only once the AIS store has data through that
  deadline, so a collector outage cannot expire calls it could not observe.
- Both stages swallow every exception: PG down costs the ledger a run, not the batch job.
- `tests/conftest.py` routes `eta_ledger._loader` to a no-op, so no test touches the live ledger.
- Tests: `tests/test_eta_ledger.py` (29: bucketing, dedupe, scoring, expiry, DST fall-back,
  PG-down). Ten mutations of the module each fail it.

## 2026-11-02 - /events: gap and loiter were collector artifacts

With reroute and position-jump noise gone, `loiter` (36k in 7 days) and `gap` (8k) swamped the
page against `sts` (2.8k). Both were artifacts of how `ais_snapshots` is written, not vessel
behaviour. The collector's vessel dict is never pruned: a vessel it stops hearing is carried
forward bit-identical (position, speed) in every snapshot until the collector restarts and
empties the dict.

**Gap.** 99.5% of stored gaps (38,344 of 38,519 in 30 days) shared a `start_ts` with 20+ others,
and those instants are collector restarts (daily ~02:30 plus each deploy; 2026-10-24 02:33:55 had
1,124 gaps, the restart is 02:34:59 in the journal). The last snapshot row is not the last time a
vessel was heard: median 4.9 h earlier, up to 24 h. Judged on the last heard fix, with an
empirical coverage map from our own fresh fixes: of the 7,842 stored gaps of the last 7 days,
4,070 had under 6 truly heard fixes, 2,371 went quiet with the neighbourhood alive but nobody
heard where the vessel was heading (steamed out of range), 641 were already marginally heard,
53 had no coverage at all, 707 (9%) stand.

**Loiter.** The batch re-detects from a sliding 48 h window, so each pass gave an ongoing episode
a new clipped start and a new id: 36,972 rows in 7 days were 2,627 episodes (14x). Of those,
1,835 were within a known port or anchorage's waiting area, 476 declared themselves moored or at
anchor, 11 were a single frozen carried-forward position, 248 stand (67 off the Small segment).

Detectors, build storage path, `cleanup_noise` (now re-judges stored gap and loiter rows) and
the events endpoint (hides stored noise until cleanup) all share the rules; see backend/CLAUDE.md
"Gap and loiter noise". A 6-hourly replay of the new detectors over the last 30 days through the
real storage path: gap 7 d 7,842 -> 1,225, 30 d 38,519 -> 6,087; loiter 7 d 37,223 -> 236, 30 d
223,591 -> 980. The replay is a lower bound for gaps (hourly passes see silences that end within
6 h of passing 6 h).

Separately, `test_eta_ml` + `test_eta_serving` took 712 s on a loaded box because LightGBM's
`num_threads: -1` workers wait on each other: with 8 busy loops on the cores the production
setting did not finish in 300 s, one thread takes 20 s (15.3 s -> 13.5 s idle). Tests now train on
one thread (autouse fixture, production params untouched).

## 2026-11-02 - Audit fixes: nightly OOM, event noise, slow endpoints, mobile

Audit of 2026-11-01 (live walkthrough of every page plus a code-health pass). Fixes below,
in the order they shipped.

**Nightly derived job OOM-killed two nights running (2026-10-31, 2026-11-01).** It died at
its 5G cap in `eta_labels.mine_arrivals` right after the Rotterdam target: the ratchet
shape again, one whole-history bbox load per target from 2026-01-01. Now read in 30-day
slices with the haversine ring cut in SQL and one open approach per vessel carried across
slices. Identical rows to the old code on Richards Bay + Zeebrugge (9,225 rows,
`check_exact`); Rotterdam alone 1.41 GB peak RSS. The rerun on 2026-11-02 then completed
but at 5.0G peak plus 1.2G swap: stage 7c (`eta_samples`, 2,406 s) held the 6.6M-row
sample table several times over. It now streams per chunk into DuckDB and finalises the
two whole-table columns in SQL: 3.45 GB peak and 1,325 s at full scale, identical output
on a 1.26M-row subset, four injected-defect tests. First production run on the new code
is the 2026-11-03 03:20 timer.

**Event noise.** One reroute definition (`app/reroutes.py`): AIS `@` padding stripped,
berth and suffix variants folded to the port, A->B->A inside 6 h dropped, unrecognised
free text needs edit distance >= 3. Position jumps: the cause was carry-forward, vessels
out of coverage repeated at a bit-identical position for ~2 h in `ais_snapshots` and then
"jumping" when heard again; jumps now measure from the last real position change, drop
anything 40 kn could cover, and drop three or more vessels jumping by one vector.
`analytics/cleanup_noise.py --apply` removed 20,112 of 115,241 stored reroutes and
12,712 of 15,164 position jumps. The vessel risk score (a ballast Supramax read Critical
85/100 on 17 "reroutes") counts only real reroutes. The nav badge counts dark voyages +
position jumps in 24 h instead of a permanent 99+.

**Slow analytics endpoints.** The Risk tab took ~23 s to settle. Time was Python, not SQL
(`iterrows` and per-row pandas, a 115k-row JSON reroute parse per request). Vectorised;
the 8 Risk-tab calls fired together now finish in ~4 s on the single uvicorn worker, each
0.1-0.7 s alone.

**Frontend.** Cluster-markers toggle crashed the tracker (`Map has no maxZoom`). Mobile
nav, no horizontal overflow at 390 px on any route, tracker Controls and Legend collapsed
on mobile, vessel panel no longer clipped. Region display names (`lib/regions.ts`),
explicit UTC times (`lib/time.ts`; backend times are naive UTC and were read as local),
per-page count qualifiers (`lib/counts.ts`). Fleet registry defaults to tanker + bulk
through a new `types` API param. Pipeline status labelled as recorded World Monitor data
(newest evidence 2026-04-25), not live flow. Leaflet no longer preloaded on every page
(entry chunk 68 -> 36 kB). The analytics Fleet tab stays (renamed "Fleet stats"): the
audit called it a duplicate of `/fleet`, but its seven cards exist nowhere else.

**Equasis parser** stripped the closing bracket from flags like "Portugal (MAR)". Fixed in
`equasis.py`; stored rows still truncated (Portugal (MAR 317, Norway (NIS 181,
Denmark (DIS 101), and ~25 flags carry a trailing "False" of unknown origin. Not yet
repaired.

**Process note.** The first attempt ran four agents in parallel (test suites, two API
copies, browsers, an uncapped old-code Rotterdam run); systemd-oomd killed the user
sessions at 00:41. Services were unaffected. Heavy work since runs one agent at a time
inside `systemd-run --user --scope -p MemoryMax=...`.

## 2026-10-29 - Phase 7: no page shows stale data as current

First phase of the display-to-decisions arc (ROADMAP). Audit found two frozen pages, an
overclaiming label and a health check that could take 27 s and answer with old data.

**/routes: stale, and wrong.** The page served a static snapshot dated 2026-08-14 that
nothing regenerated. Behind it was a correctness bug: freight was scaled by the BWET ETF
*price* (54x its 2023-24 mean on 2026-10-23, against 6.3x for the Baltic Dirty Tanker
Index), so the VLCC routes were charged ~$80/bbl and every route was closed by
construction. Now scaled per route by BDTI (crude) or BCTI (products), pipeline legs
unscaled, history scaled per day the same way (detail in the transport-arb CHANGELOG).
The endpoint computes live behind a 6 h cache with the snapshot as a failure fallback, and
the page shows the oil data date and each index fixing date, amber when past 4 days.
All 8 routes are still closed: freight really is 6.3x / 3.5x baseline.

**/dispersion: relabelled a research archive.** Its backtest stops at 2025-12-15 because
its 5TC and historical-dispersion inputs are a one-off licensed extract. The page now says
so, badges it "not live", and separates it from the live AIS series (which gets its own
data date and states the 2026-08-06 to 2026-09-08 outage gap). The Sharpe card read "10y
OOS"; it is one fixed-parameter backtest with no holdout, so it now reads "10y, fixed
params". Checked while there: no look-ahead, the engine lags positions one bar.

**/cycle.** Already flagged stale rows ("needs review - recorded <date>"), so no code
change. Container rates refreshed from the SSE primary pages: CCFI 1876.27, SCFI 3681.34,
2026-10-23. Searched 2026-10-29 and left as recorded, still flagged: container orderbook
(43.9% Alphaliner October seen only in a search snippet, Splash247 page returned 403;
Linerlytica ~45% undated), dry-bulk orderbook, tanker orderbook (an all-tanker 29% exists
but not on the recorded crude basis) and tanker scrapping (no newer tally). Hormuz stays a
published gap.

**/api/health: 27 s and old data.** Three sequential DuckDB reads each spent the full 9 s
lock-retry budget while the collector held the write lock (journal 2026-10-29 22:42-22:45:
17 "gave up" warnings beside a 6,063-vessel snapshot write and a websocket reconnect).
The locked read then fell back to a cached frame with no age limit, which reported 4,460
vessels last updated 2026-10-13. Now: the fallback frame must be under 300 s old,
`feed_status()` caches a known answer for 30 s, and health reads with a 3 s budget per
read. Not explained: how a 2026-10-13 frame survived in the cache of a single-worker
process that read successfully every few minutes; the age cap closes the symptom either
way. 6 tests in `test_live_cache.py`, two mutation-checked.

**Shared:** `frontend/src/lib/dataAge.ts` (data-age label from the newest input's date,
unknown date = stale), 8 vitest cases including a DST crossing.

## 2026-10-29 - Global Fishing Watch API access, probed at Hormuz

Registered for the Global Fishing Watch API (free, self-serve). The token is
`GFW_API_TOKEN` in `backend/.env`, backed up encrypted in `~/ops/secrets`. Nothing
consumes it yet. This entry records the probe, so the build plan (ROADMAP Phase 5)
starts from measured facts.

**Terms that constrain any build** (read 2026-10-29 from the API docs and terms):
CC BY-NC 4.0, non-commercial only. The token may not appear in any public web
interface, so it is backend-only and served through our own cache. Every page that
shows the data needs a "Powered by Global Fishing Watch" link to globalfishingwatch.org.
Quota is 50,000 requests/day and 1.5M/month, with one concurrent `/4wings/report` per
user. Going over the quota blocks the account for 24 hours or 30 days.

**What it adds that we lack.** Our AIS is terrestrial (aisstream), so Hormuz and 7 of
25 basins are empty. GFW merges satellite AIS and Sentinel-1 radar, with history back
to 2012 (AIS) and 2017 (radar). Port visits, loitering and AIS-gap events cover all
vessel types. Encounters only cover pairs involving fishing, carrier or bunker vessels,
so they do not see tanker-to-tanker STS transfers.

**Probe, Hormuz box lon 55.8-57.2 / lat 25.8-27.0:**
- `public-global-sar-presence` (radar), 2026-07-29 to 2026-10-25: a pass covered the
  box on 55 of 89 days, with data up to about 5 days old. Detections per pass ran
  19-166, and the variation follows how much of the box each pass covered, not traffic.
  The full-coverage passes repeat on the 6-day Sentinel-1 orbit cycle (2026-09-13, -19,
  -25, 10-07, -13, -19). That subset is the only comparable series: about 100 vessels
  in August, about 150 in October. About 65% of detections have no AIS match. These
  are not shadow tankers: small craft and anchored or coastal vessels are mixed in, so
  any "dark" signal needs a size cut first.
- `public-global-presence` (GFW AIS, including satellite), October: 40-69 distinct
  `cargo` MMSIs a day in the box, 3-4 days behind. This is the first daily vessel
  count we have at Hormuz.
- GFW folds tankers into `vessel_type='cargo'` (a `'tanker'` filter returns null).
  Our PG `vessels` table knows 122 of the 367 MMSIs seen (120 bulk, 2 tanker), so a
  tanker/bulk split needs another classifier (GFW vessel identity per MMSI is the
  candidate).
- API quirk: the `/4wings/report` body takes `geojson` as a JSON object. A stringified
  FeatureCollection, as in the docs' example, returns 422 "body malformed".

## 2026-10-24 - destination retrain fits in its 6 GB cap again (OOM-killed two weeks running)

`freight-dest-retrain` was OOM-killed at its `MemoryMax=6G` on 2026-10-17 and 2026-10-24,
so the destination reranker went two weekly retrains without one. Cause: the label set
grew from 130k voyages (2026-09-10, 4.35 GB peak) to 234,643, and
`build_training_candidates` held every candidate row as its own Python dict (17 keys,
about 1 KB a row) until the end, then built the DataFrame from the list. The unit's own
comment said what to do on a cgroup OOM: chunk the build, not raise the number.

- `build_training_candidates` appends to per-column lists and materialises a DataFrame
  every `_CANDIDATE_CHUNK_VOYAGES` (10,000) voyages, so only one chunk is ever held as
  Python objects. `_concat_candidate_frames` re-infers each object/string column over
  the whole concatenated column: a chunk in which an optional column (`prev_target_id`,
  `segment`, `draught`, `sog_trail6h`) is all None infers `object` where the others
  infer `str`/`float64`, and pandas 3 would otherwise leave the joined column `object`
  with a mix of None and NaN. No empty chunk is ever emitted.
- The `eta_samples` read drops `target_type`, which was never used (the type comes from
  `eta_targets`); the test-split heuristic scoring calls `to_dict("records")` per
  100k-row slice instead of on the whole split.
- Verified identical to the old build, dtypes included (`assert_frame_equal`), on a real
  3,000-voyage slice at 400 voyages per chunk. Tests: chunk size 1 vs one chunk gives
  the same frame, and the all-None string/float/bool chunk cases against a single
  `pd.DataFrame` build as the oracle. Both tests failed on the first version (a leading
  empty chunk turned `voyage_id` into float64; an object ndarray is not re-inferred,
  only a list is).
- **Full dry run, 234,643 voyages / 4,516,701 rows, under the unit's own 6G cap: 4.03 GB
  peak, 15m23s, exit 0.** Heuristic top-1 0.640 / top-3 0.907, ML 0.702 / 0.963, so the
  challenger still wins and would promote. The next timer run (Sat 02:20) does it for
  real.
- Headroom is now ~2 GB and the label set is still growing; the rest of the peak is
  after the build (`_attach_priors` copies, the train/calib/test frames, LightGBM).
  If it nears the cap again, the next step is a rolling training window or float32
  features, both of which change the model and need the gate re-checked.

Also on 2026-10-24, from the same investigation: every other freight timer unit without a
sized cap (`freight-mst`, `freight-registry`, `freight-api-errors`) got
`MemoryMax=4G` via `~/ops/batch-memory-cap.sh`. `freight-analytics-derived` was
OOM-killed at its 5G cap on 2026-10-21; not investigated yet.

## 2026-09-28 - main.py split into routers; ETA target seeding stops depending on the web app

`backend/app/main.py` had grown to 8,963 lines holding all 83 endpoints plus the
port reference data, the live-positions cache and every shared helper. It is now
a ~60-line app factory (limiter, GZip, CORS, `include_router`), and the code lives in:

- `app/routers/` - one module per page (`tracker`, `vessels`, `fleet`, `events`,
  `pipelines`, `cycle`, `research`) and six `analytics_*` modules split the same way
  as the frontend's `routes/analytics/-*Cards.tsx` (fleet, risk, chokepoints, ports,
  cargo, eta). The largest is `analytics_risk.py` at ~1.9k lines.
- `app/common.py` (freshness cutoffs, coercion, `haversine_nm`, `write_atomic`),
  `app/live.py` (the cached `live_positions` frame and feed status), `app/ports.py`
  (port and terminal reference data plus destination canonicalisation).

The move was done by an AST script, not by hand: each top-level statement moved
verbatim with its comments, imports were recomputed from `symtable` scope analysis
and pruned by ruff, and a shared name became public only where another module uses
it. **Acceptance was an identical `GET /openapi.json`** (paths and components) between
the old and new app, plus the full suite (736 passed). The suite caught two
regressions the OpenAPI comparison cannot see, both fixed: the static-JSON path was
computed from `__file__` and pointed into `app/routers/`, and three function-local
`from .schemas import` lines needed the extra dot. The stale "Phase NN" section
banners were dropped, and `_SEG_TYPICAL_SOG`, a speed-range table nothing read, was
deleted.

**`analytics/eta_labels.py` no longer imports the web app.** It pulled the
terminal dictionaries from `app.main`, which loaded FastAPI and every endpoint into
the batch job, inside a `try/except Exception` that fell back to a four-terminal
"vendored core" on any failure: target seeding would have shrunk from 47 curated
points to 4 with only a log warning. `app/ports.py` has no FastAPI or DB imports,
so this is now a plain import that fails loudly.

### Same day: generated API types, script move, card split

- **Frontend response types are generated from the backend schema.** `api.ts` hand-kept
  150 types mirroring `schemas.py`; they are now aliases into `api-schema.gen.ts`
  (`npm run gen:api`, from a committed `frontend/openapi.json` that
  `test_openapi_snapshot.py` holds to the live schema). `api.ts` went 2,556 -> 1,305 lines.
  `tsc` then found **a shipped bug**: the Fleet-at-time card read `laden` / `ballast` /
  `underway` while the API sends `*_count`, so every row showed blank counts since the card
  shipped. It also found that the fleet table pushed a `null` flag or owner into the URL filter.
  Response models now share an `ApiModel` base marking defaulted fields required in the
  serialisation schema (FastAPI always sends them), and `bbox` is a typed `(lat, lon)` pair.
- **Equasis panel 500'd for 97% of vessels** (6,900 of 7,078): the registry's integer `mmsi`
  and `ais_ship_type` columns came back as `numpy.int64`, which FastAPI cannot encode. Found
  while smoke-testing the router split; it predates it. Fixed, with a regression test.
- **The 13 pipeline ingest scripts moved to `backend/scripts/pipelines/`**, with a README
  listing each one's source and target table. Their `sys.path` inserts all pointed at paths
  that do not exist and were removed; data paths now resolve from `backend/`.
- **`-PortsCargoCards.tsx` (2,207 lines) split** into `-PortsCards`, `-CargoCards`,
  `-EuropeanSupplyCards` and `-EtaCards`, the original file keeping only the tab's
  composition. `useGoToTracker`, byte-identical in four files, now lives once in
  `-analyticsShared.tsx`.
- **The push-to-deploy workflow now has test gates.** A GitHub job type-checks the frontend
  (including the generated API types) and runs vitest; only then does the VPS deploy, which
  runs the full backend suite against the incoming revision in a throwaway worktree before
  pulling into the live checkout (the batch timers import from it, not just `freight-api`).
  Two latent faults went with it: the 10-minute default SSH `command_timeout` had killed the
  2026-08-16 deploy mid-script (now 30m), and the plain `uv sync` uninstalled pytest and four
  other dev packages on every deploy (now `--extra dev`).
- **First-load JavaScript cut from ~476 kB to ~173 kB gz** (the tracker page including its
  basemap: ~700 kB -> 394 kB). Every page was downloading deck.gl (216 kB) and recharts (107 kB).
  Rolldown's `manualChunks` shim captures a group's dependencies recursively, so the deckgl
  group swallowed `leaflet` and Vite's `__vitePreload` helper, and the recharts group swallowed
  `clsx`; the entry needed all three. Replaced with native `codeSplitting.groups` by priority,
  plus router `autoCodeSplitting` so chart-heavy route files leave the entry. WebGL mode still
  loads deck.gl on demand with no luma.gl init errors; all 12 pages checked in a browser.
- **`/api/vessels` returned 500 intermittently from 02:35 UTC.** The ghost-row lookup indexed the
  PG `vessels` master by MMSI, which is not unique there (66 duplicated MMSIs). Now `DISTINCT ON
  (mmsi)` preferring a valid IMO, then a verified row, then the newest.
- **Fleet-trend fixture no longer straddles midnight.** Two density rows seeded at `now - 2h`
  and `now - 1h` fell on different days between 00:00 and 02:00 UTC, failing two tests.

## 2026-09-27 - a second ML target, conformal calibrated on the cells the gate judges, and the served band held to the gate

The weekly ETA retrain log showed ML 4-5x worse than physics at short lead (5.35h vs
1.15h median |err| at 0-6h by actual lead). That turned out to be mostly the known
conditioning artifact of bucketing by the true outcome, but chasing it found three
real problems and one real improvement. Promoted cells went from **3 to 5**, every
cell that was already ML got more accurate, and live ML-served predictions went from
48% to 79% of the fleet.

**The ML learned hours from scratch; a log-ratio to physics does better.** Four
targets measured on the gate's own walk-forward split (P50 head, 1.46M samples):
raw hours, raw + physics as a feature, the additive residual `truth - physics`, and
`log(truth / physics)`. The additive residual was no better than raw (11.30h vs
11.35h overall), which rules out "the model just needed the physics anchor". The
log-ratio was best overall (10.75h) and, with a voyage-grouped bootstrap, beat raw
in 8 of 10 gate cells with 95% CIs excluding zero: port|0-6h 12.22 -> 11.27h
(n=128k), port|12-24h 13.51 -> 12.89, port|24-48h 12.03 -> 11.71. It lost both 48h+
cells by 2-3h, because a relative loss underweights large absolute misses. Neither
dominates, so both are trained and the gate picks per cell among physics and each
target. Quantiles are equivariant under `q -> physics * exp(q)`, so the log-ratio
heads map back to hour quantiles exactly. `raw` keeps its artifact filenames and
the loader reads the old single-target layout, so nothing broke in between.

**Chokepoint intervals were calibrated on ports.** The conformal offset was one per
lead bucket, pooled over target types. Ports are ~80% of rows, so they set it, and
chokepoint cells realised 0.68-0.74 coverage against the [0.75, 0.85] gate: four
cells where ML beat physics on error were refused on coverage alone. Offsets are now
group-conditional (Mondrian) on `target_type x bucket`, falling back to bucket, then
global. A first version keyed the bucket on the model's *own* P50, which is also
serve-time-known but is not the partition the gate judges or serving routes on, so
chokepoint|48h+ still realised 0.47. Keyed on the *physics* bucket, chokepoint|24-48h
went 0.683 -> 0.798.

**The served band had been under-covering, and a pooled number hid it.** The
production refit trains on train+calib, then recalibrated conformal on calib, which
is in-sample. On 2026-09-08 that measured harmless (0.801 vs 0.822 held-out, one
pooled number). Measured per cell on the test window (a hold-out for the refit too),
in-sample offsets under-covered in **all 20** (target, cell) pairs: 0.70-0.76 in
promoted port cells, 0.718 on port|24-48h, i.e. outside the band the promotion had
passed on. The refit now serves the evaluation model's held-out offsets
(`PROD_OFFSETS = "heldout"`), nearer 0.80 in all 20. Every run prints both, so the
choice can be re-checked from any retrain log.

**The gate judged one model and served another.** Even with held-out offsets,
chokepoint|48h+ (raw, 5.66h vs physics 8.20h) passed at 0.759 on the evaluation
model while the refit that would serve it realised 0.659. `demote_uncovered` now
holds the served model's hold-out coverage to the same band and demotes any cell
that misses it, with a warning. It fired on exactly that cell. The ML scoreboard
rows now score the served refit too, matching the hourly scorer.

Result, from the live run through `freight-eta-retrain.service` (2026-09-28 00:34):
chokepoint|12-24h, port|0-6h, port|12-24h, port|24-48h -> logratio; port|48h+ -> raw.
Served coverage in those cells 0.764-0.814. The live scoreboard returned all 24 rows
in each of 41 polls during the run. A read-only `build_predictions` smoke run on the
new artifact produced 2,120 ML rows of 2,699, all ordered, with no NaN and no
negative bounds.

Cost: 40m28s wall and 2.26 GB cgroup peak for the live run (54m13s / 2.31 GB RSS in
a dry run on 8 threads), up from ~25 min and 1.5 GB. The log-ratio P50 head
converges near 8000 rounds. Production refits reuse the evaluation fit's round
counts instead of re-probing, which is what keeps it at ~2x. `MemoryMax` 3G -> 4G
(2.31 GB RSS x ~1.17 accounting is ~2.7 GB), and the timer moved from Sun 02:20 to
01:10 so it still ends well before the 03:20 derived stages. The previous artifact
is kept at `~/data/freight-eta-models-backup-20260927/` for rollback.

Tests: 31 cases in `test_eta_ml.py` (from 16). Each new one was checked against an
independent oracle, and three were mutation-checked to fail on the bug they guard:
target choice under both dict orders, the physics-vs-ML bucket key, and the
cell-level offset lookup.

## 2026-09-10 - both challengers retrained on a schedule, and the retrain stopped blanking the site

Follow-on from the band fix. Three of the four things here were found by measuring
the cost of the work rather than by looking for bugs.

**The retrain was blanking the live analytics endpoints, and the timer shipped the
night before would have done it every Sunday.** Both trainers connected to the live
analytics DuckDB read-WRITE and held that connection for the whole run - 92s for
`eta_ml`, 24m30s for `destination_predict`. DuckDB's write lock excludes new
readers, and `app.db.query` opens a fresh read-only connection per request and
retries a locked file for only ~9s before returning an **empty DataFrame**. So
every analytics endpoint served HTTP 200 with no rows for the length of a retrain.

Confirmed live, not reasoned about: with the destination job holding the lock,
`GET /api/analytics/eta-accuracy` returned `{"run_ts": null, "rows": []}` and the
scoreboard rendered blank; killing the job made the same request return all four
models instantly. Nothing 5xxed, so neither UptimeRobot nor Sentry could see it.

Both `run()` entrypoints are now two-phase: training loads through a READ-ONLY
connection (DuckDB allows concurrent readers, so the API keeps serving), and the
exclusive connection is opened only for the sub-second metric writes. Verified by
polling the live endpoint every 8s through a full retrain - 24 rows throughout,
where before it would have been 0. Separately, exhausting the retry budget in
`app.db.query` now logs a warning instead of silently returning empty: the budget
is there for the collector's brief per-cycle lock, so using all of it means a
writer misbehaved.

That change then broke `destination_predict`, which unlike `eta_ml` routes
distances during its candidate build - `RouteCache.__init__` runs a CREATE, which
a read-only attach refuses outright. It now detects a read-only connection and
degrades to memory-only: same in-run memoization, it just cannot persist
first-time-routed cells. Cheap, because the daily derived build routes the same
cells through a writable connection anyway.

**The round count was the real tuning story, and it was a negative result.** Swept
63/127/255/511 leaves against `min_child_samples` 50/100 on an inner validation
slice carved from `train` (never `test`, which decides the gate). Every
early-stopped config landed between 9.928 and 9.995 median |err| - a 0.7% spread,
noise - while the shipped config sat 6% behind all of them at 10.640. Capacity was
never the bottleneck; `NUM_BOOST_ROUND = 400` was, and it was chosen when history
was ~3 weeks.

Raising it to a new number would just reset the trap for whoever reads this at 16
weeks - which is exactly how the P05/P95 band went wrong the day before. So it is
no longer a constant. Each head is fitted twice: a probe that early-stops on a
forward slice of `train`, then a refit on all of `train` at the round count the
probe found. The heads want budgets no single constant could serve - P50 converges
around 4500-5300 rounds, P90 around 250. Result: **7 promoted cells, up from 6**,
coverage 0.811. Cost 14m55s and 1.5 GB, up from 1m32s.

**The destination reranker had the identical staleness.** `dest_lgbm.txt` was last
trained 2026-07-04 on 40k labelled test groups; ground truth had since grown to
89k and nothing was re-deriving it - the derived build mines its labels and serves
its predictions, but never retrains it. Retrained 2026-09-10 it still beats the
heuristic and promotes:

| | 2026-07-04 (40,030 groups) | 2026-09-10 (88,657 groups) |
|---|--:|--:|
| heuristic top-1 | 0.633 | 0.647 |
| **ml top-1** | **0.678** | **0.691** |
| ml top-3 | 0.955 | 0.959 |

`freight-dest-retrain.{service,timer}` runs it weekly, **Saturday** 02:20 - a
different night from the ETA retrain's Sunday. Both take the same analytics flock
so sharing a night would only serialize them, but this job peaks at 4.35 GB
against the ETA retrain's 1.5 GB, and this box has a documented history of global
OOMs where the kernel picks the largest process and takes postgres or the AIS
collector with it. Separate nights keep the peaks from ever coinciding.
MemoryMax=6G; treat a cgroup OOM there as a signal to chunk
`build_training_candidates`, which materialises the whole 2.49M-row candidate
frame, not to raise the number.

**Two flaky tests, and they were genuinely wrong.** `test_feed_status` read `_NOW`
once at module import while the endpoint computes `age_minutes` against the wall
clock at request time, with an `abs=5` minute tolerance - so the drift was however
long the suite took to reach them. A loaded box pushed a run to 5m16s and two
failed, then passed alone. The clock is now read per fixture. That is the
project's own "never depend on wall-clock time" standard, broken.

**Also:** all four freight batch units now carry
`OnFailure=alert-email@%N.service`, which none of them had despite `~/CLAUDE.md`
saying every batch unit does. Worth knowing:
`freight-mst.{service,timer}` are SYMLINKS from `/etc/systemd/system` into this
repo while the others are copies, so editing the repo file changes production
immediately for mst and does nothing for the rest until copied.

## 2026-09-09 - the ETA gate was punishing the model for getting better

Question that started it: we have more data now, can we do more ML? We do have more
data - `eta_samples` has grown 2.5x since the ML challenger was last trained, from
1.23M rows / 51k voyages on 2026-07-01 to 3.10M / 129k. The challenger had never been
retrained against any of it, because Phase G's retrain timer was the one item of the
True ETA roadmap never built.

**Retraining on the extra data made things worse.** The gated retrain promoted 1 cell
where the frozen July artifact had 6. That is the opposite of what more data should do,
so it was worth understanding before shipping.

**Cause: a small-sample compensation that inverted.** The quantile heads were P05/P95
(nominal 90%) while `TARGET_COVERAGE` is 0.80. That was deliberate and documented: on
the original ~3-week history a P10/P90 head was under-dispersed out-of-time and realised
only ~0.71 coverage - below the [0.75, 0.85] promotion band - while the wider P05/P95
realised ~0.83 and fit inside it. Widening the heads bought coverage the model had not
earned.

On ~8 weeks the under-dispersion is gone, and the compensation became an over-correction.
Raw P05/P95 now realises **0.876** on the walk-forward test window, *above* the band. The
conformal offset is clamped non-negative (it may only widen, never shrink), so nothing
could narrow it back - every bucket's offset clamped to exactly 0.0. The per-cell
diagnostic is unambiguous:

| cell | physics \|err\| | ML \|err\| | ML coverage | verdict |
|---|--:|--:|--:|---|
| chokepoint\|0-6h | 1.37 | 3.66 | 0.882 | reject: error |
| chokepoint\|6-12h | 3.02 | 3.49 | 0.868 | reject: error |
| chokepoint\|12-24h | 9.26 | **8.31** | 0.852 | reject: coverage |
| chokepoint\|24-48h | 10.77 | **5.58** | 0.785 | promote |
| chokepoint\|48h+ | 15.38 | **6.11** | 0.877 | reject: coverage |
| port\|0-6h | 13.73 | **12.68** | 0.880 | reject: coverage |
| port\|6-12h | 12.56 | 12.96 | 0.876 | reject: error |
| port\|12-24h | 14.46 | **13.39** | 0.877 | reject: coverage |
| port\|24-48h | 16.54 | **12.91** | 0.885 | reject: coverage |
| port\|48h+ | 15.70 | **9.81** | 0.854 | reject: coverage |

Seven of ten cells had ML beating physics on median |err|. Six were rejected purely on
coverage, and **every one of them for over-covering - not one for under-covering.** The
gate was reading a better-calibrated model as a failure.

**Fix.** Heads are now P10/P90. That matches `TARGET_COVERAGE`, matches the 80% band
physics already serves (so the two models are finally compared at the same band width),
and matches the `eta_p10_h` / `eta_p90_h` names the API schema and the UI have always
used - the 90% heads made those field names untrue. Conformal is now the only thing that
moves the band, and it genuinely widens: offsets run 0.05h at 0-6h to 0.56h at 24-48h
instead of clamping to zero everywhere.

**Result.** 6 cells promoted, held-out interval coverage 0.876 -> 0.814. The wins are
exactly where physics is structurally optimistic: chokepoint 48h+ median |err| 15.38h ->
6.11h, port 48h+ 15.70h -> 9.83h, port 24-48h 16.54h -> 12.91h. The three short-lead
cells ML loses are now rejected on error, which is the honest reason to reject them.
Physics keeps the short-lead cells it genuinely owns.

**A stale-artifact bug fell out of it.** `eta_champion_map.json` (1 cell, mtime
2026-08-16) disagreed with `eta_ml_meta.json` (6 cells, mtime 2026-07-01). Nothing reads
the standalone file - `ETAModel.load` takes the map out of the meta - so serving was
unaffected, but the two are written by the same `save()` and had no business differing.
The retrain rewrote both consistently.

**Phase G closed.** `freight-eta-retrain.{service,timer}` runs the gated retrain weekly
(Sun 02:20 UTC), under the same analytics `flock`, scheduled ahead of the 03:20 derived
stages so a newly promoted champion is served the same night. It is no-promote-safe by
construction: it writes artifacts only for cells the challenger wins, and writes nothing
at all if it wins none. It carries `OnFailure=alert-email@%N.service` - a retrain that
fails silently leaves a stale champion in service and changes nothing externally
observable, which is precisely how the backup breakage hid for ten nights.
Measured cost: 1m32s wall, 1.25 GB peak RSS, so `MemoryMax=3G`.

**A defect found, measured, and deliberately not fixed.** The production model refits on
`train+calib` and then calibrates conformal on `calib` - which is inside that fit. That is
in-sample calibration, and split-conformal's guarantee needs a held-out set, so in
principle the served band is too narrow. Measured rather than argued: it realises **0.801**
test coverage against a target of 0.80. Carrying the eval model's genuinely held-out
offsets gives 0.822; a voyage-grouped cross-conformal (CV+, K=4, four extra fits) gives
0.806. Both are *further* from target than what ships. The impurity does not bite because
the offsets are 0.0-0.2h against a ~51h median band - the raw heads set the width and
conformal is a rounding correction on top. Left as-is with the measurement recorded in the
code, to revisit only if offsets ever become a material fraction of the band.

**Not addressed, and worth a session each.** (1) The destination-prediction LightGBM
reranker was last trained 2026-07-04 on 40k labelled transitions and has no retrain timer
either - same staleness, same fix. (2) `LGB_PARAMS` was tuned when history was 3 weeks
(shallow trees, `min_child_samples=100`, 400 rounds); the capacity ceiling has not been
re-measured on 2.5x the data, and that is the most likely remaining source of ML gain.
Deliberately not changed here so a capacity effect could not be confounded with the band
fix. (3) The history is 2026-06-09 to 2026-08-05 plus 2026-09-08 onward - the AIS outage
left a 33-day hole, so it is ~8 weeks of clean data spread over 13 weeks, not 13 weeks of
data.

## 2026-09-08 (later) - the map was defaced the whole time and nothing caught it

Unparking made the tracker reachable again. Opening it in a real browser showed the basemap
covered in a repeated "API KEY REQUIRED" watermark. **None of the checks that passed earlier
that evening could have caught it**: CARTO serves the watermark as HTTP 200 with a valid PNG,
so there is no 4xx, no failed request, and no console error. `curl` said 200, the API said
`feed=live`, and the map still looked broken to a human.

**Cause.** CARTO began gating its keyless *raster* endpoint in late August 2026 - after the
2026-08-16 parking, which is why it went unseen. Raster is being retired outright; *vector*
stays keyless. squiidwiki's maps were unaffected because they already use the vector GL
style, which is what pointed the way.

**Fix: vector tiles, restyled at runtime.** `lib/basemap.ts` + `components/tracker/VectorBasemap.tsx`
mount a MapLibre GL vector basemap as a Leaflet layer. Deliberately a layer swap, not a
migration - VesselLayer, markercluster, deck.gl, chokepoints, pipelines and risk all stay on
Leaflet untouched.

**The palette is the actual win.** CARTO dark-matter draws water *lighter* than land, which is
backwards for a vessel tracker: markers sit on water, so they were competing with the brightest
surface on the map. Repainted to MarineTraffic's scheme - water `#191F24`, land `#32414E` - and
the segment colours carry properly. This is only possible because vector styles are restylable
in the browser; raster could never have done it. MarineTraffic itself is Mapbox with a custom
style, which is why no off-the-shelf basemap matches it.

**Guards added, because the failure mode was silence:**
- Layer ids are **pinned, never substring-matched**. An upstream rename now fires a drift
  warning instead of quietly un-painting the map - the same silent shape as the watermark.
- `assertStyle` rejects a 200 that is not actually a style document, so a CDN error page
  cannot render as a broken map.
- OpenFreeMap is wired as an automatic fallback: a provider policy change degrades to a
  different basemap instead of a blank one.
- `basemap.test.ts`, 9 vitest cases including the drift path and a luminance assertion that
  land stays brighter than water.

**Two bugs found by checking rather than assuming:**
- Attribution rendered **twice**. Both styles declare it in their own TileJSON and maplibre
  propagates it into Leaflet's control, so the manual line was redundant - and would have
  credited CARTO while OpenFreeMap was serving the tiles. Removed.
- `@maplibre/maplibre-gl-leaflet` matches the `leaflet` manualChunks rule, which pulled all
  790 kB of maplibre-gl into the eagerly-loaded map chunk and defeated the dynamic import.
  Its own chunk rule now sits before the leaflet one: leaflet chunk 841 kB -> 49 kB.

**A CARTO key was obtained** (free tier, 5M tile req/month) and threaded through in
`VITE_CARTO_KEY`, though vector does not require it today. Verified harmless first: keyed and
unkeyed vector tiles both return 200. CARTO confirmed in writing that the key requirement is
coming to vector with notice - the point is that it will be a non-event here.

Verified live: no watermark, single attribution, 0 console errors, 0 raster tile requests,
1,036 vessels rendering.

## 2026-09-08 - unparked: the aisstream.io outage was upstream and transient

Freight had been parked since 2026-08-16 behind a 503 page because the AIS feed went
silent. Checked whether it was still down. It is not.

**The feed is healthy.** Three tests, escalating from protocol to full pipeline, all with
the production key:

| test | result |
|---|---|
| raw WebSocket, world bounding box | 9,856 messages / 60s |
| the collector's own 29-region subscription | 4,576 messages / 60s, no drop |
| `AISCollector` for 3 min against a throwaway DB | snapshots of 264 → 548 → 818 vessels, 6,850 tracked |

The third test ran the real collector class with `db_path` pointed at the scratchpad, so
the parked production DuckDB was not touched while the question was still open. Vessel
counts climbing is the exact inverse of the parking signature (`0 vessels held in memory,
feed appears silent`), and classification came back intact - Capesize, Suezmax, Aframax,
Supramax, VLCC. **No code change was needed.** The outage was entirely upstream.

**The outage started 2026-08-06, not 2026-08-16.** `/api/meta` reported
`last_seen: 2026-08-06T02:28:54` on restart. The feed had been dead for ten days before
the parking, and nothing alerted. The collector is not a batch unit, so it carries no
`OnFailure=alert-email@%N.service`, and it never exits non-zero when the feed goes quiet -
it reconnects, logs a warning and backs off to 1024s. UptimeRobot saw the site up the
whole time because nginx was serving a frontend fine; only the vessel count was zero.
There is still no alert for this shape of failure.

**What was flipped back on.** `freight-api`, `ais-collector`, `freight-analytics.timer`,
`freight-analytics-derived.timer`, all `enable --now`. The vhost was reverted to the
pre-parking config.

**The documented restore step was stale.** The header of `nginx-freight.conf` said
`git checkout nginx-freight.conf` to get the pre-parking file back, which assumed the
parking edit was uncommitted. It had since been committed as `0d60dde`, making that
checkout a no-op that would have silently left the 503 in place. The pre-parking version
had to be recovered with `git checkout 3386f4b -- nginx-freight.conf`. Note also that
`/etc/nginx/sites-enabled/freight.conf` is a symlink straight into the repo, so editing
the working tree edits the live config - there is no separate copy step.

**Memory, the coupled half.** Parking had raised `MemoryHigh` on `user-1000.slice` from
9G to 10752M because freight's ~1.7 GB left `system.slice`. Measured with freight running
again: `system.slice` 5.10 GB. By the sizing rule (`total - system.slice - 2G headroom`)
that gives 16 - 5.10 - 2 = 8.9 GB, so `MemoryHigh=9216M` with `MemoryMax=9728M`, keeping
the 0.5 GB band that session's note explains is load-bearing.

**`freight-analytics` at 1.5 GB is normal, not the stuck run.** The parking note recorded
a run "sitting in `activating` holding 1.49 GB" as evidence of a hang. The catch-up run
triggered by `Persistent=true` hovered at that same 1.49-1.51 GB while progressing through
stages normally, and finished clean: `Result=success`, exit 0, 7min 44s CPU, **1.7 GB peak**
against its 3 GB cap (`transits=0 anchored=1065 density=1344 reroutes=0 dark_voyages=25
spoof=285`). That figure is this job's ordinary working set, not a symptom. Note the live
`MemoryCurrent` sampling understated it - systemd's recorded peak is the number to trust.

**Known data gap.** No AIS history 2026-08-06 → 2026-09-08. The fleet-dispersion series
has a ~4.5 week hole and nothing can backfill it, since the source is a live feed with no
history endpoint.

**Backups need no edit.** `backup.sh` skips `ais_positions.duckdb` while an archive is
newer than the source, and says in its own comment that it resumes on its own when the
feed returns. Verified: source is now 2026-09-08 22:43 against a newest archive of
2026-08-23, so the condition is already false and tonight's run copies it again.

## 2026-08-09 (session 23) - the hourly analytics job was OOM-killed every run; the same ratchet as session 20, in a different place

`freight-analytics` failed with `oom-kill` on every run of 2026-08-09 (08:33, 09:32,
10:32, 11:19, 12:32), reaching ~5.2 GB against its 5 GB cgroup. Session 21 had pinned
DuckDB to 2 GB and that limit was being applied correctly; the overrun was in pandas,
which that fix explicitly did not cover.

**Locating it.** The journal puts the kill after `destination_labels` logs its counts and
before `eta_samples` (stage 7c) logs anything - it ran 14 minutes in silence, then died.
`_run_derived_stages` says in its own docstring that 7b-7e read the full AIS history and
are "the most memory-hungry part of the job", and the timer invokes `analytics.build`
with neither `--max-window-hours` nor `skip_derived`, so every hourly run does all of it.

**The bug, and it is the session-20 bug wearing a different hat.** Every arrival needs
only its trailing `_MAX_LEAD_H` (72h) of track. But `build_samples` took
`min(arrival_ts) - 72h` over the *entire* arrivals table as its scan lower bound. That
bound only ever moves backwards, so the scan grew by one day for every day the collector
ran while the data actually used stayed at 72 hours per arrival. With 117,067 arrivals
spanning 2026-06-09 to 2026-07-26, it was loading all 25.2M snapshot rows into pandas to
use 72-hour slices of them. Exactly the ratchet the watermark fix killed in session 20:
a window whose lower bound is a minimum over accumulated history.

Two costs compounded it. The **mmsi filter ran in pandas after the load**
(`tracks[tracks["mmsi"].isin(mmsis)].copy()`), so every vessel's rows were materialised
before ~19% of them were discarded - and the `.copy()` doubled the peak at that moment.
And `rows` accumulated **2.4M Python dicts** of ~19 fields each across the whole build,
which is several GB of interpreter objects before pandas ever sees them.

**Fixed** by chunking the track load over arrival time (`_TRACK_CHUNK_DAYS`, 7 by
default, env-overridable) and pushing both time bounds *and* the mmsi filter into SQL.
Peak memory now scales with the chunk width rather than with the length of collected
history, which is the property that was missing.

**Measured, including the part that did not work.** Two full production runs. Chunking
alone: completes, 39m01s wall, **peak 3.84 GB**, stage 7c builds and persists 3,095,683
approach samples where every prior run that day died in that stage without logging a
line. A second change - converting each chunk to columnar form instead of accumulating
3.1M Python dicts - was expected to cut the peak substantially and **did not**: 35m24s,
**peak 3.87 GB**, statistically identical. It is kept because holding millions of dicts
is worse practice regardless, but it is documented in code as measured-neutral so nobody
credits it with a saving it does not deliver. An earlier note in this session claiming a
~1.4 GB peak was wrong: that came from 60-second RSS sampling that missed the peak
between polls.

**Split hourly/daily, which is the structural half of the fix.** Under systemd's own
cgroup accounting - authoritative, and higher than `/usr/bin/time` RSS because it counts
the page cache for the ~516 MB scratch DB copy - two consecutive successful runs read
**4.0 GB and 4.1 GB against the 5 GB cap**, each consuming **42 minutes of CPU**, on an
*hourly* timer: 14:38-15:14, then 15:14-15:50. The job was running essentially back to
back and the box was never idle. The derived stages are the entire cost and they do not
depend on the incremental window, so `freight-analytics.service` now runs
`--skip-derived` hourly (**6m31s, 962 MB**, identical detector output: anchored 1065,
density 1344, dark 25, spoof 285) and a new `freight-analytics-derived.service` runs the
full pass daily at 03:20 UTC, clear of the registry (04:30) and MyShipTracking (05:00)
crawlers. Hourly cap dropped to 3 GB so the frequent job can never be the machine's
largest process; the daily one keeps 5 GB.

**The honest read on headroom.** 3.87 GB against a 5 GB cap leaves 1.13 GB, which is not
comfortable. Worse, in both runs `7d eta_serving` and `7f destination_serving` reported
0.0s because the AIS feed was dead and no live vessel could be scored; in normal
operation they add work on top of that peak. Where the remaining 3.87 GB sits has **not**
been measured - the obvious candidates (the dict list, the metrics concat) were both
checked and neither is it - so the next person should instrument rather than guess. The
structural answer is the cadence split filed in ROADMAP: the derived stages do not need
to run hourly.

**This changes when rows are read, never which.** The central test asserts
`pd.testing.assert_frame_equal` between the chunked build and the pre-fix whole-history
loader on a fixture whose arrivals span five weeks, plus a parametrised check that chunk
widths of 1, 3, 7 and 400 days all produce identical frames - the width is a memory knob
and must never be a correctness one. 11 tests in `tests/test_eta_sample_chunking.py`.

**Checked the neighbours for the same pattern**, since one instance of a ratchet suggests
others: `eta_serving._trailing_speed` is bounded by `_TRAIL_H`, and `eta_labels`
bbox-filters per target before reading. Neither shares it.

**Also cleared 37 accumulated ruff errors in `app/main.py`**, which had made the
pre-commit hook unusable on that file - every change touching it went in with
`--no-verify`, silently disabling the check for everything else in the same commit. Most
were mechanical, three were dead code (including a `fleet_mmsis` set built by `iterrows()`
over the whole live-positions frame and never read, so its removal takes a full-frame
Python-level scan out of that endpoint), and two were `B023` closure-binding warnings that
turn out to be correct only by accident of call ordering, now bound explicitly.

**Operational note, third occurrence.** `systemctl stop freight-analytics` also stops
`freight-analytics.timer`. Sessions 20 and 21 both left the timer inactive after
hand-running the job, and this session reproduced it. Restart the timer explicitly, and
check `systemctl list-timers` rather than the service status.

**Still open.** A full run takes 30-45 minutes on an hourly timer, so the job nearly
overlaps itself and is why the box sat at load 21 during this session. The derived ETA
stages almost certainly do not need to run hourly; `--max-window-hours` on the incremental
pass plus a daily derived pass is the obvious shape, and it is not built.

## 2026-08-09 (session 22) - the site said nothing while it was broken; both free AIS fallbacks are now ruled out on their own terms

The tracker had been serving an empty map since 2026-08-06 02:28 UTC and giving the
visitor no reason for it. `/api/health` returned `ok: true, tracked: 0,
last_update: null` throughout, which is the worst of both worlds: monitoring stayed
green while the product was blank.

**The reason `last_update` was null is worth writing down, because it defeats the
obvious fix.** Every vessel read filters to `VISIBLE_HOURS` (24h), so past a day of
outage they all return nothing. But the deeper problem is that the collector *prunes*
`live_positions` once rows age out of its staleness window - so during a long outage
that table empties completely and destroys the evidence of when the feed last worked.
On inspection it held 0 rows while `ais_snapshots` held 25.2M and knew the feed died at
02:28:54. `_feed_status()` therefore reads `live_positions` unfiltered and falls back to
`max(snapshot_ts)`, and only calls the state `unknown` when both are empty. Without the
fallback the banner would have said "no AIS positions have been collected yet" next to a
25-million-row store.

Four states (`live` / `stale` / `down` / `unknown`) ride along on `/api/meta`, which the
frontend already polls on the 60s tier, so the banner costs no extra request. `ok` on
`/api/health` deliberately stays `true` during an upstream outage: it is a statement
about this service, uptime monitoring watches it, and paging for an aisstream failure no
deploy of ours can fix would train the operator to ignore it. 14 tests.

Verified in production: the banner reads *"Live AIS feed is down: no new positions for
3 days. Last message Aug 6, 2026, 2:28 AM UTC. The upstream provider (aisstream.io) is
accepting connections but sending no data; the map is empty for that reason, not because
there are no ships. Historical analytics are unaffected."* Zero console errors. One bug
caught only because the check was done from a UTC browser: the timestamp was formatted
in the viewer's local zone and labelled UTC, which is wrong for everyone outside it and
silently so. Pinned to `timeZone: 'UTC'`.

**The outage itself is aisstream's, and that is now established rather than assumed.**
The collector's new close-code logging reports `close=1011 keepalive ping timeout`: the
server accepts the socket, then answers neither pings nor the subscription. A control
probe with a deliberately invalid API key gets *identical* silence, so the key is not the
problem. The recurring HTTP 429 was self-collision - one concurrent connection per key,
and our own reconnects racing a half-open server connection.

**Both free fallback candidates are now ruled out, checked against their own terms
rather than community summary.** AISHub is contributor-only (*"applications without an
operational AIS station and feed will not be approved"*), explicitly bans feeds "from
publicly available AIS sources or services" so re-feeding aisstream to qualify is out,
and gates API access behind >=10 vessels and >=90% uptime over 7 days; a receiver is not
viable from Geneva regardless. Data Docked advertises a free tier and full particulars,
and fails on shape rather than price: vessel type is not inline with area queries, and
at 10 credits per area call our 29 basins would cost ~42k credits/day at 10-minute
polling against a 20-credit free tier.

The requirement that eliminated both, and the first thing to test on any future
provider: **the feed must carry `ship_type` and dimensions**, because `classify()`
derives every segment from them and every segment-keyed surface breaks without it.
Recorded in `docs/reference/landscape.md` with the arithmetic.

## 2026-08-07 (session 21) - 80% of the analytics DB was empty space; the disk scare was never a capacity problem

Session 20 restarted the analytics job by hand but never restarted its timer, so
`freight-analytics.timer` was still `enabled`/`inactive` and the last run was 2026-07-26. The root
disk was at 93% (5.4 GB free of 75 GB) with a 10.6 GB `freight_analytics.new.duckdb` orphaned
beside the live DB. Two candidate explanations were on the table - the DB had genuinely grown, or
we needed a bigger box - and both were wrong.

**The measurement that settled it.** `PRAGMA database_size` on the 9.8 GiB live DB reported
`used_blocks 8,083` against `free_blocks 32,398` at a 256 KB block size: ~2.0 GB of data in a
9.8 GB file, **80% free space**. DuckDB reuses free blocks but never returns them to the OS, and
`_open_analytics_scratch()` `shutil.copy2`s the whole file every run, so each hourly build was
copying ~8 GB of holes and needed 10 GB free just to start. A full rewrite via
`COPY FROM DATABASE` took it to **0.45 GB - 4.2% of the original** - with all 26 tables and all
4,282,927 rows verified equal before the swap.

A caution for the next person measuring this: `duckdb_tables().estimated_size` reported
`eta_arrivals` at 57M rows when the real count is 117,067. It is an estimate and it is not close.
Count explicitly.

**DuckDB was allowed to allocate past its own cgroup cap.** `build.py` set no `memory_limit`, so
DuckDB defaulted to 80% of system RAM (~6.1 GB on this 7.6 GB box) against the unit's
`MemoryMax=5G`. It would keep allocating until the cgroup killed it rather than spilling to disk -
which reframes the July OOMs: the guard added in session 20 could not work as intended while the
engine's own ceiling sat above it. Now pinned to 2 GB (`FREIGHT_DUCKDB_MEMORY_LIMIT`), leaving the
rest of the 5 GB budget for the pandas frames DuckDB does not count.

**The WAL pairing bug, closed.** A DuckDB WAL is bound to a database *path*, not an inode.
`_open_analytics_scratch()` unlinked a stale `.new.duckdb` but not its `.wal`, so a dead run's
writes would replay into the next build's fresh copy; `_commit_scratch()`'s `os.replace` stranded
the scratch WAL under the old name and left any live-side WAL pointing at a replaced file. Both
now move in step with their DB. This was not theoretical - two killed runs (2026-08-05, and one
this session) each stranded exactly this pair. 7 unit tests in `tests/test_build_scratch.py`.

**Verified.** Bounded catch-up cleared the backlog with peak RSS 798 MB against the 4.66 GB that
died in July; watermark advanced to 2026-08-06 02:28:54, which is the end of available snapshots.
683 existing tests still pass.

**Hardware, for the record.** netcup VPS pricing was compared against a Hetzner cx43 rescale at
several points during this session. Net of VAT the two are near-identical on RAM (VPS 2000 €16.18
vs cx43 €15.99) and netcup wins heavily on disk; ARM64 is better still (VPS 3000 ARM, 24 GB /
768 GB, €15.93 net) but is currently sold out. No move was made, because after compaction there is
no capacity problem to solve: the binding constraint was free-space bloat and an unbounded window,
both fixed in code. Also corrected: `~/ops/README.md` lists cx43 as 160 GB and volumes at
~€0.04/GB; the console shows 80 GB on the disk-preserving rescale and €0.06864/GB incl. VAT.

**Found, not fixed (separate incidents).**
- The AIS collector has been delivering **zero vessels since 2026-08-06 02:29** while reporting
  `ais connected: 29 regions`. Same code that worked until then, subscription accepted, no
  messages - points at `AISSTREAM_API_KEY` or an aisstream.io outage. Untouched deliberately:
  aisstream permits one concurrent connection per key, so probing it would disconnect the live
  collector. This is why the analytics backlog "cleared" at 02:28:54.
- `vessel master upsert failed (ON CONFLICT DO UPDATE command cannot affect row a second time)`
  on every ~10 min collector cycle for as long as the journal goes back, so
  `vessel-master rows upserted` has been 0 throughout. Needs a dedupe on the conflict key before
  the upsert.

## 2026-08-05 (session 20) - The analytics job had been dead for 10 days; bounded catch-up passes and a memory guard

`freight-analytics.timer` was `enabled` but `inactive`, last run 2026-07-26 15:00. The exit state
read `Result=success` with `ExecMainStatus=9`, which is not an application failure: code 2 is
`CLD_KILLED`, and the kernel log has `Out of memory: Killed process 3675307 (python)
anon-rss:4658924kB task_memcg=/system.slice/freight-analytics.service`. Three OOM kills in total
(2026-07-20, and twice on 2026-07-26 at 4.99 GB and 4.66 GB) on a 7.6 GB box. Each was a *global*
OOM, so the victim was whichever process was largest: postgres, the AIS collector and every other
live service were in the blast radius. The 15:33 kill was triggered by an unrelated `claude`
process pushing the machine over.

**Why it could not recover on its own.** `_run_inner` loaded every snapshot since the watermark
into a single DataFrame with no upper bound. Once a run dies, the watermark stops advancing, so
the next run reads a strictly larger window and dies sooner - a ratchet. By the time it was
noticed the gap was 10.3 days, 6.2M snapshot rows against ~25k for a normal hourly increment.

- `_window_bounds(watermark, max_window_hours)` now resolves `[since, until)`, exposed as
  `--max-window-hours`. It rejects any width at or below the 6h overlap, since such a window can
  never advance the watermark and a walk-forward on it would livelock. 9 unit tests
  (`tests/test_build_window.py`), including the net-advance invariant.
- An empty *bounded* window with rows beyond it advances the watermark to `until` instead of
  returning early, so a stretch with no collector coverage cannot stall the walk.
- Stages 7b-7e (ETA labels, destination labels, ETA samples/serving, drift) moved into
  `_run_derived_stages()`, skippable via `--skip-derived`. They read the full AIS history, are
  independent of the incremental window, and only their final state matters - so intermediate
  catch-up passes should not pay for them. The 15:33 kill landed in 7c (`eta_samples`), ~11 min
  after `destination_labels` finished.
- `MemoryAccounting=yes` + `MemoryMax=5G` on `freight-analytics.service`. This does not stop an
  overrun, it *contains* it: a cgroup OOM kills only this job instead of letting the kernel pick
  a victim machine-wide. Swap left unlimited on purpose - thrashing to a slow finish beats dying.
- Cleared an orphaned `freight_analytics.new.duckdb.wal` (7.9 MB) left by the killed run.
  `_open_analytics_scratch()` unlinks a leftover `.new.duckdb` but not its WAL, so a fresh scratch
  copy would have replayed it. Related and still open: `os.replace` promotes the scratch `.duckdb`
  but leaves `freight_analytics.duckdb.wal` orphaned beside the live DB (one from 2026-07-04 is
  still there).

Backlog walked forward in 48h passes (42h net advance each), peak RSS 1.27 GB on the first pass
against the 4.66 GB that died - the window bound, not the guard, is what made it fit.

**Still open:** the derived ETA stages scale with total AIS history, not with the increment, so
their footprint grows daily regardless of the watermark. That is the next thing to fix, and it is
what the 5 GB guard is really protecting against.

## 2026-07-27 (session 19) - Tanker demolition and two fleet-age proxies; the bulker age signal came back breached

Filled the last capacity-side hole on `/cycle`. 11 signals -> 13.

**Crude tanker demolition, gap -> registered.** No free per-period demolition count exists, but a
cumulative tally does: 52 crude tankers scrapped across 2022 to mid-2026 (7 VLCC, 16 Suezmax, 23
Aframax), which annualises to 11.6/yr against a fleet with roughly 500 vessels already past 20.
The threshold is deliberately anchored to that same tally - a single year beating the whole
2022-2026 total means the wave has started - so value and threshold share a basis. It ships
`verified: false` on purpose: the annual rate is our own arithmetic on someone else's cumulative
figure and the publisher blocks automated reads, so the number reached us through search rather
than off the page. Cross-checks recorded on the tile: NGO Shipbreaking Platform counted 88 ships
dismantled in Q1 2026 and 71 in Q2 across all types worldwide, and BIMCO expects tanker scrapping
subdued through 2026, surging only from 2028.

**Fleet age at scrapping age, two live signals from our own registry.** `_fleet_age_over_20`
joins Equasis build years (PostgreSQL `vessels`) with MyShipTracking filling gaps, over vessels
seen in the last 24h, and reports the share at or past 20 years with the cutoff computed from the
current year rather than hardcoded. Tanker 20.8% (61 of 293 known build years, 24% of 1,202
tracked, mean age 14.6y). Bulk **31.9%** (137 of 430, 23% of 1,847, mean age 16.8y) - **breached**,
and the more interesting of the two: an ageing bulker fleet now meeting the rising orderbook that
last session's verification uncovered, which is the 2009 setup in miniature.

The tanker figure lands at 20.8% against BIMCO's independent 22%-of-crude-fleet-over-20, which is a
useful sanity check that the sample is not wildly skewed - but it is still roughly a quarter of the
fleet, selected in crawl order rather than at random, so the coverage count travels with the value
everywhere it is displayed and the caveat says to read the direction rather than the level.

New tests: every `live` signal in the shipped registry must name a resolver that actually exists in
DEFAULT_RESOLVERS (a typo would otherwise render an empty tile forever), and `per_year` formatting.
Backend 674 passing, frontend 50 passing.

Board now reads: 2 breached (tanker orderbook 27%, bulker fleet age 31.9%), 1 approaching
(dry-bulk orderbook 14%), 1 published gap (Hormuz transits).

## 2026-07-26 (session 18b) - Verified the four registered figures; two were wrong and both flipped a read

Every hand-recorded number on `/cycle` shipped flagged `verified: false`. Checking them against
primary and free trade-press sources took an hour and changed the board's conclusion on two of
three subsectors. Worth recording precisely, because it is the argument for the tiering:

| Signal | Was (secondary) | Now (verified) | Effect |
|---|---|---|---|
| Dry-bulk orderbook | 7.0%, "multi-year low", 2026-02-16 | **14.0%** capacity basis (Clarksons H1-2026); 11.0% by count, up from 9.5% YoY, orderbook +20% against 3.8% fleet growth (Breakwave, 2026-07-07) | holding -> **approaching** |
| Tanker orderbook | 14.7%, 2025-11-10 | **27.0%** - crude orderbook 130m dwt, 151 VLCC contracts by mid-2026, largest tally since 1973 (BIMCO via IndexBox, 2026-07-09) | holding -> **breached** |
| Container orderbook | 38.7% | **38.3%** - 1,592 ships / 12.98m TEU (Alphaliner via PortNews, 2026-06-24) | confirmed, corrected off the top of a range |
| Container rates | SCFI 3,184.83 / CCFI 1,873.15, 2026-07-10 | **CCFI 1,901.27**, SCFI 3,062.95, both 2026-07-24, read off the SSE index pages | superseded by a current fixing |

The dry-bulk error was the serious one: ~7% was not merely stale, it was the wrong picture. The
thin-orderbook supply cushion that made "early upcycle" the read is closing, and the falsifier
written into that signal - a dry-bulk ordering wave - is the thing that has been happening.
Tankers are worse still: every current source puts the orderbook above the 20% overshoot
threshold, so the signal is breached and the subsector card now reads "late expansion, ordering
has overshot" rather than "renewed expansion".

Also fixed a units mismatch found while verifying: `container_rates` stored the SCFI but carried a
CCFI threshold, so the distance-to-threshold was comparing two different indices. It now stores the
CCFI with the SCFI alongside as a note.

Review intervals on both orderbook signals cut from 90 to 60 days - they demonstrably move faster
than a quarter. New test: `verified: true` requires a `verified_note` and a source URL, so the flag
cannot be set without recording what was read and when. Backend 673 passing.

## 2026-07-26 (session 18) - Freight Cycle board: three clocks, thresholds, falsifiers, and a published gap register

**The premise: shipping is not one cycle.** Container, dry bulk and tanker run on different clocks
and the variable that separates them is the orderbook, not the spot rate. The framing came from a
Kimi Deep Research scrollytelling essay (2026-07-10 data), archived verbatim at
`docs/reference/kimi-shipping-cycles-2026-07.md`. Its numbers were *not* adopted as data - only its
structure was: the four-field signal contract (value / threshold / expected lag / falsifier), and
the discipline of publishing a gap register instead of interpolating over one.

**Data check came first, and it reshaped the design.** We had BWET (an ETF proxy, weekly, 169 rows)
and a static 5TC FFA seed. No BDI, no BDTI, no SCFI, no orderbook. And the single most quotable
figure in that genre - "Suez transits down x% vs 2023" - is uncomputable here: `transit_events`
starts 2026-06-09 and AIS history cannot be backfilled by definition. So the board is tiered by
provenance rather than pretending to uniform coverage:

- `live` - computed from a series we ingest (5 signals)
- `registered` - a disclosed observation typed in by hand, with source and as-of, that goes visibly
  stale on a stated cadence (4 signals)
- `missing` - no acceptable source; the tile renders anyway, carrying the reason (2 signals)

Registered numbers additionally carry `verified: false` plus a provenance line while they remain
unchecked against the primary source, and the UI says so on the tile. Nothing is interpolated,
nothing is carried forward silently.

**C1 - Baltic indices ingestion (market-data).** New `fetchers/baltic_indices.py` pulling BDI, BCI,
BPI, BDTI and BCTI from akshare into a new series-keyed `baltic_indices` table (35,031 rows; BDI
back to 1988-10-19, the tanker pair to 2001-12). akshare re-serves the daily fixings that Chinese
portals publish free - the only free machine-readable source with real history, since yfinance's
`^BDIY` is a 404. Loaders `load_baltic_index` / `load_baltic_indices` added, vintaging enabled, 8
unit tests on the normaliser (Chinese column headers, repeated fixing dates, null tails, upstream
schema change must raise rather than silently empty the table).

Diagnosed the stale `freight_5tc_ffa` (ends 2025-12-16) while there: it is not a broken fetcher,
it is a static case-study seed from freight-dispersion. Left as-is, not surfaced as a tile.

**C2 - signal registry.** `backend/app/cycle_signals.yaml` holds 11 signals and the three subsector
cards; `backend/app/cycle.py` loads, validates and resolves it. Validation is strict on purpose - a
signal with no falsifier, no expected lag or no threshold label is a startup error, not a blank
tile. Threshold state (`breached` / `approaching` / `holding` / `unknown`) and staleness are pure
functions with boundary tests: equality does not count as a crossing, an observation with no as-of
date is stale by definition, and a qualitative signal never asserts a read with no observation
behind it. 40 unit tests.

**C3 - API.** `GET /api/cycle/signals`, `/api/cycle/subsectors`, `/api/cycle/series`, 5-minute
in-process cache, 10 endpoint tests against a fixture registry with stubbed resolvers - including
that a dead PostgreSQL yields an empty series rather than a 500, and that gaps are returned rather
than filtered out.

**C4 - `/cycle` page.** Three subsector cards, a Baltic series chart with the threshold drawn on
it, a signal grid sorted by proximity to changing the read (breached first, gaps last), and a
closing "what this board cannot tell you" block that enumerates every gap and every unverified
observation. Provenance badges are visually distinct so a hand-recorded number can never be
mistaken for a live one. 23 vitest cases on the pure presentation logic.

Backend 672 passing, frontend 50 passing. Current read as of 2026-07-24 fixings: BDI 2,743
(+21% YoY), BDTI 2,532 (+186% YoY), BCTI 1,352, Capesize/Panamax 2.12 - all holding well clear of
their thresholds; Suez ~109 transits/day of tankers and bulkers on our own count; Hormuz a
permanent gap (no terrestrial receiver coverage in the Gulf).

## 2026-07-04 (session 17) - Destination predictor: drop redundant gc_dist_nm from ML features

**Two distance columns fighting for the same split budget - one of them strictly worse.**
Feature-importance on the just-shipped `route_dist_nm` model showed LightGBM gain concentrated on
`gc_dist_nm` (608k) well ahead of the sea-route-corrected `route_dist_nm` (162k), despite the
latter being the more accurate signal by construction. The two are highly collinear (same
distance, differing mainly on canal/cape-routed candidates), so `gc_dist_nm` was capturing split
budget that should have gone to the better feature. Same discipline as every feature change this
week: hypothesis first, then an ablation dry-run to confirm it before touching production - dropping
`gc_dist_nm` from the training/eval feature set (dry-run, not persisted) moved ml top1 0.678 ->
0.681 and top3 0.954 -> 0.957, confirming the redundancy cost real accuracy, not just wasted
capacity.

Removed `"gc_dist_nm"` from `destination_predict.py`'s `NUMERIC_FEATURES` only - it's untouched
everywhere else: candidate selection (`np.argsort(gc)` in `build_training_candidates`),
`canal_backtrack`, and `heuristic_raw_score`'s own `gc_dist_nm` fallback when `route_dist_nm` is
absent all still use it. The heuristic scorer is unaffected by this change entirely (it doesn't
read `NUMERIC_FEATURES`).

**Retrained + repromoted:** ml top1 0.6778 -> 0.6778 (flat - the dry-run's 40k-voyage snapshot
already sat close to this before the extra data the real run picked up), top3 0.9536 -> 0.9554
(n=39,975 -> 40,030) - a smaller real-run gain than the dry-run ablation preview, muddied by ~55
more voyages completing between the two runs, but still a genuine top3 improvement with no top1
cost. Heuristic essentially unchanged (0.6299/0.9085 -> 0.6329/0.9085 - the top1 drift is from the
extra voyages, not this change). Still clear of heuristic; champion/challenger gate re-verified;
promoted.

No new tests: this is a pure feature-set ablation, not a new signal - existing coverage in
`test_destination_predict.py` already exercises `heuristic_raw_score`'s `gc_dist_nm` fallback and
`candidate_frame`'s `gc_dist_nm` computation independently of what's in `NUMERIC_FEATURES`. Full
suite 615 passing (unchanged).

**Series recap (sessions 13-17, all this week):** `laden` -> `draught` -> `sog_trail6h` ->
`route_dist_nm` -> drop `gc_dist_nm`. ml moved 0.680/0.959 -> 0.678/0.955 net (a small give-back
from `route_dist_nm`'s redundancy with `gc_dist_nm` before this session's fix clawed most of it
back), while the heuristic champion picked up a real, durable gain from sea-route correction
(0.622/0.907 -> 0.633/0.909) that will keep paying off on every hourly build regardless of which
scorer is promoted that day.

## 2026-07-04 (session 16) - Destination predictor: sea-route distance for both scorers

**Great-circle distance cuts through land - the destination predictor never corrected for it,
even though True ETA already solved this problem.** `gc_dist_nm` is a straight line; a real vessel
routed via Suez, Panama, the Cape of Good Hope, or Cape Horn travels a materially longer path, and
`eta_routing.RouteCache` already computes that (a `searoute`-backed, grid-cell-memoized lookup,
persisted to `eta_route_cache`). Notably, `heuristic_raw_score` was *already written* to prefer
`route_dist_nm` over `gc_dist_nm` when present (`row.get("route_dist_nm")` with a `gc_dist_nm`
fallback) - it simply never had a live value to prefer, since nothing upstream ever populated it.

Wired in: `destination_features.candidate_frame` gained a `route_cache` param (mirrors
`trail_by_mmsi`/`laden_by_mmsi`); `destination_serving.py` now creates and flushes a `RouteCache`
per hourly build, reusing the exact `eta_route_cache` table True ETA's own `build_predictions` just
warmed moments earlier in the same build cycle, so most lookups are cache hits, not fresh
`searoute` calls (the training-set rebuild's first pass logged 1.1M hits vs 2,873 misses);
`destination_predict.py`'s `build_training_candidates` computes it per training candidate via its
own `RouteCache(conn)`, and added `route_dist_nm` to `NUMERIC_FEATURES`. This is the one feature
this series (`laden`, `draught`, `sog_trail6h`) that reaches *both* scorers, not just the ML side.

**Retrained + repromoted, mixed but instructive result:** heuristic top1 0.622 -> **0.630**, top3
0.907 -> **0.909** (n=39,975) - a genuine, real gain, exactly where expected: the heuristic's
`inv_dist` term was silently using straight-line distance for every canal/cape route until now. ML
moved the other way: top1 0.6803 -> 0.6778, top3 0.9608 -> 0.9536 - a small regression, not an
improvement, though it still clears the promotion gate on both metrics (0.678 > 0.630 top1, 0.954
>= 0.909 top3). Read honestly: `route_dist_nm` is highly correlated with `gc_dist_nm` (same
underlying geometry, differing mainly on canal/cape routes), and LightGBM's own split search likely
found `gc_dist_nm` alone at least as informative pre-correction, so the added feature cost the
model some capacity without buying it anything back - a plausible feature-redundancy story, not
clear evidence to revert (the ML model still comfortably beats the heuristic). Kept in because the
heuristic's improvement is unambiguous and the ML regression is small and still passes the gate.

- Tests: `test_destination_features.py` (+2: `route_dist_nm` passthrough via a real `RouteCache`,
  default-None without one), `test_destination_predict.py` (+2: `_prepare` default,
  training-candidate `route_dist_nm >= gc_dist_nm` invariant), `test_destination_serving.py`
  (+1: live `eta_route_cache` wiring + flush). Full suite 615 passing.

## 2026-07-04 (session 15) - Destination predictor: trailing-speed (deceleration) feature

**A vessel slowing down while pointed at a candidate is committing to arrival there - a stronger
signal than static bearing/distance, and True ETA already computes it.** `eta_serving.
_trailing_speed` (live) and `eta_samples.sog_trail6h` (training) are a rolling 6-hour median SOG
(`_TRAIL_H = 6.0`), a denoised deceleration-on-approach signal True ETA's own ML has used for
some time. Neither had reached the destination predictor - unlike `draught` (already sitting
unused in `candidate_frame`), this one needed real serving-side plumbing since
`destination_serving.py` never touched the trailing-speed scan at all.

Wired in the same shape as `laden`/`draught` before it: `destination_features.candidate_frame`
gained a `trail_by_mmsi` param (mirrors `laden_by_mmsi`), `destination_serving.py` now calls
`eta_serving._trailing_speed` directly - reusing True ETA's already-computed scan rather than a
second independent pass over `ais_snapshots` - and `destination_predict.py` added `sog_trail6h`
to `NUMERIC_FEATURES` plus the training SQL `SELECT` and per-row candidate construction. ML-only
(same rationale as `laden`/`draught`).

**Retrained + repromoted:** ml top1 0.6803 / top3 0.9608 (n=39,909), essentially flat against
0.6803/0.9609 without `sog_trail6h` earlier today (n=39,850) - the signal didn't move accuracy at
this training-set size, but it's cheap, already-computed, and physically well-motivated, so it
stays in rather than being reverted; a fresh angle (kinematics rather than geometry/history) may
pay off more as the training set grows. Still clear of heuristic (0.624/0.907). Champion/
challenger gate re-verified the challenger still wins on both top1 and top3; promoted.

- Tests: `test_destination_features.py` (+2: `sog_trail6h` passthrough/default-None cases),
  `test_destination_predict.py` (+2: `_prepare` default, training-candidate carry-through),
  `test_destination_serving.py` (+1: live `ais_snapshots` wiring case). Full suite 610 passing.

## 2026-07-04 (session 14) - Destination predictor: draught feature

**A VLCC can't call at a shallow terminal, laden or not - a vessel-size/depth signal the ML
challenger never saw, even though it was sitting right there.** `destination_features.
candidate_frame` already carried raw `draught` on every candidate row (needed for nothing until
now), and True ETA Phase C already mines it straight into `eta_samples.draught` per observation.
Neither had reached `destination_predict`'s feature set: `NUMERIC_FEATURES` stopped at
`canal_backtrack`, and `build_training_candidates`'s SQL never selected the column at all. Unlike
`laden` (a coarse draught-ratio-derived boolean), raw draught is a continuous size/depth proxy -
two laden VLCCs don't draw the same water, and a candidate port's practical reachability depends
on the absolute number, not just laden/ballast state.

Wired in by adding `"draught"` to `NUMERIC_FEATURES`, selecting `eta_samples.draught` in
`build_training_candidates`'s SQL, and attaching it per training row alongside the existing
`laden` extraction. Serving-side needed no change - `candidate_frame` was already populating it.
ML-only (same rationale as `laden`: the heuristic has no hand-built notion of draught-vs-port
compatibility to weight against it).

**Retrained + repromoted:** ml top1 0.6803 / top3 0.9609 (n=39,850), up from 0.6796/0.9610 without
`draught` earlier today - a small but real top1 gain, top3 flat within noise. Still clear of
heuristic (0.622/0.908). Champion/challenger gate re-verified the challenger still wins on both
top1 and top3; promoted.

- Tests: `test_destination_predict.py` (+2: `_prepare` defaults missing `draught` to `NaN` not a
  fabricated value; `build_training_candidates` carries `draught` through from `eta_samples`).
  Full suite 605 passing.

## 2026-07-04 (session 13) - Destination predictor: laden/ballast feature

**A laden crude tanker heads to a discharge port, a ballast one to a load port - a strong
signal the destination predictor's ML challenger never saw.** True ETA already computes a
leakage-free laden classification per observation (`eta_labels._laden_bool`, draught-ratio
against the vessel's own historical max, `True`/`False`/`None`), persisted straight into
`eta_samples.laden`; the live equivalent already exists too (`vessel_state.laden`, read via
`eta_serving._laden_map`). Neither had ever been wired into the destination predictor, even
though `destination_features.candidate_frame` already carried `draught` per candidate unused.

Wired both sources through, reusing the exact `True`/`False`/`None` encoding at both ends so
train and serve line up: `candidate_frame` gained a `laden_by_mmsi` param (sourced from
`_laden_map` at serving time), and `destination_predict.build_training_candidates` now selects
`eta_samples.laden` directly. `laden` joins `target_type`/`segment` in `CATEGORICAL_FEATURES` -
ML-only, since the heuristic scorer has no hand-built model of which ports are load-only vs
discharge-only to weight it against.

**Retrained + repromoted:** ml top1 0.680 / top3 0.961 (n=39,850), up from 0.680/0.959 without
`laden` two days ago at n=39,798, and still clear of heuristic (0.622/0.908). Champion/challenger
gate re-verified the challenger still wins on both top1 and top3; promoted.

- Tests: `test_destination_features.py` (+2 `laden` passthrough cases), `test_destination_serving.py`
  (+1 `vessel_state` wiring case). Full suite 603 passing.

## 2026-07-04 (session 12) - Destination predictor: route-leg resolver bug fix + reported-origin cold-start prior

**Found and fixed a real correctness bug in the destination predictor's reported-destination
signal.** `destination_resolver.resolve()` is supposed to resolve the *destination* leg of a
route-style AIS string ("NLRTM>USORF"), but `_try_locode`'s "first 5-char token" heuristic ran
on the unsplit string and grabbed the *origin* leg's LOCODE instead - `resolve("NLRTM>USORF")`
was returning Rotterdam, not Norfolk. This directly corrupted `reported_match`/`resolver_score`
(the heuristic scorer's "the crew agrees with this candidate" signal) for every two-LOCODE route
string in the live fleet. Fixed by splitting origin/destination legs first (same arrow/VIA/weak-
separator cascade as `app/main.py`'s `_canonical_destination`, ported into the analytics layer
to keep it dependency-free of `app`), then resolving only the relevant leg. Also fixed: "N/A"
normalizing to "N A" and fuzzy-matching an unrelated port (single-character tokens are now
dropped before the fuzzy pass), and the gazetteer's `USORF` row, which carried Tasmanian
coordinates (-42.78, 147.07) instead of Norfolk, VA's (36.85, -76.29) - a coord-fill error
silently misrouting every Norfolk-bound vessel's reported-destination ETA and candidate.

**New signal: the reported origin as a cold-start transition prior.** A vessel with no mined
arrival history yet (`eta_arrivals` has never seen it) fell back to the marginal `__any__`
transition prior, discarding all route information - even though its live AIS string often
already says where it came from ("NLRTM>USORF"). New `destination_resolver.resolve_origin()` +
`destination_features.resolve_origin_target_id()` resolve that origin leg to a curated
`eta_targets` row (within 20nm, the same threshold `reported_match` uses), and
`destination_serving._origin_target_by_mmsi()` uses it as a substitute `prev_target_id` for the
transition prior - but only for vessels lacking real arrival history; a vessel with mined history
always uses that fact instead of a hand-typed string. Serving-only (mirrors how the heuristic
already gets `reported_match`/`resolver_score` for free while ML's training set excludes them -
no training-time leakage risk since `build_training_candidates` never touches this).

**Retrained + repromoted:** ml top1 0.680 / top3 0.959 vs heuristic 0.623 / 0.907 (n=39,798 held-out
observation-groups, up from 38,642 last training run 2026-07-03). Champion/challenger gate
re-verified the challenger still wins on both top1 and top3; promoted.

**Also:** `/api/vessels` now splits route-style destinations into `origin`/`destination` fields
(`app/main.py` `_split_route`/`_canonical_origin`) instead of only folding onto the destination
leg and discarding the origin - the frontend's `VesselDetail.tsx` "Origin" row already existed
but had been silently rendering nothing since the destination-predictor commit, since the
backend never actually populated `Vessel.origin` until now.

- Tests: `test_destination_resolver.py` (+7 route-leg/regression cases), `test_destination_features.py`
  (+4 `resolve_origin_target_id` cases), `test_destination_serving.py` (+3 `_origin_target_by_mmsi`
  cases), `test_canonical_port.py` (+route-splitting/origin cases for the app-layer display path).
  Full suite 600 passing.

## 2026-07-02 (session 11) - Destination-change hysteresis (fixes ETA discontinuity from AIS destination churn)

**Quantified how often destination changes actually break the resolved-destination
ETA, then fixed it.** Pulled 24 days of `ais_snapshots` destination history
(2026-06-09 to 2026-07-02): 82% of vessels observed >=5 days changed their raw
destination string at least once, but most of that is cosmetic noise (median
"spell" length ~11h; terminal suffixes, abbreviation swaps, near-port chatter).
Re-resolving both sides through the app's real `destination_resolver` to filter
noise from genuine reroutes: **46.6% of tracked vessels (5,042/10,831) had a
destination-string change that resolved to a genuinely different real port while
still >50nm from the previously-declared one** - a true mid-voyage redirect, not
just "arrived, showing next voyage." Median great-circle jump between old and new
port: 787nm, a **~52-72h discontinuity** in the served ETA at typical laden speed.
The scored physics/ML ETA (geometric chokepoint/port targets, `eta_labels.py`)
was never exposed to this - only the `target_type='destination'` row shipped
2026-07-01, which re-resolved the live string fresh every hourly build with no
memory of what it served last time.

Fix: `eta_serving._committed_target` + a new persisted `eta_destination_state`
table (survives across builds, unlike `eta_predictions` which is fully rewritten
each run). A vessel's destination target only switches once the *same* newly
resolved port wins `_DEST_CONFIRM_STREAK` (3) consecutive hourly builds; a brand
new commitment (first sighting) is still adopted immediately since there's nothing
to be inconsistent with yet. An unresolvable/missing destination string no longer
drops the row - it just keeps serving the last committed target. State for a
vessel not seen with a resolvable destination in 30 days is garbage-collected so a
later sighting adopts fresh.

- New test `test_destination_change_is_hysteresis_gated`: commits to Port Said,
  confirms two Rotterdam readings don't switch it, the third does, and a single
  stray reading back doesn't immediately flip it again. Full suite 531 passing.

## 2026-07-01 (session 10c) - ETA to the resolved AIS destination (UN/LOCODE resolver, wired into serving)

**Now we show a computed ETA to where the ship *says* it's going - not by trusting
the raw string, but by resolving it.** New `analytics/destination_resolver.py` turns
the hand-typed AIS `destination` into a real seaport with coordinates via a cascade:
UN/LOCODE exact ("NLRTM", "NL RTM") -> exact normalized name -> rapidfuzz WRatio
(aliases/typos/terminal suffixes), same-name ports disambiguated by vessel proximity,
junk ("FOR ORDERS") left unresolved. Backed by a committed 14,582-port gazetteer
built from the free UN/LOCODE list (coordless major ports coord-filled from same-name
ports); no runtime network dependency. Resolves **79% of live vessels' destinations**.
The motivating case: **"MACAS" -> Casablanca** (MA+CAS is the LOCODE) - never garbage,
just an un-decoded code.

Wired into serving (`eta_serving._destination_rows`): each live vessel's resolved
destination gets an ETA row (`target_type='destination'`, `target_id='dest:<locode>'`),
routed to the port coords and scored by physics (the champion map has no 'destination'
cell, so ML is not applied to arbitrary destinations - honest, since it was never
validated there). Not bearing-gated: we trust the reported destination's direction.
433 live vessels now carry a destination ETA. The vessel card shows it first and
prominently ("Destination -> Casablanca, ETA ...") above the geometric waypoint ETAs -
so the card finally answers "when does it reach where it's going", like the paid AIS
products, but with our own validated model and an honest interval.

- Adds `rapidfuzz`. Robust to NaN/non-string destination values from the DB.
- Tests: `test_destination_resolver.py` (10) + destination-row coverage in
  `test_eta_serving.py`. Full suite 530 passing.
- Frontend card change (`VesselDetail.tsx`) built and live; the resolved-destination
  ETA renders above the waypoint ETAs.

## 2026-07-01 (session 10b) - Measured canal staging (replaces the hardcoded queue constants)

**The "canal queue" was two magic numbers; now it's measured from AIS.** The physics
queue term used a hardcoded `CANAL_STAGING_HOURS` (Suez 6h, Panama 10h) applied inside
a 60nm band. New `backend/analytics/eta_canal_queue.py` measures it from the transit
tracks we already mine: for each completed canal transit, the observed staging =
time spent loitering (SOG < 3kn) within the staging band before the gate crossing;
the per-canal estimate is the **median** over recent transits (robust to the long
anchorage tail), kept only when a canal has >= 20 transits.

- **Measured vs nominal (live):** Suez **6h -> 10.0h** (the constant materially
  underestimated it), Panama **10h -> 9.0h** (constant was about right). 91-96% of
  transits show real waiting; n=122 (Suez) / 109 (Panama).
- **Wiring without threading.** Rather than plumb a staging dict through ~10 physics
  call sites, `quant_lib.freight.eta` gains a process-level override:
  `set_measured_staging(map)` installs the measured values and `canal_staging_hours()`
  resolves measured -> nominal constant -> default. The hourly build measures from the
  freshly rebuilt `eta_samples`, installs it, refreshes the `dest_queue_h` feature, and
  scores physics with it; serving loads it from the new `eta_canal_queue` table. Empty
  map (fresh import / tests) falls back to the constants, so nothing else changes.
- **Leakage-safe** (mined from completed transits, never the fix being predicted) and
  **not built on the anchorage-dwell detector** (which has a flat ~6.8h artifact) - the
  loiter time is timed directly off each transit's own track.
- Tests: `tests/test_eta_canal_queue.py` (measurement, transit-count gate, non-canal
  exclusion, persist/load round-trip, override precedence in `queue_wait`). Full suite
  519 passing.

## 2026-07-01 (session 10) - True ETA Phase D: LightGBM quantile ML challenger (blended champion)

**Physics was structurally optimistic at long lead; ML fixes it, but only where it
earns promotion.** The shipped physics model (`physics_v1`) is excellent at short
range (0-6h median |err| ~1h) but the great-circle/effective-speed formula divides
a small route distance by current speed for a vessel loitering near a target and
reports near-arrival, so 24-48h+ forecasts carry a large negative (too-early) bias
no position+speed model can remove. That residual is *learnable*, so Phase D adds a
LightGBM quantile challenger and blends it with physics per lead bucket.

**What was built** (`backend/analytics/eta_ml.py`, +`lightgbm` dep):
- Three quantile boosters (alpha 0.05/0.50/0.95) on `eta_samples`. Features are all
  serve-time-known: route/gc distance, sog, trailing-6h sog, service-speed prior,
  draught, dest_queue_h, approach_bearing, and categoricals segment/target_id/
  target_type/is_canal/laden. Importance is led by `target_id`, `approach_bearing`,
  `route_dist_nm` - no `destination`-string leakage.
- **Leakage-free time-based, voyage-grouped split** (`time_voyage_split`): voyages
  ordered by arrival, split 60/15/25 into train/calib/test so the test window is
  strictly *later* than train (a real walk-forward, not a shuffle) and no voyage
  straddles a boundary.
- **Split-conformal (CQR) intervals, per predicted-lead bucket, clamped >= 0**
  (only ever widen). LightGBM's raw quantile heads are under-dispersed out-of-time
  on ~3 weeks of history (a P10/P90 head realises only ~0.71 coverage on test), and
  the calibration slice systematically *over*-covers relative to the strictly-later
  test window - so trusting a negative conformal offset would shrink the band and
  make it overconfident. The wider P05/P95 heads + non-negative CQR land realised
  walk-forward coverage at **0.83 overall**, inside the honest [0.75,0.85] band.
- **Champion/challenger, per (target_type, physics-predicted-lead) cell**
  (`build_champion_map`): ML is promoted to `method='ml'` only where it beats
  physics on held-out median |err| AND its realised P05-P95 coverage stays in
  [0.75,0.85]. Everything else stays physics.

**Walk-forward result** (leakage-free test half, by actual lead, target_type=all):

| lead | physics \|err\| | ML \|err\| | physics bias | ML bias |
|---|--:|--:|--:|--:|
| 0-6h | 1.1h | 7.1h | +0.7 | +7.1 |
| 6-12h | 2.4h | 6.1h | -0.1 | +5.9 |
| 12-24h | 9.5h | **6.7h** | -8.5 | +3.0 |
| 24-48h | 27.7h | **13.2h** | -27.6 | -12.2 |
| 48h+ | 51.2h | **34.2h** | -51.1 | -34.2 |

Physics owns short lead (kinematics win); ML roughly halves long-lead error and
collapses the bias. Overall median bias -10.1h -> -0.9h. The **6 promoted cells**
(by physics-predicted bucket): `chokepoint|12-24h`, `chokepoint|24-48h`,
`port|0-6h`, `port|6-12h`, `port|12-24h`, `port|48h+`. The gate correctly
*withheld* `chokepoint|48h+` (ML wins on |err| but coverage 0.72 < 0.75) and
`port|24-48h` (coverage 0.86 > 0.85) - rigor working, not silently promoting
overconfident cells. Ports promote broadly because anchorage/queue behaviour
(which physics cannot model) inflates physics error to 13-18h across all buckets.

**Serving + scoreboard.** `eta_serving.build_predictions` now loads the artifact
(`ETAModel.load`, None -> physics-only serving, graceful), batch-predicts ML, and
blends per the champion map keyed by the physics-predicted-lead bucket (physics is
always computed, so the routing decision is serve-time deterministic). On the live
snapshot this routed 1245/1676 predictions to `ml`. `score_and_write_ml` re-scores
the frozen champion on its own leakage-free time-split each hourly build, sharing
the run's `run_ts`, so the public accuracy scoreboard surfaces `ml` beside
`naive`/`naive+route`/`physics_v1` like-for-like (physics is deterministic and
split-invariant, so its random-split score stays a fair comparator).

**Artifacts + retrain.** Models + champion map live under
`backend/analytics/models/` (gitignored build artifacts; regenerated by
`python -m analytics.eta_ml`). The hourly build only *reads* them - it never
retrains - so it never mutates the champion mid-cycle. The weekly gated auto-retrain
(Phase G) is the remaining follow-up. Tests: `tests/test_eta_ml.py` (10 cases -
split ordering/disjointness, deterministic fit, monotone quantiles, non-negative
CQR, champion-map gating, artifact round-trip, serving-blend routing + physics
fallback). Full suite 512 passing.
