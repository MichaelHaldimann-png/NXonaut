"""The centreline of a cable: straight runs joined by bends of one radius (no NX).

A cable has a smallest bend its maker allows. A spline through way points can bend tighter
than that between them; straight runs with tangent arcs cannot, and their length is exact.
So the route is a chain of lines and arcs of one centreline radius.

A stop is ``(point, direction or None)``. Without a direction it is a corner the cable
rounds (the first and last stop excepted: there the cable starts and ends). With one the
cable passes through the point along it, straight for at least ``straight`` on each side
that has cable (out of a connector, through a clip). The corner after such a point lies on
its direction line, ``straight + radius * tan(turn / 2)`` away, and the turn depends on
where that corner is: the corners are found by iteration.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from nx_mcp.kit import geom

ITERATIONS = 2000
MAX_TURN = math.radians(175.0)  # a sharper turn runs back along itself


class RouteError(ValueError):
    """No route with this radius: ``stop`` is the index of the stop it fails at, ``radius``
    the largest centreline radius that would fit there (None when unknown)."""

    def __init__(self, message: str, stop: int, radius: float | None = None):
        super().__init__(message)
        self.stop, self.radius = stop, radius


@dataclass
class Line:
    start: list[float]
    end: list[float]

    @property
    def length(self) -> float:
        return geom.dist(self.start, self.end)

    def points(self) -> list[list[float]]:
        return [self.start, self.end]


@dataclass
class Bend:
    center: list[float]
    x: list[float]  # unit, from the centre to the bend's start
    y: list[float]  # unit, the direction the cable enters the bend
    radius: float
    turn: float  # radians
    stop: int  # the stop whose corner this bend rounds

    def at(self, angle: float) -> list[float]:
        c, s = self.radius * math.cos(angle), self.radius * math.sin(angle)
        return [o + c * a + s * b for o, a, b in zip(self.center, self.x, self.y, strict=True)]

    @property
    def start(self) -> list[float]:
        return self.at(0.0)

    @property
    def end(self) -> list[float]:
        return self.at(self.turn)

    @property
    def length(self) -> float:
        return self.radius * self.turn

    def points(self) -> list[list[float]]:
        return [self.at(self.turn * i / 8) for i in range(9)]


@dataclass
class _Corner:
    base: list[float]
    stop: int
    lead: list[float] | None = None  # unit, from the stop's point to this corner
    into: list[float] | None = None  # known travel direction into the corner
    out: list[float] | None = None  # known travel direction out of it
    reach: float = 0.0  # distance from base along lead
    turn: float = field(default=0.0)

    @property
    def point(self) -> list[float]:
        return geom.add(self.base, geom.scale(self.lead, self.reach)) if self.lead else self.base


def _heading(a, b, stop):
    step = geom.sub(b, a)
    size = geom.norm(step)
    if size <= geom.tol(a, b):
        raise RouteError("two corners of the route coincide", stop)
    return geom.scale(step, 1.0 / size)


def _turn(a, b) -> float:
    return math.atan2(geom.norm(geom.cross(a, b)), geom.dot(a, b))


def _corners(stops, straight) -> list[_Corner]:
    last = len(stops) - 1
    out = []
    for i, (p, d) in enumerate(stops):
        if d is None:
            if 0 < i < last:
                out.append(_Corner(p, i))
            continue
        if 0 < i < last:  # a clip's axis: either sign, the cable runs on through it
            onward = geom.sub(stops[i + 1][0], stops[i - 1][0])
            if geom.dot(d, onward) < 0:
                d = geom.scale(d, -1.0)
        if i > 0:
            out.append(_Corner(p, i, lead=geom.scale(d, -1.0), out=d, reach=straight))
        if i < last:
            out.append(_Corner(p, i, lead=d, into=d, reach=straight))
    return out


def _measure_turns(corners, first, last) -> None:
    points = [first, *(c.point for c in corners), last]
    for k, c in enumerate(corners):
        a = c.into or _heading(points[k], points[k + 1], c.stop)
        b = c.out or _heading(points[k + 1], points[k + 2], c.stop)
        c.turn = _turn(a, b)
        if c.turn > MAX_TURN:
            raise RouteError("the cable would turn back on itself", c.stop)


def _settle(corners, first, last, radius, straight) -> None:
    """Move the corners on direction lines to where their bends leave ``straight``."""
    size = max(1.0, *(abs(v) for c in corners for v in c.base), *map(abs, first), *map(abs, last))
    far = 1e3 * (size + radius + straight)
    for _ in range(ITERATIONS):
        _measure_turns(corners, first, last)
        moved, worst = 0.0, None
        for c in corners:
            if c.lead is None:
                continue
            reach = straight + radius * math.tan(c.turn / 2)
            if abs(reach - c.reach) > moved:
                moved, worst = abs(reach - c.reach), c
            c.reach = reach
            if reach > far:
                raise RouteError("there is no room for the bend", c.stop)
        if moved <= 1e-10 * size:
            _measure_turns(corners, first, last)
            return
    raise RouteError("there is no room for the bend", worst.stop if worst else 0)


def plan(stops, radius: float, straight: float = 0.0) -> list[Line | Bend]:
    """The lines and bends through ``stops`` (two or more; directions are unit vectors, the
    last one the way the cable travels there), or :class:`RouteError`."""
    first, last = stops[0][0], stops[-1][0]
    corners = _corners(stops, straight)
    _settle(corners, first, last, radius, straight)
    points = [first, *(c.point for c in corners), last]
    tans = [0.0, *(math.tan(c.turn / 2) for c in corners), 0.0]
    owners = [0, *(c.stop for c in corners), len(stops) - 1]
    tol = geom.tol(*points)
    # Straight runs shorter than a bend needs: the largest radius the tightest one takes.
    for k in range(len(points) - 1):
        room, need = geom.dist(points[k], points[k + 1]), tans[k] + tans[k + 1]
        if radius * need > room + tol:
            tight = k if tans[k] >= tans[k + 1] else k + 1
            raise RouteError("the straight run is too short for its bends", owners[tight],
                             room / need)  # fmt: skip
    pieces: list[Line | Bend] = []
    here = first
    for k, c in enumerate(corners):
        if c.turn <= 1e-7:
            continue
        p = points[k + 1]
        a = c.into or _heading(points[k], p, c.stop)
        b = c.out or _heading(p, points[k + 2], c.stop)
        side = geom.unit(geom.sub(b, geom.scale(a, geom.dot(a, b))))
        start = geom.sub(p, geom.scale(a, radius * tans[k + 1]))
        center = geom.add(start, geom.scale(side, radius))
        bend = Bend(center, geom.scale(side, -1.0), a, radius, c.turn, c.stop)
        if geom.dist(here, start) > tol:
            pieces.append(Line(here, start))
        pieces.append(bend)
        here = bend.end
    if geom.dist(here, last) > tol:
        pieces.append(Line(here, last))
    return pieces


def length(pieces) -> float:
    return sum(p.length for p in pieces)


def near_box(pieces, low, high, gap: float) -> bool:
    """Whether the box ``low``..``high`` may come within ``gap`` of the centreline (each
    piece by its own box: never False for a box that does)."""
    for piece in pieces:
        points = piece.points()
        # Points every turn/8 of an arc: the arc bulges less than this beyond their box.
        slack = piece.radius * (1 - math.cos(piece.turn / 16)) if isinstance(piece, Bend) else 0.0
        reach = gap + slack
        if all(
            min(p[i] for p in points) - reach <= high[i]
            and max(p[i] for p in points) + reach >= low[i]
            for i in range(3)
        ):
            return True
    return False
