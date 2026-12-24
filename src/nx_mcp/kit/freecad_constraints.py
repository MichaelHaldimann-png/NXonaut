"""NX sketch items as FreeCAD sketch constraints (NX-free, pure): ``freecad_sketch`` back.

    got = back(curves, constraints, dimensions)
    got["geometry"]      # the curve items to draw, helpers left out
    got["constraints"]   # {"type", "refs": [(index, pos) | None] * 3, "value", "name"}
    got["dropped"]       # what has no FreeCAD form

Items are those of ``kit.freecad_sketch``: a curve is its number, a point ``{"curve",
"point"}``; numbers ``H_AXIS`` and ``V_AXIS`` are the sketch's own axes. A fixed line on an
axis becomes that axis. FreeCAD refuses a sketch with one redundant constraint, NX does
not: every constraint is kept only while it takes away a freedom the ones before it left
(the rank of their derivatives at the solved sketch).
"""

from __future__ import annotations

import math

from nx_mcp.kit import geom
from nx_mcp.kit.freecad_sketch import H_AXIS, POINTS, V_AXIS, holds, measure

POSITIONS = {name: number for number, name in POINTS.items()}
AXES: dict[int, dict] = {
    H_AXIS: {"type": "line", "start": [0.0, 0.0], "end": [1.0, 0.0]},
    V_AXIS: {"type": "line", "start": [0.0, 0.0], "end": [0.0, 1.0]},
}
STEP = 1e-6  # derivative step, in units of the sketch's size
RANK = 1e-7  # what counts as no new direction (rows are normalised)
MAX_RANKED = 700  # freedoms up to which the redundancy check runs


class _NoForm(Exception):
    """The item has no FreeCAD constraint (the text says why)."""


def back(curves: list[dict], constraints: list[dict], dimensions: list[dict],
         construction=(), infer: bool = False) -> dict:  # fmt: skip
    """The FreeCAD form of a solved NX sketch (module doc). ``infer``: also hold what the
    drawing shows and no constraint says (newer NX sketches find such relations while you
    drag and store none): ends that meet, then level and upright lines."""
    b = _Back(curves, constraints, set(construction))
    dropped = []
    for group in (constraints, dimensions):
        for item in group:
            try:
                b.item(item)
            except _NoForm as reason:
                dropped.append(str(reason))
        if infer and group is constraints:
            b.meeting()
    if infer:
        b.level()
    kept, extra = independent(b.geometry, b.found)
    return {
        "geometry": b.geometry,
        "construction": b.construction,
        "constraints": kept,
        "redundant": extra,
        "dropped": dropped,
    }


