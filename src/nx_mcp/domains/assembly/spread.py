"""How an assembly comes apart: exploded offsets computed from its geometry (NX-free).

``plan`` takes the assembly apart the way a fitter would and gives every component the
offset it has in the exploded view:

1. ``_blocks`` says whether one part stops another that leaves along a direction. A face
   that leads the way meets one that looks back at it (their boxes overlap across the
   direction), or a shaft sits in a bore that closes around it. What passes through a hole
   on the same axis is let through, so a screw leaves along its axis and only headwards.
2. The part, or the smallest group of parts, that nothing stops is taken off, away from what
   it sits on; then the next. A group (a shaft with its bearings) is taken apart in itself.
   The held part, or else the largest, stays.
3. In the reverse order, the order of assembly, each one is put back at its offset: it goes
   with the part it sits on (a plate under several with the one that went aside the least), unless that
   went the other way, and on along its own way until it stands clear of everything already
   there.

Parts no direction frees (geometry that overlaps) move away from the middle and are named in
``Plan.loose``. Lengths are part units, coordinates the assembly's.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Hashable, Iterable, Sequence
from dataclasses import dataclass, field

from nx_mcp.kit import geom

Box = tuple[float, ...]  # low x, y, z, high x, y, z
Way = tuple[float, float, float]

ALONG = 0.999  # cosine from which two directions are one
SIDE = 0.35  # share of the radius a bore must reach past its axis to hold a shaft there
FIT = 0.3  # share of the radius a shaft and its bore (a thread and its core hole) differ by
GRAZE = 0.3  # share of the narrower part another may stand in its way and still let it by
AHEAD = 0.7  # own lengths a part must be free to travel; a fitter tilts it out past the rest
MAX_WAYS = 26


@dataclass(frozen=True)
class Face:
    """``plane``: a point and the outward normal; ``cylinder``: a point on the axis and its
    direction, ``hole`` when the material is outside."""

    kind: str
    point: tuple[float, ...]
    way: tuple[float, ...]
    box: Box
    radius: float = 0.0
    hole: bool = False


@dataclass(frozen=True)
class Shape:
    """A component: its box, its flat and cylindrical faces, and what it is a copy of."""

    key: Hashable
    box: Box
    faces: tuple[Face, ...] = ()
    twin: Hashable = None


@dataclass
class Plan:
    offsets: dict[Hashable, list[float]] = field(default_factory=dict)
    order: list[Hashable] = field(default_factory=list)  # order of assembly
    loose: list[Hashable] = field(default_factory=list)


@dataclass
class _Unit:
    keys: list[Hashable]
    way: Way


def _reach(box: Box, way: Sequence[float]) -> float:
    """How far ``box`` goes along ``way``."""
    return sum(w * (box[i + 3] if w > 0 else box[i]) for i, w in enumerate(way))


def _shifted(box: Box, by: Sequence[float]) -> Box:
    return tuple(box[i] + by[i % 3] for i in range(6))


def _join(boxes: Iterable[Box]) -> Box:
    rows = list(boxes)
    return tuple([min(b[i] for b in rows) for i in range(3)]
                 + [max(b[i] for b in rows) for i in range(3, 6)])  # fmt: skip


def _diagonal(box: Box) -> float:
    return math.dist(box[:3], box[3:])


def _volume(box: Box) -> float:
    thin = 1e-3 * _diagonal(box) or 1e-9
    return math.prod(max(box[i + 3] - box[i], thin) for i in range(3))


def _centre(box: Box) -> list[float]:
    return [(box[i] + box[i + 3]) / 2 for i in range(3)]


def footprint(box: Box) -> float:
    """The largest side of the box: a base plate or a housing, not the longest shaft."""
    sides = sorted(box[i + 3] - box[i] for i in range(3))
    return sides[1] * sides[2]


def _width(box: Box, way: Sequence[float]) -> float:
    return _reach(box, way) + _reach(box, [-v for v in way])


def _shared(a: Box, b: Box, way: Sequence[float]) -> tuple[float, float]:
    """The stretch of ``way`` both boxes cover (empty when low > high)."""
    back = [-v for v in way]
    return max(-_reach(a, back), -_reach(b, back)), min(_reach(a, way), _reach(b, way))


def _across(way: Sequence[float]) -> tuple[list[float], list[float]]:
    x, y, _z = geom.frame_from_normal(list(way))
    return x, y


class _Parting:
    """The questions ``plan`` asks about a set of shapes, answered once per pair."""

    def __init__(self, shapes: Sequence[Shape]):
        self.shapes = {s.key: s for s in shapes}
        self.size = _diagonal(_join(s.box for s in shapes)) or 1.0
        self.tol = 1e-4 * self.size
        self._blocked: dict[tuple, bool] = {}
        self._coax: dict[tuple, list] = {}
        self._ways: dict[Hashable, list[Way]] = {}

    # ---- one pair --------------------------------------------------------------------------

    def _beside(self, a: Box, b: Box, axes) -> bool:
        """The boxes pass each other: across the direction they do not, or hardly, overlap."""
        for axis in axes:
            low, high = _shared(a, b, axis)
            narrow = min(_width(a, axis), _width(b, axis))
            if high - low <= max(self.tol, GRAZE * narrow):
                return True
        return False

    def coaxial(self, a: Hashable, b: Hashable) -> list[tuple[Face, Face]]:
        """``(cylinder of a, cylinder of b)`` rows on one axis, one a hole for the other."""
        if (a, b) not in self._coax:
            found = []
            if not self._apart(a, b):
                for f, g in itertools.product(self._round(a), self._round(b)):
                    if f.hole == g.hole or abs(geom.dot(f.way, g.way)) < ALONG:
                        continue
                    off = geom.norm(geom.cross(geom.sub(f.point, g.point), f.way))
                    if off <= 10 * self.tol and self._overlap(f, g):
                        found.append((f, g))
            self._coax[a, b] = found
            self._coax[b, a] = [(g, f) for f, g in found]
        return self._coax[a, b]

    def _round(self, key) -> list[Face]:
        return [f for f in self.shapes[key].faces if f.kind == "cylinder"]

    def _apart(self, a, b) -> bool:
        p, q = self.shapes[a].box, self.shapes[b].box
        return any(p[i] > q[i + 3] + self.tol or q[i] > p[i + 3] + self.tol for i in range(3))

    def _overlap(self, f: Face, g: Face) -> bool:
        """The two cylinders share a stretch of their axis."""
        low, high = _shared(f.box, g.box, f.way)
        return high - low > self.tol

    @staticmethod
    def _fits(f: Face, g: Face) -> bool:
        return abs(f.radius - g.radius) <= FIT * max(f.radius, g.radius)

    def _front(self, f: Face, way: Way, back: bool) -> float | None:
        """Where along ``way`` the material of ``f`` looks that way (``back``: looks back
        against it); None when no part of the face does."""
        sign = -1.0 if back else 1.0
        if f.kind == "plane":
            if sign * geom.dot(f.way, way) < 0.1:
                return None
            towards = [sign * v for v in way]
            return sign * _reach(f.box, towards)
        if abs(geom.dot(f.way, way)) > 0.1:
            return None
        side = sign * (-1.0 if f.hole else 1.0)  # the side of the axis where the wall is
        towards = [side * v for v in way]
        out = _reach(f.box, towards) - geom.dot(f.point, towards)
        if out < SIDE * f.radius:
            return None
        return geom.dot(f.point, way) + side * min(out, f.radius)

    def _here(self, f: Face, other: Box, way: Way, at: float) -> float:
        """``_front`` of a cylinder where it meets ``other``: beside its crest it is lower."""
        if f.kind == "plane":
            return at
        side = geom.unit(geom.cross(list(f.way), list(way)))
        low, high = _shared(f.box, other, side)
        beside = min(abs((low + high) / 2 - geom.dot(f.point, side)), f.radius)
        level = geom.dot(f.point, way)
        crest = math.sqrt(f.radius**2 - beside**2)
        return level + math.copysign(min(crest, abs(at - level)), at - level)

    def _through(self, mover, other, f: Face, g: Face, way: Way, at_f, at_g) -> bool:
        """``f`` passes ``g`` through a hole on a shared axis along ``way``."""
        for mine, _theirs in self.coaxial(mover, other):
            if abs(geom.dot(mine.way, way)) < ALONG:
                continue
            outer_f, outer_g = self._outer(f, mine.point, way), self._outer(g, mine.point, way)
            # The face around the hole lets it through, the bottom of a blind hole does not.
            if outer_f <= self._bore(other, mine.point, way, at_g) + self.tol < outer_g:
                return True
            if outer_g <= self._bore(mover, mine.point, way, at_f) + self.tol < outer_f:
                return True
        return False

    def _outer(self, f: Face, axis, way: Way) -> float:
        return max(
            abs(sign * geom.dot(axis, v) - _reach(f.box, [sign * c for c in v]))
            for v in _across(way)
            for sign in (1.0, -1.0)
        )

    def _bore(self, key, axis, way: Way, at: float) -> float:
        """The radius of the hole of ``key`` around ``axis`` at height ``at``, else 0."""
        best = 0.0
        for f in self._round(key):
            if not f.hole or abs(geom.dot(f.way, way)) < ALONG:
                continue
            if geom.norm(geom.cross(geom.sub(f.point, axis), way)) > 10 * self.tol:
                continue
            low, high = -_reach(f.box, [-v for v in way]), _reach(f.box, way)
            if low - 10 * self.tol <= at <= high + 10 * self.tol:
                best = max(best, f.radius)
        return best

    def blocks(self, other, mover, way: Way) -> bool:
        """Whether ``other`` stops ``mover`` on its way out along ``way``."""
        key = (other, mover, way)
        if key not in self._blocked:
            self._blocked[key] = self._blocks(other, mover, way)
        return self._blocked[key]

    def _blocks(self, other, mover, way: Way) -> bool:
        a, b = self.shapes[mover], self.shapes[other]
        axes = _across(way)
        if self._beside(a.box, b.box, axes):
            return False
        if _reach(b.box, way) <= -_reach(a.box, [-v for v in way]) + self.tol:
            return False  # it lies behind
        for f, g in self.coaxial(mover, other):
            if self._fits(f, g) and abs(geom.dot(f.way, way)) < ALONG:
                hole, sign = (g, 1.0) if g.hole else (f, -1.0)
                towards = [sign * v for v in way]
                towards = geom.sub(towards, geom.scale(f.way, geom.dot(towards, f.way)))
                if geom.norm(towards) > 0.1:
                    towards = geom.unit(towards)
                    wall = _reach(hole.box, towards) - geom.dot(hole.point, towards)
                    if wall > SIDE * hole.radius:
                        return True
        if not a.faces or not b.faces:
            return _reach(b.box, way) > _reach(a.box, way) + self.tol
        far = AHEAD * _width(a.box, way)
        ahead = [(g, s) for g in b.faces if (s := self._front(g, way, True)) is not None]
        for f in a.faces:
            at = self._front(f, way, False)
            if at is None:
                continue
            for g, s in ahead:
                if (
                    s >= at - 2 * self.tol
                    and not self._beside(f.box, g.box, axes)
                    and -2 * self.tol
                    <= self._here(g, f.box, way, s) - self._here(f, g.box, way, at)
                    <= far
                    and not self._through(mover, other, f, g, way, at, s)
                ):
                    return True
        return False

    def sits_on(self, mover, other, way: Way) -> int:
        """How firmly ``mover`` rests on ``other`` against ``way``: 2 on a face, 1 in a bore
        along it, 0 not at all."""
        if self._apart(mover, other):
            return 0
        axes = _across(way)
        for f in self.shapes[mover].faces:
            if f.kind != "plane" or geom.dot(f.way, way) > -0.9:
                continue
            for g in self.shapes[other].faces:
                if (
                    g.kind == "plane"
                    and geom.dot(g.way, way) > 0.9
                    and abs(geom.dot(geom.sub(f.point, g.point), way)) <= 10 * self.tol
                    and not self._beside(f.box, g.box, axes)
                ):
                    return 2
        return int(any(self._fits(f, g) and abs(geom.dot(f.way, way)) >= ALONG
                       for f, g in self.coaxial(mover, other)))  # fmt: skip

    # ---- one part ----------------------------------------------------------------------------

    def ways(self, key) -> list[Way]:
        """The directions tried for a part: the assembly's axes, its own axes and normals."""
        if key not in self._ways:
            found: list[Way] = []
            own = sorted(self.shapes[key].faces, key=lambda f: -_diagonal(f.box))
            for v in [(0.0, 0.0, 1.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), *(f.way for f in own)]:
                if len(found) >= MAX_WAYS:
                    break
                if all(abs(geom.dot(v, w)) < ALONG for w in found):
                    unit = geom.unit(list(v))
                    found += [(unit[0], unit[1], unit[2]), (-unit[0], -unit[1], -unit[2])]
            self._ways[key] = found
        return self._ways[key]

    def group(self, key, way: Way, rest, held, limit: int) -> list | None:
        """The parts that must leave with ``key`` along ``way``; None with the held one or
        more than ``limit``."""
        out, queue = [key], [key]
        while queue:
            mover = queue.pop()
            for other in rest:
                if other not in out and self.blocks(other, mover, way):
                    if other == held or len(out) >= limit:
                        return None
                    out.append(other)
                    queue.append(other)
        return out

    def merit(self, key, way: Way, rest, middle) -> float:
        """How natural it is that ``key`` leaves along ``way``."""
        box = self.shapes[key].box
        centre = geom.sub(_centre(box), middle)
        seats = [self.sits_on(key, other, way) for other in rest if other != key]
        out = 2.0 * (2 in seats) + 1.5 * (1 in seats)
        out += geom.dot(centre, way) / self.size + 0.05 * way[2]
        behind = max((_reach(self.shapes[o].box, way) for o in rest), default=0.0)
        return out - 0.5 * (behind + _reach(box, [-v for v in way])) / self.size


