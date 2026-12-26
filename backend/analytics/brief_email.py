"""Email the daily brief and threshold alerts through Resend.

    python -m analytics.brief_email                   # dry run (default): write HTML + text
    python -m analytics.brief_email --out /tmp/brief  # ... to /tmp/brief.html and /tmp/brief.txt
    python -m analytics.brief_email --send            # really send (digest, then new alerts)
    python -m analytics.brief_email --send --alerts-only

It reads ``freight_analytics.duckdb`` **read-only** (the brief is written by the hourly build,
``analytics.brief``) and never sends in dry-run mode. Its own sent-state lives in a small JSON
file (``BRIEF_EMAIL_STATE``, default ``data/brief_email_state.json``) that only this job writes,
and only after a successful send.

Alerts (thresholds in ``brief_alerts.yaml``): a chokepoint's transits dropped, an anchorage queue
built up, or the brief itself gone stale. Items the brief held back as ``coverage`` never alert.
Each alert is mailed once per episode: it stays "sent" while the condition holds, is mailed
again only after ``renotify_hours``, and re-arms when it has cleared in a well-covered run (a run
whose coverage is thin proves nothing, so it leaves the state as it was).

Sending follows ``~/ops/alert-email.sh``: from ``alerts@lbzgiu.xyz``, to
``irishrugbyman@gmail.com``, ``RESEND_API_KEY`` from ``~/ops/.env``, and the caller's environment
(``RESEND_API_KEY``, ``ALERT_FROM``, ``ALERT_TO``) wins over the file. Transient failures
(no response, 429, 5xx) are retried with backoff; other 4xx are not.
"""

from __future__ import annotations

import argparse
import html
import json
import logging
import math
import os
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import duckdb
import httpx
import yaml

from .brief import ITEMS_SQL, LATEST_RUN_SQL

log = logging.getLogger(__name__)

_BACKEND = Path(__file__).resolve().parents[1]
DEFAULT_DB = _BACKEND / "data" / "freight_analytics.duckdb"
DEFAULT_STATE = _BACKEND / "data" / "brief_email_state.json"
DEFAULT_OUT = _BACKEND / "data" / "brief-email-dry-run"
ALERTS_CONFIG = Path(__file__).with_name("brief_alerts.yaml")
ENV_FILE = Path("~/ops/.env").expanduser()
SITE_URL = "https://freight.lbzgiu.xyz"
DEFAULT_FROM = "alerts@lbzgiu.xyz"
DEFAULT_TO = "irishrugbyman@gmail.com"
RESEND_URL = "https://api.resend.com/emails"
_RETRY_BACKOFF = (5, 15, 30)  # seconds before attempts 2..4, as alert-email.sh


# --- configuration -------------------------------------------------------------------------


@dataclass(frozen=True)
class AlertConfig:
    """Thresholds read from ``brief_alerts.yaml``."""

    drop_min_baseline: float
    drop_max_ratio: float
    drop_min_z: float
    queue_min_vessels: float
    queue_min_ratio: float
    queue_min_z: float
    stale_after_h: float
    renotify_h: float
    max_moves: int
    max_held_back: int


def load_config(path: Path = ALERTS_CONFIG) -> AlertConfig:
    """Parse and validate the committed thresholds; a missing key is an error, not a default."""
    raw = yaml.safe_load(path.read_text())
    try:
        d, q, dg = raw["transit_drop"], raw["queue_buildup"], raw["digest"]
        cfg = AlertConfig(
            float(d["min_baseline"]),
            float(d["max_ratio"]),
            float(d["min_abs_z"]),
            float(q["min_vessels"]),
            float(q["min_ratio"]),
            float(q["min_abs_z"]),
            float(raw["stale_after_hours"]),
            float(raw["renotify_hours"]),
            int(dg["max_moves"]),
            int(dg["max_held_back"]),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"{path}: bad or missing threshold: {exc!r}") from exc
    if not 0 < cfg.drop_max_ratio < 1 or cfg.queue_min_ratio <= 1:
        raise ValueError(f"{path}: drop max_ratio must be in (0,1) and queue min_ratio > 1")
    return cfg


# --- reading the brief ---------------------------------------------------------------------


