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


def choose(edges: Sequence[dict]) -> Worth:
    """The rows of nx_list_view_edges to dimension."""
    true = [e for e in edges if not e.get("tangent")]
    sizes = [e for e in true if size_of(e)]
    out = Worth(true, sizes)
    curved = any(e.get("tangent") or e["type"] == "other" for e in edges)
    turned = any("diameter" in e for e in edges)
    count = sum(max(0, len(_places(true, i)) - 1) for i in (0, 1))
    count += len({size_of(e) for e in sizes})
    if curved and not turned and count > MANY:
        out.simplified = True
        walls = [e for e in true if not e.get("sloped")]
        bores = [e for e in walls if closed(e)]
        out.sizes = bores + [
            e for e in walls
            if size_of(e) and not closed(e)
            and any(math.dist(e["center"], b["center"]) <= SAME for b in bores)
        ]  # fmt: skip
        out.positions = list(bores)
        for axis, across in ((0, "vertical"), (1, "horizontal")):
            lines = [e for e in true if e["type"] == "line" and e.get("orientation") == across]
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
