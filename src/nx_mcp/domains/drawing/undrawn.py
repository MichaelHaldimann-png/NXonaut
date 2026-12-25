"""Sizes of the model no dimension of a sheet gives: bores, slot ends, pocket floors.

``check_drawing.missing`` sees what a view draws; a slot in a curved wall or a pocket behind
an edge gives no size there. Here the faces of the part are asked: every cylinder needs its
diameter or radius (a slot its width), a 45 degree chamfer its size, every plane square to
the part's axes a distance to another one beside it. Slanted and drafted walls are not
judged: a distance between them means nothing to who makes the part.
"""

from __future__ import annotations

import contextlib
import math
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Any

from nx_mcp.kit import bodies, facts, geom, select

SAME = 1e-3  # part units
BROKEN = 0.5  # of its smaller radius: a wider cone is a countersink or a taper
PARALLEL = 1e-6


@dataclass
class Face:
    kind: str  # plane, cylinder, chamfer (radius: its size)
    point: list[float]
    direction: list[float]  # normal or axis
    radius: float = 0.0
    obj: Any = None
    inside: bool = False  # a bore, not a shaft


def read(tx, threaded: Collection[int] = ()) -> list[Face]:
    """The planes and cylinders of the work part's solids. ``threaded``: tags of edges a
    threaded hole made; its core hole needs no size, the thread has one."""
    out = []
    for body in bodies.scope(tx, "part"):
        if not getattr(body, "IsSolidBody", False):
            continue
        tx.checkpoint()
        for face in body.GetFaces():
            with contextlib.suppress(Exception):  # a face NX cannot evaluate
                data = tx.uf.Modeling.AskFaceData(face.Tag)
                point, direction = ([float(v) for v in data[i]] for i in (1, 2))
                if int(data[0]) == select.FACE_PLANE:
                    out.append(Face("plane", point, geom.unit(direction), obj=face))
                elif int(data[0]) == select.FACE_CYLINDER:
                    if threaded and any(int(e.Tag) in threaded for e in face.GetEdges()):
                        continue
                    axis = geom.unit(direction)
                    inside = float(data[6]) < 0
                    out.append(Face("cylinder", point, axis, float(data[4]), face, inside))
                elif int(data[0]) == select.FACE_CONE:
                    size = _chamfer(tx, face)
                    if size is not None:
                        out.append(Face("chamfer", point, geom.unit(direction), size, face))
    return out


def _type(tx, face: Any) -> int:
    return int(tx.uf.Modeling.AskFaceData(face.Tag)[0])


def _chamfer(tx, face: Any) -> float | None:
    """The size of a 45 degree chamfer around a bore or shaft end, else None."""
    ends = [facts.edge(tx, e) for e in face.GetEdges()]
    if len(ends) != 2 or not all(e["kind"] == "arc" and e.get("closed") for e in ends):
        return None
    wide = abs(ends[0]["radius"] - ends[1]["radius"])
    high = math.dist(ends[0]["center"], ends[1]["center"])
    small = min(e["radius"] for e in ends)
    return wide if SAME < wide <= BROKEN * small and abs(wide - high) <= SAME else None


def breaks(tx, edge: Any, row: dict) -> bool:
    """Whether a circle is only the outer end of a chamfer: the chamfer gives its size, and
    the bore or shaft has its own edge."""
    if row["type"] != "circle":
        return False
    with contextlib.suppress(Exception):  # an edge without faces: a circle like any other
        around = {_type(tx, f): f for f in edge.GetFaces()}
        cone = around.get(select.FACE_CONE)
        return (
            cone is not None
            and select.FACE_CYLINDER not in around
            and _chamfer(tx, cone) is not None
        )
    return False


def _slot(tx, face: Any) -> bool:
    """Whether a cylinder is the round end of a slot: it runs out in two parallel walls."""
    with contextlib.suppress(Exception):
        walls = []
        for edge in face.GetEdges():
            if facts.edge(tx, edge)["kind"] == "line":
                for other in edge.GetFaces():
                    data = tx.uf.Modeling.AskFaceData(other.Tag)
                    if int(data[0]) == select.FACE_PLANE:
                        walls.append(geom.unit([float(v) for v in data[2]]))
        return len(walls) == 2 and abs(geom.dot(*walls)) >= 1 - PARALLEL
    return False


def _corner(tx, face: Any) -> dict[int, tuple[list[float], list[float]]]:
    """``{tag: (point, normal)}`` of the two square planes a rounded inside edge joins (the
    floor of a groove and its wall), else empty."""
    beside: dict[int, tuple[list[float], list[float]]] = {}
    with contextlib.suppress(Exception):  # geometry NX cannot evaluate
        for edge in face.GetEdges():
            if facts.edge(tx, edge)["kind"] != "line":
                continue
            for other in edge.GetFaces():
                data = tx.uf.Modeling.AskFaceData(other.Tag)
                if int(data[0]) == select.FACE_PLANE:
                    point, normal = ([float(v) for v in data[i]] for i in (1, 2))
                    beside[int(other.Tag)] = point, geom.unit(normal)
    if len(beside) != 2:
        return {}
    (_, a), (_, b) = beside.values()
    return beside if abs(geom.dot(a, b)) <= PARALLEL else {}


