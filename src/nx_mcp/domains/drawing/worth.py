"""Which of the edges a view shows are worth a dimension (NX-free, pure).

A part with fillets and drafts shows an edge wherever one runs out; dimensioning each gave a
forged connecting rod 47 sizes such as 0.055 or R25.739 (live, 2026-12-24). So: a tangent
edge gives no size, positions closer than about 1 mm are one, and a view of such a shape
that still has more than :data:`MANY` sizes keeps its bores, their distances, the eyes
around them and the outer straight edges. What is left out is known, so the final check does
not add it again.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field

MANY = 15  # sizes of one view
NEAR = 0.01  # of the view's extent: positions closer than this (and than 1 mm) are one
SAME = 1e-3
OUTER = 10.0  # sheet mm: a view's border stands about 7 mm out of what it shows
EYE = 1.25  # of its bore: a smaller concentric circle is the bore's chamfer
HALF = 0.9 * math.pi  # an arc that turns farther is dimensioned as a diameter
REST = 0.1  # of the view: a shorter line between two roundings is what they left over


@dataclass
class Worth:
    positions: list[dict]  # rows that give positions
    sizes: list[dict]  # circle rows that give diameters and radii
    left: set[tuple[str, float]] = field(default_factory=set)  # sizes left out on purpose
    simplified: bool = False


def closed(edge: dict) -> bool:
    return edge["type"] == "circle" and math.dist(edge["start"], edge["end"]) <= 1e-6


def size_of(edge: dict) -> tuple[str, float] | None:
    """``(kind, size)`` as nx_check_drawing names it."""
    if edge["type"] != "circle" or "radius" not in edge:
        return None
    whole = closed(edge)
    return ("diameter" if whole else "radius", round(edge["radius"] * (1 + whole), 3))


def _places(rows: Sequence[dict], axis: int) -> set[float]:
    across = "vertical" if axis == 0 else "horizontal"
    return {round(e["center"][axis], 2) for e in rows
            if closed(e) or e["type"] == "line" and e.get("orientation") == across}  # fmt: skip


def _outer(edge: dict, bounds: Sequence[float] | None) -> bool:
    """Whether a straight edge ends the view: it then gives an overall size."""
    if bounds is None or edge.get("orientation") not in ("vertical", "horizontal"):
        return True
    i = 0 if edge["orientation"] == "vertical" else 1
    slack = min(OUTER, (bounds[i + 2] - bounds[i]) / 4)
    return edge["center"][i] <= bounds[i] + slack or edge["center"][i] >= bounds[i + 2] - slack


def _rest(edge: dict, round_: Sequence[dict], reach: float) -> bool:
    """A short line whose two ends run into roundings (a pocket's end between its radii)."""
    if edge["type"] != "line" or edge.get("length", reach) > REST * reach:
        return False
    return all(
        any(math.dist(edge[k], r[n]) <= SAME for r in round_ for n in ("start", "end"))
        for k in ("start", "end")
    )


def _turn(edge: dict) -> float:
    """How far an arc turns (radians); when the row does not say, at least by its chord."""
    if edge.get("turn"):
        return math.radians(edge["turn"])
    chord = math.dist(edge["start"], edge["end"])
    r = math.dist(edge["center"], edge["start"]) or 1.0
    return 2 * math.asin(min(1.0, chord / (2 * r)))


def _eyes(true: Sequence[dict], bores: Sequence[dict]) -> list[dict]:
    """The outer edge around each bore, also where it is drafted: a diameter for an eye, a
    radius for less than half a circle (the rounded corner around a corner hole)."""
    out: list[dict] = []
    for bore in bores:
        around = [e for e in true if size_of(e) and e not in bores
                  and math.dist(e["center"], bore["center"]) <= SAME
                  and e["radius"] > EYE * bore["radius"]]  # fmt: skip
        if around:
            most = max(e["radius"] for e in around)  # its longest piece: slots split it
            eye = max((e for e in around if e["radius"] >= most - SAME), key=_turn)
            if not any(eye["id"] == o["id"] for o in out):
                same = {(tuple(e["start"]), tuple(e["end"])): _turn(e) for e in around
                        if abs(e["radius"] - eye["radius"]) <= SAME}  # fmt: skip
                out.append({**eye, "eye": True} if sum(same.values()) > HALF else dict(eye))
    return out


def choose(edges: Sequence[dict], bounds: Sequence[float] | None = None) -> Worth:
    """The rows of nx_list_view_edges to dimension. ``bounds``: the view's border."""
    true = [e for e in edges if not e.get("tangent")]
    sizes = [e for e in true if size_of(e)]
    out = Worth(true, sizes)
    curved = any(e.get("tangent") or e["type"] == "other" for e in edges)
    turned = any("diameter" in e for e in edges)
    if curved and not turned and bounds is not None:
        reach = max(bounds[2] - bounds[0], bounds[3] - bounds[1])
        round_ = [e for e in edges if e["type"] != "line" and not closed(e)]
        true = [e for e in true if _outer(e, bounds) or not _rest(e, round_, reach)]
        out.positions = true
    count = sum(max(0, len(_places(true, i)) - 1) for i in (0, 1))
    count += len({size_of(e) for e in sizes})
    bores = [e for e in true if closed(e) and not e.get("sloped")]
    if curved and not turned:
        # Of the circles around a bore only its eye counts: no chamfers and draft edges.
        near = {e["id"] for e in sizes for b in bores
                if math.dist(e["center"], b["center"]) <= SAME}  # fmt: skip
        out.sizes = [e for e in sizes if e["id"] not in near] + bores + _eyes(true, bores)
    if curved and not turned and count > MANY:
        out.simplified = True
        out.sizes = bores + _eyes(true, bores)
        out.positions = list(bores)
        for axis, across in ((0, "vertical"), (1, "horizontal")):
            lines = [e for e in true if e["type"] == "line" and e.get("orientation") == across
                     and _outer(e, bounds)]  # fmt: skip
            if not lines:
                continue
            lines.sort(key=lambda e, i=axis: e["center"][i])  # type: ignore[misc]
            out.positions += [e for e in (lines[0], lines[-1]) if e not in out.positions]
    kept = {size_of(e) for e in out.sizes}
    out.left = {s for e in edges if (s := size_of(e)) and s not in kept}
    return out


def merged(
    points: Sequence[tuple[str, float]], rows: Sequence[dict], near: float
) -> list[tuple[str, float]]:
    """``points`` (id, coordinate; the lowest first) without those closer than ``near`` to
    another: the ends stay, then hole centres, then the longer edge."""
    if len(points) < 3 or near <= 0:
        return list(points)
    near = min(near, NEAR * (points[-1][1] - points[0][1]))
    weight = {e["id"]: math.inf if closed(e) else e.get("length", 0.0) for e in rows}
    weight[points[0][0]] = weight[points[-1][0]] = math.inf
    ends = (points[0], points[-1])
    out = [points[0]]
    for point in points[1:]:
        if point[1] - out[-1][1] >= near:
            out.append(point)
        elif (
            point is ends[1]
            and out[-1] is not ends[0]
            or out[-1] is not ends[0]
            and weight.get(point[0], 0.0) > weight.get(out[-1][0], 0.0)
        ):
            out[-1] = point
    return out
