"""Forecast-ledger writer and scorer for the live ETA (ROADMAP Phase 8).

`eta_predictions` is a full-rewrite snapshot, so every issued ETA used to vanish on the next
run. This module keeps them: each issued ETA is logged to the shared `market_data`
`forecast_ledger` (DDL and immutability guard: market-data `sql/forecast_ledger.sql`; access:
`loaders.ledger`) strictly before it can have arrived, and scored from `eta_arrivals` once the
vessel gets there. The ledger is the live out-of-sample record: no backfill, no edits.

Logging (`log_issued_etas`, called at the end of `eta_serving.run_in_conn`)
    * One call per (mmsi, target, approach, lead bucket). The lead bucket is the scoreboard's
      (`eta_backtest.lead_bucket`: 0-6h, 6-12h, 12-24h, 24-48h, 48h+) applied to the issued P50.
      The approach is identified by the previous mined arrival of that (mmsi, target) -
      `series_id = "after:<ts>"`, or `"first"` - so a repeat visit is a new call while a
      re-run, or an hourly pass inside the same bucket, is skipped by the ledger's natural key.
    * The first call in a bucket stands; the champion (physics / ML raw / ML logratio) is
      recorded as `model` and its artifact as `model_version`.
    * `target_observable_after` = issue time + 5 min: an arrival counts only if it is mined
      at or after that instant, so a vessel already inside the ring cannot score an ETA that
      was issued after it got there.

Scoring (`run_scoring_in_conn`, a stage after the arrivals are mined)
    * An arrived call gets `outcome = {"status": "arrived", ...}` and a score of absolute and
      signed error in hours (predicted minus actual, so negative means too early, the
      convention of the scoreboard) and whether the realised lead fell in [low, high].
    * Expiry: an ETA must be met by `issued_at + expires_after_h`, with
      `expires_after_h = p50 + max(p50, 24)`. A call with no arrival by then is scored
      `{"status": "no_arrival"}` and kept, never deleted; a vessel that does reach the target,
      but later, is the same status with `reason = "arrival_after_deadline"`, and one not
      heard again before its predicted arrival has `reason = "signal_lost"`. Expiry waits
      for the AIS store to have data through the deadline, so a collector outage cannot
      expire a call that simply could not be observed.

Both stages swallow every exception: a PG outage must cost the ledger a run, never the batch.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import duckdb
import pandas as pd
from app.ports import call_kind_of

from analytics import eta_destinations
from analytics.eta_backtest import lead_bucket

log = logging.getLogger(__name__)

PROJECT = "freight"

#: Names under which the served champion is recorded. The ledger's `model` column.
ETA_MODELS = ("eta-physics", "eta-ml-raw", "eta-ml-logratio", "eta-naive")

#: Version of the non-ML ETA (physics, and the naive floor it degrades to).
PHYSICS_MODEL_VERSION = "physics_v1"

#: An arrival counts only if it is at least this long after the call was issued.
OBSERVABLE_LEAD = timedelta(minutes=5)

#: Floor of the grace added to the issued P50 before a call expires, in hours.
EXPIRY_MIN_GRACE_H = 24.0

#: `analytics.eta_recent`'s time and range, logged beside the served ones and scored by nothing yet.
RECENT_KEYS = ("recent_p50_h", "recent_low_h", "recent_high_h")

#: Every arrival a call can be scored against: mined targets and reported destinations.
_ALL_ARRIVALS = (
    "SELECT mmsi, target_id, arrival_ts FROM eta_arrivals UNION ALL "
    "SELECT mmsi, target_id, arrival_ts FROM eta_destination_arrivals"
)


def expires_after_h(p50_h: float) -> float:
    """Hours after issue by which the arrival must have happened to score the call."""
    return p50_h + max(p50_h, EXPIRY_MIN_GRACE_H)


def _loader():
    """The market-data ledger loader. One seam, so tests never reach the live database."""
    from loaders import ledger

    return ledger


def _utc(ts) -> datetime:
    """A naive-UTC or aware timestamp as an aware UTC datetime."""
    t = pd.Timestamp(ts)
    t = t.tz_localize("UTC") if t.tzinfo is None else t.tz_convert("UTC")
    return t.to_pydatetime()


def _iso(ts: datetime) -> str:
    return ts.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _series_id(last_arrival) -> str:
    return "first" if last_arrival is None else f"after:{_iso(_utc(last_arrival))}"


def _model_of(row) -> tuple[str, str]:
    """(model, model_version) of a prediction row, deriving them from `method` if unset."""
    model = row.get("ledger_model")
    version = row.get("ledger_version")
    if isinstance(model, str) and model and isinstance(version, str) and version:
        return model, version
    return f"eta-{row['method']}", PHYSICS_MODEL_VERSION


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------


def build_ledger_rows(
    preds: pd.DataFrame,
    last_arrival: dict[tuple[int, str], datetime],
    scorable_targets: set[str] | None = None,
) -> list[dict]:
    """Ledger rows for a frame of issued ETAs (pure; see the module docstring).

    ``last_arrival`` maps (mmsi, target_id) to the latest mined arrival at or before the
    issue time. ``scorable_targets`` limits logging to targets where an arrival has been
    observed, so no call is logged that could only expire.
    """
    rows: list[dict] = []
    for r in preds.to_dict("records"):
        p50 = r["eta_p50_h"]
        if not isinstance(p50, int | float) or not math.isfinite(p50) or p50 <= 0:
            continue
        target = str(r["target_id"])
        if scorable_targets is not None and target not in scorable_targets:
            continue
        issued = _utc(r["as_of"])
        mmsi = int(r["mmsi"])
        model, version = _model_of(r)
        prediction = {
            "p50_h": float(p50),
            "low_h": _finite_or_none(r["eta_low_h"]),
            "high_h": _finite_or_none(r["eta_high_h"]),
            "naive_h": _finite_or_none(r["eta_naive_h"]),
            "eta_arrival_ts": _iso(issued + timedelta(hours=float(p50))),
            "expires_after_h": expires_after_h(float(p50)),
            "method": str(r["method"]),
            "target_type": str(r["target_type"]),
            "call_kind": call_kind_of(r["target_type"]),
            "route_dist_nm": _finite_or_none(r["route_dist_nm"]),
            "gc_dist_nm": _finite_or_none(r["gc_dist_nm"]),
            # What the model chain said, whether or not `eta_gate` served it.
            "model_p50_h": _finite_or_none(r.get("model_p50_h")),
            "model_method": r.get("model_method")
            if isinstance(r.get("model_method"), str)
            else None,
            # What the site showed instead of p50_h, where `eta_recent` had an estimate.
            **{k: _finite_or_none(r.get(k)) for k in RECENT_KEYS if k in r},
            # The chance, stated at issue, of being seen at the target before the deadline.
            "p_arrive": _finite_or_none(r.get("p_arrive")),
            "p_arrive_version": r.get("p_arrive_version")
            if isinstance(r.get("p_arrive_version"), str)
            else None,
        }
        rows.append(
            {
                "issued_at": issued,
                "project": PROJECT,
                "model": model,
                "model_version": version,
                "target": target,
                "subject": str(mmsi),
                "horizon": lead_bucket(float(p50)),
                "series_id": _series_id(last_arrival.get((mmsi, target))),
                "prediction": prediction,
                "target_observable_after": issued + OBSERVABLE_LEAD,
            }
        )
    return rows


def _finite_or_none(x) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def scorable_target_ids(conn: duckdb.DuckDBPyConnection) -> set[str]:
    """Targets where an arrival has been, or could be, observed."""
    # A target outside the collector's boxes is seeded but can never yield an arrival:
    # 35 of 96 on 2026-11-09, which was 2,466 of the first 6,522 expiries.
    mined = {
        r[0]
        for r in conn.execute(
            "SELECT DISTINCT target_id FROM eta_arrivals "
            "WHERE target_id IN (SELECT target_id FROM eta_targets)"
        ).fetchall()
    }
    # A reported destination has no mined history yet, so it qualifies by AIS hearing
    # ships stopped there.
    return mined | eta_destinations.observed_target_ids(conn)


def log_issued_etas(
    conn: duckdb.DuckDBPyConnection,
    preds: pd.DataFrame,
    log_forecasts: Callable[[list[dict]], int] | None = None,
) -> int:
    """Log the just-issued ETAs to the forecast ledger. Returns rows newly logged.

    Never raises: any failure (PG down, malformed row, guard rejection) is logged as a
    warning and the batch job carries on. ``log_forecasts`` is injectable for tests; by
    default `loaders.ledger.log_forecasts`.
    """
    try:
        if preds is None or preds.empty:
            return 0
        if log_forecasts is None:
            log_forecasts = _loader().log_forecasts
        as_of = _utc(preds["as_of"].max())
        eta_destinations.ensure_schema(conn)
        last = {
            (int(m), str(t)): ts
            for m, t, ts in conn.execute(
                f"SELECT mmsi, target_id, max(arrival_ts) FROM ({_ALL_ARRIVALS}) "
                "WHERE arrival_ts <= ? GROUP BY mmsi, target_id",
                [as_of.replace(tzinfo=None)],
            ).fetchall()
        }
        rows = build_ledger_rows(preds, last, scorable_target_ids(conn))
        n = log_forecasts(rows)
        log.info("forecast ledger: %d ETAs offered, %d newly logged", len(rows), n)
        return n
    except Exception as exc:  # noqa: BLE001 - the ledger must never break the batch job
        log.warning("forecast ledger: logging skipped: %s", exc, exc_info=True)
        return 0


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------


def score_pending(
    pending: pd.DataFrame,
    arrivals: pd.DataFrame,
    now: datetime,
    data_through: datetime | None,
    last_heard: dict[int, datetime] | None = None,
) -> list[dict]:
    """Outcome updates for the pending calls that can be settled now (pure).

    ``pending``: ledger rows (issued_at, subject, target, prediction, target_observable_after,
    ledger_id). ``arrivals``: mmsi, target_id, arrival_ts (naive UTC, as mined).
    ``data_through``: the latest AIS snapshot time, bounding what "no arrival" can mean.
    ``last_heard``: the newest AIS position time per mmsi. A call whose vessel went silent
    before its predicted arrival expires as `signal_lost`, since nobody was listening when it
    should have arrived; `none_mined` then means it was heard and did not arrive.
    Calls that can be neither scored nor expired yet are left out and stay pending.
    """
    if pending.empty:
        return []
    arr = arrivals.copy()
    if not arr.empty:
        arr["arrival_ts"] = pd.to_datetime(arr["arrival_ts"], utc=True)
        arr = arr.sort_values("arrival_ts")
    by_key = {k: g["arrival_ts"].tolist() for k, g in arr.groupby(["mmsi", "target_id"])}

    updates: list[dict] = []
    for r in pending.to_dict("records"):
        pred = r["prediction"]
        issued = _utc(r["issued_at"])
        observable = _utc(r["target_observable_after"])
        deadline = issued + timedelta(hours=float(pred["expires_after_h"]))
        arrivals_here = by_key.get((int(r["subject"]), str(r["target"])), [])
        hit = next((a for a in arrivals_here if a >= observable), None)
        if hit is not None:
            hit = hit.to_pydatetime()

        if hit is not None and hit <= deadline:
            actual_h = (hit - issued).total_seconds() / 3600.0
            p50 = float(pred["p50_h"])
            low, high = pred.get("low_h"), pred.get("high_h")
            covered = None if low is None or high is None else bool(low <= actual_h <= high)
            updates.append(
                {
                    "ledger_id": int(r["ledger_id"]),
                    "outcome": {
                        "status": "arrived",
                        "arrival_ts": _iso(hit),
                        "actual_h": round(actual_h, 4),
                    },
                    "score": {
                        "abs_err_h": round(abs(p50 - actual_h), 4),
                        "signed_err_h": round(p50 - actual_h, 4),
                        "covered": covered,
                        "p50_h": p50,
                        "actual_lead_bucket": lead_bucket(actual_h),
                    },
                }
            )
        elif data_through is not None and now >= deadline and data_through >= deadline:
            outcome = {"status": "no_arrival", "deadline": _iso(deadline)}
            if hit is not None:
                outcome["reason"] = "arrival_after_deadline"
                outcome["arrival_ts"] = _iso(hit)
            else:
                heard = (last_heard or {}).get(int(r["subject"]))
                due = issued + timedelta(hours=float(pred["p50_h"]))
                lost = last_heard is not None and (heard is None or _utc(heard) < due)
                outcome["reason"] = "signal_lost" if lost else "none_mined"
            updates.append({"ledger_id": int(r["ledger_id"]), "outcome": outcome, "score": None})
    return updates


def _mine_reported_destinations(conn, ais_query, pend: pd.DataFrame, now: datetime) -> None:
    """Mine arrivals for the pending reported-destination calls. A failure costs only them."""
    try:
        eta_destinations.ensure_schema(conn)
        mask = [
            call_kind_of(p.get("target_type")) == "reported_destination" for p in pend["prediction"]
        ]
        open_calls = pend.loc[mask, ["subject", "target", "issued_at"]]
        if open_calls.empty:
            return
        calls = pd.DataFrame(
            {
                "mmsi": open_calls["subject"].astype(int),
                "target_id": open_calls["target"].astype(str),
                "issued_at": pd.to_datetime(open_calls["issued_at"], utc=True).dt.tz_localize(None),
            }
        )
        eta_destinations.mine_open_calls(
            conn, ais_query, calls, now.astimezone(UTC).replace(tzinfo=None)
        )
    except Exception as exc:  # noqa: BLE001 - the ledger must never break the batch job
        log.warning("forecast ledger: destination mining skipped: %s", exc, exc_info=True)


def _last_heard(ais_query, pend: pd.DataFrame) -> dict[int, datetime]:
    """Newest received position time per pending vessel, since the oldest pending call."""
    since = _utc(pend["issued_at"].min()).replace(tzinfo=None)
    df = ais_query(
        "SELECT mmsi, max(pos_ts) AS heard_ts FROM ais_snapshots "
        "WHERE snapshot_ts >= ? AND mmsi IN (SELECT UNNEST(?::BIGINT[])) GROUP BY mmsi",
        [since, sorted({int(s) for s in pend["subject"]})],
    )
    return {int(r.mmsi): r.heard_ts for r in df.itertuples() if pd.notna(r.heard_ts)}


def run_scoring_in_conn(
    conn: duckdb.DuckDBPyConnection,
    ais_query,
    now: datetime | None = None,
    ledger=None,
) -> dict[str, int]:
    """Score the pending ETA calls against the freshly mined `eta_arrivals`.

    Never raises (see `log_issued_etas`). ``ledger`` is injectable for tests; by default the
    `loaders.ledger` module. Returns {"pending", "scored", "expired"}.
    """
    out = {"pending": 0, "scored": 0, "expired": 0}
    try:
        if ledger is None:
            ledger = _loader()
        now = _utc(now) if now is not None else datetime.now(UTC)
        pend = ledger.pending(PROJECT, list(ETA_MODELS))
        out["pending"] = len(pend)
        if pend.empty:
            return out
        _mine_reported_destinations(conn, ais_query, pend, now)
        arrivals = conn.execute(
            f"SELECT mmsi, target_id, arrival_ts FROM ({_ALL_ARRIVALS}) WHERE mmsi IN "
            "(SELECT UNNEST(?::BIGINT[]))",
            [sorted({int(s) for s in pend["subject"]})],
        ).df()
        hi = ais_query("SELECT max(snapshot_ts) AS hi FROM ais_snapshots")
        data_through = (
            None if hi is None or hi.empty or pd.isna(hi["hi"].iloc[0]) else _utc(hi["hi"].iloc[0])
        )
        updates = score_pending(pend, arrivals, now, data_through, _last_heard(ais_query, pend))
        ledger.record_outcomes(updates)
        out["scored"] = sum(1 for u in updates if u["outcome"]["status"] == "arrived")
        out["expired"] = len(updates) - out["scored"]
        log.info(
            "forecast ledger: %d pending, %d scored, %d expired no_arrival",
            out["pending"],
            out["scored"],
            out["expired"],
        )
    except Exception as exc:  # noqa: BLE001 - the ledger must never break the batch job
        log.warning("forecast ledger: scoring skipped: %s", exc, exc_info=True)
    return out
