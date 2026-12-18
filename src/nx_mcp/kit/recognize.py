"""Reverse engineering: recognise a dumb solid (STEP, Parasolid: no feature history) and
plan its rebuild as native, fully constrained NX features.

    faces = recognize.read_faces(tx, body)      # NX side: face type, axis, edges
    shape = recognize.recognise(faces)          # pure: turned or prismatic, else Unsupported
    steps = recognize.plan(shape)               # nx_run_batch steps (sketch .. feature)

Two shapes are recognised, the ones most imported parts are made of:

- ``turned``: every face is a plane across one axis, or a cylinder, cone or torus about
  it, and every edge a circle about it. The faces are segments of one half-profile in
  (axial, radial) coordinates; the profile closes along the axis. Rebuilt as one sketch
  revolved once (the project's modelling rule for shafts).
- ``prismatic``: one direction where every face is a plane along it, a cylinder along it
  or one of two end caps across it. The lower cap's edges are the profile (outer loop,
  inner loops, circles). Rebuilt as one sketch extruded.

Fillets (a torus in a profile, an arc between two lines of a cap) come back as sharp
corners and are listed in ``blends`` for ``nx_create_blend`` after the rebuild; an arc
between parallel lines (a slot end) or a cross hole is refused with the faces that do not
fit. The sketch is fully constrained: the first vertex fixed, lines along the sketch axes
horizontal or vertical, and one driving dimension from the fixed vertex for every other
x and y position (circles: their centre and diameter).

Coordinates are part units. The face records are plain dicts so the planner runs without
NX: ``{"type", "point", "dir", "radius", "minor", "edges": [facts.edge rows]}``.
"""

from __future__ import annotations

import math

from nx_mcp.kit import geom