def _clean(v):
    """None for NULL / NaN, so a missing number never prints as 'nan'."""
    if v is None:
        return None
    if isinstance(v, float) and math.isnan(v):
        return None
    return v


@dataclass(frozen=True)
class StoredBrief:
    """The newest brief as stored: run header and ranked items (plain dicts)."""

    run: dict
    items: list[dict]

    @property
    def as_of(self) -> datetime:
        """Instant the brief is as of (the snapshot watermark, naive UTC)."""
        return self.run["as_of"]

    @property
    def coverage_ok(self) -> bool:
        """Whether the AIS feed was well heard in the brief's window."""
        return bool(self.run["cov_ok"])


def load_brief(db_path: Path, retries: int = 30) -> StoredBrief | None:
    """Newest stored brief, opened read-only; None when there is none (or the table is absent)."""
    if not Path(db_path).exists():
        return None
    for attempt in range(retries):
        try:
            conn = duckdb.connect(str(db_path), read_only=True)
        except duckdb.IOException:
            if attempt == retries - 1:
                raise
            time.sleep(0.3)  # the build holds the file for the instant of its atomic swap
            continue
        try:
            run = conn.execute(LATEST_RUN_SQL).df()
            if run.empty:
                return None
            r = {k: _clean(v) for k, v in run.iloc[0].to_dict().items()}
            r["as_of"] = run.iloc[0]["as_of"].to_pydatetime()
            rows = conn.execute(ITEMS_SQL, [r["as_of"]]).df()
            items = [{k: _clean(v) for k, v in x.items()} for x in rows.to_dict("records")]
            for i in items:
                try:
                    i["details"] = json.loads(i["details"]) if i.get("details") else {}
                except ValueError:
                    i["details"] = {}
            return StoredBrief(r, items)
        except duckdb.CatalogException:
            return None  # an analytics DB from before the brief stage
        finally:
            conn.close()
    return None


# --- formatting (mirrors frontend/src/lib/brief.ts) ----------------------------------------

_NAMES = {
    "singapore_malacca": "Singapore / Malacca",
    "suez": "Suez Canal",
    "hormuz": "Strait of Hormuz",
    "panama": "Panama Canal",
    "gibraltar": "Strait of Gibraltar",
    "bosphorus_dardanelles": "Turkish Straits",
    "dover_channel": "Dover Strait",
    "cape_good_hope": "Cape of Good Hope",
    "bab_el_mandeb": "Bab el-Mandeb",
    "ara": "ARA",
}
_NOUN = {"transits": "transits", "queue": "anchorage queue", "laden_share": "laden share"}


def _place(key: str) -> str:
    return _NAMES.get(key) or key.replace("_", " ").title()


def item_title(i: dict) -> str:
    """Headline for an item: 'Suez Canal transits', 'Rotterdam anchorage queue', 'Reroutes'."""
    noun = _NOUN.get(i["kind"])
    return f"{_place(i['key'])} {noun}" if noun else str(i["label"])


def fmt_value(kind: str, v) -> str:
    """Unit-aware value; a withheld value is '-' and never a number."""
    if v is None:
        return "-"
    if kind == "laden_share":
        return f"{v * 100:.1f}%"
    if kind == "queue":
        return f"{v:.1f}"
    return f"{round(v):,}"


def fmt_delta(kind: str, d) -> str:
    """Signed raw delta ('-16', '+4.2', '+11.4 pp')."""
    if d is None:
        return "-"
    sign = "+" if d > 0 else "-" if d < 0 else ""
    a = abs(d)
    if kind == "laden_share":
        return f"{sign}{a * 100:.1f} pp"
    if kind == "queue":
        return f"{sign}{a:.1f}"
    return f"{sign}{round(a):,}"


def fmt_z(z) -> str:
    """Robust z, signed, one decimal."""
    if z is None:
        return "-"
    return f"{'+' if z > 0 else '-' if z < 0 else ''}{abs(z):.1f}"


def fmt_utc(ts: datetime) -> str:
    """'2 Nov 2026 06:20 UTC'."""
    return f"{ts.day} {ts.strftime('%b %Y %H:%M')} UTC"


def age_text(as_of: datetime, now: datetime) -> str:
    """How old the brief is, as 'N min', 'N h' or 'N days'."""
    mins = max(0, round((now - as_of).total_seconds() / 60))
    if mins < 90:
        return f"{mins} min"
    if mins < 48 * 60:
        return f"{round(mins / 60)} h"
    return f"{round(mins / 1440)} days"