def _take_apart(parting: _Parting, keys: list, held) -> tuple[list[_Unit], list]:
    """The units in the order they come off, and the parts nothing frees."""
    rest, units, stuck = list(keys), [], []
    middle = _centre(_join(parting.shapes[k].box for k in keys))
    while len(rest) > 1:
        best: dict[Hashable, tuple[float, _Unit]] = {}
        limit = len(rest) - 1
        for key in rest:
            if key == held:
                continue
            for way in parting.ways(key):
                found = parting.group(key, way, rest, held, limit)
                if found is None:
                    continue
                if len(found) < limit:  # only as small a group is of interest from now on
                    best = {}
                    limit = len(found)
                merit = parting.merit(key, way, [k for k in rest if k not in found], middle)
                if key not in best or merit > best[key][0]:
                    best[key] = (merit, _Unit(found, way))
        if not best:
            stuck = [k for k in rest if k != held]
            break
        if limit > 1:  # one group at a time: the next part may then be free alone
            taken = [max(best.values(), key=lambda row: row[0])[1]]
        else:
            taken = []
            for key in sorted(best, key=lambda k: _volume(parting.shapes[k].box)):
                way = best[key][1].way
                near = [u for u in taken if parting.sits_on(key, u.keys[0], way)
                        or parting.sits_on(u.keys[0], key, u.way)]  # fmt: skip
                if not near:
                    taken.append(best[key][1])
        for unit in taken:
            units.append(unit)
            rest = [k for k in rest if k not in unit.keys]
    return units, stuck


