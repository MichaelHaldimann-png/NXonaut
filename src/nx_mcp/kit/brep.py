"""OpenCASCADE BREP text (``.brp``, the geometry in a FreeCAD file) read in plain Python.

    model = brep.parse(data)            # bytes of a .brp file
    faces = model.faces()               # oriented faces with their surface and location
    edge = model.edges()[11]            # FreeCAD's "Edge12": same numbering
    volume = model.volume()             # exact integration over the faces, or None

NX reads no BREP, so ``kit/brep_step.py`` writes these shapes as STEP; ``volume`` is what
the rebuilt NX body is compared with. NX-free, and only numbers are read: nothing in the
file is run. ``BrepError`` is raised for a damaged file or geometry not covered here.

Format (``BRepTools::Write``, versions 1 to 3): tables of locations, 2D curves, 3D curves,
polygons, surfaces and triangulations, then the shapes, children first. A shape reference
is an orientation sign, a number counted from the end of the table and a location number.
Curves and surfaces are kept as dicts with ``kind``; every B-spline (Bezier, periodic) is
turned into a clamped one with homogeneous poles, so one evaluator covers them all.
"""

from __future__ import annotations

import bisect
import math
import re
from typing import Any

from nx_mcp.kit import geom

MAX_TOKENS = 40_000_000
IDENTITY = ((1.0, 0.0, 0.0, 0.0), (0.0, 1.0, 0.0, 0.0), (0.0, 0.0, 1.0, 0.0))
KINDS = {"Ve": "vertex", "Ed": "edge", "Wi": "wire", "Fa": "face", "Sh": "shell",
         "So": "solid", "CS": "compsolid", "Co": "compound"}  # fmt: skip
FLAGS = re.compile(r"^[01]{7,8}$")
TWO_PI = 2 * math.pi
ROUND = ("cylinder", "cone", "sphere", "torus")
# Gauss-Legendre nodes and weights on [-1, 1], 8 points.
GAUSS = tuple(
    (s * x, w)
    for x, w in (
        (0.1834346424956498, 0.3626837833783620),
        (0.5255324099163290, 0.3137066458778873),
        (0.7966664774136267, 0.2223810344533745),
        (0.9602898564975363, 0.1012285362903763),
    )
    for s in (-1, 1)
)
# Surface evaluations one volume may cost (a few seconds of Python); beyond it: unknown.
MAX_EVALUATIONS = 1_000_000


class BrepError(ValueError):
    """The BREP text is damaged, or holds geometry this reader does not cover."""


# ---------------------------------------------------------------------------
# Transforms: 3x4 row tuples


def compose(a, b):
    """The transform ``a`` after ``b``."""
    return tuple(
        tuple(
            sum(a[i][k] * b[k][j] for k in range(3)) + (a[i][3] if j == 3 else 0.0)
            for j in range(4)
        )
        for i in range(3)
    )


def apply(m, p):
    """The point ``p`` moved by ``m``."""
    return [m[i][0] * p[0] + m[i][1] * p[1] + m[i][2] * p[2] + m[i][3] for i in range(3)]


def turn(m, v):
    """The vector ``v`` turned (and scaled) by ``m``, without its shift."""
    return [m[i][0] * v[0] + m[i][1] * v[1] + m[i][2] * v[2] for i in range(3)]


def unit(v):
    size = geom.norm(v)
    if not size > 1e-300:
        raise BrepError("a direction has no length")
    return [x / size for x in v]


def determinant(m) -> float:
    return geom.dot(m[0][:3], geom.cross(m[1][:3], m[2][:3]))


def invert(m):
    det = determinant(m)
    if abs(det) < 1e-300:
        raise BrepError("a location is singular")
    r = [
        [
            (m[(j + 1) % 3][(i + 1) % 3] * m[(j + 2) % 3][(i + 2) % 3]
             - m[(j + 1) % 3][(i + 2) % 3] * m[(j + 2) % 3][(i + 1) % 3]) / det
            for j in range(3)
        ]
        for i in range(3)
    ]  # fmt: skip
    return tuple((*row, -sum(row[k] * m[k][3] for k in range(3))) for row in r)


def _close(a, b, tol=1e-7) -> bool:
    return a == b or all(abs(a[i][j] - b[i][j]) <= tol for i in range(3) for j in range(4))


# ---------------------------------------------------------------------------
# B-splines: clamped flat knots, homogeneous poles


def _insert(poles, flat, p, u):
    """One knot ``u`` inserted (Boehm)."""
    k = bisect.bisect_right(flat, u) - 1
    out = []
    for i in range(len(poles) + 1):
        if i <= k - p:
            out.append(poles[i])
        elif i > k:
            out.append(poles[i - 1])
        else:
            span = flat[i + p] - flat[i]
            a = (u - flat[i]) / span if span > 0 else 0.0
            out.append([a * x + (1 - a) * y for x, y in zip(poles[i], poles[i - 1], strict=True)])
    return out, flat[: k + 1] + [u] + flat[k + 1 :]


def _count(flat, u, tol) -> int:
    return sum(1 for f in flat if abs(f - u) <= tol)


