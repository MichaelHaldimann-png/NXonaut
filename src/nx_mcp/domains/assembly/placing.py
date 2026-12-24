"""Where the components of ``nx_create_assembly`` sit: computed from the constraints before
NX solves them (NX-free).

A ``Link`` is one constraint between two components, its geometry in each part's own
coordinates (``Geo``). ``place`` walks from the grounded components outwards and gives each
further one a pose that meets its links to those already placed: first the rotation (face
normals and axes that must point the same or opposite way, then a second axis or a second
hole that fixes the turn), then the translation (planes, axes and centres that must meet).
Freedom the links leave keeps the start pose. So NX's solver starts on the solution: an
inferred alignment cannot pick the wrong side, and nothing has to travel.

``gap`` measures how far a link is from being met at given poses; it finds links that
contradict each other before NX is asked, and proves the result afterwards.
"""

from __future__ import annotations

import math
from collections.abc import Hashable, Mapping, Sequence
from dataclasses import dataclass, field

from nx_mcp.kit import geom
from nx_mcp.kit import pose as kpose

# Types that make two axes, or two circle centres, meet.
AXIAL = ("align", "align_lock", "fit", "concentric", "center_1_2", "center_2_2")
Pose = tuple[list[float], list[list[float]]]


@dataclass(frozen=True)
class Geo:
    """One face or edge in its part's coordinates. ``plane``: a point and the outward
    normal; ``axis``: a point on it and its direction; ``circle``: centre and normal."""

    kind: str
    point: tuple[float, ...]
    direction: tuple[float, ...]


@dataclass(frozen=True)
class Link:
    a: Hashable
    b: Hashable
    type: str
    ga: tuple[Geo, ...] = ()
    gb: tuple[Geo, ...] = ()
    alignment: str = "infer"
    value: float | None = None

    def swapped(self) -> Link:
        """The same constraint seen from ``b``. A distance runs along the normal of the
        second face, so its sign turns with that normal."""
        value = self.value
        if value is not None and self.type == "distance":
            value = -(sense(self) or 0) * value
        return Link(self.b, self.a, self.type, self.gb, self.ga, self.alignment, value)


@dataclass
class _Goal:
    """What a component must meet: ``turns`` (own direction, world direction, sign: +1 same,
    -1 opposite, 0 either), ``axes`` (own point, world point, world direction)."""

    turns: list[tuple] = field(default_factory=list)
    axes: list[tuple] = field(default_factory=list)


def sense(link: Link) -> int | None:
    """How the two directions of ``link`` relate: 1 same, -1 opposite, 0 either way, None:
    the constraint does not make them parallel. Two planes that touch, or keep a distance,
    face each other unless asked otherwise."""
    if not link.ga or not link.gb:
        return None
    planes = link.ga[0].kind == link.gb[0].kind == "plane"
    asked = {"same": 1, "opposite": -1}.get(link.alignment, 0)
    if link.type in ("touch", "distance"):
        return (asked or -1) if planes else None
    if link.type == "align":
        return 1 if planes else asked if "plane" not in (link.ga[0].kind, link.gb[0].kind) else None
    if link.type in ("parallel", "align_lock", "concentric", "fit"):
        return asked
    if link.type in ("center_1_2", "center_2_2"):
        return 0 if link.ga[0].kind == link.gb[0].kind else None
    return None


def world(pose: Pose, geo: Geo) -> tuple[list[float], list[float]]:
    t, r = pose
    return geom.add(geom.matvec(r, geo.point), t), geom.matvec(r, geo.direction)


def _middle(pose: Pose, geos: Sequence[Geo]) -> tuple[list[float], list[float]]:
    points = [world(pose, g)[0] for g in geos]
    centre = [sum(p[i] for p in points) / len(points) for i in range(3)]
    return centre, world(pose, geos[0])[1]


def _across(direction) -> list[list[float]]:
    x, y, _z = geom.frame_from_normal(direction)
    return [x, y]


def _equations(link: Link, a: Pose, b: Pose) -> list[tuple[list[float], float]]:
    """``(n, miss)`` rows: ``link.a`` must shift by ``miss`` along the unit ``n``."""
    if not link.ga or not link.gb:
        return []
    (pa, _da), (pb, db) = _middle(a, link.ga), _middle(b, link.gb)
    kinds = {link.ga[0].kind, link.gb[0].kind}
    delta = geom.sub(pb, pa)
    if link.type == "concentric":
        return [([float(i == k) for i in range(3)], delta[k]) for k in range(3)]
    if link.type in ("touch", "align", "distance") and kinds == {"plane"}:
        offset = float(link.value or 0.0) if link.type == "distance" else 0.0
        return [(db, geom.dot(delta, db) + offset)]
    if link.type in ("center_1_2", "center_2_2"):
        if link.gb[0].kind == "plane":
            return [(db, geom.dot(delta, db))]
        between = geom.sub(world(b, link.gb[-1])[0], world(b, link.gb[0])[0])
        between = geom.sub(between, geom.scale(db, geom.dot(between, db)))
        if geom.norm(between) < 1e-9:
            return []
        n = geom.unit(between)
        return [(n, geom.dot(delta, n))]
    if link.type in ("align", "align_lock", "fit") and "plane" not in kinds:
        return [(n, geom.dot(delta, n)) for n in _across(db)]
    return []


