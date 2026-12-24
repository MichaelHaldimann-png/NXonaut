"""A FreeCAD sketch as NX sketch curves, constraints and dimensions (NX-free, pure).

    got = freecad_sketch.convert(geometry, constraints, external, mirrored, shift)
    got["curves"]        # nx_create_sketch_curves items, one per curve
    got["construction"]  # indices of construction curves
    got["constraints"]   # nx_create_sketch_constraints items; a curve is its index
    got["dimensions"]    # nx_create_sketch_dimensions items; a curve is its index
                         # (plus "formula" and "key", the caller's own, where FreeCAD has them)
    got["dropped"]       # ["angle at an arc", ...]: what has no NX form here

FreeCAD measures from the sketch axes and the origin, and may name points where NX wants
curves. So the axes become two fixed construction lines when something refers to them,
external geometry becomes fixed construction curves, and a symmetry of two points gets
helper construction lines. Each helper adds as many constraints as it adds freedoms: a
sketch fully constrained in FreeCAD is fully constrained in NX.

``mirrored``: NX's sketch normal is the other way round (the XY plane seen from below), so
y changes sign, and an arc's start and end change places. Every item is checked against
the curves before it is sent: one that does not hold (a sketch FreeCAD could not solve) is
dropped, never "solved" into another shape.
"""

from __future__ import annotations

import math
import re
from typing import Any

from nx_mcp.kit import geom

START, END, CENTRE = 1, 2, 3
POINTS = {START: "start", END: "end", CENTRE: "center"}
H_AXIS, V_AXIS = -1, -2
SOLVED = 1e-5  # mm (and radians): FreeCAD's solver stops well below it


class Unmapped(Exception):
    """The sketch has a curve NX's sketch tools do not draw."""


class _Drop(Exception):
    """One constraint has no NX form here (the text says which)."""


def _name(text: str) -> str:
    """A FreeCAD constraint name as an NX expression name, '' when nothing is left."""
    clean = re.sub(r"\W+", "_", text, flags=re.ASCII).strip("_")
    if clean and not clean[0].isalpha():
        clean = "d_" + clean
    return clean[:50]