def clamp(poles, flat, p, a, b):
    """``(poles, flat)`` of the piece on [``a``, ``b``], clamped at both ends."""
    tol = 1e-10 * max(1.0, abs(a), abs(b), flat[-1] - flat[0])
    flat = [a if abs(f - a) <= tol else b if abs(f - b) <= tol else f for f in flat]
    for u in (a, b):
        while _count(flat, u, 0.0) < p:
            poles, flat = _insert(poles, flat, p, u)
    first = bisect.bisect_right(flat, a) - 1  # the last knot at a
    last = bisect.bisect_left(flat, b)  # the first knot at b
    inner = flat[first + 1 : last]
    poles = poles[first - p : first - p + len(inner) + p + 1]
    if len(poles) != len(inner) + p + 1:
        raise BrepError("a B-spline cannot be trimmed to its edge")
    return poles, [a] * (p + 1) + inner + [b] * (p + 1)


def _flat(knots, mults, p, periodic, count):
    """``(flat knots, how often the poles repeat, first pole)``: a periodic spline is
    written out over three periods so any piece of it can be cut."""
    if not periodic:
        flat = [k for k, m in zip(knots, mults, strict=True) for _ in range(m)]
        if len(flat) != count + p + 1:
            raise BrepError("a B-spline's knots and poles do not fit")
        return flat
    period = knots[-1] - knots[0]
    one = [k for k, m in zip(knots[:-1], mults[:-1], strict=True) for _ in range(m)]
    if len(one) != count or period <= 0:
        raise BrepError("a periodic B-spline's knots and poles do not fit")
    return [k + n * period for n in range(-3, 5) for k in one]


def _periodic_poles(poles, mults, p, n_flat):
    """The poles of ``_flat``'s written-out periodic spline. OCC: pole 1 starts at the flat
    knot ``p + 1 - mults[0]`` places before the first knot's last copy."""
    count = len(poles)
    shift = mults[0] - p - 1  # flat index (within one period) where pole 0's support starts
    return [poles[(i - shift) % count] for i in range(n_flat - p - 1)]


def spline(poles, knots, mults, p, periodic):
    """The clamped B-spline dict of OCC's (periodic) data."""
    flat = _flat(knots, mults, p, periodic, len(poles))
    made: dict[str, Any] = {"kind": "bspline", "degree": p, "period": 0.0}
    if periodic:
        poles = _periodic_poles(poles, mults, p, len(flat))
        made["period"] = knots[-1] - knots[0]
        made["wide"] = (poles, flat)
    made["poles"], made["flat"] = clamp(poles, flat, p, knots[0], knots[-1])
    return made


def cut(curve, a, b):
    """The B-spline ``curve`` cut to [``a``, ``b``] (a periodic one also across its seam)."""
    poles, flat = curve["poles"], curve["flat"]
    lo, hi = flat[0], flat[-1]
    tol = 1e-9 * max(1.0, abs(lo), abs(hi))
    if curve["period"]:
        turns = math.floor((a - lo + tol) / curve["period"])
        a, b = a - turns * curve["period"], b - turns * curve["period"]
        poles, flat = curve["wide"]
    else:
        a, b = max(a, lo), min(b, hi)
    if not b > a:
        raise BrepError("an edge has no length on its B-spline")
    poles, flat = clamp(poles, flat, curve["degree"], a, b)
    return {"kind": "bspline", "degree": curve["degree"], "period": 0.0, "poles": poles,
            "flat": flat}  # fmt: skip


def _basis(flat, p, count, u):
    """``(first pole, values, derivatives)`` of the non-zero basis functions at ``u``."""
    u = min(max(u, flat[p]), flat[count])
    k = min(bisect.bisect_right(flat, u, p, count + 1) - 1, count - 1)
    while flat[k] == flat[k + 1] and k > p:
        k -= 1
    n = [1.0]
    lower = n
    for d in range(1, p + 1):
        lower, out = n, [0.0] * (d + 1)
        for r in range(d):
            left, right = flat[k + 1 + r - d], flat[k + 1 + r]
            t = n[r] / (right - left) if right > left else 0.0
            out[r] += (right - u) * t
            out[r + 1] += (u - left) * t
        n = out
    der = [0.0] * (p + 1)
    for r in range(p):  # from the degree p-1 functions
        span = flat[k + 1 + r] - flat[k + 1 + r - p]
        t = p * lower[r] / span if span > 0 else 0.0
        der[r] -= t
        der[r + 1] += t
    return k - p, n, der


def _wrap(u, flat, period):
    if period:
        lo = flat[0]
        if u < lo or u > flat[-1]:
            u = lo + (u - lo) % period
    return u


def _divide(h, dh):
    """Point and derivative from homogeneous ones."""
    w = h[-1]
    p = [x / w for x in h[:-1]]
    return p, [(dx - x * dh[-1]) / w for dx, x in zip(dh[:-1], p, strict=True)]


# ---------------------------------------------------------------------------
# Evaluation


