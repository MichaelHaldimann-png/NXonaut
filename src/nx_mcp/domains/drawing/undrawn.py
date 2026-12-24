"""Sizes of the model no dimension of a sheet gives: bores, slot ends, pocket floors.

``check_drawing.missing`` sees what a view draws; a slot in a curved wall or a pocket behind
an edge gives no size there. Here the faces of the part are asked: every cylinder needs its
diameter or radius, every plane a distance to another one beside it. Rounded edges (blend
faces), cones and drafted walls are not judged: general notes cover them.
"""

from __future__ import annotations

import contextlib
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from typing import Any

from nx_mcp.kit import bodies, facts, geom, select

SAME = 1e-3  # part units
PARALLEL = 1e-6


@dataclass
class Face:
    kind: str  # plane, cylinder
    point: list[float]
    direction: list[float]  # normal or axis
    radius: float = 0.0
    obj: Any = None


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
                    out.append(Face("cylinder", point, axis, float(data[4]), face))
    return out


def _full(tx, face: Any) -> bool:
    """Whether a cylinder goes all round (one of its ends is a full circle)."""
    with contextlib.suppress(Exception):
        return any(facts.edge(tx, e).get("closed") for e in face.GetEdges())
    return False


def _rounds(tx, faces: Sequence[Face], given: Sequence[float]) -> list[dict]:
    open_: dict[float, list[Face]] = {}
    for f in faces:
        if f.kind == "cylinder" and not any(
            abs(v - f.radius) <= SAME or abs(v - 2 * f.radius) <= SAME for v in given
        ):
            open_.setdefault(round(f.radius, 3), []).append(f)
    out = []
    for radius, found in open_.items():
        whole = any(_full(tx, f.obj) for f in found)
        out.append({"kind": "diameter" if whole else "radius",
                    "size": round(radius * (1 + whole), 3), "faces": len(found)})  # fmt: skip
    return out


def _steps(faces: Sequence[Face], given: Sequence[float]) -> list[dict]:
    """Planes whose distance to no parallel plane or round beside them is given; ``size`` is
    the distance to the nearest plane, else to the nearest side of a round."""
    planes = [f for f in faces if f.kind == "plane"]
    ways: list[list[float]] = []
    for f in planes:
        if not any(abs(geom.dot(f.direction, w)) >= 1 - PARALLEL for w in ways):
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
    return _rounds(tx, faces, given) + _steps(faces, given)
