"""The brief email: alert thresholds, once-per-episode dedupe, composition, sending.

No test here can reach Resend: an autouse fixture makes the real HTTP transport raise, and
every send goes through ``httpx.MockTransport``.
"""

from __future__ import annotations

import json
from datetime import timedelta

import httpx
import pytest
from analytics import brief, brief_email
from analytics.brief_email import (
    Alert,
    StoredBrief,
    advance_state,
    can_clear,
    compose_alerts,
    compose_digest,
    evaluate_alerts,
    load_config,
    load_state,
    resolve_mail_settings,
    save_state,
    select_new,
    send_email,
)
from brief_world import AS_OF, new_db, seed_events, seed_queue, seed_transits, standard_feed

NOW = AS_OF + timedelta(minutes=30)
CFG = load_config()


@pytest.fixture(autouse=True)
def _no_real_network(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("a test tried to open a real HTTP transport")

    monkeypatch.setattr(brief_email.httpx, "HTTPTransport", boom)


def item(**over) -> dict:
    base = {
        "rank": 1, "kind": "transits", "key": "gibraltar", "label": "gibraltar transits",
        "unit": "transits", "value": 4.0, "baseline_median": 40.0, "baseline_sigma": 6.3,
        "n_baseline": 28, "delta": -36.0, "z": -5.7, "status": "signal", "direction": "down",
        "reason": None, "cov_region": 1.0, "details": {},
    }  # fmt: skip
    return base | over


def stored(items, *, as_of=AS_OF, cov_ok=True, reason=None) -> StoredBrief:
    run = {"as_of": as_of, "cov_ok": cov_ok, "cov_reason": reason, "cov_cadence": 1.0}
    return StoredBrief(run, items)


# ---------------------------------------------------------------------------
# thresholds
# ---------------------------------------------------------------------------


def test_committed_config_loads_with_sane_values():
    assert 0 < CFG.drop_max_ratio < 1 < CFG.queue_min_ratio
    assert CFG.drop_min_z >= brief.SIGNAL_Z and CFG.queue_min_z >= brief.SIGNAL_Z
    assert CFG.stale_after_h > 1 and CFG.renotify_h >= 24


def test_config_missing_key_is_an_error(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text("transit_drop: {min_baseline: 1}\n")
    with pytest.raises(ValueError, match="bad or missing"):
        load_config(p)


def test_transit_drop_alerts_with_the_numbers():
    (a,) = evaluate_alerts(stored([item()]), CFG, NOW)
    assert a.key == "transit_drop:gibraltar"
    assert "Strait of Gibraltar transits down to 4" in a.title and "-90%" in a.title
    assert "usual 40" in a.detail


@pytest.mark.parametrize(
    ("over", "why"),
    [
        ({"value": 24.0, "delta": -16.0}, "only -40%: ratio 0.6 above max_ratio 0.5"),
        ({"baseline_median": 8.0, "value": 2.0}, "usual 8/day below min_baseline 12"),
        ({"z": -3.5}, "z below the alert z (the brief's 3 is not enough to interrupt)"),
        ({"direction": "up", "value": 80.0, "delta": 40.0, "z": 6.0}, "a rise is not a drop"),
        ({"status": "normal"}, "not a signal"),
    ],
)
def test_transit_drop_thresholds_each_hold_back_an_alert(over, why):
    assert evaluate_alerts(stored([item(**over)]), CFG, NOW) == [], why


def test_coverage_held_item_never_alerts_however_large_its_z():
    held = item(status="coverage", z=-30.0, direction=None, reason="AIS feed thin")
    assert evaluate_alerts(stored([held], cov_ok=False), CFG, NOW) == []


def test_queue_buildup_alerts_and_its_thresholds_hold():
    q = item(kind="queue", key="rotterdam", value=30.0, baseline_median=12.0, delta=18.0,
             z=6.0, direction="up", unit="vessels at anchor")  # fmt: skip
    (a,) = evaluate_alerts(stored([q]), CFG, NOW)
    assert a.key == "queue_buildup:rotterdam" and "+150%" in a.title
    small = q | {"value": 8.0, "baseline_median": 3.0}  # ratio fine, size below min_vessels
    assert evaluate_alerts(stored([small]), CFG, NOW) == []
    mild = q | {"value": 14.0}  # 14/12 = 1.17x, below min_ratio
    assert evaluate_alerts(stored([mild]), CFG, NOW) == []


def test_stale_brief_raises_the_stale_alert_and_not_item_alerts():
    old = AS_OF
    alerts = evaluate_alerts(stored([item()], as_of=old), CFG, old + timedelta(hours=8))
    assert [a.key for a in alerts] == ["brief_stale"]


def test_missing_brief_raises_the_stale_alert():
    assert [a.key for a in evaluate_alerts(None, CFG, NOW)] == ["brief_stale"]


# ---------------------------------------------------------------------------
# dedupe
# ---------------------------------------------------------------------------

A = Alert("transit_drop:gibraltar", "t", "d")


def test_new_alert_is_selected_and_a_sent_one_is_not_resent():
    assert select_new([A], {}, NOW, 72) == [A]
    state = advance_state({}, [A], [A], NOW, can_clear(stored([item()]), CFG, NOW))
    assert select_new([A], state, NOW + timedelta(hours=24), 72) == []


def test_persisting_alert_renotifies_after_the_interval():
    state = advance_state({}, [A], [A], NOW, True)
    assert select_new([A], state, NOW + timedelta(hours=71), 72) == []
    assert select_new([A], state, NOW + timedelta(hours=73), 72) == [A]


def test_renotify_keeps_the_first_sent_stamp():
    s1 = advance_state({}, [A], [A], NOW, True)
    s2 = advance_state(s1, [A], [A], NOW + timedelta(days=4), True)
    entry = s2["alerts"][A.key]
    assert entry["first_sent"] == NOW.isoformat()
    assert entry["last_sent"] == (NOW + timedelta(days=4)).isoformat()


def test_cleared_alert_rearms_when_the_run_is_well_covered():
    state = advance_state({}, [A], [A], NOW, True)
    cleared = advance_state(state, [], [], NOW + timedelta(days=1), coverage_ok=True)
    assert cleared["alerts"] == {}
    assert select_new([A], cleared, NOW + timedelta(days=2), 72) == [A]


def test_thin_coverage_run_does_not_rearm_an_alert():
    # Its items were held back, so "not in the signals" proves nothing: keep the entry, or the
    # next well-covered run would re-send a condition that never went away.
    state = advance_state({}, [A], [A], NOW, True)
    kept = advance_state(state, [], [], NOW + timedelta(days=1), coverage_ok=False)
    assert A.key in kept["alerts"]


def test_can_clear_needs_a_fresh_and_well_covered_brief():
    ok = stored([item()])
    assert can_clear(ok, CFG, NOW)
    assert not can_clear(stored([item()], cov_ok=False), CFG, NOW)
    assert not can_clear(ok, CFG, AS_OF + timedelta(hours=9))
    assert not can_clear(None, CFG, NOW)


def test_state_roundtrip_and_corrupt_file(tmp_path):
    p = tmp_path / "s" / "state.json"
    state = advance_state({}, [A], [A], NOW, True)
    save_state(p, state)
    assert load_state(p) == state
    assert not list(p.parent.glob("*.tmp"))
    p.write_text("{not json")
    assert load_state(p) == {}
    assert load_state(tmp_path / "absent.json") == {}


# ---------------------------------------------------------------------------
# composition
# ---------------------------------------------------------------------------


def test_digest_lists_moves_with_values_and_links_to_the_page():
    b = stored([item(), item(key="hormuz", status="normal", z=0.4, direction=None, value=40.0)])
    subject, text, html = compose_digest(b, [], CFG, NOW)
    assert subject == "Freight brief 2 Nov: 1 move"
    assert "Strait of Gibraltar transits: 4 vs usual 40 (-36, z -5.7)" in text
    assert "1 item within the usual range." in text
    assert "https://freight.lbzgiu.xyz/brief" in text and "https://freight.lbzgiu.xyz/brief" in html
    assert "2 Nov 2026 06:20 UTC" in text


def test_digest_with_no_moves_says_so_and_does_not_invent_any():
    subject, text, _ = compose_digest(stored([item(status="normal", direction=None)]), [], CFG, NOW)
    assert subject.endswith("no moves")
    assert "Nothing moved beyond its usual range." in text


def test_digest_with_nothing_judged_does_not_say_nothing_moved():
    short = item(status="no_baseline", direction=None, reason="2 usable baseline days, 14 needed")
    subject, text, _ = compose_digest(stored([short]), [], CFG, NOW)
    assert subject.endswith("nothing can be judged yet")
    assert "Nothing moved" not in text
    assert "no item has enough days to compare with" in text


def test_digest_with_thin_coverage_names_the_reason_and_holds_items_back():
    held = item(status="coverage", direction=None, reason="AIS feed thin: 0.42x the usual")
    b = stored([held], cov_ok=False, reason="AIS feed thin: 0.42x the usual")
    subject, text, html = compose_digest(b, [], CFG, NOW)
    assert "coverage thin, nothing judged" in subject
    assert "Nothing can be called a move while coverage is thin." in text
    assert "HELD BACK" in text and "AIS feed thin" in html


def test_digest_stale_brief_is_flagged_in_subject_and_body():
    subject, text, html = compose_digest(stored([item()]), [], CFG, AS_OF + timedelta(hours=9))
    assert "STALE (9 h old)" in subject
    assert "do not read it as current" in text and "Stale." in html


def test_digest_with_no_brief_at_all():
    subject, text, _ = compose_digest(None, [], CFG, NOW)
    assert subject == "Freight brief: no brief available"
    assert "No brief has been computed yet." in text


def test_digest_alert_count_is_in_the_subject():
    b = stored([item()])
    subject, text, _ = compose_digest(b, evaluate_alerts(b, CFG, NOW), CFG, NOW)
    assert subject.endswith("(1 alert)") and "ALERTS" in text


def test_digest_escapes_html_in_item_text_and_never_prints_nan_or_none():
    evil = item(
        status="coverage", direction=None, label="<script>x</script>", kind="events",
        reason="<b>bad</b> & worse", value=None, baseline_median=None, delta=None, z=None,
    )  # fmt: skip
    _, text, html = compose_digest(stored([evil], cov_ok=False), [], CFG, NOW)
    assert "<script>" not in html and "&lt;script&gt;" in html
    assert "&lt;b&gt;bad&lt;/b&gt; &amp; worse" in html
    for bad in ("nan", "None"):
        assert bad not in text and bad not in html


def test_digest_truncates_long_lists_and_says_how_many_more():
    many = [item(key=f"zone_{n}", rank=n, z=-5.0 - n * 0.01) for n in range(12)]
    _, text, _ = compose_digest(stored(many), [], CFG, NOW)
    assert text.count("transits:") == CFG.max_moves
    assert f"... and {12 - CFG.max_moves} more on the page" in text


def test_alert_email_single_and_multiple_subjects():
    s1, t1, h1 = compose_alerts([A], NOW)
    assert s1 == "[freight] ALERT: t" and "- t" in t1 and "<li>" in h1
    s2, _, _ = compose_alerts([A, Alert("queue_buildup:x", "q", "d")], NOW)
    assert s2 == "[freight] 2 alerts: t and 1 more"


# ---------------------------------------------------------------------------
# sending
# ---------------------------------------------------------------------------


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_send_posts_to_resend_with_bearer_key_and_the_alert_email_conventions():
    seen = {}

    def handler(req: httpx.Request):
        seen["req"] = req
        return httpx.Response(200, json={"id": "abc"})

    mid = send_email(
        "subj", "txt", "<p>h</p>", api_key="k", sender="alerts@lbzgiu.xyz",
        to="irishrugbyman@gmail.com", client=_client(handler),
    )  # fmt: skip
    req = seen["req"]
    body = json.loads(req.content)
    assert mid == "abc" and str(req.url) == "https://api.resend.com/emails"
    assert req.headers["authorization"] == "Bearer k"
    assert body["from"] == "Freight Hub <alerts@lbzgiu.xyz>"
    assert body["to"] == ["irishrugbyman@gmail.com"]
    assert body["subject"] == "subj" and body["text"] == "txt" and body["html"] == "<p>h</p>"


def test_send_retries_transient_failures_then_succeeds():
    codes = iter([500, 429, 200])
    sleeps = []

    def handler(req):
        c = next(codes)
        return httpx.Response(c, json={"id": "ok"} if c == 200 else {"message": "x"})

    send_email("s", "t", "h", api_key="k", sender="a", to="b", client=_client(handler),
               sleep=sleeps.append)  # fmt: skip
    assert sleeps == [5, 15]


def test_send_retries_a_transport_error():
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ConnectError("dns")
        return httpx.Response(200, json={"id": "ok"})

    send_email("s", "t", "h", api_key="k", sender="a", to="b", client=_client(handler),
               sleep=lambda s: None)  # fmt: skip
    assert calls["n"] == 2


def test_send_does_not_retry_a_client_error():
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(403, json={"message": "domain not verified"})

    with pytest.raises(RuntimeError, match="http 403"):
        send_email("s", "t", "h", api_key="k", sender="a", to="b", client=_client(handler),
                   sleep=lambda s: None)  # fmt: skip
    assert calls["n"] == 1


def test_send_gives_up_after_four_attempts():
    calls = {"n": 0}

    def handler(req):
        calls["n"] += 1
        return httpx.Response(503, text="down")

    with pytest.raises(RuntimeError, match="after 4 attempt"):
        send_email("s", "t", "h", api_key="k", sender="a", to="b", client=_client(handler),
                   sleep=lambda s: None)  # fmt: skip
    assert calls["n"] == 4


def test_mail_settings_caller_env_beats_file_beats_default(tmp_path):
    f = tmp_path / ".env"
    f.write_text("# c\nexport RESEND_API_KEY='filekey'\nALERT_TO=file@x.test\nOTHER=1\n")
    key, frm, to = resolve_mail_settings({}, f)
    assert (key, frm, to) == ("filekey", "alerts@lbzgiu.xyz", "file@x.test")
    key, frm, to = resolve_mail_settings(
        {"RESEND_API_KEY": "envkey", "ALERT_TO": "env@x.test", "ALERT_FROM": "me@x.test"}, f
    )
    assert (key, frm, to) == ("envkey", "me@x.test", "env@x.test")


def test_mail_settings_without_a_key_is_an_error(tmp_path):
    with pytest.raises(RuntimeError, match="RESEND_API_KEY unset"):
        resolve_mail_settings({}, tmp_path / "missing.env")


# ---------------------------------------------------------------------------
# run: dry run by default, real send only with --send, state only after a send
# ---------------------------------------------------------------------------


def _db_with_drop(tmp_path, gibraltar_now=4, name="freight_analytics.duckdb"):
    path = tmp_path / name
    conn = new_db(path)
    standard_feed(conn)
    seed_transits(conn, "gibraltar", 40, now_count=gibraltar_now)
    seed_queue(conn, "rotterdam", 10)
    seed_events(conn, "sts", 2)
    brief.run_stage(conn, AS_OF)
    conn.close()
    return path


def _run(tmp_path, db, *, send, client=None, now=NOW, alerts_only=False, env=None):
    return brief_email.run(
        db_path=db, state_path=tmp_path / "state.json", out=tmp_path / "out" / "mail",
        send=send, alerts_only=alerts_only, now=now, cfg=CFG,
        env=env if env is not None else {"RESEND_API_KEY": "k"},
        env_file=tmp_path / "none.env", client=client, sleep=lambda s: None,
    )  # fmt: skip


def test_dry_run_writes_files_sends_nothing_and_leaves_state_alone(tmp_path):
    db = _db_with_drop(tmp_path)
    s = _run(tmp_path, db, send=False)
    assert s["sent"] is False and s["new_alerts"] == ["transit_drop:gibraltar"]
    out = tmp_path / "out"
    names = sorted(p.name for p in out.iterdir())
    assert names == ["mail-alerts.html", "mail-alerts.txt", "mail-digest.html", "mail-digest.txt"]
    assert "Strait of Gibraltar transits" in (out / "mail-digest.html").read_text()
    assert not (tmp_path / "state.json").exists()  # a dry run must not consume an alert


def test_send_mails_the_alert_then_the_digest_and_records_state(tmp_path):
    db = _db_with_drop(tmp_path)
    subjects = []

    def handler(req):
        subjects.append(json.loads(req.content)["subject"])
        return httpx.Response(200, json={"id": "x"})

    s = _run(tmp_path, db, send=True, client=_client(handler))
    assert s["sent"] is True
    assert subjects[0].startswith("[freight] ALERT: Strait of Gibraltar transits down to 4")
    assert subjects[1].startswith("Freight brief 2 Nov: 1 move (1 alert)")
    assert list(load_state(tmp_path / "state.json")["alerts"]) == ["transit_drop:gibraltar"]


def test_second_run_while_the_condition_persists_sends_only_the_digest(tmp_path):
    db = _db_with_drop(tmp_path)
    subjects = []

    def handler(req):
        subjects.append(json.loads(req.content)["subject"])
        return httpx.Response(200, json={"id": "x"})

    _run(tmp_path, db, send=True, client=_client(handler))
    subjects.clear()
    s = _run(tmp_path, db, send=True, client=_client(handler), now=NOW + timedelta(hours=3))
    assert s["new_alerts"] == [] and s["suppressed_as_already_sent"] == ["transit_drop:gibraltar"]
    assert len(subjects) == 1 and not subjects[0].startswith("[freight]")


def test_alert_send_failure_leaves_state_untouched_so_the_next_run_retries(tmp_path):
    db = _db_with_drop(tmp_path)

    def handler(req):
        return httpx.Response(401, json={"message": "bad key"})

    with pytest.raises(RuntimeError, match="http 401"):
        _run(tmp_path, db, send=True, client=_client(handler))
    assert not (tmp_path / "state.json").exists()


def test_cleared_condition_rearms_on_a_later_well_covered_run(tmp_path):
    db = _db_with_drop(tmp_path)
    ok = _client(lambda req: httpx.Response(200, json={"id": "x"}))
    _run(tmp_path, db, send=True, client=ok)
    assert load_state(tmp_path / "state.json")["alerts"]
    recovered = _db_with_drop(tmp_path, gibraltar_now=40, name="recovered.duckdb")
    _run(tmp_path, recovered, send=True, client=ok, now=NOW + timedelta(hours=2))
    assert load_state(tmp_path / "state.json")["alerts"] == {}


def test_alerts_only_skips_the_digest(tmp_path):
    db = _db_with_drop(tmp_path)
    subjects = []

    def handler(req):
        subjects.append(json.loads(req.content)["subject"])
        return httpx.Response(200, json={"id": "x"})

    s = _run(tmp_path, db, send=True, client=_client(handler), alerts_only=True)
    assert s["digest_subject"] is None and len(subjects) == 1


def test_stale_brief_sends_the_stale_alert(tmp_path):
    db = _db_with_drop(tmp_path)
    s = _run(tmp_path, db, send=False, now=AS_OF + timedelta(hours=9))
    assert s["new_alerts"] == ["brief_stale"]


def test_missing_database_still_produces_an_honest_digest_and_alert(tmp_path):
    s = _run(tmp_path, tmp_path / "absent.duckdb", send=False)
    assert s["as_of"] is None and s["new_alerts"] == ["brief_stale"]
    assert "no brief available" in s["digest_subject"]


def test_cli_defaults_to_a_dry_run_and_send_without_a_key_fails(tmp_path, monkeypatch):
    db = _db_with_drop(tmp_path)
    monkeypatch.delenv("RESEND_API_KEY", raising=False)
    monkeypatch.setenv("BRIEF_ENV_FILE", str(tmp_path / "no.env"))
    args = ["--db", str(db), "--state", str(tmp_path / "st.json"), "--out", str(tmp_path / "o" / "m"),
            "--now", NOW.isoformat()]  # fmt: skip
    assert brief_email.main(args) == 0
    assert (tmp_path / "o" / "m-digest.html").exists()
    assert brief_email.main([*args, "--send"]) == 1
    assert not (tmp_path / "st.json").exists()


def test_dry_run_default_out_is_not_inside_the_api_served_tree():
    # The API never serves backend/data; a dry run's HTML must not land under app/ or frontend/.
    assert "data" in brief_email.DEFAULT_OUT.parts