def _clear(boxes, start, way: Way, placed: list[Box], gap: float) -> float:
    """How far along ``way`` from ``start`` the ``boxes`` stand clear of ``placed``."""
    far = gap
    back = [-v for v in way]
    for _ in range(4 * len(placed) + 1):
        shift = [s + far * w for s, w in zip(start, way, strict=True)]
        more = 0.0
        for box in (_shifted(b, shift) for b in boxes):
            for other in placed:
                if all(box[i] < other[i + 3] and other[i] < box[i + 3] for i in range(3)):
                    more = max(more, _reach(other, way) + _reach(box, back) + gap)
        if more <= 0.0:
            break
        far += more
    return far


def _put_back(parting: _Parting, keys, held, units, spread: float) -> Plan:
    """The offsets of ``units`` (in the order they came off) around the held part."""
    out = Plan({held: [0.0, 0.0, 0.0]}, [held])
    shapes = parting.shapes
    rows: list[list] = []  # twin mark, distance, components
    for unit in reversed(units):
        inner = Plan({unit.keys[0]: [0.0, 0.0, 0.0]}, [unit.keys[0]])
        if len(unit.keys) > 1:
            inner = _plan(parting, unit.keys, None, spread)
        out.loose += inner.loose
        boxes = [_shifted(shapes[k].box, inner.offsets[k]) for k in unit.keys]
        seat, best = [0.0, 0.0, 0.0], (0, 0.0)
        own = _centre(_join(shapes[k].box for k in unit.keys))
        firmly = {o: max(parting.sits_on(k, o, unit.way) for k in unit.keys) for o in out.order}
        flat = [o for o, firm in firmly.items() if firm == 2]
        size = max(footprint(shapes[k].box) for k in unit.keys)
        if len(flat) > 1 and size > max(footprint(shapes[o].box) for o in flat):
            # A plate under several stays by the one that went aside the least.
            firmly = {min(flat, key=lambda o: geom.norm(geom.cross(out.offsets[o], unit.way))): 2}
        for other, firm in firmly.items():  # where it sits most firmly, then most in line
            aside = geom.norm(geom.cross(geom.sub(_centre(shapes[other].box), own), unit.way))
            if firm and (firm > best[0] or (firm == best[0] and -aside > best[1] + parting.tol)):
                seat, best = out.offsets[other], (firm, -aside)
        # What went the other way does not take it along: it would pass through its neighbours.
        back = min(0.0, geom.dot(seat, unit.way))
        seat = geom.sub(seat, geom.scale(unit.way, back))
        whole = _join(boxes)
        length = _width(whole, unit.way)
        gap = spread * (0.03 * parting.size + 0.2 * min(length, 0.3 * parting.size))
        placed = [_shifted(shapes[k].box, out.offsets[k]) for k in out.order]
        far = _clear(boxes, seat, unit.way, placed, gap)
        twin = (shapes[unit.keys[0]].twin, unit.way, tuple(seat), len(unit.keys))
        if shapes[unit.keys[0]].twin is not None:
            # Copies that leave together stay side by side: the farthest decides.
            same = [row for row in rows if row[0] == twin]
            far = max([far, *(row[1] for row in same)])
            for row in same:
                for k in row[2]:
                    move = far - row[1]
                    out.offsets[k] = [o + move * w for o, w in zip(out.offsets[k], unit.way,
                                                                   strict=True)]  # fmt: skip
                row[1] = far
        rows.append([twin, far, unit.keys])
        for k in inner.order:
            out.offsets[k] = [s + far * w + i for s, w, i in
                              zip(seat, unit.way, inner.offsets[k], strict=True)]  # fmt: skip
            out.order.append(k)
    return out