PLANE, CYLINDER, CONE, SPHERE, TORUS = 22, 16, 17, 18, 19
AXIAL = (CYLINDER, CONE, TORUS)
TYPE_NAMES = {PLANE: "plane", CYLINDER: "cylinder", CONE: "cone", SPHERE: "sphere", TORUS: "torus"}
# Sketch planes and their frames (as nx_create_sketch's principal placements).
PLANES = {
    "xy": ([1.0, 0.0, 0.0], [0.0, 1.0, 0.0]),
    "xz": ([1.0, 0.0, 0.0], [0.0, 0.0, 1.0]),
    "yz": ([0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
}
DIRECTIONS = ([1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0])
ANGLE_TOL = 1e-6  # |sin| of the angle between directions taken as parallel
CHUNK = 50  # items per sketch constraint/dimension call


class Unsupported(Exception):
    """The body is not a shape the planner rebuilds; ``faces`` are the indices that do not
    fit (into the body's face list)."""

    def __init__(self, message: str, faces=(), stage: int = 0):
        super().__init__(message)
        self.faces = sorted(set(faces))
        self.stage = stage  # how far the fit got: the furthest names the best reason


# ---------------------------------------------------------------------------
# NX side


def read_faces(tx, body) -> list[dict]:
    """The face records of ``body`` (module doc); a face or edge NX cannot describe gets
    type 0 or kind ``other`` (the planner then refuses it)."""
    from nx_mcp.kit import facts

    out = []
    for face in body.GetFaces():
        try:
            data = tx.uf.Modeling.AskFaceData(face.Tag)
            rec = {
                "type": int(data[0]),
                "point": [float(v) for v in data[1]],
                "dir": [float(v) for v in data[2]],
                "radius": float(data[4]),
                "minor": float(data[5]),
            }
        except Exception:  # noqa: BLE001 - a face UF cannot describe
            rec = {"type": 0, "point": [0.0] * 3, "dir": [0.0] * 3, "radius": 0.0, "minor": 0.0}
        edges = []
        for edge in face.GetEdges():
            try:
                edges.append(facts.edge(tx, edge))
            except Exception:  # noqa: BLE001 - an edge the evaluator cannot read
                edges.append({"kind": "other", "start": [0.0] * 3, "end": [0.0] * 3})
        rec["edges"] = edges
        out.append(rec)
    return out


# ---------------------------------------------------------------------------
# Pure geometry helpers


def _tol(faces) -> float:
    pts = [e[k] for f in faces for e in f["edges"] for k in ("start", "end")]
    if not pts:
        return 1e-6
    span = max(max(p[i] for p in pts) - min(p[i] for p in pts) for i in range(3))
    return max(1e-6, span * 1e-6)


def _parallel(a, b) -> bool:
    na, nb = geom.norm(a), geom.norm(b)
    if na < 1e-12 or nb < 1e-12:
        return False
    return geom.norm(geom.cross(a, b)) / (na * nb) <= ANGLE_TOL * 100


def _perpendicular(a, b) -> bool:
    na, nb = geom.norm(a), geom.norm(b)
    if na < 1e-12 or nb < 1e-12:
        return False
    return abs(geom.dot(a, b)) / (na * nb) <= ANGLE_TOL * 100


def _off_axis(p, a, d) -> float:
    v = geom.sub(p, a)
    return geom.norm(geom.sub(v, geom.scale(d, geom.dot(v, d))))


def _key(p, tol):
    return tuple(round(v / (tol * 10)) for v in p)


def _intersect(p0, p1, q0, q1):
    """Intersection of the lines p0-p1 and q0-q1 (2D), or None when parallel."""
    r, s = geom.sub(p1, p0), geom.sub(q1, q0)
    den = r[0] * s[1] - r[1] * s[0]
    if abs(den) <= 1e-12 * max(1.0, geom.norm(r) * geom.norm(s)):
        return None
    t = ((q0[0] - p0[0]) * s[1] - (q0[1] - p0[1]) * s[0]) / den
    return [p0[0] + t * r[0], p0[1] + t * r[1]]


def _collinear(a, b, c, tol) -> bool:
    ab, ac = geom.sub(b, a), geom.sub(c, a)
    length = geom.norm(ac)
    return length > 0 and abs(ab[0] * ac[1] - ab[1] * ac[0]) / length <= tol


def _plane_of(d):
    """``(name, x_axis, y_axis, normal)`` of a principal sketch plane containing ``d``."""
    for name, (x0, y0) in PLANES.items():
        n = geom.cross(x0, y0)
        if _perpendicular(d, n):
            return name, geom.unit(d), geom.cross(n, geom.unit(d)), n
    return None


def _across(d):
    """``(name, x_axis, y_axis, normal)`` of the principal sketch plane across ``d``."""
    for name, (x0, y0) in PLANES.items():
        n = geom.cross(x0, y0)
        if _parallel(d, n):
            return name, x0, y0, n
    return None


# ---------------------------------------------------------------------------
# Profiles: segments -> closed loops -> sharp polygons


def _sharpen(segs, tol, blends, where):
    """Replace each fillet segment (``kind`` ``arc``) between two lines by the lines'
    corner; ``blends`` gets its radius and corner. Then merge collinear lines. ``segs`` is
    one closed loop in order: ``[{"kind", "a", "b", "radius", "face"}]``; returns the
    polygon's points."""
    segs = [dict(s) for s in segs]
    n = len(segs)
    if all(s["kind"] == "arc" for s in segs):
        raise Unsupported("A loop made only of arcs (not a circle) cannot be rebuilt",
                          [s["face"] for s in segs])  # fmt: skip
    for i, s in enumerate(segs):
        if s["kind"] != "arc":
            continue
        prev, nxt = segs[(i - 1) % n], segs[(i + 1) % n]
        if prev["kind"] == "arc" or nxt["kind"] == "arc":
            raise Unsupported("Two fillets meet: rebuild of chained arcs is not supported",
                              [s["face"]])  # fmt: skip
        corner = _intersect(prev["a"], prev["b"], nxt["a"], nxt["b"])
        if corner is None:
            raise Unsupported(
                "An arc joins parallel lines (a slot end or full round): not supported yet",
                [s["face"]],
            )
        prev["b"], nxt["a"] = corner, corner
        blends.append({"radius": s["radius"], "corner": where(corner), "face": s["face"]})
    pts = [s["a"] for s in segs if s["kind"] != "arc"]
    changed = True
    while changed and len(pts) > 3:
        changed = False
        for i in range(len(pts)):
            a, b, c = pts[i - 1], pts[i], pts[(i + 1) % len(pts)]
            if _collinear(a, b, c, tol) or geom.dist(a, b) <= tol:
                del pts[i]
                changed = True
                break
    if len(pts) < 3:
        raise Unsupported("The profile collapses to fewer than 3 corners")
    return pts


def _loops(segs, tol):
    """Chain segments (``a``, ``b`` 2D ends) into closed loops; Unsupported otherwise."""
    left = list(segs)
    loops = []
    while left:
        first = left.pop(0)
        loop = [first]
        start, end = _key(first["a"], tol), _key(first["b"], tol)
        while end != start:
            for i, s in enumerate(left):
                if _key(s["a"], tol) == end:
                    nxt = s
                elif _key(s["b"], tol) == end:
                    nxt = {**s, "a": s["b"], "b": s["a"], "flipped": not s.get("flipped")}
                else:
                    continue
                del left[i]
                loop.append(nxt)
                end = _key(nxt["b"], tol)
                break
            else:
                raise Unsupported("The profile does not close", [s["face"] for s in loop])
        loops.append(loop)
    return loops


# ---------------------------------------------------------------------------
# Turned parts


def _turned(faces, tol):
    axial = [f for f in faces if f["type"] in AXIAL]
    if not axial:
        raise Unsupported("No cylinder, cone or torus face: not a turned part")
    d = geom.unit(axial[0]["dir"])
    a = list(axial[0]["point"])
    bad, segs = [], []
    for i, f in enumerate(faces):
        kind = f["type"]
        if kind in AXIAL:
            if not _parallel(f["dir"], d) or _off_axis(f["point"], a, d) > tol * 10:
                bad.append(i)
                continue
        elif kind != PLANE or not _parallel(f["dir"], d):
            bad.append(i)
            continue
        rings: dict = {}
        for e in f["edges"]:
            if _seam(e, a, d, tol):
                continue  # a face split in halves: its seam lines
            ok = (
                e.get("kind") == "arc"
                and e.get("normal") is not None
                and _parallel(e["normal"], d)
                and _off_axis(e["center"], a, d) <= tol * 10
            )
            if not ok:
                break
            ring = (geom.dot(geom.sub(e["center"], a), d), float(e["radius"]))
            rings[_key(ring, tol)] = ring
        else:
            seg = _turned_segment(kind, f, a, d, list(rings.values()), tol)
            if seg is not None:
                segs.append({**seg, "face": i})
                continue
        bad.append(i)
    unique: dict = {}
    for s in segs:  # halves of a split face give the same segment
        unique.setdefault(frozenset((_key(s["a"], tol), _key(s["b"], tol))), s)
    segs = list(unique.values())
    if bad:
        raise Unsupported(
            "Not a turned part: faces that are not planes across the axis, coaxial "
            "cylinders/cones/tori with circular edges (cross holes, flats, keyways)",
            bad,
        )
    on_axis = sorted({_key((z, 0.0), tol): [z, 0.0] for s in segs for z, r in (s["a"], s["b"])
                      if abs(r) <= tol * 10}.values())  # fmt: skip
    if len(on_axis) % 2:
        raise Unsupported("The profile meets the axis an odd number of times")
    for k in range(0, len(on_axis), 2):
        segs.append({"kind": "line", "a": on_axis[k], "b": on_axis[k + 1], "face": -1})
    loops = _loops(segs, tol)
    if len(loops) != 1:
        raise Unsupported(f"The half-profile has {len(loops)} loops: one solid of revolution "
                          "has one")  # fmt: skip
    plane = _plane_of(d)
    if plane is None:
        raise Unsupported("The turning axis lies in no principal plane (XY, XZ, YZ)")
    name, x_axis, y_axis, _n = plane
    blends: list = []

    def where(p):
        return [round(v, 6) for v in geom.add(a, geom.add(geom.scale(x_axis, p[0]),
                                                         geom.scale(y_axis, p[1])))]  # fmt: skip

    pts = _first(_sharpen(loops[0], tol, blends, where), lambda p: (abs(p[1]) > tol * 10, p))
    return {
        "kind": "turned",
        "plane": name,
        "origin": a,
        "x_axis": x_axis,
        "axis": {"origin": a, "direction": d},
        "loops": [pts],
        "circles": [],
        "blends": blends,
        "tol": tol,
    }


def _seam(e, a, d, tol) -> bool:
    """A straight edge along the axis (a cylinder's seam) or radial in a plane across it
    (an end face's seam): it adds no profile segment."""
    if e.get("kind") != "line":
        return False
    v = geom.sub(e["end"], e["start"])
    if geom.norm(v) <= tol:
        return True
    if _parallel(v, d):
        return True
    if not _perpendicular(v, d):
        return False
    # radial: the line points at the axis
    p = geom.sub(e["start"], a)
    radial = geom.sub(p, geom.scale(d, geom.dot(p, d)))
    return geom.norm(radial) <= tol * 10 or _parallel(v, radial)


def _turned_segment(kind, f, a, d, rings, tol):
    """One half-profile segment ``{"kind", "a", "b"}`` in (axial, radial) of a face."""
    rings = sorted(rings)
    if kind == PLANE:
        z = geom.dot(geom.sub(f["point"], a), d)
        if any(abs(rz - z) > tol * 10 for rz, _ in rings):
            return None
        rs = sorted(r for _, r in rings)
        if len(rs) == 1:
            return {"kind": "line", "a": [z, 0.0], "b": [z, rs[0]]}
        if len(rs) == 2:
            return {"kind": "line", "a": [z, rs[0]], "b": [z, rs[1]]}
        return None
    if len(rings) != 2:
        return None  # a cone to its apex or a closed torus: not supported
    (z0, r0), (z1, r1) = rings
    if kind == CYLINDER and abs(r0 - r1) > tol * 10:
        return None
    if kind == TORUS:
        return {"kind": "arc", "a": [z0, r0], "b": [z1, r1], "radius": f.get("minor", 0.0)}
    return {"kind": "line", "a": [z0, r0], "b": [z1, r1]}


# ---------------------------------------------------------------------------
# Prismatic parts


def _prismatic(faces, tol):
    tried = [geom.unit(d) for d in DIRECTIONS]
    for f in faces:
        if f["type"] == PLANE and geom.norm(f["dir"]) > 1e-12:
            u = geom.unit(f["dir"])
            if not any(_parallel(u, t) for t in tried):
                tried.append(u)
    best: Unsupported | None = None
    for d in tried:
        try:
            return _prismatic_along(faces, d, tol)
        except Unsupported as error:
            if best is None or (-error.stage, len(error.faces)) < (-best.stage, len(best.faces)):
                best = error
    raise best or Unsupported("No extrusion direction fits")


def _prismatic_along(faces, d, tol):
    plane = _across(d)
    if plane is None:
        raise Unsupported("The extrusion direction is no principal axis", range(len(faces)))
    name, x0, y0, n = plane
    bad, caps = [], {}
    for i, f in enumerate(faces):
        if f["type"] == PLANE and _parallel(f["dir"], n):
            level = geom.dot(f["point"], n)
            caps.setdefault(round(level / (tol * 10)), []).append((level, i))
        elif (f["type"] == PLANE and _perpendicular(f["dir"], n)) or (
            f["type"] == CYLINDER and _parallel(f["dir"], n)
        ):
            continue
        else:
            bad.append(i)
    if bad:
        raise Unsupported("Faces that are not along one extrusion direction", bad)
    if len(caps) != 2:
        raise Unsupported(f"{len(caps)} levels of end faces: steps and pockets need more than "
                          "one extrude", [i for v in caps.values() for _, i in v], 1)  # fmt: skip
    (_lo_key, lo), (_hi_key, hi) = sorted(caps.items())
    try:
        return _cap_profile(faces, lo, hi, plane, tol)
    except Unsupported as error:
        error.stage = 2  # the direction fits; its end face does not
        raise


def _cap_profile(faces, lo, hi, plane, tol):
    name, x0, y0, n = plane
    low, high = lo[0][0], hi[0][0]
    segs, circles = [], []
    for _, i in lo:
        for e in faces[i]["edges"]:
            two = [[geom.dot(e[k], x0), geom.dot(e[k], y0)] for k in ("start", "end")]
            if e.get("kind") == "line":
                segs.append({"kind": "line", "a": two[0], "b": two[1], "face": i})
            elif e.get("kind") == "arc" and e.get("closed"):
                c = [geom.dot(e["center"], x0), geom.dot(e["center"], y0)]
                circles.append({"center": c, "radius": float(e["radius"])})
            elif e.get("kind") == "arc":
                segs.append({"kind": "arc", "a": two[0], "b": two[1],
                             "radius": float(e["radius"]), "face": i})  # fmt: skip
            else:
                raise Unsupported("The end face has a spline or other edge", [i])
    blends: list = []
    origin = geom.scale(n, low)

    def where(p):
        return [round(v, 6) for v in geom.add(origin, geom.add(geom.scale(x0, p[0]),
                                                              geom.scale(y0, p[1])))]  # fmt: skip

    loops = [_sharpen(loop, tol, blends, where) for loop in _loops(segs, tol)] if segs else []
    if not loops and not circles:
        raise Unsupported("The end face has no edges", [i for _, i in lo])
    # outer loop first (the largest), so the fixed vertex is on the outline
    loops.sort(key=lambda pts: -abs(_area(pts)))
    loops = [_first(pts, lambda p: (p[0], p[1])) for pts in loops]
    return {
        "kind": "prismatic",
        "plane": name,
        "origin": origin,
        "x_axis": x0,
        "direction": n,
        "length": high - low,
        "loops": loops,
        "circles": circles,
        "blends": blends,
        "tol": tol,
    }


def _first(pts, key):
    """``pts`` rotated (order kept) so the point with the smallest ``key`` comes first."""
    k = min(range(len(pts)), key=lambda i: key(pts[i]))
    return pts[k:] + pts[:k]


def _area(pts) -> float:
    return 0.5 * sum(
        pts[i][0] * pts[(i + 1) % len(pts)][1] - pts[(i + 1) % len(pts)][0] * pts[i][1]
        for i in range(len(pts))
    )


def recognise(faces) -> dict:
    """The shape of a body from its face records: ``turned`` or ``prismatic`` (module doc).
    Raises :class:`Unsupported` naming the reason of the closer fit and its faces."""
    if not faces:
        raise Unsupported("The body has no faces")
    tol = _tol(faces)
    errors = []
    for attempt in (_turned, _prismatic):
        try:
            return attempt(faces, tol)
        except Unsupported as error:
            errors.append(error)
    best = min(errors, key=lambda e: len(e.faces) or math.inf)
    raise Unsupported("; ".join(str(e) for e in errors), best.faces)


# ---------------------------------------------------------------------------
# The plan: nx_run_batch steps


def _r(v, digits: int = 6) -> float:
    """``v`` rounded for a step's arguments (keeps the plan short and readable)."""
    return round(float(v), digits)


def _chunks(items):
    return [items[i : i + CHUNK] for i in range(0, len(items), CHUNK)]


class _Groups:
    """Union-find of vertex coordinates joined by horizontal or vertical lines."""

    def __init__(self):
        self.up: dict = {}

    def find(self, v):
        self.up.setdefault(v, v)
        while self.up[v] != v:
            self.up[v] = self.up[self.up[v]]
            v = self.up[v]
        return v

    def join(self, a, b) -> bool:
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return False
        self.up[rb] = ra
        return True


def _constrain(shape):
    """``(curves, constraints, dimensions)`` of the shape's sketch: one closed polyline per
    loop, one circle per circle; rows are numbered in that order (a closed polyline of n
    points gives n lines, line j from point j to point j+1)."""
    tol = shape["tol"]
    curves, cons, dims = [], [], []
    verts = []  # (ref point, [x, y])
    lines = []  # (row, vertex a, vertex b)
    row = 0
    for pts in shape["loops"]:
        curves.append({"type": "polyline", "points": [[_r(x), _r(y)] for x, y in pts],
                       "closed": True})  # fmt: skip
        base = len(verts)
        for j, p in enumerate(pts):
            verts.append(({"curve": f"$0.data.curves.{row + j}", "point": "start"}, p))
        for j in range(len(pts)):
            lines.append((row + j, base + j, base + (j + 1) % len(pts)))
        row += len(pts)
    centres = []
    for c in shape["circles"]:
        curves.append({"type": "circle", "center": [_r(v) for v in c["center"]],
                       "radius": _r(c["radius"])})  # fmt: skip
        ref = f"$0.data.curves.{row}"
        centres.append(len(verts))
        verts.append(({"curve": ref, "point": "center"}, c["center"]))
        dims.append({"kind": "diameter", "first": ref, "value": _r(2 * c["radius"])})
        row += 1
    gx, gy = _Groups(), _Groups()
    for i in range(len(verts)):
        gx.find(i), gy.find(i)
    for line, va, vb in lines:
        (xa, ya), (xb, yb) = verts[va][1], verts[vb][1]
        ref = f"$0.data.curves.{line}"
        if abs(ya - yb) <= tol and gy.join(va, vb):
            cons.append({"type": "horizontal", "curves": [ref]})
        elif abs(xa - xb) <= tol and gx.join(va, vb):
            cons.append({"type": "vertical", "curves": [ref]})
    anchor = 0
    cons.insert(0, {"type": "fixed", "points": [verts[anchor][0]]})
    for axis, groups, kind in ((0, gx, "horizontal"), (1, gy, "vertical")):
        root = groups.find(anchor)
        reps = {}
        for i in range(len(verts)):
            reps.setdefault(groups.find(i), i)
        far = [i for r, i in reps.items()
               if r != root and abs(verts[i][1][axis] - verts[anchor][1][axis]) > tol]  # fmt: skip
        for r, i in reps.items():
            if r == root:
                continue
            gap = abs(verts[i][1][axis] - verts[anchor][1][axis])
            src = anchor
            if gap <= tol:  # level with the fixed vertex: measure from another position
                if not far:
                    raise Unsupported("The profile has no extent to dimension")
                src = far[0]
                gap = abs(verts[i][1][axis] - verts[src][1][axis])
            dims.append({"kind": kind, "first": verts[src][0], "second": verts[i][0],
                         "value": _r(gap)})  # fmt: skip
    return curves, cons, dims


def plan(shape, name: str | None = None) -> list[dict]:
    """The ``nx_run_batch`` steps that rebuild ``shape``: the sketch with its curves,
    constraints and dimensions, finish, then the revolve or extrude (the last step)."""
    curves, cons, dims = _constrain(shape)
    placement = {
        "principal": shape["plane"],
        "origin": [_r(v) for v in shape["origin"]],
        "x_axis": [_r(v) for v in shape["x_axis"]],
    }
    sketch_args: dict = {"placement": placement, "curves": curves}
    if name:
        sketch_args["name"] = name
    steps = [{"tool": "nx_create_sketch", "arguments": sketch_args}]
    for chunk in _chunks(cons):
        steps.append({"tool": "nx_create_sketch_constraints",
                      "arguments": {"sketch": "$0.data.sketch", "constraints": chunk}})  # fmt: skip
    for chunk in _chunks(dims):
        steps.append({"tool": "nx_create_sketch_dimensions",
                      "arguments": {"sketch": "$0.data.sketch", "dimensions": chunk}})  # fmt: skip
    steps.append({"tool": "nx_finish_sketch", "arguments": {"sketch": "$0.data.sketch"}})
    if shape["kind"] == "turned":
        axis = {k: [_r(v) for v in shape["axis"][k]] for k in ("origin", "direction")}
        steps.append({"tool": "nx_create_revolve",
                      "arguments": {"sketch": "$0.data.sketch", "axis": axis}})  # fmt: skip
    else:
        steps.append({"tool": "nx_create_extrude", "arguments": {
            "sketch": "$0.data.sketch", "end": _r(shape["length"]),
            "direction": [_r(v) for v in shape["direction"]]}})  # fmt: skip
    return steps
