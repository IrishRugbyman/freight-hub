---
name: verify
description: Prove a freight hub change works by using the app like a visitor - a private copy of this checkout's API and frontend on free ports, reading the real ship data that it cannot change, driven in a headless browser (Playwright MCP) with screenshots, then stopped. Use before calling any freight backend or frontend change done, and when the user says "verify", "check it in the browser", "does it actually work", "show me", "screenshot it" or "reproduce the bug". Never touches freight-api on :8003 or frontend/dist.
---

# Verify a change in the running freight hub

pytest and vitest run on seeded data. This shows the page a visitor gets, on today's ships. A UI
bug is reproduced here **before** the fix, and the same steps are replayed after it.

`verify.sh` works from the live checkout or a worktree and runs the code of the checkout it
sits in, uncommitted changes included.

## 1. Start

```bash
.claude/skills/verify/verify.sh up
```

About 5 s (plus `npm ci` in a new worktree). It prints `RUN=<folder>` and the address to open.
It stops with `STOP:` unless all of these hold:

- the API imports this checkout's code, not the live one;
- the home folder is read-only for the API (a systemd sandbox, not a convention) and
  PostgreSQL refuses writes;
- the page's `/api` reaches this run's API and not :8003.

The API opens the live DuckDB files read-only, as the site does. `freight_analytics.duckdb` is
2.3 GB, so it is not copied. A batch job's output is therefore **not** visible here until that job
has run: to check a change under `backend/analytics/`, write to a file of your own and start with
that file in place of the live one (edit `prepare` in `verify.sh` for the run, do not commit it).

## 2. Use it

Playwright MCP tools, starting at the printed address. `browser_resize` to 1440 x 900 first; also
390 x 844 when the change touches layout.

1. **Go to what changed the way a visitor would**, from the nav bar. Click, filter, page, reload,
   and check the result after the reload: filters live in the URL.
2. **Try one awkward case**: a search that matches nothing, page 2 then reload, a filter combined
   with a tile.
3. **Check numbers against each other.** A tile's count must equal the list it opens (on /fleet,
   *High Risk* and the "N registry vessels" line above the table).
4. **Check the plumbing.** `browser_console_messages` at level `error` must be empty,
   `browser_network_requests` filtered on `/api/` must show no 5xx, and:

   ```bash
   .claude/skills/verify/verify.sh errors <RUN>
   ```
5. **Screenshot** into `<RUN>/shots/` with an absolute path. `Read` each one before showing it.

Good to know:

- /fleet and /tracker snapshots are huge (88 kB for one page of /fleet). Use `browser_find`, or
  `browser_evaluate` for a count, not a full `browser_snapshot`.
- Ship counts move with the live feed. Compare with `curl -s 127.0.0.1:8003/api/health` before
  blaming the change: a drop on both is the feed, not your code.
- In a worktree the map has no `frontend/.env`, so its tiles may show a missing-key watermark.

After a backend edit (Vite reloads the frontend by itself):

```bash
.claude/skills/verify/verify.sh restart-api <RUN>
```

When the change touches `vite.config.ts`, lazy routes or a dependency, check the production build
too. It is served on the same address, from the run folder. Never `npm run build` to verify: that
publishes to the live site.

```bash
.claude/skills/verify/verify.sh build <RUN>
```

## 3. Stop

```bash
.claude/skills/verify/verify.sh down <RUN>
```

Then `browser_close`. Delete the run folder once the user has seen the screenshots.

## Report

Say what was tested live (pages, inputs, the awkward case), what only unit tests cover, and what
was not checked. Attach the screenshots.