def curve_at(c, t):
    """``(point, derivative)`` of a curve (2D or 3D) at parameter ``t``."""
    kind = c["kind"]
    if kind == "line":
        return geom.add(c["origin"], geom.scale(c["dir"], t)), c["dir"]
    if kind in ("circle", "ellipse", "parabola", "hyperbola"):
        r1, r2 = c["r1"], c["r2"]
        if kind == "parabola":  # r1: focal length
            x, y, dx, dy = t * t / (4 * r1), t, t / (2 * r1), 1.0
        elif kind == "hyperbola":
            x, y = r1 * math.cosh(t), r2 * math.sinh(t)
            dx, dy = r1 * math.sinh(t), r2 * math.cosh(t)
        else:
            x, y = r1 * math.cos(t), r2 * math.sin(t)
            dx, dy = -r1 * math.sin(t), r2 * math.cos(t)
        p = [o + x * a + y * b for o, a, b in zip(c["origin"], c["x"], c["y"], strict=True)]
        return p, [dx * a + dy * b for a, b in zip(c["x"], c["y"], strict=True)]
    if kind == "bspline":
        poles, flat = c["poles"], c["flat"]
        first, n, d = _basis(flat, c["degree"], len(poles), _wrap(t, flat, c["period"]))
        dims = range(len(poles[0]))
        near = poles[first : first + len(n)]
        h = [sum(a * q[i] for a, q in zip(n, near, strict=True)) for i in dims]
        dh = [sum(a * q[i] for a, q in zip(d, near, strict=True)) for i in dims]
        return _divide(h, dh)
    raise BrepError(f"a curve of type {kind} is not supported")


def surface_at(s, u, v):
    """``(point, d/du, d/dv)`` of a surface."""
    kind = s["kind"]
    if kind == "plane":
        p = [o + u * a + v * b for o, a, b in zip(s["origin"], s["x"], s["y"], strict=True)]
        return p, s["x"], s["y"]
    if kind == "extrusion":
        p, du = curve_at(s["curve"], u)
        return geom.add(p, geom.scale(s["dir"], v)), du, s["dir"]
    if kind == "revolution":
        q, dq = curve_at(s["curve"], v)
        rel = geom.sub(q, s["origin"])
        return (geom.add(s["origin"], _spin(rel, s["z"], u)),
                _spin(geom.cross(s["z"], rel), s["z"], u), _spin(dq, s["z"], u))  # fmt: skip
    if kind == "bspline_surface":
        pu, pv = s["pu"], s["pv"]
        rows = s["poles"]
        fu, nu, du = _basis(s["fu"], pu, len(rows), _wrap(u, s["fu"], s["period_u"]))
        fv, nv, dv = _basis(s["fv"], pv, len(rows[0]), _wrap(v, s["fv"], s["period_v"]))
        h, hu, hv = [0.0] * 4, [0.0] * 4, [0.0] * 4
        for i, (a, da) in enumerate(zip(nu, du, strict=True)):
            row = rows[fu + i]
            for j, (b, db) in enumerate(zip(nv, dv, strict=True)):
                q = row[fv + j]
                ab, dab, adb = a * b, da * b, a * db
                for k in range(4):
                    h[k] += ab * q[k]
                    hu[k] += dab * q[k]
                    hv[k] += adb * q[k]
        p, pu_ = _divide(h, hu)
        return p, pu_, _divide(h, hv)[1]
    cu, su = math.cos(u), math.sin(u)
    r = s.get("radius", 0.0)
    if kind == "cylinder":
        rho, z, drho, dz = r, v, 0.0, 1.0
    elif kind == "cone":
        drho, dz = math.sin(s["angle"]), math.cos(s["angle"])
        rho, z = r + v * drho, v * dz
    elif kind == "sphere":
        rho, z, drho, dz = r * math.cos(v), r * math.sin(v), -r * math.sin(v), r * math.cos(v)
    elif kind == "torus":
        m = s["minor"]
        rho, z, drho, dz = r + m * math.cos(v), m * math.sin(v), -m * math.sin(v), m * math.cos(v)
    else:
        raise BrepError(f"a surface of type {kind} is not supported")
    o, x, y, ax = s["origin"], s["x"], s["y"], s["z"]
    radial = [cu * a + su * b for a, b in zip(x, y, strict=True)]
    p = [o[i] + rho * radial[i] + z * ax[i] for i in range(3)]
    around = [rho * (cu * y[i] - su * x[i]) for i in range(3)]
    return p, around, [drho * radial[i] + dz * ax[i] for i in range(3)]


def _spin(v, axis, angle):
    c, s = math.cos(angle), math.sin(angle)
    k = geom.dot(axis, v) * (1 - c)
    w = geom.cross(axis, v)
    return [v[i] * c + w[i] * s + axis[i] * k for i in range(3)]


def moved_curve(c, m):
    """``c`` moved by the transform ``m`` (also mirrored or scaled)."""
    if m == IDENTITY:
        return c
    out = dict(c)
    if c["kind"] == "bspline":
        out["poles"] = _moved_poles(c["poles"], m)
        if "wide" in c:
            out["wide"] = (_moved_poles(c["wide"][0], m), c["wide"][1])
        return out
    out["origin"] = apply(m, c["origin"])
    for key in ("dir", "x", "y"):
        if key in c:
            out[key] = turn(m, c[key])
    return out


