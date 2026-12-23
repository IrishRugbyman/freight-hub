# Amendments to PREREG-port-list-visits.md

The plan and its files are locked and stay as they are.

## 2026-12-23, 00:55 UTC - Two nights without ships, before anything was scored

The replay of the week of 11-26 stopped on 2026-11-30: the AIS feed had been silent since 02:34, so no ship was under way at 04:00.
12-01 is the same. The nightly job makes no list on such a night. The two nights are left out, which leaves 15.

The week is replayed with the locked `week_lists`, told to go on when a night has no ship. The other two weeks were
complete and are kept. `judge` had not run: it stopped on the missing file before reading any next stop.