# --- alerts --------------------------------------------------------------------------------


@dataclass(frozen=True)
class Alert:
    """One alert condition that currently holds."""

    key: str  # stable identity for dedupe, e.g. 'transit_drop:suez'
    title: str
    detail: str


def evaluate_alerts(b: StoredBrief | None, cfg: AlertConfig, now: datetime) -> list[Alert]:
    """Alert conditions that hold in this brief. Coverage-held items never qualify."""
    if b is None:
        return [
            Alert("brief_stale", "No brief has been computed", "brief_runs is empty or absent.")
        ]
    out: list[Alert] = []
    age_h = (now - b.as_of).total_seconds() / 3600
    if age_h > cfg.stale_after_h:
        out.append(
            Alert(
                "brief_stale",
                f"Brief is stale: {age_text(b.as_of, now)} old",
                f"The newest brief is as of {fmt_utc(b.as_of)}. The hourly analytics pass or the "
                f"AIS collector has stopped advancing.",
            )
        )
    if age_h > cfg.stale_after_h:
        return out  # an old brief's items are not current conditions
    for i in b.items:
        if i["status"] != "signal" or i["z"] is None or i["baseline_median"] in (None, 0):
            continue
        ratio = i["value"] / i["baseline_median"]
        base = f"usual {fmt_value_n(i)}, z {fmt_z(i['z'])}"
        if (
            i["kind"] == "transits"
            and i["direction"] == "down"
            and i["baseline_median"] >= cfg.drop_min_baseline
            and ratio <= cfg.drop_max_ratio
            and abs(i["z"]) >= cfg.drop_min_z
        ):
            out.append(
                Alert(
                    f"transit_drop:{i['key']}",
                    f"{item_title(i)} down to {fmt_value_n(i, 'value')} in 24 h ({ratio - 1:+.0%})",
                    f"{base}. The AIS feed was well heard, so this is a change in traffic.",
                )
            )
        elif (
            i["kind"] == "queue"
            and i["direction"] == "up"
            and i["value"] >= cfg.queue_min_vessels
            and ratio >= cfg.queue_min_ratio
            and abs(i["z"]) >= cfg.queue_min_z
        ):
            out.append(
                Alert(
                    f"queue_buildup:{i['key']}",
                    f"{item_title(i)} built up to {fmt_value_n(i, 'value')} vessels ({ratio - 1:+.0%})",
                    f"{base}. Mean vessels at anchor over the last 24 h.",
                )
            )
    return out


def fmt_value_n(i: dict, field: str = "baseline_median") -> str:
    """Format ``i[field]`` in the item's own unit."""
    return fmt_value(i["kind"], i[field])


def can_clear(b: StoredBrief | None, cfg: AlertConfig, now: datetime) -> bool:
    """True when this run may declare a missing alert cleared: fresh brief, well covered."""
    if b is None:
        return False
    fresh = (now - b.as_of).total_seconds() / 3600 <= cfg.stale_after_h
    return fresh and b.coverage_ok


def select_new(active: list[Alert], state: dict, now: datetime, renotify_h: float) -> list[Alert]:
    """Alerts to mail now: newly active, or mailed more than ``renotify_h`` ago."""
    sent = state.get("alerts", {})
    out = []
    for a in active:
        prev = sent.get(a.key)
        if prev is None:
            out.append(a)
            continue
        last = datetime.fromisoformat(prev["last_sent"])
        if now - last >= timedelta(hours=renotify_h):
            out.append(a)
    return out


def advance_state(
    state: dict, active: list[Alert], sent: list[Alert], now: datetime, coverage_ok: bool
) -> dict:
    """State after a successful send: stamp what was sent; drop cleared alerts if well covered.

    A run with thin coverage cannot show that a condition cleared (its items were held back),
    so it keeps every entry; a well-covered run that no longer shows an alert re-arms it.
    """
    alerts = dict(state.get("alerts", {}))
    for a in sent:
        first = alerts.get(a.key, {}).get("first_sent", now.isoformat())
        alerts[a.key] = {"first_sent": first, "last_sent": now.isoformat()}
    if coverage_ok:
        live = {a.key for a in active}
        alerts = {k: v for k, v in alerts.items() if k in live}
    return {"version": 1, "alerts": alerts}


