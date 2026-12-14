"""Planes and circular holes of a triangle mesh (STL), in pure Python (no NX).

For a reference mesh such as a 3D-print STL whose hole positions a native model must
match::

    triangles = mesh.read_stl(data)              # [(a, b, c)] vertex tuples, file units
    found = mesh.analyse(triangles, tol=0.05)    # {"planes": [...], "holes": [...], ...}

- Planes: triangles grouped by their plane (unit normal within ``ANGLE_TOL``, offset
  ``n . p`` within ``tol``), largest area first. One row per plane equation: separate
  faces on one plane are one row.
- Circles: the closed boundary loops of each plane's triangles (edges one triangle of
  the plane uses) that are round: at least ``MIN_SEGMENTS`` vertices, every vertex within
  ``max(tol, 2 % of r)`` of the fitted radius. The largest loop of a plane is its outer
  edge, never a hole.
- Holes: circles of one diameter whose centres lie on one line along the planes' normal
  are one hole (``depth`` the distance between its first and last plane, e.g. the wall
  of a sheet); a circle seen on one plane only has no depth.

A loop around a boss looks like a hole loop in the plane it stands on: ``holes`` lists
round openings and bosses alike (``kind`` is not told apart).
"""

from __future__ import annotations

import math
import re
import struct

ANGLE_TOL = 1e-3  # normals closer than this (radians, about 0.06 deg) are one plane
MIN_SEGMENTS = 8  # a tessellated circle has at least this many sides
MAX_TRIANGLES = 2_000_000


def read_stl(data: bytes) -> list[tuple]:
    """The triangles of a binary or ASCII STL, as three ``(x, y, z)`` tuples each."""
    if len(data) >= 84:
        count = struct.unpack_from("<I", data, 80)[0]
        if len(data) == 84 + 50 * count:
            if count > MAX_TRIANGLES:
                raise ValueError(f"the STL has {count} triangles; at most {MAX_TRIANGLES}")
            out = []
            for i in range(count):
                v = struct.unpack_from("<12f", data, 84 + 50 * i)
                out.append((v[3:6], v[6:9], v[9:12]))
            return out
    if data[:512].lstrip().lower().startswith(b"solid"):
        number = r"([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)"
        found = re.findall(r"\bvertex\s+" + r"\s+".join([number] * 3), data.decode("latin-1"),
                           re.IGNORECASE)  # fmt: skip
        points = [tuple(float(c) for c in m) for m in found]
        if len(points) % 3:
            raise ValueError("the ASCII STL has a facet without three vertices")
        if len(points) // 3 > MAX_TRIANGLES:
            raise ValueError(f"the STL has {len(points) // 3} triangles; at most {MAX_TRIANGLES}")
        return [tuple(points[i : i + 3]) for i in range(0, len(points), 3)]
    raise ValueError("not an STL file (size does not match its triangle count, no 'solid')")


def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _norm(a):
    return math.sqrt(_dot(a, a))


def _round(values, step):
    return (
        tuple(round(v, 12) for v in values) if step <= 0 else tuple(round(v / step) for v in values)
    )


class _Plane:
    def __init__(self, normal, offset):
        self.normal, self.offset = normal, offset
        self.area = 0.0
        self.moment = [0.0, 0.0, 0.0]
        self.triangles: list[tuple] = []  # welded vertex keys


def analyse(triangles, *, tol: float = 0.05, min_area: float = 0.0, limit: int = 50) -> dict:
    """``{"triangles", "min", "max", "planes", "holes"}`` of a mesh (see the module)."""
    weld = max(tol / 10, 1e-6)
    keys: dict[tuple, int] = {}
    points: list[tuple] = []

    def key(p) -> int:
        k = _round(p, weld)
        if k not in keys:
            keys[k] = len(points)
            points.append(tuple(float(c) for c in p))
        return keys[k]

    planes: dict[tuple, _Plane] = {}
    by_normal: dict[tuple, list[tuple]] = {}
    for a, b, c in triangles:
        n = _cross(_sub(b, a), _sub(c, a))
        length = _norm(n)
        if length <= 1e-12:
            continue
        n = (n[0] / length, n[1] / length, n[2] / length)
        area = length / 2
        offset = _dot(n, a)
        plane = _find_plane(planes, by_normal, n, offset, tol)
        plane.area += area
        centre = ((a[0] + b[0] + c[0]) / 3, (a[1] + b[1] + c[1]) / 3, (a[2] + b[2] + c[2]) / 3)
        for k in range(3):
            plane.moment[k] += centre[k] * area
        plane.triangles.append((key(a), key(b), key(c)))
    if not points:
        return {"triangles": 0, "min": None, "max": None, "planes": [], "holes": []}
    low = [min(p[k] for p in points) for k in range(3)]
    high = [max(p[k] for p in points) for k in range(3)]
    ordered = sorted(planes.values(), key=lambda p: -p.area)
    rows: list[dict] = []
    circles: list[tuple] = []
    for plane in ordered:
        if plane.area < min_area or len(plane.triangles) < 2:
            continue
        index = len(rows)
        rows.append({
            "normal": _clean(plane.normal),
            "offset": _clean([plane.offset])[0],
            "area": plane.area,
            "centroid": _clean([m / plane.area for m in plane.moment]),
            "triangles": len(plane.triangles),
        })  # fmt: skip
        circles += [(index, plane, c) for c in _circles(plane, points, tol)]
    holes = _holes(circles, tol)
    return {
        "triangles": len(triangles),
        "min": low,
        "max": high,
        "planes": rows[:limit],
        "plane_count": len(rows),
        "holes": holes[: max(limit, 200)],
        "hole_count": len(holes),
    }