def _moved_poles(poles, m):
    out = []
    for q in poles:
        w = q[3]
        out.append([m[i][0] * q[0] + m[i][1] * q[1] + m[i][2] * q[2] + m[i][3] * w
                    for i in range(3)] + [w])  # fmt: skip
    return out


def moved_surface(s, m):
    if m == IDENTITY:
        return s
    out = dict(s)
    if s["kind"] == "bspline_surface":
        out["poles"] = [_moved_poles(row, m) for row in s["poles"]]
        return out
    if "origin" in s:
        out["origin"] = apply(m, s["origin"])
    for key in ("dir", "x", "y", "z"):
        if key in s:
            out[key] = turn(m, s[key])
    if s["kind"] == "revolution" and determinant(m) < 0:
        out["z"] = geom.scale(out["z"], -1.0)  # a mirrored turn runs the other way
    for key in ("curve", "basis"):
        if key in s:
            move = moved_curve if key == "curve" else moved_surface
            out[key] = move(s[key], m)
    return out


# ---------------------------------------------------------------------------
# Reading


class _Tokens:
    def __init__(self, text: str) -> None:
        self.items = text.split()
        self.at = 0
        if len(self.items) > MAX_TOKENS:
            raise BrepError("the shape is too large")

    def next(self) -> str:
        try:
            item = self.items[self.at]
        except IndexError:
            raise BrepError("the shape ends too early") from None
        self.at += 1
        return item

    def peek(self) -> str:
        return self.items[self.at] if self.at < len(self.items) else ""

    def whole(self) -> int:
        item = self.next()
        try:
            return int(item)
        except ValueError:
            raise BrepError(f"expected a whole number, found {item[:20]!r}") from None

    def count(self) -> int:
        n = self.whole()
        if not 0 <= n <= len(self.items):
            raise BrepError("a table length does not fit the file")
        return n

    def number(self) -> float:
        item = self.next()
        try:
            value = float(item)
        except ValueError:
            raise BrepError(f"expected a number, found {item[:20]!r}") from None
        if not math.isfinite(value):
            raise BrepError("a number is not finite")
        return value

    def floats(self, n) -> list[float]:
        return [self.number() for _ in range(n)]

    def table(self, name: str) -> int:
        word = self.next()
        if word != name:
            raise BrepError(f"expected the {name} table, found {word[:20]!r}")
        return self.count()


def _homogeneous(q, w):
    return [x * w for x in q] + [w]


def _read_curve(t: _Tokens, dim: int, depth: int = 0) -> dict:
    if depth > 8:
        raise BrepError("curves are nested too deep")
    kind = t.whole()
    if kind == 1:
        return {"kind": "line", "origin": t.floats(dim), "dir": t.floats(dim)}
    if kind in (2, 3, 4, 5):
        origin = t.floats(dim)
        if dim == 3:
            t.floats(3)  # the axis: x and y carry the direction
        x, y = t.floats(dim), t.floats(dim)
        r1 = t.number()
        r2 = t.number() if kind in (3, 5) else r1
        name = {2: "circle", 3: "ellipse", 4: "parabola", 5: "hyperbola"}[kind]
        return {"kind": name, "origin": origin, "x": x, "y": y, "r1": r1, "r2": r2}
    if kind == 6:
        rational, degree = t.whole(), t.count()
        poles = [_homogeneous(t.floats(dim), t.number() if rational else 1.0)
                 for _ in range(degree + 1)]  # fmt: skip
        return spline(poles, [0.0, 1.0], [degree + 1] * 2, degree, False)
    if kind == 7:
        rational, periodic = t.whole(), t.whole()
        degree, n_poles, n_knots = t.count(), t.count(), t.count()
        poles = [_homogeneous(t.floats(dim), t.number() if rational else 1.0)
                 for _ in range(n_poles)]  # fmt: skip
        knots, mults = _knots(t, n_knots)
        return spline(poles, knots, mults, degree, bool(periodic))
    if kind == 8:
        t.floats(2)
        return _read_curve(t, dim, depth + 1)
    if kind == 9:
        t.number()
        if dim == 3:
            t.floats(3)
        _read_curve(t, dim, depth + 1)
        return {"kind": "offset"}
    raise BrepError(f"unknown curve type {kind}")


def _knots(t: _Tokens, n: int):
    if n < 2:
        raise BrepError("a B-spline has no knots")
    knots, mults = [], []
    for _ in range(n):
        knots.append(t.number())
        mults.append(t.count())
    if any(b <= a for a, b in zip(knots, knots[1:], strict=False)) or min(mults) < 1:
        raise BrepError("a B-spline's knots do not rise")
    return knots, mults


