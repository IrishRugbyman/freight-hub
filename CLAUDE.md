# CLAUDE.md

Guidance for Claude Code when working in the freight hub.

**Active build plan: [`docs/ROADMAP.md`](docs/ROADMAP.md)** - phased enhancement roadmap
(collector capture upgrade, map UX, analytics, intelligence). Read it at the start of a
session and pick up the first incomplete phase.

**Active initiative: [`docs/eta/ROADMAP.md`](docs/eta/ROADMAP.md)** - ETA phases
E1-E7 (clean arrival labels, separate call kinds, baselines, destination + ETA). Pick up
the first incomplete phase.

## What this is

Standalone freight/maritime web app, live at **https://freight.lbzgiu.xyz**. First and
centre of the site is a **live vessel tracker** (interactive Leaflet map of tankers +
bulk carriers from AIS), with Analytics, Fleet, Events, Pipelines, Cycle, Routes and
Dispersion pages beside it. Routes and Dispersion are fed by the research projects in
`research/` (see below): Routes is recomputed every 6 h by a batch job, Dispersion is a dated research archive. Separate from
quant-portfolio because it is a *live* app, not the static precompute showcase.

## Freight Cycle board (`/cycle`)

A monitoring board on one claim: shipping is not one cycle, and the orderbook is what separates
the three subsectors. See [`docs/cycle/ROADMAP.md`](docs/cycle/ROADMAP.md) for what remains and
[`docs/reference/kimi-shipping-cycles-2026-07.md`](docs/reference/kimi-shipping-cycles-2026-07.md)
for the archived essay the framing came from (reference only, never a data source).

- **Registry:** `backend/app/cycle_signals.yaml` is the single source of truth - what is watched,
  the threshold, the expected lag, the falsifier, the source. Edited by commit, never from the app.
- **Resolver:** `backend/app/cycle.py` validates it at load (a signal with no falsifier is a
  startup error) and resolves `live` signals through the market-data loaders and `transit_events`.
- **Provenance tiering is the whole point.** `live` = computed from an ingested series;
  `registered` = a hand-recorded disclosed observation with an as-of date that goes visibly stale;
  `missing` = a published gap carrying the reason. Never interpolate, never carry forward silently,
  and keep `verified: false` on any registered number nobody has checked against the primary.
- **Baltic indices** (BDI/BCI/BPI/BDTI/BCTI) come from `market_data.baltic_indices`, ingested by
  market-data's `ingest.py baltic-indices` (akshare). Prefer these over the BWET ETF proxy.
- **Strait traffic is IMF PortWatch** (`app/portwatch.py`, weekly, from 2019), not our AIS, which hears few or none of
  the ships in most straits (`common.TRANSITS_WITHHELD`). Credit it wherever it shows and never add the two.

## Research subprojects (`research/`)

Freight-domain backtests co-located here for eventual wiring into the Routes/Dispersion tabs.
Each is a standalone Python project with its own venv (symlinked from `~/data/`).

- **`research/transport-arb/`** - Forward-adjusted crude/products transport arbitrage matrix (8 routes).
  Frozen by `backend/analytics/snapshot_routes.py` every 6 h. Target tab: `/routes`.
- **`research/freight-dispersion/`** - Capesize 5TC FFA vs fleet geographic dispersion backtest.
  Frozen by `backend/analytics/snapshot_dispersion.py` (by hand). Target tab: `/dispersion`.
- **`research/supply-nowcast/`** - Probabilistic seaborne supply nowcast from the AIS collector's own
  store: a two-stage cascade `P(destination zone) x P(arrival day | zone)` weighted by carrying
  capacity, plus a floating-storage curve (storage vs in-movement, at 5 and 10 days) and a Suez-queue
  count. **Phase 1 shipped 2026-08-09**: the floating-storage curve, the Suez queue and the coverage
  report run over the full history; the forecast cascade (Phases 2-5) is still scaffold. Build order
  is inverted relative to the source system - floating storage first, because it needs no labels, no
  models and no long history. Belongs to the quant clean-room family (`docs/SOURCE.md` committed,
  `docs/_source.md` gitignored). No target tab yet; the storage ratio or queue count are the
  candidates, but **not before the live-reading problem is fixed** - the panel ends at each vessel's
  last observed day, so the latest day's denominator is the fleet still being seen, not the fleet
  afloat. Two rules any consumer must respect: `undetermined` is a published third state that stays
  out of every denominator, and vessel class is re-derived from `length_m`, never read from the
  stored `segment` column (pre-calibration for tankers across the whole history).