def _grooves(tx, faces: Sequence[Face]) -> list[float]:
    """The widths of the grooves with rounded long edges, one per groove: two rounded edges
    on one plane with walls that face each other. In a slot with all four edges rounded
    every plane is such a floor: of its two sizes the smaller is the width."""
    corners = [c for f in faces if f.kind == "cylinder" and f.inside if (c := _corner(tx, f.obj))]
    out: dict[int, tuple[float, set[int]]] = {}
    for i, a in enumerate(corners):
        for b in corners[i + 1 :]:
            for floor in a.keys() & b.keys():
                (p, n), (q, m) = (next(v for t, v in c.items() if t != floor) for c in (a, b))
                width = geom.dot(geom.sub(q, p), n)
                if geom.dot(n, m) <= PARALLEL - 1 and width > SAME:
                    old = out.get(floor)
                    if old is None or width < old[0]:
                        out[floor] = width, a.keys() | b.keys()
    widths, used = [], set[int]()
    for width, planes in sorted(out.values(), key=lambda g: g[0]):
        if not planes & used:  # else the same groove, seen from one of its other planes
            widths.append(width)
        used |= planes
    return widths


def _full(tx, face: Any) -> bool:
    """Whether a cylinder goes all round (one of its ends is a full circle)."""
    with contextlib.suppress(Exception):
        return any(facts.edge(tx, e).get("closed") for e in face.GetEdges())
    return False


def _rounds(tx, faces: Sequence[Face], given: Sequence[float]) -> list[dict]:
    out: dict[tuple[str, float], int] = {}
    for f in faces:
        if f.kind == "plane":
            continue
        sizes = (f.radius,) if f.kind == "chamfer" else (f.radius, 2 * f.radius)
        if any(abs(v - s) <= SAME for v in given for s in sizes):
            continue
        kind = "chamfer" if f.kind == "chamfer" else "radius"
        if kind == "radius" and _full(tx, f.obj):
            kind = "diameter"
        elif kind == "radius" and f.inside and _slot(tx, f.obj):
            kind = "slot"
        key = kind, round(f.radius * (2 if kind in ("diameter", "slot") else 1), 3)
        out[key] = out.get(key, 0) + 1
    for width in _grooves(tx, faces):
        if not any(abs(v - width) <= SAME for v in given):
            key = "slot", round(width, 3)
            out[key] = out.get(key, 0) + 1
    order = ("diameter", "slot", "chamfer", "radius")
    rows = sorted(out.items(), key=lambda r: (order.index(r[0][0]), -r[0][1]))
    return [{"kind": kind, "size": size, "faces": n} for (kind, size), n in rows]


def _steps(faces: Sequence[Face], given: Sequence[float]) -> list[dict]:
    """Planes whose distance to no parallel plane or round beside them is given; ``size`` is
    the distance to the nearest plane, else to the nearest side of a round."""
    planes = [f for f in faces if f.kind == "plane"]
    ways: list[list[float]] = []
    for f in planes:
        if max(map(abs, f.direction)) >= 1 - PARALLEL and not any(
            abs(geom.dot(f.direction, w)) >= 1 - PARALLEL for w in ways
        ):
            ways.append(f.direction)
    out: dict[float, int] = {}
    for way in ways:
        at: dict[float, int] = {}
        for f in planes:
            if abs(geom.dot(f.direction, way)) >= 1 - PARALLEL:
                key = round(geom.dot(f.point, way), 3)
                at[key] = at.get(key, 0) + 1
        rounds = {
            round(geom.dot(f.point, way) + s * f.radius, 3)
            for f in faces if f.kind == "cylinder" and abs(geom.dot(f.direction, way)) <= PARALLEL
            for s in (-1, 0, 1)
        }  # fmt: skip
        for here, count in at.items():
            others = [v for v in at if v != here]
            near = [abs(v - here) for v in [*others, *rounds] if abs(v - here) > SAME]
            if not near or any(abs(d - v) <= SAME for d in near for v in given):
                continue
            size = round(min((abs(v - here) for v in others), default=min(near)), 3)
            out[size] = out.get(size, 0) + count
    return [{"kind": "step", "size": size, "faces": n} for size, n in out.items()]


def open_sizes(tx, faces: Sequence[Face], given: Sequence[float]) -> list[dict]:
    """``{kind, size, faces}`` of what ``given`` (the values on the sheet) leaves open."""
    rounds = _rounds(tx, faces, given)
    slots = [r["size"] for r in rounds if r["kind"] == "slot"]  # its walls are named with it
    steps = [s for s in _steps(faces, given) if not any(abs(s["size"] - w) <= SAME for w in slots)]
    cut = [i for i, r in enumerate(rounds) if r["kind"] == "radius"]
    at = cut[0] if cut else len(rounds)  # radii last: a general note may cover them
    return rounds[:at] + steps + rounds[at:]