def _read_surface(t: _Tokens, depth: int = 0) -> dict:
    if depth > 8:
        raise BrepError("surfaces are nested too deep")
    kind = t.whole()
    if kind in (1, 2, 3, 4, 5):
        s: dict[str, Any] = {
            "origin": t.floats(3),
            "z": t.floats(3),
            "x": t.floats(3),
            "y": t.floats(3),
        }
        s["kind"] = {1: "plane", 2: "cylinder", 3: "cone", 4: "sphere", 5: "torus"}[kind]
        if kind > 1:
            s["radius"] = t.number()
        if kind == 3:
            s["angle"] = t.number()
        if kind == 5:
            s["minor"] = t.number()
        return s
    if kind == 6:
        d = t.floats(3)
        return {"kind": "extrusion", "dir": d, "curve": _read_curve(t, 3, depth + 1)}
    if kind == 7:
        origin, axis = t.floats(3), t.floats(3)
        curve = _read_curve(t, 3, depth + 1)
        return {"kind": "revolution", "origin": origin, "z": axis, "curve": curve}
    if kind == 8:
        rational = t.whole() | t.whole()
        pu, pv = t.count(), t.count()
        poles = [[_homogeneous(t.floats(3), t.number() if rational else 1.0)
                  for _ in range(pv + 1)] for _ in range(pu + 1)]  # fmt: skip
        ends = [0.0, 1.0]
        return _spline_surface(poles, pu, pv, (ends, [pu + 1] * 2, 0), (ends, [pv + 1] * 2, 0))
    if kind == 9:
        rational = t.whole() | t.whole()
        per_u, per_v = t.whole(), t.whole()
        pu, pv, nu, nv, ku, kv = (t.count() for _ in range(6))
        poles = [[_homogeneous(t.floats(3), t.number() if rational else 1.0)
                  for _ in range(nv)] for _ in range(nu)]  # fmt: skip
        u = (*_knots(t, ku), per_u)
        v = (*_knots(t, kv), per_v)
        return _spline_surface(poles, pu, pv, u, v)
    if kind == 10:
        t.floats(4)
        return _read_surface(t, depth + 1)
    if kind == 11:
        distance = t.number()
        return {"kind": "offset", "distance": distance, "basis": _read_surface(t, depth + 1)}
    raise BrepError(f"unknown surface type {kind}")


def _spline_surface(poles, pu, pv, u, v) -> dict:
    """Both directions clamped: along v row by row, along u column by column."""
    rows = [spline(row, v[0], v[1], pv, bool(v[2])) for row in poles]
    fv, period_v = rows[0]["flat"], rows[0]["period"]
    grid = [r["poles"] for r in rows]
    cols = [spline(list(col), u[0], u[1], pu, bool(u[2])) for col in zip(*grid, strict=True)]
    return {"kind": "bspline_surface", "pu": pu, "pv": pv, "fu": cols[0]["flat"], "fv": fv,
            "period_u": cols[0]["period"], "period_v": period_v,
            "poles": [list(row) for row in zip(*(c["poles"] for c in cols), strict=True)]}  # fmt: skip


def _read_locations(t: _Tokens) -> list:
    out: list = [IDENTITY]
    m: Any
    for _ in range(t.table("Locations")):
        kind = t.whole()
        if kind == 1:
            v = t.floats(12)
            m = (tuple(v[0:4]), tuple(v[4:8]), tuple(v[8:12]))
            if abs(abs(determinant(m)) - 1) > 1e-6:  # radii would not follow
                raise BrepError("a scaled location is not supported")
            out.append(m)
            continue
        if kind != 2:
            raise BrepError(f"unknown location type {kind}")
        m = IDENTITY
        while True:
            index = t.whole()
            if index == 0:
                break
            power = t.whole()
            if not 0 < index < len(out) or abs(power) > 1000:
                raise BrepError("a location refers to a later one")
            base = out[index] if power > 0 else invert(out[index])
            for _ in range(abs(power)):
                m = compose(base, m)
        out.append(m)
    return out


def parse(data: bytes) -> Model:
    """The shape of a ``.brp`` file. Raises :class:`BrepError`."""
    if data[:20].lstrip().startswith(b"Open CASCADE Binary") or b"\0" in data[:200]:
        raise BrepError("binary BREP is not supported")
    text = data.decode("latin-1")
    head = re.search(r"CASCADE Topology V([0-9]+)[^\n]*\n", text[:500])
    if head is None:
        raise BrepError("no 'CASCADE Topology' header")
    version = int(head.group(1))
    if not 1 <= version <= 3:
        raise BrepError(f"BREP version {version} is not supported")
    t = _Tokens(text[head.end() :])
    locations = _read_locations(t)
    curves2 = [_read_curve(t, 2) for _ in range(t.table("Curve2ds"))]
    curves3 = [_read_curve(t, 3) for _ in range(t.table("Curves"))]
    for _ in range(t.table("Polygon3D")):
        n, params = t.count(), t.whole()
        t.floats(1 + 3 * n + (n if params else 0))
    for _ in range(t.table("PolygonOnTriangulations")):
        n = t.count()
        t.floats(n)
        t.next()  # "p"
        t.number()
        if t.whole():
            t.floats(n)
    surfaces = [_read_surface(t) for _ in range(t.table("Surfaces"))]
    for _ in range(t.table("Triangulations")):
        nodes, triangles, uv = t.count(), t.count(), t.whole()
        normals = t.whole() if version >= 3 else 0
        t.floats(1 + 3 * nodes + (2 * nodes if uv else 0) + 3 * triangles)
        t.floats(3 * nodes if normals else 0)
    shapes = [_read_shape(t, version) for _ in range(t.table("TShapes"))]
    root = _read_ref(t, t.next())
    return Model(locations, curves2, curves3, surfaces, shapes, root)


