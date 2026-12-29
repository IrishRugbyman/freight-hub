"""Make pipeline routes small enough to send: fewer digits, fewer pieces, the same lines.

The source maps cut US networks into some 20,000 pieces of two or three points. Pieces that share
an end are chained, so each shared point is sent and drawn once.
"""

from __future__ import annotations

from collections import defaultdict

Segment = list[list[float]]

# 0.001 degree is about 110 m; the maps themselves are simplified to 1 or 2 km.
DECIMALS = 3


def chain_segments(segments: list[Segment]) -> list[Segment]:
    """Round every point and join segments end to end wherever two ends meet.

    Every piece of the input is drawn exactly once. Pieces that round to a single point are
    dropped.
    """
    pieces = []
    for seg in segments:
        pts: list[tuple[float, float]] = []
        for lat, lon in seg:
            p = (round(lat, DECIMALS), round(lon, DECIMALS))
            if not pts or pts[-1] != p:
                pts.append(p)
        if len(pts) > 1:
            pieces.append(pts)

    at: dict[tuple[float, float], list[int]] = defaultdict(list)
    for i, pts in enumerate(pieces):
        at[pts[0]].append(i)
        at[pts[-1]].append(i)

    used = [False] * len(pieces)

    def extend(chain: list[tuple[float, float]]) -> None:
        while True:
            free = at[chain[-1]]
            while free and used[free[-1]]:
                free.pop()
            if not free:
                return
            i = free.pop()
            used[i] = True
            pts = pieces[i] if pieces[i][0] == chain[-1] else pieces[i][::-1]
            chain.extend(pts[1:])

    out = []
    for i, pts in enumerate(pieces):
        if used[i]:
            continue
        used[i] = True
        chain = list(pts)
        extend(chain)
        chain.reverse()
        extend(chain)
        out.append([list(p) for p in chain])
    return out