def _plan(parting: _Parting, keys: list, held, spread: float) -> Plan:
    if held is None:
        held = max(keys, key=lambda k: footprint(parting.shapes[k].box))
    units, stuck = _take_apart(parting, keys, held)
    whole = _join(parting.shapes[k].box for k in keys)
    middle = _centre(whole)
    longest = max(range(3), key=lambda i: whole[i + 3] - whole[i])
    for i, key in enumerate(stuck):  # nothing frees them: out from the middle
        box = parting.shapes[key].box
        away = geom.sub(_centre(box), middle)
        axis = max(range(3), key=lambda j: abs(away[j]))
        sign = 1.0 if away[axis] >= 0 else -1.0
        if abs(away[axis]) < 0.02 * parting.size:
            axis, sign = longest, 1.0 if i % 2 == 0 else -1.0
        way = [0.0, 0.0, 0.0]
        way[axis] = sign
        units.append(_Unit([key], (way[0], way[1], way[2])))
    out = _put_back(parting, keys, held, units, spread)
    out.loose += stuck
    return out


def plan(shapes: Sequence[Shape], held: Hashable = None, spread: float = 1.0) -> Plan:
    """The exploded offsets of ``shapes``; ``held`` (default the largest) stays where it is,
    ``spread`` scales the gaps."""
    if not shapes:
        return Plan()
    return _plan(_Parting(shapes), [s.key for s in shapes], held, spread)
