"""Which section views a part needs so its sizes can be read: keyways of a shaft.

A keyway's width and depth show only across the shaft. ``keyways`` finds them on the model,
``cut_of`` says how the section is taken from a view that shows the shaft from the side
(live on NX 2512, 2026-12-24: a cut through the centre of the keyway's round end takes both
floor edges, seen as points). A keyway with square ends has no such point and is named
without a cut.
"""

from __future__ import annotations

import contextlib
from collections.abc import Sequence
from typing import Any

from nx_mcp.kit import bodies, facts, geom, select

SAME = 1e-3  # part units
SQUARE = 1e-6
LABEL = 14.0  # mm under a section view: its name
ROOM = 22.0  # mm around a section view: its two dimensions
# The sheet's right and up of the standard views, in part coordinates.
SHEET_AXES = {
    "front": ((1, 0, 0), (0, 0, 1)),
    "back": ((-1, 0, 0), (0, 0, 1)),
    "top": ((1, 0, 0), (0, 1, 0)),
    "bottom": ((1, 0, 0), (0, -1, 0)),
    "right": ((0, 1, 0), (0, 0, 1)),
    "left": ((0, -1, 0), (0, 0, 1)),
}


def _along(a, b) -> bool:
    return abs(geom.dot(a, b)) >= 1 - SQUARE


def _square(a, b) -> bool:
    return abs(geom.dot(a, b)) <= SQUARE


def _data(tx, face) -> tuple[int, list[float], list[float], float, float]:
    data = tx.uf.Modeling.AskFaceData(face.Tag)
    point, way = ([float(v) for v in data[i]] for i in (1, 2))
    return int(data[0]), point, geom.unit(way), float(data[4]), float(data[6])


def _across(edge, face):
    """The other face of ``edge``."""
    return next((f for f in edge.GetFaces() if int(f.Tag) != int(face.Tag)), None)


def _keyway(tx, floor) -> dict[str, Any] | None:
    """The keyway whose floor this plane is, else None."""
    code, at, normal, *_ = _data(tx, floor)
    if code != select.FACE_PLANE:
        return None
    walls, ends = [], []
    for edge in floor.GetEdges():
        found, wall = facts.edge(tx, edge), _across(edge, floor)
        if found["kind"] == "arc" and not found.get("closed"):
            ends.append(found["center"])
        elif found["kind"] == "line" and wall is not None:
            kind, _point, way, *_ = _data(tx, wall)
            if kind == select.FACE_PLANE and _square(way, normal):
                run = geom.unit(geom.sub(found["end"], found["start"]))
                walls.append((edge, wall, found["start"], run))
    for i, (first, wall, start, run) in enumerate(walls):
        for second, _wall, other, way in walls[i + 1 :]:
            side = geom.cross(run, normal)
            width = abs(geom.dot(geom.sub(other, start), side))
            if not _along(run, way) or width <= SAME:
                continue
            for edge in wall.GetEdges():
                shaft = _across(edge, wall)
                if shaft is None:
                    continue
                kind, point, axis, radius, sense = _data(tx, shaft)
                if kind != select.FACE_CYLINDER or sense < 0 or not _along(axis, run):
                    continue
                high = geom.dot(geom.sub(at, point), normal)
                if not SAME < high < radius - SAME:
                    continue
                # A key sits in the middle of its shaft: anything else is a pocket.
                middle = geom.scale(geom.add(start, other), 0.5)
                if abs(geom.dot(geom.sub(middle, point), side)) > SAME:
                    continue
                return {
                    "kind": "keyway",
                    "width": round(width, 4),
                    "depth": round(radius - high, 4),
                    "diameter": round(2 * radius, 4),
                    "axis": [round(v, 6) for v in axis],
                    "opens": [round(v, 6) for v in normal],
                    "edges": [tx.ref(e, "edge")["id"] for e in (first, second)],
                    **_cut(ends, axis),
                }
    return None


def _cut(ends: Sequence[Sequence[float]], axis) -> dict[str, Any]:
    """The round end the section is cut through and the way to it from the middle."""
    if len(ends) != 2:
        return {}
    a, b = ends
    way = geom.scale(axis, 1.0 if geom.dot(geom.sub(a, b), axis) > 0 else -1.0)
    return {"center": [round(float(v), 6) for v in a], "toward": [round(v, 6) for v in way]}


def keyways(tx) -> list[dict[str, Any]]:
    """The keyways of the work part's shafts, equal ones once with their ``count``."""
    out: dict[tuple, dict[str, Any]] = {}
    for body in bodies.scope(tx, "part"):
        if not getattr(body, "IsSolidBody", True):
            continue
        tx.checkpoint()
        for face in body.GetFaces():
            found = None
            with contextlib.suppress(Exception):  # geometry NX cannot evaluate
                found = _keyway(tx, face)
            if found is None:
                continue
            key = tuple(round(found[k], 3) for k in ("width", "depth", "diameter"))
            if key in out:
                out[key]["count"] += 1
            else:
                out[key] = {**found, "count": 1}
    return list(out.values())


# ---- planning on the sheet (NX-free) -----------------------------------------------------------


def _on_sheet(way: Sequence[float], orientation: str) -> list[float] | None:
    """A model direction on the sheet of a standard view when it lies along the sheet's
    horizontal or vertical there, else None."""
    axes = SHEET_AXES.get(orientation)
    if axes is None:
        return None
    x, y = (round(geom.dot(way, a), 6) for a in axes)
    if sorted((abs(x), abs(y))) != [0.0, 1.0]:
        return None
    return [x, y]


def cut_of(row: dict, views: Sequence[tuple[str, str]]) -> tuple[str, list[float]] | None:
    """``(parent view, arrow)`` of the section through a keyway; ``views``: ``(id,
    orientation)`` of the sheet's flat views. None when none shows the shaft level or
    upright, or the keyway has no point to cut through."""
    if "center" not in row:
        return None
    for ref, orientation in views:
        arrow = _on_sheet(row["toward"], orientation)
        if arrow is not None:
            return ref, arrow
    return None


def room(row: dict, scale: float) -> tuple[float, float]:
    """Width and height a section with its dimensions and name takes on the sheet."""
    size = row["diameter"] * scale
    return size + 2 * ROOM, size + 2 * ROOM + LABEL


def width_place(
    row: dict, orientation: str, center, scale: float
) -> tuple[str, list[float]] | None:
    """``(horizontal/vertical, text point)`` of the keyway's width in its section view; None
    when the keyway stands aslant there."""
    opens = _on_sheet(row["opens"], orientation)
    if opens is None:
        return None
    far = row["diameter"] / 2 * scale + 11.0
    return ("horizontal" if opens[1] else "vertical"), [
        c + o * far for c, o in zip(center, opens, strict=True)
    ]