class _Back:
    def __init__(self, curves, constraints, construction) -> None:
        self.curves: dict[int, dict] = {**AXES, **dict(enumerate(curves))}
        self.number: dict[int, int] = {H_AXIS: H_AXIS, V_AXIS: V_AXIS}
        self.geometry: list[dict] = []
        self.construction: set[int] = set()
        self.found: list[dict] = []
        fixed = {c["curves"][0] for c in constraints if c["type"] == "fixed" and c.get("curves")}
        for i, c in enumerate(curves):
            axis = _axis(c) if i in fixed and i in construction else None
            if axis is not None:
                self.number[i] = axis
                continue
            self.number[i] = len(self.geometry)
            self.geometry.append(c)
            if i in construction:
                self.construction.add(self.number[i])

    def add(self, kind: str, *refs, value: float = 0.0, name: str = "") -> None:
        refs = tuple([*refs, None, None][:3])
        self.found.append({"type": kind, "refs": refs, "value": value, "name": name})

    def meeting(self) -> None:
        """Ends in one place are one point."""
        seen: list[tuple[list[float], tuple[int, int]]] = []
        for n, c in enumerate(self.geometry):
            if c["type"] not in ("line", "arc"):
                continue
            for name in ("start", "end"):
                p, here = _point(c, name), (n, POSITIONS[name])
                found = next((r for q, r in seen if geom.dist(p, q) < 1e-6), None)
                if found is None:
                    seen.append((p, here))
                else:
                    self.add("coincident", found, here)

    def level(self) -> None:
        for n, c in enumerate(self.geometry):
            if c["type"] == "line":
                x, y = (abs(v) for v in _way(c))
                if min(x, y) < 1e-9:
                    self.add("horizontal" if y < x else "vertical", (n, 0))

    def whole(self, i: int) -> tuple[int, int]:
        return self.number[i], 0

    def vertex(self, p: dict) -> tuple[int, int]:
        n, pos = self.number[p["curve"]], POSITIONS[p["point"]]
        if n < 0 and pos != 1:
            raise _NoForm("the end of a sketch axis")
        return n, pos

    def at(self, p: dict) -> list[float]:
        return _point(self.curves[p["curve"]], p["point"])

    def item(self, item: dict) -> None:
        kind = item.get("type") or item["kind"]
        do = getattr(self, "_" + kind, None)
        if do is None:
            raise _NoForm(kind.replace("_", " "))
        if (
            "type" in item
            and kind not in ("symmetric", "concentric")
            and not (
                holds(self.curves, item)  # type: ignore[arg-type]
            )
        ):
            raise _NoForm(f"{kind.replace('_', ' ')}: not solved in NX")
        do(item)

    # -- geometric constraints -------------------------------------------------------

    def _fixed(self, item) -> None:
        if item.get("curves"):
            n = self.number[item["curves"][0]]
            if n >= 0:
                self.add("block", (n, 0))
            return
        p = item["points"][0]
        x, y = self.at(p)
        v = self.vertex(p)
        if math.hypot(x, y) < 1e-7:
            self.add("coincident", v, (H_AXIS, 1))
            return
        self._extent("distance_x", v, x, "")
        self._extent("distance_y", v, y, "")

    def _extent(self, kind: str, v, value: float, name: str) -> None:
        """A point's distance from the origin along an axis; zero: it lies on the other."""
        if abs(value) < 1e-9:
            self.add("point_on", v, (V_AXIS if kind == "distance_x" else H_AXIS, 0))
        elif value > 0:
            self.add(kind, (H_AXIS, 1), v, value=value, name=name)
        else:
            self.add(kind, v, (H_AXIS, 1), value=-value, name=name)

    def _horizontal(self, item) -> None:
        if "kind" in item:
            return self._span(item, 0, "distance_x")
        self.add("horizontal", self.whole(item["curves"][0]))
        return None

    def _vertical(self, item) -> None:
        if "kind" in item:
            return self._span(item, 1, "distance_y")
        self.add("vertical", self.whole(item["curves"][0]))
        return None

    def _coincident(self, item) -> None:
        a, b = (self.vertex(p) for p in item["points"])
        if a != b:
            self.add("coincident", a, b)

    def _concentric(self, item) -> None:
        a, b = item["curves"]
        self.add("coincident", (self.number[a], 3), (self.number[b], 3))

    def _midpoint(self, item) -> None:
        n = self.number[item["curves"][0]]
        self.add("symmetric", (n, 1), (n, 2), self.vertex(item["points"][0]))

    def _point_on_curve(self, item) -> None:
        self.add("point_on", self.vertex(item["points"][0]), self.whole(item["curves"][0]))

    def _pair(self, kind: str, item) -> None:
        a, b = (self.whole(i) for i in item["curves"])
        if a[0] < 0 and b[0] < 0:
            return
        self.add(kind, a, b)

    def _equal_length(self, item) -> None:
        self._pair("equal", item)

    _equal_radius = _equal_length

    def _parallel(self, item) -> None:
        a, b = item["curves"]
        for one, other in ((a, b), (b, a)):  # to an axis: level or upright
            if self.number[one] < 0:
                flat = self.number[one] == H_AXIS
                self.add("horizontal" if flat else "vertical", self.whole(other))
                return
        self._pair("parallel", item)

    def _perpendicular(self, item) -> None:
        a, b = item["curves"]
        for one, other in ((a, b), (b, a)):
            if self.number[one] < 0:
                flat = self.number[one] == H_AXIS
                self.add("vertical" if flat else "horizontal", self.whole(other))
                return
        self._pair("perpendicular", item)

    def _collinear(self, item) -> None:
        self._pair("tangent", item)

    def _tangent(self, item) -> None:
        """End to end where the curves meet (the coincidence is part of it in FreeCAD)."""
        a, b = item["curves"]
        ends = [(p, q) for p in ("start", "end") for q in ("start", "end")
                if self.curves[a]["type"] in ("line", "arc")
                and self.curves[b]["type"] in ("line", "arc")
                and self.number[a] >= 0 and self.number[b] >= 0
                and geom.dist(_point(self.curves[a], p), _point(self.curves[b], q)) < 1e-6]  # fmt: skip
        if not ends:
            self._pair("tangent", item)
            return
        first = (self.number[a], POSITIONS[ends[0][0]])
        second = (self.number[b], POSITIONS[ends[0][1]])
        self.found = [c for c in self.found
                      if not (c["type"] == "coincident" and set(c["refs"][:2]) == {first, second})]  # fmt: skip
        # in front of the coincidences: one between the same points through others is redundant
        self.found.insert(0, {"type": "tangent", "refs": (first, second, None), "value": 0.0,
                              "name": ""})  # fmt: skip

    def _symmetric(self, item) -> None:
        a, b = item["curves"]
        axis = item["centerline"]
        one, two, line = self.curves[a], self.curves[b], self.curves[axis]
        about = self.whole(axis)
        if one["type"] != two["type"]:
            raise _NoForm("a symmetry of two kinds of curves")
        names = ["start", "end"] if one["type"] in ("line", "arc") else ["center"]
        for p in names:
            image = _mirrored(_point(one, p), line)
            q = min(names, key=lambda n: geom.dist(image, _point(two, n)))
            if geom.dist(image, _point(two, q)) > 1e-5:
                raise _NoForm("symmetric: not solved in NX")
            self.add("symmetric", (self.number[a], POSITIONS[p]), (self.number[b], POSITIONS[q]),
                     about)  # fmt: skip
        if one["type"] != "line":
            self.add("equal", self.whole(a), self.whole(b))

    # -- dimensions ------------------------------------------------------------------

    def _span(self, item, axis: int, kind: str) -> None:
        first, second = item["first"], item.get("second")
        if not isinstance(first, dict):
            first, second = {"curve": first, "point": "start"}, {"curve": first, "point": "end"}
        p, q = (self.at(r)[axis] for r in (first, second))
        a, b = self.vertex(first), self.vertex(second)
        if abs(p - q) < 1e-9:
            raise _NoForm("a dimension of zero")
        if p > q:
            a, b = b, a
        self.add(kind, a, b, value=abs(p - q), name=item.get("name", ""))

    def size(self, item) -> float:
        return measure(self.curves, item)  # type: ignore[arg-type]

    def _length(self, item) -> None:
        self.add("distance", self.whole(item["first"]), value=self.size(item),
                 name=item.get("name", ""))  # fmt: skip

    def _distance(self, item) -> None:
        self.add("distance", self.vertex(item["first"]), self.vertex(item["second"]),
                 value=self.size(item), name=item.get("name", ""))  # fmt: skip

    def _perpendicular_distance(self, item) -> None:
        self.add("distance", self.vertex(item["second"]), self.whole(item["first"]),
                 value=self.size(item), name=item.get("name", ""))  # fmt: skip

    def _parallel_distance(self, item) -> None:
        point = {"curve": item["second"], "point": "start"}
        line = item["first"]
        if self.number[item["second"]] < 0 and self.number[line] >= 0:
            point, line = {"curve": line, "point": "start"}, item["second"]
        self._perpendicular_distance({**item, "kind": "perpendicular_distance", "first": line,
                                      "second": point})  # fmt: skip

    def _radius(self, item) -> None:
        self.add("radius", self.whole(item["first"]), value=self.size(item),
                 name=item.get("name", ""))  # fmt: skip

    def _diameter(self, item) -> None:
        self.add("diameter", self.whole(item["first"]), value=self.size(item),
                 name=item.get("name", ""))  # fmt: skip

    def _angle(self, item) -> None:
        a, b = item["first"], item["second"]
        u, v = (geom.sub(self.curves[i]["end"], self.curves[i]["start"]) for i in (a, b))
        angle = math.atan2(geom.cross2(u, v), geom.dot(u, v))
        if angle < 0:
            a, b, angle = b, a, -angle
        self.add("angle", self.whole(a), self.whole(b), value=angle, name=item.get("name", ""))


