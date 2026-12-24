"""Shapes of FreeCAD features read off their saved geometry (NX-free): what a taper, a
shell, a draft, a loft or a pipe needs beyond its numbers.

``taper`` finds the angle of a tapered pad, ``flat_face`` points on a flat face's outline
(they find the same face on NX's body), ``one_loop`` and ``smooth`` judge the curves of a
sketch step.
"""

from __future__ import annotations

import math
from typing import Any

from nx_mcp.kit import brep, geom

NEAR = 1e-6


def normal(face) -> list[float] | None:
    """The outward normal of a flat face, None for a curved one."""
    s = face["surface"]
    if s["kind"] == "plane":
        n = brep.unit(geom.cross(s["x"], s["y"]))
    elif s["kind"] == "bspline_surface" and s["pu"] == s["pv"] == 1:
        # FreeCAD's sloping sides: ruled between two edges, flat when these are parallel
        p = [[x / q[3] for x in q[:3]] for row in s["poles"] for q in row]
        n = geom.cross(geom.sub(p[-1], p[0]), geom.sub(p[len(s["poles"][0]) - 1], p[0]))
        if geom.norm(n) < 1e-12:
            return None
        n = brep.unit(n)
        if any(abs(geom.dot(geom.sub(q, p[0]), n)) > 1e-6 for q in p):
            return None
    else:
        return None
    return n if face["sign"] == "+" else geom.scale(n, -1.0)


def flat_face(model: brep.Model, sub: str) -> dict[str, Any] | None:
    """``{"normal", "axis", "points"}`` of the flat face FreeCAD calls ``sub``;
    ``axis`` is its plane's own normal, whichever side the material lies on."""
    faces = model.faces()
    index = int(sub[4:]) - 1 if sub.startswith("Face") and sub[4:].isdigit() else -1
    if not 0 <= index < len(faces):
        return None
    face = faces[index]
    outward = normal(face)
    if outward is None:
        return None
    points = []
    for wire in face["wires"]:
        for e in wire:
            if e["curve"] is not None:
                a, b = e["first"], e["last"]
                points += [brep.curve_at(e["curve"], a + (b - a) * k)[0] for k in (0.25, 0.75)]
    axis = outward if face["sign"] == "+" else geom.scale(outward, -1.0)
    return {"normal": outward, "axis": axis, "points": points[:: max(1, len(points) // 12)]}


def taper(model: brep.Model, origin, n) -> tuple[float, float, float] | None:
    """``(start, end, angle)`` along ``n`` from ``origin`` of a tapered prism; a positive
    angle narrows along ``n``. None when it is no such shape."""
    levels: list[float] = []
    angles: list[float] = []
    cones = False
    for face in model.faces():
        s = face["surface"]
        out = normal(face)
        if out is not None:
            lean = geom.dot(out, n)
            if abs(lean) > 1 - 1e-9 and s["kind"] == "plane":
                levels.append(geom.dot(geom.sub(s["origin"], origin), n))
            else:
                angles.append(math.degrees(math.asin(lean)))
        elif s["kind"] == "cone" and geom.norm(geom.cross(brep.unit(s["z"]), n)) <= 1e-7:
            cones = True
            half = math.degrees(s["angle"])
            along = geom.dot(s["z"], n) > 0
            angles.append(-half if along else half)
        else:
            return None
    if len(levels) != 2 or not angles or (cones and len(angles) > 1 and _mixed(angles)):
        return None
    if max(angles) - min(angles) > 1e-5:
        return None
    return min(levels), max(levels), sum(angles) / len(angles)


def _mixed(angles) -> bool:
    return min(angles) < 0 < max(angles)


def _ends(curve):
    if curve["type"] == "line":
        d = geom.unit([*geom.sub(curve["end"], curve["start"]), 0.0])
        return (curve["start"], d), (curve["end"], d)
    if curve["type"] == "arc":
        out = []
        for key in ("start_angle", "end_angle"):
            t = math.radians(curve[key])
            c, s = math.cos(t), math.sin(t)
            at = [curve["center"][0] + curve["radius"] * c,
                  curve["center"][1] + curve["radius"] * s]  # fmt: skip
            out.append((at, [-s, c, 0.0]))
        return tuple(out)
    return None


def _joints(curves) -> list[list] | None:
    """The curve ends grouped by the point they meet in; None with a closed curve in it."""
    joints: list[list] = []
    for i, c in enumerate(curves):
        ends = _ends(c)
        if ends is None:
            return None
        for at, d in ends:
            joint = next((j for j in joints if geom.dist(j[0][0], at) <= 1e-5), None)
            if joint is None:
                joints.append([(at, d, i)])
            else:
                joint.append((at, d, i))
    return joints


def _connected(curves, joints) -> bool:
    reached, todo = {0}, [0]
    while todo:
        i = todo.pop()
        for joint in joints:
            on = {k for _, _, k in joint}
            if i in on:
                todo += on - reached
                reached |= on
    return len(reached) == len(curves)


def one_loop(curves) -> bool:
    """Whether the curves are a single closed outline."""
    if len(curves) == 1 and curves[0]["type"] in ("circle", "ellipse"):
        return True
    joints = _joints(curves)
    return bool(curves) and joints is not None and all(len(j) == 2 for j in joints) \
        and _connected(curves, joints)  # fmt: skip


def path(curves) -> bool | None:
    """Whether the curves, one unbranched chain, run on without a corner; None when they
    are no such chain."""
    if len(curves) == 1 and curves[0]["type"] in ("circle", "ellipse"):
        return True
    joints = _joints(curves)
    if not curves or joints is None or any(len(j) > 2 for j in joints) \
            or not _connected(curves, joints):  # fmt: skip
        return None
    return all(geom.norm(geom.cross(j[0][1], j[1][1])) <= 1e-5 for j in joints if len(j) == 2)