def load_state(path: Path) -> dict:
    """The sent-state, or an empty one when absent or unreadable (worst case: one re-send)."""
    try:
        s = json.loads(Path(path).read_text())
        return s if isinstance(s, dict) and isinstance(s.get("alerts", {}), dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(path: Path, state: dict) -> None:
    """Atomic write (tempfile + os.replace); this job is the file's only writer."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(state, f, indent=2, sort_keys=True)
            f.write("\n")
        os.replace(tmp, path)
    except Exception:
        Path(tmp).unlink(missing_ok=True)
        raise


# --- composing -----------------------------------------------------------------------------

_CSS = {
    "body": "margin:0;padding:0;background:#f4f5f7;",
    "wrap": "max-width:640px;margin:0 auto;padding:16px;font-family:-apple-system,Segoe UI,"
    "Helvetica,Arial,sans-serif;font-size:14px;line-height:1.45;color:#1b2430;",
    "card": "background:#ffffff;border:1px solid #dfe3e8;border-radius:6px;padding:12px 14px;"
    "margin:0 0 12px 0;",
    "h1": "font-size:18px;margin:0 0 4px 0;",
    "h2": "font-size:14px;margin:0 0 8px 0;text-transform:uppercase;letter-spacing:.04em;"
    "color:#5b6675;",
    "muted": "color:#5b6675;font-size:12px;",
    "warn": "background:#fff6e0;border:1px solid #f0d58a;color:#6b4e00;border-radius:6px;"
    "padding:10px 14px;margin:0 0 12px 0;",
    "alert": "background:#fdecea;border:1px solid #f1b5ae;color:#7a1c12;border-radius:6px;"
    "padding:10px 14px;margin:0 0 12px 0;",
    "td": "padding:4px 8px 4px 0;border-bottom:1px solid #eef0f3;vertical-align:top;",
}


def _e(s) -> str:
    return html.escape(str(s))


def compose_digest(
    b: StoredBrief | None,
    alerts: list[Alert],
    cfg: AlertConfig,
    now: datetime,
) -> tuple[str, str, str]:
    """(subject, text, html) of the daily digest. Honest when empty, stale or thinly covered."""
    link = f"{SITE_URL}/brief"
    if b is None:
        subject = "Freight brief: no brief available"
        text = f"No brief has been computed yet.\n\n{link}\n"
        body = f'<div style="{_CSS["warn"]}">No brief has been computed yet.</div>'
        return subject, text, _wrap(subject, body, link)

    signals = [i for i in b.items if i["status"] == "signal"]
    normal = [i for i in b.items if i["status"] == "normal"]
    unjudged = [i for i in b.items if i["status"] == "no_baseline"]
    held = [i for i in b.items if i["status"] == "coverage"]
    stale = (now - b.as_of).total_seconds() / 3600 > cfg.stale_after_h
    day = f"{b.as_of.day} {b.as_of.strftime('%b')}"

    if stale:
        subject = f"Freight brief {day}: STALE ({age_text(b.as_of, now)} old)"
    elif not b.coverage_ok:
        subject = f"Freight brief {day}: AIS coverage thin, nothing judged"
    elif signals:
        subject = f"Freight brief {day}: {len(signals)} move{'s' if len(signals) != 1 else ''}"
    elif not normal:
        subject = f"Freight brief {day}: nothing can be judged yet"
    else:
        subject = f"Freight brief {day}: no moves"
    if alerts:
        subject += f" ({len(alerts)} alert{'s' if len(alerts) != 1 else ''})"

    t: list[str] = [subject, "", f"As of {fmt_utc(b.as_of)} ({age_text(b.as_of, now)} ago)"]
    h: list[str] = []
    h.append(
        f'<h1 style="{_CSS["h1"]}">{_e(subject)}</h1>'
        f'<p style="{_CSS["muted"]}">As of {_e(fmt_utc(b.as_of))}, window the 24 h before, '
        f"compared with the same window on each of the previous 28 days.</p>"
    )
    if stale:
        msg = (
            f"This brief is {age_text(b.as_of, now)} old. The hourly analytics pass or the AIS "
            f"collector has stopped advancing; do not read it as current."
        )
        t += ["", "STALE: " + msg]
        h.append(f'<div style="{_CSS["warn"]}"><b>Stale.</b> {_e(msg)}</div>')
    if not b.coverage_ok:
        msg = f"{b.run.get('cov_reason') or 'AIS coverage is thin'}. No item is reported as a move."
        t += ["", "COVERAGE: " + msg]
        h.append(f'<div style="{_CSS["warn"]}"><b>Coverage thin.</b> {_e(msg)}</div>')

    if alerts:
        t += ["", "ALERTS"]
        rows = []
        for a in alerts:
            t.append(f"  - {a.title}\n    {a.detail}")
            rows.append(f"<li><b>{_e(a.title)}</b><br><span>{_e(a.detail)}</span></li>")
        h.append(
            f'<div style="{_CSS["alert"]}"><b>Alerts</b>'
            f'<ul style="margin:6px 0 0 18px;padding:0;">{"".join(rows)}</ul></div>'
        )

    t += ["", "WHAT MOVED"]
    if signals:
        rows = []
        for i in signals[: cfg.max_moves]:
            line = (
                f"{item_title(i)}: {fmt_value_n(i, 'value')} vs usual {fmt_value_n(i)} "
                f"({fmt_delta(i['kind'], i['delta'])}, z {fmt_z(i['z'])})"
            )
            t.append("  - " + line)
            colour = "#a4261a" if i["direction"] == "down" else "#1a5fa4"
            rows.append(
                f'<tr><td style="{_CSS["td"]}"><b>{_e(item_title(i))}</b></td>'
                f'<td style="{_CSS["td"]}text-align:right;">{_e(fmt_value_n(i, "value"))}</td>'
                f'<td style="{_CSS["td"]}text-align:right;color:#5b6675;">'
                f"{_e(fmt_value_n(i))}</td>"
                f'<td style="{_CSS["td"]}text-align:right;color:{colour};">'
                f"{_e(fmt_delta(i['kind'], i['delta']))}</td>"
                f'<td style="{_CSS["td"]}text-align:right;color:{colour};">'
                f"{_e(fmt_z(i['z']))}</td></tr>"
            )
        if len(signals) > cfg.max_moves:
            t.append(f"  ... and {len(signals) - cfg.max_moves} more on the page")
        head = (
            f'<tr style="{_CSS["muted"]}"><td style="padding:0 8px 4px 0;">Item</td>'
            '<td style="text-align:right;">Now</td><td style="text-align:right;">Usual</td>'
            '<td style="text-align:right;">Delta</td><td style="text-align:right;">z</td></tr>'
        )
        h.append(
            f'<div style="{_CSS["card"]}"><div style="{_CSS["h2"]}">What moved</div>'
            f'<table role="presentation" width="100%" cellspacing="0" cellpadding="0" '
            f'style="font-size:13px;">{head}{"".join(rows)}</table></div>'
        )
    else:
        if not b.coverage_ok:
            msg = "Nothing can be called a move while coverage is thin."
        elif not normal:
            msg = "Nothing can be called a move yet: no item has enough days to compare with."
        else:
            msg = "Nothing moved beyond its usual range."
        t.append("  " + msg)
        h.append(
            f'<div style="{_CSS["card"]}"><div style="{_CSS["h2"]}">What moved</div>{_e(msg)}</div>'
        )

    summary = (
        f"{len(normal)} item{'s' if len(normal) != 1 else ''} within the usual range"
        + (f", {len(unjudged)} not judged (short history)" if unjudged else "")
        + "."
    )
    t += ["", summary]
    h.append(f'<p style="{_CSS["muted"]}">{_e(summary)}</p>')

    if held:
        t += ["", "HELD BACK (coverage, not a move)"]
        rows = []
        for i in held[: cfg.max_held_back]:
            t.append(f"  - {item_title(i)}: {i['reason']}")
            rows.append(f"<li><b>{_e(item_title(i))}</b>: {_e(i['reason'])}</li>")
        if len(held) > cfg.max_held_back:
            t.append(f"  ... and {len(held) - cfg.max_held_back} more on the page")
            rows.append(f"<li>... and {len(held) - cfg.max_held_back} more on the page</li>")
        h.append(
            f'<div style="{_CSS["card"]}"><div style="{_CSS["h2"]}">Held back: coverage, not a '
            f'move</div><ul style="margin:0 0 0 18px;padding:0;font-size:13px;">'
            f"{''.join(rows)}</ul></div>"
        )

    t += ["", f"Full page: {link}"]
    return subject, "\n".join(t) + "\n", _wrap(subject, "".join(h), link)


def compose_alerts(alerts: list[Alert], now: datetime) -> tuple[str, str, str]:
    """(subject, text, html) of one email covering every new alert."""
    link = f"{SITE_URL}/brief"
    subject = (
        f"[freight] ALERT: {alerts[0].title}"
        if len(alerts) == 1
        else f"[freight] {len(alerts)} alerts: {alerts[0].title} and {len(alerts) - 1} more"
    )
    t = [subject, f"Raised {fmt_utc(now)}", ""]
    rows = []
    for a in alerts:
        t += [f"- {a.title}", f"  {a.detail}", ""]
        rows.append(f"<li><b>{_e(a.title)}</b><br>{_e(a.detail)}</li>")
    t.append(f"Brief: {link}")
    body = (
        f'<h1 style="{_CSS["h1"]}">{_e(subject)}</h1>'
        f'<div style="{_CSS["alert"]}"><ul style="margin:0 0 0 18px;padding:0;">'
        f"{''.join(rows)}</ul></div>"
        f'<p style="{_CSS["muted"]}">Each alert is mailed once per episode and again after the '
        f"renotify interval while it persists.</p>"
    )
    return subject, "\n".join(t) + "\n", _wrap(subject, body, link)


def _wrap(title: str, body: str, link: str) -> str:
    return (
        '<!doctype html><html><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{_e(title)}</title></head>"
        f'<body style="{_CSS["body"]}"><div style="{_CSS["wrap"]}">{body}'
        f'<p style="{_CSS["muted"]}"><a href="{_e(link)}" style="color:#1a5fa4;">Open the brief</a>'
        f" | Freight Hub</p></div></body></html>"
    )


# --- sending -------------------------------------------------------------------------------


def read_env_file(path: Path) -> dict[str, str]:
    """KEY=VALUE pairs of a shell-style env file ('export ' and quotes tolerated)."""
    out: dict[str, str] = {}
    try:
        lines = Path(path).read_text().splitlines()
    except OSError:
        return out
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.removeprefix("export ").split("=", 1)
        out[k.strip()] = v.strip().strip("'\"")
    return out


def resolve_mail_settings(env: dict[str, str], env_file: Path) -> tuple[str, str, str]:
    """(api_key, from, to): the caller's environment, then the env file, then the default."""
    file_vars = read_env_file(env_file)

    def pick(name: str, default: str = "") -> str:
        return env.get(name) or file_vars.get(name) or default

    key = pick("RESEND_API_KEY")
    if not key:
        raise RuntimeError(f"RESEND_API_KEY unset (environment and {env_file})")
    return key, pick("ALERT_FROM", DEFAULT_FROM), pick("ALERT_TO", DEFAULT_TO)


def send_email(
    subject: str,
    text: str,
    html_body: str,
    *,
    api_key: str,
    sender: str,
    to: str,
    client: httpx.Client | None = None,
    sleep=time.sleep,
) -> str:
    """POST one message to Resend; returns its id. Retries transient failures, raises otherwise.

    The default client is pinned to IPv4 like ``curl -4`` in alert-email.sh: the box prefers
    IPv6 and egress on it is not something a 06:30 mail should depend on.
    """
    payload = {
        "from": f"Freight Hub <{sender}>",
        "to": [to],
        "subject": subject,
        "text": text,
        "html": html_body,
    }
    own = client is None
    http = client or httpx.Client(
        transport=httpx.HTTPTransport(local_address="0.0.0.0"), timeout=20.0
    )
    try:
        last = ""
        for attempt, backoff in enumerate((*_RETRY_BACKOFF, 0), start=1):
            try:
                r = http.post(
                    RESEND_URL, json=payload, headers={"Authorization": f"Bearer {api_key}"}
                )
                code, body = r.status_code, r.text
            except httpx.TransportError as exc:
                code, body = 0, repr(exc)
            if code == 200:
                return str(json.loads(body).get("id", ""))
            last = f"http {code}: {body[:300]}"
            if not (code == 0 or code == 429 or code >= 500) or backoff == 0:
                break
            log.warning("resend attempt %d failed (%s); retrying in %ss", attempt, last, backoff)
            sleep(backoff)
        raise RuntimeError(f"Resend send failed after {attempt} attempt(s): {last}")
    finally:
        if own:
            http.close()


# --- run -----------------------------------------------------------------------------------


def run(
    *,
    db_path: Path,
    state_path: Path,
    out: Path,
    send: bool,
    alerts_only: bool,
    now: datetime,
    cfg: AlertConfig,
    env: dict[str, str],
    env_file: Path = ENV_FILE,
    client: httpx.Client | None = None,
    sleep=time.sleep,
) -> dict:
    """Compose, then write (dry run) or send. Returns a summary of what was or would be done."""
    b = load_brief(db_path)
    state = load_state(state_path)
    active = evaluate_alerts(b, cfg, now)
    new = select_new(active, state, now, cfg.renotify_h)
    digest = None if alerts_only else compose_digest(b, active, cfg, now)
    alert_mail = compose_alerts(new, now) if new else None
    summary = {
        "as_of": None if b is None else b.as_of.isoformat(),
        "active_alerts": [a.key for a in active],
        "new_alerts": [a.key for a in new],
        "suppressed_as_already_sent": [a.key for a in active if a not in new],
        "digest_subject": None if digest is None else digest[0],
        "sent": False,
    }
    if not send:
        out = Path(out)
        out.parent.mkdir(parents=True, exist_ok=True)
        for name, mail in (("digest", digest), ("alerts", alert_mail)):
            if mail is None:
                continue
            out.with_name(f"{out.name}-{name}.html").write_text(mail[2])
            out.with_name(f"{out.name}-{name}.txt").write_text(mail[1])
        return summary

    key, sender, to = resolve_mail_settings(env, env_file)
    kw = {"api_key": key, "sender": sender, "to": to, "client": client, "sleep": sleep}
    if alert_mail is not None:
        send_email(*alert_mail, **kw)
        # Stamped before the digest is attempted: the alert did go out.
        save_state(
            state_path,
            advance_state(state, active, new, now, b is not None and b.coverage_ok),
        )
    elif b is not None and b.coverage_ok:
        # Nothing to mail, but a well-covered run that shows an alert gone re-arms it.
        cleared = advance_state(state, active, [], now, True)
        if cleared != {"version": 1, "alerts": state.get("alerts", {})}:
            save_state(state_path, cleared)
    if digest is not None:
        send_email(*digest, **kw)
    summary["sent"] = True
    return summary


def main(argv: list[str] | None = None) -> int:
    """CLI entry. Exit 0 on success, 1 on any failure (so OnFailure= alerts)."""
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--send", action="store_true", help="really send (default: dry run)")
    p.add_argument("--alerts-only", action="store_true", help="skip the daily digest")
    p.add_argument("--out", type=Path, default=DEFAULT_OUT, help="dry-run output path prefix")
    p.add_argument("--db", type=Path, default=Path(os.environ.get("ANALYTICS_DB", DEFAULT_DB)))
    p.add_argument(
        "--state", type=Path, default=Path(os.environ.get("BRIEF_EMAIL_STATE", DEFAULT_STATE))
    )
    p.add_argument("--now", help="override the clock (ISO, naive UTC); for tests and replays")
    a = p.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    now = datetime.fromisoformat(a.now) if a.now else datetime.now(UTC).replace(tzinfo=None)
    try:
        summary = run(
            db_path=a.db,
            state_path=a.state,
            out=a.out,
            send=a.send,
            alerts_only=a.alerts_only,
            now=now,
            cfg=load_config(),
            env=dict(os.environ),
            env_file=Path(os.environ.get("BRIEF_ENV_FILE", ENV_FILE)),
        )
    except Exception as exc:
        log.error("brief_email failed: %s", exc, exc_info=True)
        return 1
    log.info("brief_email %s: %s", "SENT" if summary["sent"] else "dry run", json.dumps(summary))
    if not a.send:
        log.info("dry run: wrote %s-*.html / .txt (use --send to mail)", a.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