def _axis(c: dict) -> int | None:
    """The sketch axis a line from the origin runs along."""
    if c["type"] != "line" or geom.norm(c["start"]) > 1e-9:
        return None
    if abs(c["end"][1]) < 1e-9 < c["end"][0]:
        return H_AXIS
    return V_AXIS if abs(c["end"][0]) < 1e-9 < c["end"][1] else None


def _point(c: dict, name: str) -> list[float]:
    if name != "center" and "major_radius" in c:
        raise _NoForm("an ellipse's end point")
    if name == "center":
        if "center" not in c:
            raise _NoForm("the centre of a line")
        return c["center"]
    if c["type"] == "line":
        return c[name]
    a = math.radians(c.get(name + "_angle", 0.0))
    return [c["center"][0] + c["radius"] * math.cos(a), c["center"][1] + c["radius"] * math.sin(a)]


def _mirrored(p, line) -> list[float]:
    d = geom.sub(line["end"], line["start"])
    d = geom.scale(d, 1.0 / geom.norm(d))
    r = geom.sub(p, line["start"])
    foot = geom.add(line["start"], geom.scale(d, geom.dot(r, d)))
    return geom.sub(geom.scale(foot, 2.0), p)


# ---------------------------------------------------------------------------
# Redundancy: the rank of the constraints' derivatives