class _Sketch:
    def __init__(self, geometry, external, mirrored: bool, shift) -> None:
        self.flip = -1.0 if mirrored else 1.0
        self.mirrored, self.shift = mirrored, shift
        self.curves: list[dict] = []
        self.construction: list[int] = []
        self.constraints: list[dict] = []
        self.dimensions: list[dict] = []
        self.index: dict[int, int] = {}  # FreeCAD index -> curve index
        self.external = external
        self.names: set[str] = set()
        for i, g in enumerate(geometry):
            self._draw(i, g)
        pts = [p for c in self.curves for p in _box(c)]
        self.size = max([10.0, *(abs(v) for p in pts for v in p)])

    # -- curves --------------------------------------------------------------------

    def at(self, p) -> list[float]:
        return [round(p[0] + self.shift[0], 9) + 0.0,
                round(self.flip * p[1] + self.shift[1], 9) + 0.0]  # fmt: skip

    def _item(self, g) -> dict | None:
        kind = g["kind"]
        if kind == "line":
            return {"type": "line", "start": self.at(g["start"]), "end": self.at(g["end"])}
        if kind == "circle":
            return {"type": "circle", "center": self.at(g["center"]), "radius": g["radius"]}
        if kind == "arc":
            a, b = math.degrees(g["start_angle"]), math.degrees(g["end_angle"])
            if self.mirrored:
                a, b = -b, -a
            turns = math.floor(a / 360.0) * 360.0
            a, b = a - turns, b - turns
            while b <= a:
                b += 360.0
            return {"type": "arc", "center": self.at(g["center"]), "radius": g["radius"],
                    "start_angle": a, "end_angle": b}  # fmt: skip
        if kind == "ellipse":
            turn = math.degrees(g["rotation"]) * self.flip
            return {"type": "ellipse", "center": self.at(g["center"]), "rotation": turn,
                    "major_radius": g["major"], "minor_radius": g["minor"]}  # fmt: skip
        return None

    def _draw(self, i: int, g) -> None:
        if g.get("internal"):  # an ellipse's own axes and foci
            return
        item = self._item(g)
        if item is None:
            if g["kind"] == "point" or g["construction"]:
                return
            raise Unmapped(f"the sketch has a curve of type {g.get('type') or g['kind']}")
        if item["type"] == "line" and geom.dist(item["start"], item["end"]) < 1e-7:
            raise Unmapped("the sketch has a line without length")
        self.index[i] = self.add(item, g["construction"])

    def add(self, item: dict, construction: bool = True) -> int:
        self.curves.append(item)
        if construction:
            self.construction.append(len(self.curves) - 1)
        return len(self.curves) - 1

    def helper(self, a, b) -> int:
        """A construction line between two points of curves, tied to them."""
        p, q = self.where(*a), self.where(*b)
        if geom.dist(p, q) < 1e-6:
            raise _Drop("points in one place")
        line = self.add({"type": "line", "start": p, "end": q})
        self.tie((line, "start"), a)
        self.tie((line, "end"), b)
        return line

    # -- references ------------------------------------------------------------------

    def curve(self, i: int) -> int:
        """The curve of FreeCAD geometry ``i``; axes and external ones drawn when used."""
        if i in self.index:
            return self.index[i]
        if i in (H_AXIS, V_AXIS):
            far = [self.size, 0.0] if i == H_AXIS else [0.0, self.size]
            item: dict | None = {"type": "line", "start": self.at([0.0, 0.0]), "end": self.at(far)}
        else:
            n = -i - 1  # external geometry -3 is the third entry, after the two axes
            g = self.external[n] if i < 0 and n < len(self.external) else None
            item = self._item(g) if g is not None else None
        if item is None or item["type"] == "ellipse":
            raise _Drop("a point, ellipse or spline")
        self.index[i] = self.add(item)
        self.constraints.append({"type": "fixed", "curves": [self.index[i]]})
        return self.index[i]

    def ref(self, r) -> tuple[int, str]:
        """``(curve, point name)`` of a FreeCAD point reference."""
        i, pos = r
        k = self.curve(i)
        kind = self.curves[k]["type"]
        name = POINTS.get(pos)
        if name is None or (name == "center" and kind == "line"):
            raise _Drop("a point NX has no name for")
        if kind == "circle" and name != "center":
            raise _Drop("a point NX has no name for")
        if kind == "arc" and self.mirrored and name != "center":
            name = "end" if name == "start" else "start"
        return k, name

    def where(self, k: int, name: str) -> list[float]:
        return point_of(self.curves[k], name)

    def tie(self, a, b) -> None:
        self.constrain({"type": "coincident", "points": [_vertex(a), _vertex(b)]})

    def constrain(self, item: dict) -> None:
        if not holds(self.curves, item):
            raise _Drop(f"{item['type'].replace('_', ' ')}: not solved in the file")
        self.constraints.append(item)

    def kind(self, k: int) -> str:
        return self.curves[k]["type"]

    # -- constraints -----------------------------------------------------------------

    def apply(self, c: dict) -> None:
        first, second, third = c["refs"]
        if first is None:
            raise _Drop("nothing")
        do = getattr(self, "_" + c["type"], None)
        if do is None:
            raise _Drop(c["type"])
        marks = (len(self.curves), len(self.construction), len(self.constraints),
                 len(self.dimensions), dict(self.index), set(self.names))  # fmt: skip
        try:
            do(c, first, second, third)
        except _Drop:  # nothing of a half-made one stays
            del self.curves[marks[0] :], self.construction[marks[1] :]
            del self.constraints[marks[2] :], self.dimensions[marks[3] :]
            self.index, self.names = marks[4], marks[5]
            raise

    def _coincident(self, _c, a, b, _third) -> None:
        self.tie(self.ref(a), self.ref(b))

    def _level(self, kind: str, a, b) -> None:
        if b is None:
            self.constrain({"type": kind, "curves": [self._line(a)]})
        else:
            self.constrain({"type": kind, "curves": [self.helper(self.ref(a), self.ref(b))]})

    def _horizontal(self, _c, a, b, _third) -> None:
        self._level("horizontal", a, b)

    def _vertical(self, _c, a, b, _third) -> None:
        self._level("vertical", a, b)

    def _line(self, r) -> int:
        k = self.curve(r[0])
        if self.kind(k) != "line":
            raise _Drop("a line constraint on another curve")
        return k

    def _meet(self, a, b, third) -> None:
        """The shared point of an end-to-end (or via-point) tangency or right angle."""
        if a[1] and b[1]:
            self.tie(self.ref(a), self.ref(b))
        elif a[1]:
            self._on(self.ref(a), self.curve(b[0]))
        elif b[1]:
            self._on(self.ref(b), self.curve(a[0]))
        elif third is not None and third[1]:
            for r in (a, b):
                if r[0] != third[0]:
                    self._on(self.ref(third), self.curve(r[0]))

    def _on(self, point, k: int) -> None:
        self.constrain({"type": "point_on_curve", "points": [_vertex(point)], "curves": [k]})

    def _tangent(self, _c, a, b, third) -> None:
        if b is None:
            raise _Drop("a tangent of one curve")
        self._meet(a, b, third)
        k, m = self.curve(a[0]), self.curve(b[0])
        kinds = {self.kind(k), self.kind(m)}
        if "ellipse" in kinds:
            raise _Drop("tangent to an ellipse")
        kind = "collinear" if kinds == {"line"} else "tangent"
        self.constrain({"type": kind, "curves": [k, m]})

    def _perpendicular(self, _c, a, b, third) -> None:
        if b is None:
            raise _Drop("a right angle of one curve")
        self._meet(a, b, third)
        k, m = self.curve(a[0]), self.curve(b[0])
        if self.kind(k) == self.kind(m) == "line":
            self.constrain({"type": "perpendicular", "curves": [k, m]})
        elif "line" in (self.kind(k), self.kind(m)):  # the line runs through the centre
            line, arc = (k, m) if self.kind(k) == "line" else (m, k)
            self._on((arc, "center"), line)
        else:
            raise _Drop("a right angle of two arcs")

    def _parallel(self, _c, a, b, _third) -> None:
        self.constrain({"type": "parallel", "curves": [self._line(a), self._line(b)]})

    def _equal(self, _c, a, b, _third) -> None:
        k, m = self.curve(a[0]), self.curve(b[0])
        kinds = {self.kind(k), self.kind(m)}
        if "ellipse" in kinds or ("line" in kinds and len(kinds) > 1):
            raise _Drop("equal sizes of these curves")
        kind = "equal_length" if kinds == {"line"} else "equal_radius"
        self.constrain({"type": kind, "curves": [k, m]})

    def _point_on(self, _c, a, b, _third) -> None:
        k = self.curve(b[0])
        if self.kind(k) == "ellipse":
            raise _Drop("a point on an ellipse")
        self._on(self.ref(a), k)

    def _block(self, _c, a, _b, _third) -> None:
        self.constrain({"type": "fixed", "curves": [self.curve(a[0])]})

    def _symmetric(self, _c, a, b, about) -> None:
        if b is None or about is None:
            raise _Drop("a symmetry without a centre")
        p, q = self.ref(a), self.ref(b)
        if about[1]:  # about a point: the middle of the line between them
            own = a[0] == b[0] and self.kind(p[0]) == "line"
            line = p[0] if own else self.helper(p, q)
            self.constrain({"type": "midpoint", "points": [_vertex(self.ref(about))],
                            "curves": [line]})  # fmt: skip
            return
        axis = self._line(about)
        middle = geom.scale(geom.add(self.where(*p), self.where(*q)), 0.5)
        if geom.dist(self.where(*p), middle) < 1e-6:
            raise _Drop("points in one place")
        one = self.add({"type": "line", "start": self.where(*p), "end": middle})
        two = self.add({"type": "line", "start": middle, "end": self.where(*q)})
        self.tie((one, "start"), p)
        self.tie((two, "end"), q)
        self.tie((one, "end"), (two, "start"))
        self._on((one, "end"), axis)
        for line in (one, two):
            self.constrain({"type": "perpendicular", "curves": [axis, line]})
        self.constrain({"type": "equal_length", "curves": [one, two]})

    # -- dimensions ------------------------------------------------------------------

    def _size(self, c, item: dict) -> None:
        if not c["driving"]:
            return  # a reference dimension holds nothing
        size = measure(self.curves, item)
        value = abs(math.degrees(c["value"]) if item["kind"] == "angle" else c["value"])
        if item["kind"] == "angle":
            value = size  # NX measures between the lines' directions, FreeCAD may not
        elif abs(size - value) > SOLVED * max(1.0, value):
            raise _Drop(f"{item['kind']}: not solved in the file")
        if value < 1e-9:
            raise _Drop("a dimension of zero")
        item["value"] = round(value, 9)
        name = _name(c["name"])
        if name and name.casefold() not in self.names:
            self.names.add(name.casefold())
            item["name"] = name
        shown = abs(math.degrees(c["value"]) if item["kind"] == "angle" else c["value"])
        if abs(shown - value) <= SOLVED * max(1.0, value):  # the same number in NX
            item.update({k: c[k] for k in ("formula", "key") if c.get(k)})
        self.dimensions.append(item)

    def _radius(self, c, a, _b, _third) -> None:
        k = self.curve(a[0])
        if self.kind(k) not in ("arc", "circle"):
            raise _Drop("a radius of this curve")
        self._size(c, {"kind": c["type"], "first": k})

    _diameter = _radius

    def _along(self, c, a, b, kind: str) -> None:
        if not c["driving"]:
            return
        if b is None and not a[1]:
            item: dict[str, Any] = {"kind": kind, "first": self._line(a)}
        else:
            p = self.ref(a)
            q = self.ref(b) if b is not None else (self.curve(H_AXIS), "start")
            if abs(c["value"]) < 1e-9:  # NX has no dimension of zero: level the points
                flat = "vertical" if kind == "horizontal" else "horizontal"
                line = self.helper(p, q)
                self.constrain({"type": flat, "curves": [line]})
                return
            item = {"kind": kind, "first": _vertex(p), "second": _vertex(q)}
        self._size(c, item)

    def _distance_x(self, c, a, b, _third) -> None:
        self._along(c, a, b, "horizontal")

    def _distance_y(self, c, a, b, _third) -> None:
        self._along(c, a, b, "vertical")

    def _distance(self, c, a, b, _third) -> None:
        if b is None:
            self._size(c, {"kind": "length", "first": self._line(a)})
        elif a[1] and b[1]:
            self._size(c, {"kind": "distance", "first": _vertex(self.ref(a)),
                           "second": _vertex(self.ref(b))})  # fmt: skip
        elif a[1] or b[1]:
            point, line = (a, b) if a[1] else (b, a)
            self._size(c, {"kind": "perpendicular_distance", "first": self._line(line),
                           "second": _vertex(self.ref(point))})  # fmt: skip
        else:
            raise _Drop("a distance between two curves")

    def _angle(self, c, a, b, third) -> None:
        if third is not None:
            raise _Drop("an angle at a point")
        line = self._line(a)
        other = self._line(b) if b is not None else self.curve(H_AXIS)
        self._size(c, {"kind": "angle", "first": other, "second": line})