def _read_ref(t: _Tokens, item: str):
    if len(item) < 2 or item[0] not in "+-ie" or not item[1:].isdigit():
        raise BrepError(f"expected a shape reference, found {item[:20]!r}")
    return item[0], int(item[1:]), t.whole()


def _read_shape(t: _Tokens, version: int) -> dict:
    word = t.next()
    kind = KINDS.get(word)
    if kind is None:
        raise BrepError(f"unknown shape type {word[:20]!r}")
    s: dict[str, Any] = {"kind": kind}
    if kind == "vertex":
        t.number()
        s["point"] = t.floats(3)
        while not FLAGS.match(t.peek()):  # points on curves and surfaces: not needed
            t.next()
    elif kind == "edge":
        _read_edge(t, s, version)
    elif kind == "face":
        t.whole()
        t.number()
        s["surface"], s["loc"] = t.whole(), t.whole()
        while not FLAGS.match(t.peek()):  # "2 <triangulation>"
            t.next()
    if not FLAGS.match(t.next()):
        raise BrepError("a shape has no flags")
    subs = []
    while (item := t.next()) != "*":
        subs.append(_read_ref(t, item))
    s["subs"] = subs
    return s


def _read_edge(t: _Tokens, s: dict, version: int) -> None:
    t.number()
    t.whole()
    t.whole()
    s["degenerated"] = bool(t.whole())
    s["curve"], s["pcurves"], s["smooth"] = None, [], False
    while True:
        kind = t.whole()
        if kind == 0:
            return
        if kind == 1:
            index, loc = t.whole(), t.whole()
            s["curve"] = (index, loc, t.number(), t.number())
        elif kind in (2, 3):
            first = t.whole()
            second = None
            if kind == 3:  # "4CN": the second curve and the continuity run together
                match = re.match(r"^([0-9]+)(C[0-3N]|G[12])?$", t.next())
                if match is None:
                    raise BrepError("a seam edge is damaged")
                second = int(match.group(1))
                if match.group(2) is None:
                    t.next()
            surface, loc = t.whole(), t.whole()
            span = (t.number(), t.number())
            if version == 2:
                t.floats(8 if kind == 3 else 4)
            s["pcurves"].append((first, second, surface, loc, *span))
        elif kind == 4:
            smooth = t.next()
            t.floats(4)
            s["smooth"] = s["smooth"] or smooth != "C0"
        elif kind == 5:
            t.floats(2)
        elif kind == 6:
            t.floats(3)
        elif kind == 7:
            t.floats(4)
        else:
            raise BrepError(f"unknown edge record {kind}")


# ---------------------------------------------------------------------------
# The model


def _joined(outer: str, inner: str) -> str:
    if inner in "ie":
        return inner
    if outer in "ie":
        return outer
    return inner if outer == "+" else ("-" if inner == "+" else "+")