FIELDS: dict[str, tuple[str, ...]] = {
    "line": ("start", "end"),
    "circle": ("center", "radius"),
    "arc": ("center", "radius", "start_angle", "end_angle"),
    "ellipse": ("center", "major_radius", "minor_radius", "rotation"),
}


def independent(curves: list[dict], constraints: list[dict]) -> tuple[list[dict], int]:
    """``(kept, number left out)``: the constraints that each take a freedom away."""
    layout: list[tuple[int, str, int]] = []
    for i, c in enumerate(curves):
        for name in FIELDS.get(c["type"], ()):
            layout += [(i, name, k) for k in range(2)] if isinstance(c[name], list) \
                else [(i, name, -1)]  # fmt: skip
    if len(layout) > MAX_RANKED:
        return constraints, 0
    where: dict[int, list[int]] = {}
    for column, (i, _, _) in enumerate(layout):
        where.setdefault(i, []).append(column)
    size = max([1.0, *(abs(v) for c in curves for p in (c.get("start"), c.get("end"),
                c.get("center"), [c.get("radius", 0.0)]) if p for v in p)])  # fmt: skip
    basis: list[tuple[int, dict[int, float]]] = []  # (pivot column, row), reduced
    kept, extra = [], 0
    for c in constraints:
        used = sorted({r[0] for r in c["refs"] if r is not None and r[0] >= 0})
        columns = [k for i in used for k in where.get(i, [])]
        rows: list[dict[int, float]] = []
        for column in columns:
            i, name, k = layout[column]
            h = STEP * (57.3 if name.endswith("angle") or name == "rotation" else size)
            up, down = (_residual(_nudged(curves, i, name, k, s * h), c) for s in (1, -1))
            while len(rows) < len(up):
                rows.append({})
            for row, a, b in zip(rows, up, down, strict=True):
                if abs(a - b) > 1e-12:
                    row[column] = (a - b) / 2.0 * size / (STEP * size)
        fresh: list[tuple[int, dict[int, float]]] = []
        for row in rows:
            left = _reduced(row, [*basis, *fresh])
            if left is not None:
                fresh.append(left)
        # one that only partly adds (a symmetry with one half held already) is redundant to
        # FreeCAD as a whole; leaving it out frees the other half, so it is counted
        if rows and len(fresh) == len(rows):
            basis += fresh
            kept.append(c)
        else:
            extra += 1
    return kept, extra


def _reduced(row: dict[int, float], basis) -> tuple[int, dict[int, float]] | None:
    size = max((abs(v) for v in row.values()), default=0.0)
    if size == 0.0:
        return None
    row = {k: v / size for k, v in row.items()}
    for pivot, other in basis:
        factor = row.get(pivot)
        if factor:
            for k, v in other.items():
                row[k] = row.get(k, 0.0) - factor * v
            row.pop(pivot, None)
    best = max(row, key=lambda k: abs(row[k]), default=None)
    if best is None or abs(row[best]) < RANK * 100:
        return None
    top = row[best]
    return best, {k: v / top for k, v in row.items() if abs(v) > 1e-14}