`uv.lock` paths point one level deeper than `research/` projects elsewhere: `../../../quant-lib`, `../../../market-data`.

## Stack

- **Frontend** (`frontend/`): React 19 + Vite + TypeScript, TanStack Router (file-based
  `src/routes`) + TanStack Query (60s polling), Tailwind v4, react-leaflet +
  leaflet.markercluster, over a MapLibre GL **vector** basemap (`lib/basemap.ts`). `npm` toolchain (mirrors quant-portfolio).
- **Backend** (`backend/`): FastAPI `freight-api` on `:8003`, a thin read layer over the
  AIS collector's `live_positions` table. pytest suite (mirrors squiidwiki).

Each half has its own CLAUDE.md with the detail that belongs to it - read the one for the
side you are working on: [`backend/CLAUDE.md`](backend/CLAUDE.md) (read-only DB rules, batch
jobs, ETA stack, test fixtures) and [`frontend/CLAUDE.md`](frontend/CLAUDE.md) (routing,
query cadence tiers, theme tokens, the deck.gl bundling constraint).

## Data flow

```
market-data/ais/collector.py  →  ais_positions.duckdb (live_positions, upsert ~90s)
                                        │ read-only (lock-retry)
backend/app  →  GET /api/vessels|chokepoints|meta|health  →  frontend polls every 60s
```

The collector (in market-data, NOT here) is the only consumer of the ship feed (Open Waters since 2026-12-24). The feed's terms require its credits wherever ships are shown: `frontend/src/lib/aisSource.ts`. The live
read path never writes. Vessels older than `FREIGHT_STALE_HOURS` (3) are excluded everywhere.

### Vessel enrichment crawlers (scheduled writers)

Two daily crawlers enrich vessels from external sources into their own DuckDB files,
read-only-served by the API. Both are deliberately slow/polite (rate-limited externals):

```
registry/crawl.py     → Equasis      → vessel_registry.duckdb + PG vessels  (04:30 daily)
                        ownership, class society, P&I, PSC/MOU, risk, OFAC. Per-account
                        quota: NEVER raise the cap/rate (locks the account 7 days).
                        Served by GET /api/vessels/{imo}/equasis. See memory equasis-integration.

registry/crawl_mst.py → MyShipTracking → mst.duckdb   (timer OFF since 2026-12-12: 403s, frozen at 2026-09-26)
                        MOVEMENT data Equasis/AIS lack: voyage history (immutable trips:
                        origin/dest/dates/distance/draught), port calls, live dest/ETA/draught.
                        Page is server-rendered → httpx + BeautifulSoup (app/myshiptracking.py),
                        no headless browser. Immutable trips persisted once, never re-scraped;
                        only live state is overwritten. Served by GET /api/vessels/{mmsi}/myshiptracking.
                        Anonymous scraping (no account), but IP-rate-limited: keep the cap modest.
```

## Run / build / test

```bash
# backend
cd backend && uv sync --extra dev
.venv/bin/python -m pytest -q                      # seeded-DuckDB endpoint tests
.venv/bin/uvicorn app.main:app --port 8003         # local serve (proxied at /api in dev)

# frontend
cd frontend && npm install
npm run dev        # http://localhost:5173, proxies /api -> :8003
npm test           # vitest (segment color/order logic)
npm run build      # tsc -b && vite build -> dist/ (nginx root)
```

**To check a change in the running app, use the `verify` skill** (`.claude/skills/verify/`): a private
copy of this checkout on free ports, on the real data, read-only. `npm run build` publishes to the
live site, so it is not a way to check anything.

## Deploy

- `backend/freight-api.service` → systemd (`:8003`). `sudo systemctl restart freight-api` after backend changes.
- `nginx-freight.conf` → symlinked into sites-enabled; TLS via certbot (already issued). After a frontend change just `npm run build` (dist is the nginx root, no reload).
- Cloudflare A record `freight.lbzgiu.xyz` → 46.62.129.153 (orange-cloud; certbot HTTP-01 passed through the proxy fine).

## Conventions

- Frontend map markers are rendered imperatively in `components/tracker/VesselLayer.tsx`
  (cheap for ~1500 points); everything else is normal React.
- Segment→color and ordering live in `lib/segments.ts` (pure, unit-tested) — reuse it,
  don't hardcode colors in components.
- The 4 map layers (clustering, heading arrows, counts, chokepoints) are independently
  toggleable; state lives in the page (`routes/index.tsx`).
