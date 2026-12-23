"""The judge pairs both versions on the same ship-nights."""

import pandas as pd
import pytest
from analytics import port_list_visits_judge as judge

D = pd.Timestamp("2026-11-19 04:00")
CORK, ROTTERDAM = (51.90, -8.49), (51.95, 4.05)


def _row(mmsi, version, rank, at, prob=0.5):
    where = dict(zip(("target_lat", "target_lon"), at, strict=True))
    return {"mmsi": mmsi, "issued_at": D, "version": version, "rank": rank, "prob": prob} | where


def _seen(*rows):
    cols = ["mmsi", "true_lat", "true_lon", "next_by_gfw"]
    return pd.DataFrame(rows, columns=cols).assign(issued_at=D)


def test_outcomes_score_first_and_listed_and_count_a_missing_list_as_wrong():
    lists = pd.DataFrame(
        [
            _row(1, "without", 1, ROTTERDAM),
            _row(1, "without", 2, CORK),
            _row(1, "with", 1, CORK),
            _row(2, "with", 1, ROTTERDAM),
        ]
    )
    o = judge.outcomes(lists, _seen((1, *CORK, True), (2, *CORK, True))).droplevel("issued_at")
    assert o.loc[1, ["first_without", "listed_without", "first_with"]].tolist() == [0, 1, 1]
    assert o.loc[2, ["first_without", "listed_without", "first_with"]].tolist() == [0, 0, 0]


def test_outcomes_leave_out_ships_with_no_known_stop():
    lists = pd.DataFrame([_row(1, "without", 1, CORK), _row(1, "with", 1, CORK)])
    o = judge.outcomes(lists, _seen((1, float("nan"), float("nan"), False)))
    assert o.empty


def test_a_first_port_without_a_chance_marks_the_crews_port_as_not_heard():
    lists = pd.DataFrame(
        [
            _row(1, "without", 1, CORK, prob=float("nan")),
            _row(1, "with", 1, CORK),
            _row(2, "without", 1, CORK),
            _row(2, "with", 1, CORK),
        ]
    )
    o = judge.outcomes(lists, _seen((1, *CORK, True), (2, *CORK, False))).droplevel("issued_at")
    assert o["unheard"].to_dict() == {1: True, 2: False}


def test_the_judge_does_not_run_before_the_plan_is_locked(monkeypatch, tmp_path):
    doc = tmp_path / "PREREG.md"
    doc.write_text("not locked")
    monkeypatch.setattr(judge, "DOC", doc)
    monkeypatch.setattr("sys.argv", ["x", "judge"])
    monkeypatch.setattr(judge, "judge", lambda _w: pytest.fail("ran"))
    with pytest.raises(Exception, match="(?i)lock"):
        judge.main()
