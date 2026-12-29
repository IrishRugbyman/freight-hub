"""Chaining route pieces: fewer polylines, and every edge still drawn exactly once."""

from __future__ import annotations

from collections import Counter

from app.pipeline_geometry import chain_segments

A, B, C, D = [10.0, 1.0], [11.0, 2.0], [12.0, 3.0], [13.0, 9.0]


def _edges(segments):
    return Counter(
        frozenset((tuple(p), tuple(q))) for s in segments for p, q in zip(s, s[1:], strict=False)
    )


def test_chain_joins_pieces_in_any_order_and_direction():
    got = chain_segments([[C, B], [A, B], [D, C]])
    assert len(got) == 1
    assert got[0] in ([A, B, C, D], [D, C, B, A])


def test_chain_branch_keeps_every_edge_once():
    pieces = [[A, B], [B, C], [B, D]]
    got = chain_segments(pieces)
    assert _edges(got) == _edges(pieces)
    assert len(got) == 2


def test_chain_closed_loop_terminates():
    pieces = [[A, B], [B, C], [C, A]]
    got = chain_segments(pieces)
    assert len(got) == 1
    assert _edges(got) == _edges(pieces)


def test_chain_separate_lines_stay_separate():
    assert len(chain_segments([[A, B], [C, D]])) == 2


def test_chain_rounds_and_drops_pieces_that_vanish():
    assert chain_segments([[[1.00001, 2.0], [1.00002, 2.0]]]) == []
    line = [[1.235, 2.0], [3.0, 2.0]]
    got = chain_segments([[[1.23456, 2.0], [1.23461, 2.0], [3.0, 2.0]]])
    assert got in ([line], [line[::-1]])  # the direction a line is drawn in means nothing
    assert chain_segments([]) == []