def _nudged(curves, i, name, k, h) -> dict[int, dict]:
    c = dict(curves[i])
    if k < 0:
        c[name] = c[name] + h
    else:
        c[name] = [v + h if j == k else v for j, v in enumerate(c[name])]
    return _Overlay(curves, i, c)


class _Overlay(dict):
    """The curves with one of them changed, and the axes."""

    def __init__(self, curves, i, c) -> None:
        super().__init__(AXES)
        self.curves, self.i, self.c = curves, i, c

    def __missing__(self, i):
        return self.c if i == self.i else self.curves[i]


def _way(c) -> list[float]:
    d = geom.sub(c["end"], c["start"])
    return geom.scale(d, 1.0 / max(geom.norm(d), 1e-300))


def _along(c, pos: int) -> list[float]:
    """The unit tangent of a line or arc at its start (1) or end (2)."""
    if c["type"] == "line":
        return _way(c)
    a = math.radians(c["start_angle"] if pos == 1 else c["end_angle"])
    return [-math.sin(a), math.cos(a)]


def _residual(cs, c: dict) -> list[float]:
    """What the constraint holds at zero (up to a constant)."""
    kind, (a, b, third) = c["type"], c["refs"]
    one = cs[a[0]]

    def spot(r):
        return _point(cs[r[0]], POINTS[r[1]])

    if kind == "block":
        return [v for f in FIELDS[one["type"]]
                for v in (one[f] if isinstance(one[f], list) else [one[f]])]  # fmt: skip
    if kind in ("horizontal", "vertical"):
        return [_way(one)[1 if kind == "horizontal" else 0]]
    if kind == "coincident":
        return geom.sub(spot(a), spot(b))
    if kind in ("distance_x", "distance_y"):
        return [geom.sub(spot(b), spot(a))[0 if kind == "distance_x" else 1]]
    if kind in ("radius", "diameter"):
        return [one["radius"]]
    if kind == "distance" and b is None:
        return [geom.dist(one["start"], one["end"])]
    if kind == "distance" and b[1]:
        return [geom.dist(spot(a), spot(b))]
    if kind in ("distance", "point_on"):
        return [_off(spot(a), cs[b[0]])]
    if kind == "symmetric":
        p, q = spot(a), spot(b)
        middle = geom.scale(geom.add(p, q), 0.5)
        if third[1]:
            return geom.sub(middle, spot(third))
        line = cs[third[0]]
        return [_off(middle, line), geom.dot(geom.sub(q, p), _way(line))]
    two = cs[b[0]]
    if kind == "tangent" and a[1] and b[1]:
        return [*geom.sub(spot(a), spot(b)), geom.cross2(_along(one, a[1]), _along(two, b[1]))]
    if kind == "tangent":
        if one["type"] == two["type"] == "line":
            return [_off(two["start"], one), _off(two["end"], one)]
        if "line" in (one["type"], two["type"]):
            line, arc = (one, two) if one["type"] == "line" else (two, one)
            side = _off(arc["center"], line)
            return [abs(side) - arc["radius"]]
        gap = geom.dist(one["center"], two["center"])
        apart = abs(gap - one["radius"] - two["radius"])
        inside = abs(gap - abs(one["radius"] - two["radius"]))
        if apart < inside:
            return [gap - one["radius"] - two["radius"]]
        return [gap - abs(one["radius"] - two["radius"])]
    if kind == "equal":
        if one["type"] == "line":
            return [geom.dist(one["start"], one["end"]) - geom.dist(two["start"], two["end"])]
        return [one["radius"] - two["radius"]]
    u, v = _way(one), _way(two)
    return [geom.dot(u, v)] if kind == "perpendicular" else [geom.cross2(u, v)]


def _off(p, c: dict) -> float:
    if c["type"] == "line":
        return geom.cross2(_way(c), geom.sub(p, c["start"]))
    return geom.dist(p, c["center"]) - c["radius"]