def _vertex(p) -> dict:
    return {"curve": p[0], "point": p[1]}


def point_of(c: dict, name: str) -> list[float]:
    """The named point of a curve item."""
    if name == "center":
        return c["center"]
    if c["type"] == "line":
        return c[name]
    angle = math.radians(c[name + "_angle"])
    return [c["center"][0] + c["radius"] * math.cos(angle),
            c["center"][1] + c["radius"] * math.sin(angle)]  # fmt: skip


def _box(c: dict) -> list[list[float]]:
    if c["type"] == "line":
        return [c["start"], c["end"]]
    r = c.get("radius") or c["major_radius"]
    return [[v - r for v in c["center"]], [v + r for v in c["center"]]]


def _direction(c: dict) -> list[float]:
    d = geom.sub(c["end"], c["start"])
    return geom.scale(d, 1.0 / max(geom.norm(d), 1e-300))


def _off_line(p, c: dict) -> float:
    return abs(geom.cross2(_direction(c), geom.sub(p, c["start"])))


def error_of(curves: list[dict], item: dict) -> float:
    """How far the curves are from the constraint, in mm (directions: radians)."""
    kind = item["type"]
    cs = [curves[k] for k in item.get("curves", [])]
    ps = [point_of(curves[p["curve"]], p["point"]) for p in item.get("points", [])]
    if kind == "fixed":
        return 0.0
    if kind in ("horizontal", "vertical"):
        return abs(_direction(cs[0])[1 if kind == "horizontal" else 0])
    if kind == "coincident":
        return geom.dist(*ps)
    if kind == "midpoint":
        return geom.dist(ps[0], geom.scale(geom.add(cs[0]["start"], cs[0]["end"]), 0.5))
    if kind == "point_on_curve":
        if cs[0]["type"] == "line":
            return _off_line(ps[0], cs[0])
        return abs(geom.dist(ps[0], cs[0]["center"]) - cs[0]["radius"])
    a, b = cs
    if kind == "equal_length":
        return abs(geom.dist(a["start"], a["end"]) - geom.dist(b["start"], b["end"]))
    if kind == "equal_radius":
        return abs(a["radius"] - b["radius"])
    if kind == "tangent":
        if "line" in (a["type"], b["type"]):
            line, arc = (a, b) if a["type"] == "line" else (b, a)
            return abs(_off_line(arc["center"], line) - arc["radius"])
        d = geom.dist(a["center"], b["center"])
        return min(abs(d - a["radius"] - b["radius"]), abs(d - abs(a["radius"] - b["radius"])))
    if kind == "collinear":
        return max(_off_line(b["start"], a), _off_line(b["end"], a))
    u, v = _direction(a), _direction(b)
    return abs(geom.dot(u, v)) if kind == "perpendicular" else abs(geom.cross2(u, v))