class Model:
    """A shape with its tables; ``placed`` gives the same shape elsewhere."""

    def __init__(self, locations, curves2, curves3, surfaces, shapes, root) -> None:
        self.locations, self.curves2, self.curves3 = locations, curves2, curves3
        self.surfaces, self.shapes, self.root = surfaces, shapes, root
        self.base: Any = IDENTITY
        for n, s in enumerate(shapes, 1):  # children come first: no cycles, no holes
            for _sign, index, loc in s["subs"]:
                if not len(shapes) - n + 1 < index <= len(shapes) or not self._has_loc(loc):
                    raise BrepError("a shape refers to one that is not there")
        if not 1 <= root[1] <= len(shapes) or not self._has_loc(root[2]):
            raise BrepError("the root shape is not there")

    def _has_loc(self, loc: int) -> bool:
        return 0 <= loc < len(self.locations)

    def _shape(self, index: int) -> dict:
        return self.shapes[len(self.shapes) - index]

    def placed(self, m) -> Model:
        """This shape under a further transform ``m``."""
        other = Model.__new__(Model)
        other.__dict__.update(self.__dict__)
        other.base = compose(m, self.base)
        return other

    def _root(self):
        sign, index, loc = self.root
        return sign, index, compose(self.base, self.locations[loc])

    def _children(self, node):
        sign, index, m = node
        for s, i, loc in self._shape(index)["subs"]:
            yield _joined(sign, s), i, compose(m, self.locations[loc]) if loc else m

    def walk(self, kind: str, node=None):
        """Every occurrence ``(sign, index, transform)`` of ``kind``, depth first."""
        stack = [node or self._root()]
        while stack:
            item = stack.pop()
            if self._shape(item[1])["kind"] == kind:
                yield item
            else:
                stack.extend(reversed(list(self._children(item))))

    # -- parts ---------------------------------------------------------------------

    @staticmethod
    def key(node):
        """Equal for two occurrences of the same shape at the same place."""
        return node[1], tuple(round(v, 7) + 0.0 for row in node[2] for v in row)

    def edges(self) -> list[dict]:
        """The edges in FreeCAD's order (``Edge1`` first), each once (``edge``)."""
        seen, out = set(), []
        for node in self.walk("edge"):
            k = self.key(node)
            if k not in seen:
                seen.add(k)
                out.append(self.edge(node))
        return out

    def edge(self, node) -> dict:
        """``{"key", "sign", "curve", "first", "last", "smooth", "seam", "degenerated",
        "vertices", "node"}``; ``curve`` is placed, None where the edge has none."""
        s = self._shape(node[1])
        out: dict[str, Any] = {"key": self.key(node), "sign": node[0], "curve": None, "node": node,
               "smooth": s["smooth"], "degenerated": s["degenerated"],
               "seam": any(p[1] is not None for p in s["pcurves"])}  # fmt: skip
        ends: dict = {}
        for child in self._children(("+", node[1], node[2])):
            if child[0] in "+-":
                ends.setdefault(child[0], child)
        out["vertices"] = (ends.get("+"), ends.get("-"))
        if s["curve"] is not None and not s["degenerated"]:
            index, loc, first, last = s["curve"]
            if index:
                m = compose(node[2], self._location(loc))
                out["curve"] = moved_curve(self._entry(self.curves3, index), m)
                out["first"], out["last"] = first, last
        return out

    def _location(self, loc):
        if not self._has_loc(loc):
            raise BrepError("a location is not there")
        return self.locations[loc]

    @staticmethod
    def _entry(table, index):
        if not 1 <= index <= len(table):
            raise BrepError("a curve or surface is not there")
        return table[index - 1]

    def point(self, vertex) -> list[float]:
        return apply(vertex[2], self._shape(vertex[1])["point"])

    def middle(self, edge) -> list[float] | None:
        """The point halfway along the edge's parameter range."""
        if edge["curve"] is None:
            return None
        return curve_at(edge["curve"], (edge["first"] + edge["last"]) / 2)[0]

    def face(self, node) -> dict:
        """``{"sign", "surface", "wires": [[edge, ...]], "node"}``, the surface placed."""
        s = self._shape(node[1])
        m = compose(node[2], self._location(s["loc"]))
        surface = moved_surface(self._entry(self.surfaces, s["surface"]), m)
        wires = [[self.edge(e) for e in self.walk("edge", w)] for w in self.walk("wire", node)]
        return {"sign": node[0], "surface": surface, "wires": wires, "node": node,
                "index": s["surface"], "at": m}  # fmt: skip

    def faces(self, node=None) -> list[dict]:
        return [self.face(n) for n in self.walk("face", node)]

    def solids(self) -> list:
        return list(self.walk("solid"))

    def vertices(self) -> list[list[float]]:
        return [self.point(v) for v in self.walk("vertex")]

    # -- volume ----------------------------------------------------------------------

    def volume(self) -> float | None:
        """The solids' volume, None when it cannot be integrated (unsupported or too
        large a surface). Exact up to rounding for planes, cylinders, cones, spheres and
        tori; the divergence theorem, face by face, over each face's own boundary."""
        budget = [MAX_EVALUATIONS]
        try:
            total = 0.0
            for solid in self.solids():
                faces = self.faces(solid)
                pivot = next((p for p in map(self.point, self.walk("vertex", solid))), [0.0] * 3)
                total += sum(self._flux(f, pivot, budget) for f in faces)
        except BrepError:
            return None
        except (ArithmeticError, ValueError):
            return None
        return abs(total)

    def _flux(self, face, pivot, budget) -> float:
        """A third of the flux of ``p - pivot`` out of the face."""
        s = face["surface"]
        if s["kind"] == "plane":
            return self._plane_flux(face, pivot)
        breaks_u = _breaks(s)
        turning = s["kind"] != "bspline_surface"
        total = 0.0
        for wire in face["wires"]:
            for e in wire:
                if e["sign"] not in "+-":
                    continue
                pcurve, first, last = self.face_curve(face, e)
                way = 1.0 if e["sign"] == face["sign"] else -1.0
                part = 0.0
                for a, b in _pieces(pcurve, first, last, turning):
                    for x, w in GAUSS:
                        t = (a + b) / 2 + (b - a) / 2 * x
                        (u, v), (_du, dv) = curve_at(pcurve, t)
                        if dv:
                            inner = _along_u(s, breaks_u, u, v, pivot, budget)
                            part += w * (b - a) / 2 * dv * inner
                total += way * part
        return total / 3 * (1.0 if face["sign"] == "+" else -1.0)

    def face_curve(self, face, e):
        """The edge's 2D curve on the face (of a seam: the side this occurrence is)."""
        found = None
        for first, second, surface, loc, a, b in self._shape(e["node"][1])["pcurves"]:
            if surface != face["index"]:
                continue
            found = (first, second, a, b)
            if _close(compose(e["node"][2], self._location(loc)), face["at"]):
                break
        if found is None:
            raise BrepError("an edge has no curve on its face")
        first, second, a, b = found
        backwards = e["sign"] != face["sign"]
        index = second if second is not None and backwards else first
        return self._entry(self.curves2, index), a, b

    def _plane_flux(self, face, pivot) -> float:
        s = face["surface"]
        normal = geom.cross(s["x"], s["y"])
        normal = unit(normal)
        height = geom.dot(geom.sub(s["origin"], pivot), normal)
        x = unit(s["x"])
        y = geom.cross(normal, x)
        area = 0.0
        for wire in face["wires"]:
            for e in wire:
                if e["curve"] is None or e["sign"] not in "+-":
                    continue
                way = 1.0 if e["sign"] == face["sign"] else -1.0
                for a, b in _pieces(e["curve"], e["first"], e["last"]):
                    for g, w in GAUSS:
                        p, d = curve_at(e["curve"], (a + b) / 2 + (b - a) / 2 * g)
                        r = geom.sub(p, s["origin"])
                        area += (way * w * (b - a) / 4
                                 * (geom.dot(r, x) * geom.dot(d, y)
                                    - geom.dot(r, y) * geom.dot(d, x)))  # fmt: skip
        return area * height / 3 * (1.0 if face["sign"] == "+" else -1.0)