def gap(link: Link, a: Pose, b: Pose) -> tuple[float, float]:
    """``(length, angle)`` by which ``link`` is missed: part units and radians. The axis of
    a cylinder or circle has no sense of its own: only its line counts."""
    length = math.sqrt(sum(miss * miss for _n, miss in _equations(link, a, b)))
    way = sense(link)
    if way is None:
        return length, 0.0
    if {link.ga[0].kind, link.gb[0].kind} != {"plane"}:
        way = 0
    da, db = world(a, link.ga[0])[1], world(b, link.gb[0])[1]
    cosine = geom.dot(da, db)
    across = geom.norm(geom.cross(da, db))
    return length, math.atan2(across, abs(cosine) if way == 0 else way * cosine)


def _turn(v, w, about=None) -> list[list[float]]:
    """The smallest rotation taking unit ``v`` to unit ``w`` (about ``about`` if given,
    where both are projected across it)."""
    if about is not None:
        v, w = (geom.sub(x, geom.scale(about, geom.dot(x, about))) for x in (v, w))
        angle = math.atan2(geom.dot(about, geom.cross(v, w)), geom.dot(v, w))
        return kpose.axis_rotation(about, math.degrees(angle))
    normal = geom.cross(v, w)
    size = geom.norm(normal)
    if size < 1e-12:
        if geom.dot(v, w) > 0:
            return kpose.identity()
        # Half a turn: about the principal axis most across v, so parts stay square.
        axes = kpose.identity()
        axis = min(axes[::-1], key=lambda e: round(abs(geom.dot(e, v)), 9))
        axis = geom.sub(axis, geom.scale(v, geom.dot(axis, v)))
        return kpose.axis_rotation(axis, 180.0)
    return kpose.axis_rotation(normal, math.degrees(math.atan2(size, geom.dot(v, w))))


def _goal(links: Sequence[Link], poses: Mapping[Hashable, Pose]) -> _Goal:
    """The goals of ``links``' ``a`` against the placed ``b`` components."""
    goal = _Goal()
    for link in links:
        way = sense(link)
        if way is None:
            continue
        b = poses[link.b]
        point, direction = _middle(b, link.gb)
        goal.turns.append((list(link.ga[0].direction), direction, way))
        if link.type in AXIAL and link.gb[0].kind != "plane":
            own = [sum(g.point[i] for g in link.ga) / len(link.ga) for i in range(3)]
            goal.axes.append((own, point, direction))
    return goal


def _rotation(start, goal: _Goal) -> list[list[float]]:
    r = [list(row) for row in start]
    turns = sorted(goal.turns, key=lambda row: row[2] == 0)  # a known sense first
    if not turns:
        return r

    def wanted(own, target, way):
        if way == 0:  # the sense nearer the present orientation
            way = 1 if geom.dot(geom.matvec(r, own), target) >= -1e-9 else -1
        return geom.scale(target, float(way))

    own, target, way = turns[0]
    first = wanted(own, target, way)
    r = geom.matmul(_turn(geom.matvec(r, own), first), r)
    for own, target, way in turns[1:]:
        if geom.norm(geom.cross(target, first)) > 1e-4:
            now = geom.matvec(r, own)
            if geom.norm(geom.cross(now, first)) > 1e-4:
                return geom.matmul(_turn(now, wanted(own, target, way), first), r)
    # Parallel directions only: a second axis (the second bolt hole) fixes the turn.
    along = [row for row in goal.axes if geom.norm(geom.cross(row[2], first)) <= 1e-4]
    for own_point, point, _direction in along[1:]:
        now = geom.matvec(r, geom.sub(own_point, along[0][0]))
        aim = geom.sub(point, along[0][1])
        flat = [geom.norm(geom.cross(first, x)) for x in (now, aim)]
        if min(flat) > 1e-6:
            return geom.matmul(_turn(now, aim, first), r)
    return r


def _translation(t, r, links, poses) -> list[float]:
    """``t`` shifted by the least that meets the links' equations; one that contradicts the
    earlier ones is left (``gap`` finds it)."""
    base: list[list[float]] = []
    t = list(t)
    for link in links:
        for i, (n, _miss) in enumerate(_equations(link, (t, r), poses[link.b])):
            left = n
            for e in base:
                left = geom.sub(left, geom.scale(e, geom.dot(left, e)))
            size = geom.norm(left)
            if size < 1e-6:
                continue
            e = geom.scale(left, 1.0 / size)
            # Shifting along e keeps the earlier equations and closes this one.
            miss = _equations(link, (t, r), poses[link.b])[i][1]
            t = geom.add(t, geom.scale(e, miss / size))
            base.append(e)
    return t


def place(start: Mapping[Hashable, Pose], grounded: Sequence[Hashable], links: Sequence[Link]):
    """``(poses, order)``: every component's pose and the order the movable ones were placed
    in, the ``grounded`` ones left at their start. A component no link reaches from a placed
    one keeps its start pose and places its own neighbours in turn."""
    poses = {key: start[key] for key in grounded}
    waiting = [key for key in start if key not in poses]
    order = []
    while waiting:
        reach = {key: _to_placed(key, links, poses) for key in waiting}
        key = max(waiting, key=lambda k: len(reach[k]))  # the first of equals
        mine = reach[key]
        t, r = start[key]
        r = _rotation(r, _goal(mine, poses))
        poses[key] = (_translation(t, r, mine, poses), r)
        waiting.remove(key)
        order.append(key)
    return poses, order


def _to_placed(key, links, poses) -> list[Link]:
    found = [link for link in links if link.a == key and link.b in poses and link.b != key]
    return found + [k.swapped() for k in links if k.b == key and k.a in poses and k.a != key]