def _find_plane(planes, by_normal, n, offset, tol) -> _Plane:
    """The plane of ``n`` (unit) and ``offset``, made when none is close enough."""
    bucket = _round(n, 0.01)
    for near in _neighbours(bucket):
        for plane_key in by_normal.get(near, ()):
            plane = planes[plane_key]
            if _dot(plane.normal, n) >= math.cos(ANGLE_TOL) and abs(plane.offset - offset) <= tol:
                return plane
    plane_key = (bucket, round(offset / max(tol, 1e-9)), len(planes))
    planes[plane_key] = _Plane(n, offset)
    by_normal.setdefault(bucket, []).append(plane_key)
    return planes[plane_key]


def _neighbours(bucket):
    x, y, z = bucket
    return [(x + i, y + j, z + k) for i in (-1, 0, 1) for j in (-1, 0, 1) for k in (-1, 0, 1)]


def _clean(values):
    return [0.0 if abs(v) < 1e-12 else float(v) for v in values]


def _loops(triangles) -> list[list[int]]:
    """Closed boundary loops (vertex indexes) of a triangle set: its edges one triangle uses."""
    count: dict[tuple, int] = {}
    directed: dict[int, list[int]] = {}
    for a, b, c in triangles:
        for u, v in ((a, b), (b, c), (c, a)):
            if u == v:
                continue
            k = (min(u, v), max(u, v))
            count[k] = count.get(k, 0) + 1
    for a, b, c in triangles:
        for u, v in ((a, b), (b, c), (c, a)):
            if u != v and count[(min(u, v), max(u, v))] == 1:
                directed.setdefault(u, []).append(v)
    loops, used = [], set()
    for start in list(directed):
        for first in directed[start]:
            if (start, first) in used:
                continue
            loop, u, v = [start], start, first
            used.add((u, v))
            while v != start and len(loop) < 100000:
                loop.append(v)
                nxt = [w for w in directed.get(v, ()) if (v, w) not in used]
                if not nxt:
                    break
                u, v = v, nxt[0]
                used.add((u, v))
            if v == start and len(loop) >= 3:
                loops.append(loop)
    return loops


def _circles(plane, points, tol) -> list[dict]:
    """Round boundary loops of one plane (its outer edge left out)."""
    loops = _loops(plane.triangles)
    if len(loops) < 2:
        return []
    n = plane.normal
    helper = (1.0, 0.0, 0.0) if abs(n[0]) < 0.9 else (0.0, 1.0, 0.0)
    u = _cross(n, helper)
    u = tuple(c / _norm(u) for c in u)
    v = _cross(n, u)
    flat = []
    for loop in loops:
        xy = [(_dot(points[i], u), _dot(points[i], v)) for i in loop]
        area = (
            abs(
                sum(
                    x0 * y1 - x1 * y0
                    for (x0, y0), (x1, y1) in zip(xy, xy[1:] + xy[:1], strict=True)
                )
            )
            / 2
        )
        flat.append((area, loop, xy))
    flat.sort(key=lambda f: -f[0])
    out = []
    for _area, loop, xy in flat[1:]:  # the largest loop is the plane's outer edge
        if len(loop) < MIN_SEGMENTS:
            continue
        cx = sum(p[0] for p in xy) / len(xy)
        cy = sum(p[1] for p in xy) / len(xy)
        radii = [math.hypot(p[0] - cx, p[1] - cy) for p in xy]
        r = sum(radii) / len(radii)
        if r <= 0 or max(abs(x - r) for x in radii) > max(tol, 0.02 * r):
            continue
        centre = tuple(n[k] * plane.offset + u[k] * cx + v[k] * cy for k in range(3))
        # A tessellated circle's vertices lie on the true circle: its edges cut inside it.
        out.append({"centre": centre, "diameter": 2 * r, "segments": len(loop)})
    return out


def _holes(circles, tol) -> list[dict]:
    """Circles of one diameter on one axis (along their planes' normal) as one hole."""
    holes: list[dict] = []
    for index, plane, circle in circles:
        n = plane.normal
        for hole in holes:
            if abs(abs(_dot(hole["axis"], n)) - 1) > 1e-3:
                continue
            if abs(hole["diameter"] - circle["diameter"]) > max(tol, 0.02 * circle["diameter"]):
                continue
            d = _sub(circle["centre"], hole["centre"])
            along = _dot(d, hole["axis"])
            off = _sub(d, tuple(c * along for c in hole["axis"]))
            if _norm(off) > max(tol, 0.02 * circle["diameter"]):
                continue
            hole["planes"].append(index)
            hole["_along"].append(along)
            break
        else:
            holes.append({
                "centre": circle["centre"],
                "axis": n,
                "diameter": circle["diameter"],
                "planes": [index],
                "_along": [0.0],
                "segments": circle["segments"],
            })  # fmt: skip
    out = []
    for hole in holes:
        along = hole.pop("_along")
        row = {
            "centre": _clean(hole["centre"]),
            "axis": _clean(hole["axis"]),
            "diameter": hole["diameter"],
            "planes": hole["planes"],
            "segments": hole["segments"],
        }
        if len(along) > 1:
            row["depth"] = max(along) - min(along)
        out.append(row)
    out.sort(key=lambda h: (h["planes"][0], h["centre"]))
    return out