def _pieces(c, a, b, turning=False):
    """[a, b] split where the curve is not smooth or turns far; ``turning``: a 2D curve on
    a surface of revolution, whose coordinates are angles."""
    cuts = [a, b]
    if c["kind"] == "bspline":
        inner = sorted(set(c["flat"]))
        shifts = [0.0]
        if c["period"]:
            shifts = [n * c["period"] for n in range(-3, 4)]
        cuts += [k + n for n in shifts for k in inner if a < k + n < b]
    elif c["kind"] in ("circle", "ellipse"):
        n = max(1, math.ceil((b - a) / (math.pi / 3)))
        cuts += [a + (b - a) * i / n for i in range(1, n)]
    elif c["kind"] == "offset":
        raise BrepError("offset curves are not supported")
    elif turning and c["kind"] == "line":
        far = max(abs(x) for x in c["dir"]) * (b - a)
        n = min(24, max(1, math.ceil(far / (math.pi / 3))))
        cuts += [a + (b - a) * i / n for i in range(1, n)]
    cuts = sorted(set(cuts))
    return list(zip(cuts, cuts[1:], strict=False))


def _breaks(s) -> list[float] | None:
    """Where the surface is not smooth along u; None: turn-like, split by angle."""
    if s["kind"] == "bspline_surface":
        inner = sorted(set(s["fu"]))
        if s["period_u"]:
            return sorted({k + n * s["period_u"] for n in (-2, -1, 0, 1, 2) for k in inner})
        return inner
    if s["kind"] == "extrusion":
        c = s["curve"]
        return sorted(set(c["flat"])) if c["kind"] == "bspline" else None
    if s["kind"] == "offset":
        raise BrepError("offset surfaces are not supported")
    return None


def _round_along_u(s, u, v, pivot) -> float:
    """``_along_u`` in closed form for a cylinder, cone, sphere or torus."""
    r = s["radius"]
    c, sn = math.cos(v), math.sin(v)
    if s["kind"] == "cylinder":
        rho, z, drho, dz = r, v, 0.0, 1.0
    elif s["kind"] == "cone":
        drho, dz = math.sin(s["angle"]), math.cos(s["angle"])
        rho, z = r + v * drho, v * dz
    elif s["kind"] == "sphere":
        rho, z, drho, dz = r * c, r * sn, -r * sn, r * c
    else:
        m = s["minor"]
        rho, z, drho, dz = r + m * c, m * sn, -m * sn, m * c
    q = geom.sub(s["origin"], pivot)
    swept = geom.dot(q, s["x"]) * math.sin(u) + geom.dot(q, s["y"]) * (1 - math.cos(u))
    hand = 1.0 if geom.dot(geom.cross(s["x"], s["y"]), s["z"]) > 0 else -1.0
    axial = geom.dot(q, s["z"]) + z
    return hand * rho * (dz * (swept + rho * u) - drho * axial * u)


def _along_u(s, breaks, u, v, pivot, budget) -> float:
    """The integral over u, from a fixed start to ``u``, of (p - pivot) . (pu x pv)."""
    if s["kind"] in ROUND:
        return _round_along_u(s, u, v, pivot)
    if breaks is None:
        n = max(1, math.ceil(abs(u) / (math.pi / 3)))
        cuts = [u * i / n for i in range(n + 1)]
    else:
        start = breaks[len(breaks) // 2]
        low, high = min(start, u), max(start, u)
        cuts = [low, *[k for k in breaks if low < k < high], high]
        if u < start:
            cuts.reverse()
    total = 0.0
    for a, b in zip(cuts, cuts[1:], strict=False):
        budget[0] -= len(GAUSS)
        if budget[0] < 0:
            raise BrepError("the surface is too large to integrate")
        for x, w in GAUSS:
            p, pu, pv = surface_at(s, (a + b) / 2 + (b - a) / 2 * x, v)
            total += w * (b - a) / 2 * geom.dot(geom.sub(p, pivot), geom.cross(pu, pv))
    return total