def holds(curves: list[dict], item: dict) -> bool:
    return error_of(curves, item) <= SOLVED


def measure(curves: list[dict], item: dict) -> float:
    """The present size of a dimension item, in mm or degrees."""
    kind: str = item["kind"]
    first: Any = item["first"]
    second: Any = item.get("second")

    def spot(r):
        return point_of(curves[r["curve"]], r["point"])

    if kind in ("radius", "diameter"):
        return curves[first]["radius"] * (2 if kind == "diameter" else 1)
    if kind == "perpendicular_distance":
        return _off_line(spot(second), curves[first])
    if kind == "angle":
        u, v = _direction(curves[first]), _direction(curves[second])
        return math.degrees(math.atan2(abs(geom.cross2(u, v)), geom.dot(u, v)))
    if isinstance(first, dict):
        p, q = spot(first), spot(second)
    else:
        p, q = curves[first]["start"], curves[first]["end"]
    if kind in ("length", "distance"):
        return geom.dist(p, q)
    axis = 0 if kind == "horizontal" else 1
    return abs(p[axis] - q[axis])


def convert(geometry, constraints, external=(), mirrored=False, shift=(0.0, 0.0)) -> dict:
    """The NX items of a FreeCAD sketch (module doc). Raises :class:`Unmapped` for a
    profile curve NX's sketch tools do not draw (splines, arcs of ellipses)."""
    s = _Sketch(geometry, list(external), mirrored, shift)
    if len(s.index) == len(s.construction):
        raise Unmapped("the sketch has no profile curves")
    dropped = []
    for c in constraints:
        if not c["active"] or c["type"] == "internal":
            continue
        try:
            s.apply(c)
        except _Drop as reason:
            if c["driving"]:
                dropped.append(f"{c['name'] or c['type'].replace('_', ' ')} ({reason})")
    return {"curves": s.curves, "construction": s.construction, "constraints": s.constraints,
            "dimensions": s.dimensions, "dropped": dropped}  # fmt: skip
