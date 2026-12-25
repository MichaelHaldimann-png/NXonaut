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
- ``prismatic``: a part milled along a principal direction, from one end or both: every
  face is a wall along it (plane or cylinder), a cap across it, a hole or a chamfer between
  a cap and a wall, and every point of the outline has one column of material (no
  undercut). Rebuilt as the base face's outline (with its through cut-outs) extruded
  through the part, one subtracting extrude per floor level (pockets, steps, islands) from
  that floor up and per ceiling level (recesses from the base side) from the base to it.
  Of the two ends the one with the larger outline is the base; of the directions, the one
  whose base outline is largest.
- Holes along the direction with a drill point, countersink or counterbore (coaxial
  concave cylinders and cones with the flat floors between them) become one half-profile
  revolved and subtracted each; a plain cylinder stays a circle in the sketches. Round
  cross holes (concave full cylinders along another principal axis), in turned parts too,
  become circle cuts along their axis over the face's extent.

Fillets (a torus in a profile, an arc between two lines of a cap) and chamfers between a
cap and a wall come back as sharp corners and are listed (``blends``, ``chamfers``) for
``nx_create_blend`` / ``nx_create_chamfer`` after the rebuild. A half circle between two
parallel lines of a cap (a slot end) stays an arc in the sketch, its ends joined to them. A
chamfer on a corner or freeform is refused with the faces that do not fit. Each sketch is fully constrained: the first vertex fixed, lines along the sketch
axes horizontal or vertical, and one driving dimension from the fixed vertex for every
other x and y position (circles: their centre and diameter).

Face records also carry ``box`` (UF face box), ``sense`` (UF norm_dir: -1 for a concave,
inward-facing cylinder or cone) and each edge its ``tag`` (shared edges match faces up).

Coordinates are part units. The face records are plain dicts so the planner runs without
NX: ``{"type", "point", "dir", "radius", "minor", "edges": [facts.edge rows]}``.
"""

from __future__ import annotations

import math

from nx_mcp.kit import geom
from nx_mcp.kit.step_faces import box_points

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
INLINE = 100  # curves, constraints or dimensions nx_create_sketch takes in one call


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
                "box": [float(v) for v in data[3]],
                "radius": float(data[4]),
                "minor": float(data[5]),
                "sense": int(data[6]),
            }
        except Exception:  # noqa: BLE001 - a face UF cannot describe
            rec = {"type": 0, "point": [0.0] * 3, "dir": [0.0] * 3, "radius": 0.0, "minor": 0.0}
        edges = []
        for edge in face.GetEdges():
            try:
                row = facts.edge(tx, edge)
            except Exception:  # noqa: BLE001 - an edge the evaluator cannot read
                row = {"kind": "other", "start": [0.0] * 3, "end": [0.0] * 3}
            row["tag"] = int(edge.Tag)
            edges.append(row)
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


def _slot_end(prev, arc, tol) -> bool:
    """``arc`` is a half circle from the end of line ``prev`` (a slot end)."""
    chord = math.dist(arc["a"], arc["b"])
    return abs(chord - 2 * arc["radius"]) <= tol * 10 and math.dist(prev["b"], arc["a"]) <= tol * 10


def _sharpen(segs, tol, blends, where, arcs=None):
    """Replace each fillet segment (``kind`` ``arc``) between two lines by the lines'
    corner; ``blends`` gets its radius and corner. Then merge collinear lines. ``segs`` is
    one closed loop in order: ``[{"kind", "a", "b", "radius", "face"}]``; returns the
    polygon's points. With ``arcs`` (a list) a half circle between two parallel lines (a
    slot end) stays an arc: the polygon gets its chord and ``arcs`` the arc."""
    segs = [dict(s) for s in segs]
    n = len(segs)
    if all(s["kind"] == "arc" for s in segs):
        raise Unsupported("A loop made only of arcs (not a circle) cannot be rebuilt",
                          [s["face"] for s in segs])  # fmt: skip
    for s in segs:  # a chamfered edge: the line moves out to the sharp edge
        if s.get("line"):
            p, d = s["line"]
            s["a"], s["b"] = (geom.add(p, geom.scale(d, geom.dot(geom.sub(x, p), d)))
                              for x in (s["a"], s["b"]))  # fmt: skip
    for i, s in enumerate(segs):
        if s["kind"] != "arc":
            continue
        prev, nxt = segs[(i - 1) % n], segs[(i + 1) % n]
        if prev["kind"] == "arc" or nxt["kind"] == "arc":
            raise Unsupported("Two fillets meet: rebuild of chained arcs is not supported",
                              [s["face"]])  # fmt: skip
        corner = _intersect(prev["a"], prev["b"], nxt["a"], nxt["b"])
        if corner is None and arcs is not None and _slot_end(prev, s, tol):
            centre = [(s["a"][0] + s["b"][0]) / 2, (s["a"][1] + s["b"][1]) / 2]
            d = [prev["b"][0] - prev["a"][0], prev["b"][1] - prev["a"][1]]
            k = s["radius"] / math.hypot(*d)
            arcs.append({"a": s["a"], "b": s["b"], "center": centre, "radius": s["radius"],
                         "mid": [centre[0] + d[0] * k, centre[1] + d[1] * k]})  # fmt: skip
            s["kind"] = "chord"
            continue
        if corner is None:
            raise Unsupported(
                "An arc joins parallel lines (a slot end or full round): not supported yet",
                [s["face"]],
            )
        prev["b"], nxt["a"] = corner, corner
        blends.append({"radius": s["radius"], "corner": where(corner), "face": s["face"]})
    straight = [s for s in segs if s["kind"] != "arc"]
    pts = []
    for i, s in enumerate(straight):
        prev = straight[i - 1]
        corner = None
        if s.get("line") or prev.get("line"):  # the moved lines meet in a new corner
            corner = _intersect(prev["a"], prev["b"], s["a"], s["b"])
        pts.append(corner or s["a"])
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
    axes: list = []
    for f in sorted(axial, key=lambda f: -f["radius"]):  # the largest diameter first
        if not any(_parallel(f["dir"], d) and _off_axis(f["point"], a, d) <= tol * 10
                   for a, d in axes):  # fmt: skip
            axes.append((list(f["point"]), geom.unit(f["dir"])))
    best: Unsupported | None = None
    for a, d in axes:
        try:
            return _turned_about(faces, a, d, tol)
        except Unsupported as error:
            if best is None or len(error.faces) < len(best.faces):
                best = error
    raise best or Unsupported("No turning axis fits")


def _milled_face(f, a, d) -> bool:
    """A face a mill cut into the turned body (a flat, a keyway): a plane along the axis, a
    cylinder across it (a keyway's round end) or a plane across it off the axis (a flat's
    end wall: its box does not reach the axis)."""
    if f["type"] == PLANE and _perpendicular(f["dir"], d):
        return True
    if f["type"] == CYLINDER and _perpendicular(f["dir"], d):
        return True
    if f["type"] == PLANE and _parallel(f["dir"], d) and "box" in f:
        lo, hi = f["box"][:3], f["box"][3:]
        reach = 1e-6 * max(1.0, max(abs(v) for v in lo + hi))
        on = geom.sub(a, geom.scale(d, geom.dot(geom.sub(a, f["point"]), d)))  # axis at it
        return not all(lo[k] - reach <= on[k] <= hi[k] + reach for k in range(3))
    return False


def _turned_about(faces, a, d, tol):
    holes, hole_faces, hole_edges = _cross_holes(faces, d, tol)
    milled = {i for i, f in enumerate(faces) if i not in hole_faces and _milled_face(f, a, d)}
    cut_edges = {e.get("tag") for i in milled for e in faces[i]["edges"]} - {None}
    bad, segs = [], []
    for i, f in enumerate(faces):
        if i in hole_faces or i in milled:
            continue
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
            if e.get("tag") in hole_edges or e.get("tag") in cut_edges or _seam(e, a, d, tol):
                continue  # a cross hole's or mill cut's outline, or a seam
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
    for b in blends:  # the fillet's sharp edge is a circle around the axis
        b["around"] = {"origin": list(a), "direction": list(d)}
    base = {
        "op": "revolve",
        "plane": name,
        "origin": a,
        "x_axis": x_axis,
        "axis": {"origin": a, "direction": d},
        "loops": [pts],
        "circles": [],
    }
    cuts = _turn_mill_cuts(faces, milled, a, d, max(r for p in pts for r in p[1:]), tol, blends)
    return {"kind": "turned", "features": [base, *holes, *cuts], "blends": blends, "tol": tol}


def _turn_mill_cuts(faces, milled, a, d, radius, tol, blends):
    """The cuts of flats and keyways: per floor (a plane along the axis facing away from
    it) and level, its outline extruded from the floor out past the turned radius."""
    groups: dict = {}
    for i in sorted(milled):
        f = faces[i]
        if f["type"] != PLANE or not _perpendicular(f["dir"], d):
            continue
        e = geom.unit(f["dir"])
        if geom.dot(geom.sub(f["point"], a), e) <= tol * 10:
            continue  # a keyway's side wall faces across, not out
        if _across(e) is None:
            raise Unsupported("A flat or keyway floor faces no principal direction", [i])
        if geom.dot(geom.sub(f["point"], a), e) >= radius - tol * 10:
            raise Unsupported("A plane along the axis lies outside the turned radius", [i])
        level = geom.dot(f["point"], e)
        key = (tuple(round(v) for v in e), round(level / (tol * 10)))
        groups.setdefault(key, (e, []))[1].append((level, i))
    if milled and not groups:
        raise Unsupported("Faces cut into the turned part without a floor", sorted(milled))
    cuts = []
    for e, members in groups.values():
        name, x0, y0, nplane = _across(e)
        level = members[0][0]
        origin = geom.scale(nplane, geom.dot(faces[members[0][1]]["point"], nplane))

        def where(p, origin=origin, x0=x0, y0=y0):
            return [round(v, 6) for v in geom.add(origin, geom.add(geom.scale(x0, p[0]),
                                                                  geom.scale(y0, p[1])))]  # fmt: skip

        loops, circles, arcs = _region(faces, members, x0, y0, tol, blends, where)
        top = geom.dot(a, e) + radius
        cuts.append({"op": "cut", "plane": name, "origin": origin, "x_axis": x0,
                     "direction": e, "length": top - level, "loops": loops,
                     "circles": circles, "arcs": arcs})  # fmt: skip
    return cuts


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


def _cross_holes(faces, main, tol):
    """``(features, face indices, edge tags)`` of the round holes across ``main``: concave
    full cylinders along a principal axis other than ``main`` (a fillet is a partial
    cylinder, never one). Each becomes a circle cut along its axis over the face's extent."""
    feats, used, edges = [], set(), set()
    for i, f in enumerate(faces):
        if f["type"] != CYLINDER or f.get("sense", 1) >= 0 or "box" not in f:
            continue
        u = geom.unit(f["dir"]) if geom.norm(f["dir"]) > 1e-12 else None
        if u is None or _parallel(u, main):
            continue
        plane = _across(u)
        if plane is None:  # a slanted hole: through the part, on a plane across its axis
            hole = _slanted_hole(faces, f, u, tol)
            if hole is not None:
                feats.append(hole)
                used.add(i)
                edges.update(e.get("tag") for e in f["edges"] if e.get("tag") is not None)
            continue
        name, x0, y0, n = plane
        lo, hi = f["box"][:3], f["box"][3:]
        across = [abs(hi[k] - lo[k]) for k in range(3) if abs(n[k]) < 0.5]
        if min(across) < 2 * f["radius"] * (1 - 1e-3):
            continue  # a partial cylinder: a fillet or a slot end
        low = min(geom.dot(lo, n), geom.dot(hi, n))
        high = max(geom.dot(lo, n), geom.dot(hi, n))
        c = f["point"]
        feats.append({
            "op": "cut",
            "plane": name,
            "origin": geom.scale(n, low),
            "x_axis": x0,
            "direction": n,
            "length": high - low,
            "loops": [],
            "circles": [{"center": [geom.dot(c, x0), geom.dot(c, y0)], "radius": f["radius"]}],
        })  # fmt: skip
        used.add(i)
        edges.update(e.get("tag") for e in f["edges"] if e.get("tag") is not None)
    return feats, used, edges


def _slanted_hole(faces, f, u, tol):
    """A round hole along ``u`` (no main axis) that runs through the part: both its ends are
    closed curves. Its cut is a circle on a plane across ``u``, extruded over the part's
    extent along ``u`` (the plan puts the sketch on a datum plane: ``normal``)."""
    ends = f["edges"]
    if len(ends) != 2 or any(geom.dist(e["start"], e["end"]) > tol * 10 for e in ends):
        return None
    pts = [q for g in faces if g.get("box") for q in (g["box"][:3], g["box"][3:])]
    lo = [min(q[k] for q in pts) for k in range(3)]
    hi = [max(q[k] for q in pts) for k in range(3)]
    span = [geom.dot([(lo, hi)[i][0], (lo, hi)[j][1], (lo, hi)[k][2]], u)
            for i in (0, 1) for j in (0, 1) for k in (0, 1)]  # fmt: skip
    low, high = min(span), max(span)
    base = DIRECTIONS[0] if abs(u[0]) < 0.9 else DIRECTIONS[1]
    x0 = geom.unit(geom.sub(base, geom.scale(u, geom.dot(base, u))))
    y0 = geom.cross(u, x0)
    c = f["point"]
    return {"op": "cut", "plane": "xy", "origin": geom.scale(u, low), "x_axis": x0,
            "normal": u, "direction": u, "length": high - low, "loops": [], "arcs": [],
            "circles": [{"center": [geom.dot(c, x0), geom.dot(c, y0)],
                         "radius": f["radius"]}]}  # fmt: skip


def _prismatic(faces, tol):
    """The best fit over the principal directions and both ends: the build whose base face
    has the largest outline (the sketch on the part's main face)."""
    best: Unsupported | None = None
    fits = []
    for d in DIRECTIONS:
        for sign in (1.0, -1.0):
            try:
                fits.append(_prismatic_along(faces, geom.unit(d), sign, tol))
            except Unsupported as error:
                if best is None or (-error.stage, len(error.faces)) < (
                    -best.stage,
                    len(best.faces),
                ):
                    best = error
    if not fits:
        raise best or Unsupported("No extrusion direction fits")
    shape = max(fits, key=lambda s: s["footprint"])
    del shape["footprint"]
    return shape


def _hole_stacks(faces, n, e, tol):
    """``(features, face indices, axes)`` of the stepped holes along ``n``: coaxial concave
    cylinders and cones (drill points, countersinks) with the flat floors between them
    (counterbores), each rebuilt as one half-profile revolved and subtracted. A plain
    cylinder stays in the profile sketches as a circle."""
    groups: dict = {}
    for i, f in enumerate(faces):
        if f["type"] in (CYLINDER, CONE) and f.get("sense", 1) < 0 and _parallel(f["dir"], n):
            c = f["point"]
            key = _key([geom.dot(c, v) for v in _across_axes(n)], tol)
            groups.setdefault(key, []).append(i)
    feats, used, axes = [], set(), []
    plane = _plane_of(n)
    if plane is None:
        return feats, used, axes
    name, _x, _y, normal = plane
    for members in groups.values():
        kinds = [faces[i]["type"] for i in members]
        if CONE not in kinds and len(members) < 2:
            continue  # a plain hole: a circle in the profiles
        point = faces[members[0]]["point"]
        a = geom.sub(point, geom.scale(e, geom.dot(point, e)))  # on the axis, at level 0
        for i, f in enumerate(faces):  # flat floors between the steps
            if i in members or f["type"] != PLANE or not _parallel(f["dir"], n):
                continue
            rings = [x.get("kind") == "arc" and _off_axis(x["center"], a, e) <= tol * 10
                     for x in f["edges"]]  # fmt: skip
            if rings and all(rings):
                members.append(i)
        segs = []
        for i in members:
            seg = _hole_segment(faces[i], a, e, tol)
            if seg is None:
                raise Unsupported("A stepped hole's face cannot be read", [i])
            segs.append({**seg, "face": i})
        ends = _open_ends(segs, tol)
        if len(ends) != 2:
            raise Unsupported("A stepped hole's faces do not chain", members)
        (z1, r1), (z2, r2) = ends
        for p, q in (([z1, r1], [z1, 0.0]), ([z1, 0.0], [z2, 0.0]), ([z2, 0.0], [z2, r2])):
            if geom.dist(p, q) > tol:
                segs.append({"kind": "line", "a": p, "b": q, "face": -1})
        (loop,) = _loops(segs, tol)
        pts = _first(_sharpen(loop, tol, [], lambda p: p), lambda p: (abs(p[1]) > tol * 10, p))
        feats.append({"op": "revolve_cut", "plane": name, "origin": a, "x_axis": e,
                      "axis": {"origin": a, "direction": e}, "loops": [pts], "circles": []})  # fmt: skip
        used.update(members)
        axes.append(a)
    return feats, used, axes


def _across_axes(n):
    """Two unit vectors across ``n`` (the plane's frame when ``n`` is principal)."""
    plane = _across(n)
    if plane is not None:
        return plane[1], plane[2]
    return geom.frame_from_normal(n)[:2]


def _hole_segment(f, a, e, tol):
    rings: dict = {}
    for x in f["edges"]:
        if _seam(x, a, e, tol):
            continue
        if x.get("kind") != "arc" or _off_axis(x["center"], a, e) > tol * 10:
            return None
        ring = (geom.dot(geom.sub(x["center"], a), e), float(x["radius"]))
        rings[_key(ring, tol)] = ring
    found = sorted(rings.values())
    if f["type"] == CONE and len(found) == 1 and "box" in f:  # a drill point: to its apex
        z, r = found[0]
        lo, hi = f["box"][:3], f["box"][3:]
        ends = [geom.dot(lo, e) - geom.dot(a, e), geom.dot(hi, e) - geom.dot(a, e)]
        apex = max(ends, key=lambda v: abs(v - z))
        return {"kind": "line", "a": [z, r], "b": [apex, 0.0]}
    return _turned_segment(f["type"], f, a, e, found, tol)


def _open_ends(segs, tol):
    count: dict = {}
    where: dict = {}
    for s in segs:
        for p in (s["a"], s["b"]):
            k = _key(p, tol)
            count[k] = count.get(k, 0) + 1
            where[k] = p
    return sorted(where[k] for k, c in count.items() if c == 1)


def _edge_chamfers(faces, n, x0, y0, tol):
    """``(face indices, swaps, chamfers, rounds)`` of the chamfers and fillets between an end
    face and a wall: planes neither along nor across ``n``, or convex cylinders across it,
    whose straight edges are shared (by edge tag) with one end face and one wall. ``swaps``
    maps the end face's edge to the sharp edge's line in sketch coordinates; each chamfer
    has a point on the sharp edge and its two offsets (along the end face, along the wall),
    each round (a blend) its radius, a point on the sharp edge and the edge's direction."""
    owners: dict = {}
    for i, f in enumerate(faces):
        for x in f["edges"]:
            if x.get("tag") is not None:
                owners.setdefault(x["tag"], []).append(i)
    used, swaps, chamfers, rounds = set(), {}, [], []
    for i, f in enumerate(faces):
        if f["type"] == TORUS and _parallel(f["dir"], n):
            row = _corner_round(faces, owners, i, n, tol)
            if row is not None:
                swaps[("grow", row.pop("tag"))] = f["minor"]
                rounds.append(row)
                used.add(i)
            continue
        bevel = f["type"] == PLANE and not (_parallel(f["dir"], n) or _perpendicular(f["dir"], n))
        fillet = f["type"] == CYLINDER and _perpendicular(f["dir"], n)  # outer or pocket floor
        if not (bevel or fillet):
            continue
        cap = wall = None
        for x in f["edges"]:
            for j in owners.get(x.get("tag"), []):
                g = faces[j]
                if j == i or g["type"] != PLANE or x.get("kind") != "line":
                    continue
                if _parallel(g["dir"], n):
                    cap = (j, x)
                elif _perpendicular(g["dir"], n):
                    wall = wall if wall and _parallel(
                        geom.sub(wall[1]["end"], wall[1]["start"]),
                        geom.sub(x["end"], x["start"])) else (j, x)  # fmt: skip
        if cap is None or wall is None:
            continue
        (_c, cap_edge), (w, wall_edge) = cap, wall
        along = geom.unit(geom.sub(cap_edge["end"], cap_edge["start"]))
        level = geom.dot(cap_edge["start"], n)
        wn = geom.unit(faces[w]["dir"])
        # the sharp edge: the wall plane at the end face's level, along the edge
        p_cap = cap_edge["start"]
        shift = geom.dot(geom.sub(faces[w]["point"], p_cap), wn)
        sharp = geom.add(p_cap, geom.scale(wn, shift))
        sharp = geom.add(sharp, geom.scale(n, level - geom.dot(sharp, n)))
        offset_cap = abs(shift)
        offset_wall = abs(geom.dot(geom.sub(wall_edge["start"], sharp), n))
        if offset_cap <= tol or offset_wall <= tol:
            continue
        if fillet and max(abs(offset_cap - f["radius"]),
                          abs(offset_wall - f["radius"])) > tol * 10:  # fmt: skip
            continue  # not tangent to both: a round this rebuild does not know
        flat = [geom.dot(along, x0), geom.dot(along, y0)]
        size = math.hypot(*flat)
        swaps[cap_edge["tag"]] = (
            [geom.dot(sharp, x0), geom.dot(sharp, y0)],
            [flat[0] / size, flat[1] / size],
        )
        mid = geom.scale(geom.add(cap_edge["start"], cap_edge["end"]), 0.5)
        corner = geom.add(mid, geom.scale(wn, geom.dot(geom.sub(sharp, mid), wn)))
        row = {"corner": [round(v, 6) for v in corner], "order": 1,
               "along": geom.sub(cap_edge["end"], cap_edge["start"]), "face": i}  # fmt: skip
        if fillet:
            rounds.append({**row, "radius": f["radius"]})
        else:
            chamfers.append({**row, "offset": offset_cap, "offset2": offset_wall})
        used.add(i)
    chamfers += _corner_chamfers(faces, owners, used, n, tol)
    return used, swaps, chamfers, rounds


def _corner_chamfers(faces, owners, used, n, tol):
    """Chamfers on edges along ``n`` that meet chamfered end-face edges in a corner face (a
    small oblique plane between the chamfers, no end face edge). The wall between the corner
    faces is the chamfer: a row along ``n`` at the sharp edge of the walls beside it. Marks
    the corner faces used."""
    rows, done = [], set()
    for i, f in enumerate(faces):
        if i in used or f["type"] != PLANE or _parallel(f["dir"], n) or _perpendicular(f["dir"], n):
            continue
        near = {j for x in f["edges"] for j in owners.get(x.get("tag"), []) if j != i}
        walls = [
            j for j in near if faces[j]["type"] == PLANE and _perpendicular(faces[j]["dir"], n)
        ]
        if len(walls) != 1 or not (near - set(walls)) <= used:
            continue
        w = walls[0]
        if w not in done:
            row = _wall_chamfer(faces, owners, w, n, tol)
            if row is None:
                continue
            rows.append(row)
            done.add(w)
        used.add(i)
    return rows


def _wall_chamfer(faces, owners, w, n, tol):
    """The chamfer row of wall ``w`` (a chamfer along ``n``) between the two walls that share
    its edges along ``n``: equal offsets only."""
    sides = []
    for x in faces[w]["edges"]:
        v = geom.sub(x["end"], x["start"]) if x.get("kind") == "line" else None
        if v is None or not _parallel(v, n):
            continue
        for j in owners.get(x.get("tag"), []):
            g = faces[j]
            if j != w and g["type"] == PLANE and _perpendicular(g["dir"], n):
                sides.append((g, x["start"]))
    if len(sides) != 2:
        return None
    (g1, p1), (g2, p2) = sides
    a1, a2 = geom.unit(g1["dir"]), geom.unit(g2["dir"])
    # the sharp edge: on both side planes, at p1's level
    m = [[a1[k] for k in range(3)], [a2[k] for k in range(3)], list(n)]
    rhs = [geom.dot(a1, g1["point"]), geom.dot(a2, g2["point"]), geom.dot(n, p1)]
    det = geom.dot(m[0], geom.cross(m[1], m[2]))
    if abs(det) < 1e-9:
        return None
    corner = geom.scale(geom.add(geom.add(geom.scale(geom.cross(m[1], m[2]), rhs[0]),
                                          geom.scale(geom.cross(m[2], m[0]), rhs[1])),
                                 geom.scale(geom.cross(m[0], m[1]), rhs[2])), 1 / det)  # fmt: skip
    p2 = geom.add(p2, geom.scale(n, geom.dot(geom.sub(p1, p2), n)))
    d1, d2 = geom.dist(corner, p1), geom.dist(corner, p2)
    if min(d1, d2) <= tol or abs(d1 - d2) > tol * 10:
        return None
    return {"corner": [round(v, 6) for v in corner], "along": list(n), "face": w,
            "offset": d1, "offset2": d2}  # fmt: skip


def _corner_round(faces, owners, i, n, tol):
    """The round of an end face's edge where it runs around a fillet along ``n`` (a torus
    about ``n`` between the end face and the fillet's cylinder): the end face's arc ``tag``
    and the blend row along the sharp arc (radius major + minor at the end face's level)."""
    f = faces[i]
    for x in f["edges"]:
        if x.get("kind") != "arc" or x.get("normal") is None:
            continue
        if not any(faces[j]["type"] == PLANE and _parallel(faces[j]["dir"], n)
                   for j in owners.get(x.get("tag"), []) if j != i):  # fmt: skip
            continue
        if abs(float(x["radius"]) - f["radius"]) > tol * 10:
            return None
        c = x["center"]
        mid = geom.sub(geom.scale(geom.add(x["start"], x["end"]), 0.5), c)
        mid = geom.sub(mid, geom.scale(n, geom.dot(mid, n)))
        if geom.norm(mid) <= tol:
            return None
        corner = geom.add(c, geom.scale(geom.unit(mid), f["radius"] + f["minor"]))
        return {"tag": x.get("tag"), "corner": [round(v, 6) for v in corner], "order": 1,
                "around": {"origin": list(c), "direction": list(n)}, "face": i,
                "radius": f["minor"]}  # fmt: skip
    return None


def _inside(p, poly, tol, edge=True) -> bool:
    """``p`` inside the polygon ``poly`` (2D), or on its edge when ``edge``."""
    for i in range(len(poly) if edge else 0):
        a, b = poly[i - 1], poly[i]
        d = geom.sub(b, a)
        length = geom.norm(d)
        if length > 0:
            t = max(0.0, min(1.0, geom.dot(geom.sub(p, a), d) / length**2))
            if geom.dist(p, geom.add(a, geom.scale(d, t))) <= tol * 10:
                return True
    hit = False
    for i in range(len(poly)):
        (x1, y1), (x2, y2) = poly[i - 1], poly[i]
        if (y1 > p[1]) != (y2 > p[1]) and p[0] < x1 + (p[1] - y1) * (x2 - x1) / (y2 - y1):
            hit = not hit
    return hit


def _prismatic_along(faces, d, sign, tol):
    """A part milled along ``sign`` * the plane normal, from one or both ends: every face is
    a wall along the direction, a cap across it, a stepped hole along it or a cross hole.
    Rebuilt as the base face's outline extruded through the part (with its through
    cut-outs), one cut per floor level from that floor to the top, one per ceiling level
    from the base to that ceiling, the stepped holes revolved, then the cross holes."""
    plane = _across(d)
    if plane is None:
        raise Unsupported("The extrusion direction is no principal axis", range(len(faces)))
    name, x0, y0, n = plane
    e = geom.scale(n, sign)  # the build direction: from the base up
    holes, hole_faces, hole_edges = _cross_holes(faces, n, tol)
    stacks, stack_faces, axes = _hole_stacks(faces, n, e, tol)
    bevels, swaps, chamfers, rounds = _edge_chamfers(faces, n, x0, y0, tol)
    bad, down, up = [], {}, {}
    for i, f in enumerate(faces):
        if i in hole_faces or i in stack_faces or i in bevels:
            continue
        if f["type"] == PLANE and _parallel(f["dir"], n):
            level = geom.dot(f["point"], e)
            facing = down if geom.dot(f["dir"], e) < 0 else up
            facing.setdefault(round(level / (tol * 10)), []).append((level, i))
        elif (f["type"] == PLANE and _perpendicular(f["dir"], n)) or (
            f["type"] == CYLINDER and _parallel(f["dir"], n)
        ):
            continue
        else:
            bad.append(i)
    if bad:
        raise Unsupported(
            "Faces that are not walls along one direction, end faces across it or holes "
            "(chamfers on corners, freeform)",
            bad,
        )
    if not down or not up:
        raise Unsupported("No end faces across the direction", [], 1)
    low = min(v[0][0] for v in down.values())
    top = max(v[0][0] for v in up.values())
    if top <= low:
        raise Unsupported("The part has no height along the direction", [], 1)
    try:
        shape = _milled(faces, plane, e, sign, down, up, low, top, holes + stacks, axes,
                        swaps, tol, hole_edges)  # fmt: skip
        shape["chamfers"] = chamfers
        shape["blends"] += rounds
        return shape
    except Unsupported as error:
        error.stage = 2  # the direction fits; a face's outline does not
        raise


def _region(faces, members, x0, y0, tol, blends, where, axes=(), swaps=None, skip=()):
    """``(loops, circles)`` of the planar faces ``members`` [(level, index)] in sketch
    coordinates: their edges chained into sharp polygons and full circles (the circles of
    stepped holes on ``axes`` left out: their revolved cut removes them). Edges ``skip``
    (where a cross hole cuts the face in two) are left out and the gaps they leave in
    straight sides closed again."""
    centres = [[geom.dot(a, x0), geom.dot(a, y0)] for a in axes]
    segs, circles = [], []
    for _, i in members:
        for edge in faces[i]["edges"]:
            if edge.get("tag") is not None and edge.get("tag") in skip:
                continue
            two = [[geom.dot(edge[k], x0), geom.dot(edge[k], y0)] for k in ("start", "end")]
            if edge.get("kind") == "line":
                segs.append({"kind": "line", "a": two[0], "b": two[1], "face": i,
                             "line": (swaps or {}).get(edge.get("tag"))})  # fmt: skip
            elif edge.get("kind") == "arc" and edge.get("closed"):
                c = [geom.dot(edge["center"], x0), geom.dot(edge["center"], y0)]
                if not any(geom.dist(c, h) <= tol * 10 for h in centres):
                    circles.append({"center": c, "radius": float(edge["radius"])})
            elif edge.get("kind") == "arc":
                grow = (swaps or {}).get(("grow", edge.get("tag")), 0.0)
                segs.append({"kind": "arc", "a": two[0], "b": two[1],
                             "radius": float(edge["radius"]) + grow, "face": i})  # fmt: skip
            else:
                raise Unsupported("An end face has a spline or other edge", [i])
    if skip:
        segs = _bridge(segs, tol)
    first = len(blends)
    arcs: list = []
    loops = [_sharpen(loop, tol, blends, where, arcs) for loop in _loops(segs, tol)] if segs else []
    for b in blends[first:]:  # the fillet's sharp edge runs along the extrude direction
        b["along"] = geom.cross(x0, y0)
    if not loops and not circles:
        raise Unsupported("An end face has no edges", [i for _, i in members])
    loops.sort(key=lambda pts: -abs(_area(pts)))
    return [_first(pts, lambda p: (p[0], p[1])) for pts in loops], circles, arcs


def _bridge(segs, tol):
    """Close the gaps a cross hole leaves: two open ends on one straight side (each the end
    of a line along the gap) get the line between them."""
    count: dict = {}
    for s in segs:
        for k in ("a", "b"):
            key = _key(s[k], tol)
            count[key] = count.get(key, 0) + 1
    ends = [(s, k) for s in segs for k in ("a", "b")
            if s["kind"] == "line" and count[_key(s[k], tol)] == 1]  # fmt: skip
    used: set = set()
    out = list(segs)
    for i, (s, k) in enumerate(ends):
        if i in used:
            continue
        p, q = s[k], s["b" if k == "a" else "a"]
        d = [p[0] - q[0], p[1] - q[1]]
        length = math.hypot(*d)
        best, gap = None, math.inf
        for j, (t, m) in enumerate(ends):
            if j == i or j in used:
                continue
            r = t[m]
            v = [r[0] - p[0], r[1] - p[1]]
            ahead = (v[0] * d[0] + v[1] * d[1]) / length
            if ahead > tol and abs(v[0] * d[1] - v[1] * d[0]) / length <= tol * 10 and ahead < gap:
                best, gap = j, ahead
        if best is not None:
            used.update((i, best))
            out.append({"kind": "line", "a": p, "b": ends[best][0][ends[best][1]],
                        "face": s["face"], "line": None})  # fmt: skip
    return out


def _milled(faces, plane, e, sign, down, up, low, top, extra, axes, swaps, tol, skip=()):
    name, x0, y0, n = plane
    blends: list = []

    def at(level):
        origin = geom.scale(n, level * sign)  # e = sign * n: a level along e is sign * along n

        def where(p):
            return [round(v, 6) for v in geom.add(origin, geom.add(geom.scale(x0, p[0]),
                                                                  geom.scale(y0, p[1])))]  # fmt: skip

        return origin, where

    def cut(members, level, start, length):
        origin, where = at(level)
        loops, circles, arcs = _region(faces, members, x0, y0, tol, blends, where, axes, swaps,
                                       skip)  # fmt: skip
        return {"op": "cut", "plane": name, "origin": at(start)[0], "x_axis": x0,
                "direction": e, "length": length, "loops": loops, "circles": circles,
                "arcs": arcs}  # fmt: skip

    ceilings = [cut(m, m[0][0], low, m[0][0] - low)
                for k, m in sorted(down.items(), key=lambda kv: kv[1][0][0])
                if m[0][0] > low + tol * 10]  # fmt: skip
    floors = [cut(m, m[0][0], m[0][0], top - m[0][0])
              for k, m in sorted(up.items(), key=lambda kv: -kv[1][0][0])
              if m[0][0] < top - tol * 10]  # fmt: skip
    base = next(m for m in down.values() if abs(m[0][0] - low) <= tol * 10)
    origin, where = at(low)
    loops, circles, arcs = _region(faces, base, x0, y0, tol, blends, where, axes, swaps, skip)
    probes = [p for c in ceilings for p in (c["loops"][0] if c["loops"] else
              [c["circles"][0]["center"]])]  # fmt: skip
    outer = [pts for pts in loops if not any(pts is not o and _inside(pts[0], o, tol, edge=False) and
             abs(_area(o)) > abs(_area(pts)) for o in loops)]  # fmt: skip
    # an opening in the base face is a through cut-out unless a ceiling closes it
    kept = outer + [pts for pts in loops if not any(pts is o for o in outer)
                    and not any(_inside(p, pts, tol) for p in probes)]  # fmt: skip
    circles = [c for c in circles
               if not any(geom.dist(p, c["center"]) < c["radius"] for p in probes)]  # fmt: skip
    feats = [{"op": "extrude", "plane": name, "origin": origin, "x_axis": x0, "direction": e,
              "length": top - low, "loops": kept, "circles": circles, "arcs": arcs}]  # fmt: skip
    return {
        "kind": "prismatic",
        "features": feats + floors + ceilings + extra,
        "blends": blends,
        "tol": tol,
        "footprint": sum(abs(_area(p)) for p in outer),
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
    try:
        return _recognise(faces)
    except Unsupported as error:
        frame = _frame(faces)
        if frame is None:
            raise
        try:  # a part turned away from the main axes: recognised in its own axes
            shape = _recognise([_turn_face(f, frame) for f in faces])
        except Unsupported:
            raise error from None
        return _to_world(shape, frame)


def _recognise(faces) -> dict:
    tol = _tol(faces)
    errors = []
    for attempt in (_turned, _prismatic):
        try:
            return attempt(faces, tol)
        except Unsupported as error:
            errors.append(error)
    # the fewest faces that do not fit; on a tie the later (prismatic) reason
    best = min(reversed(errors), key=lambda e: len(e.faces) or math.inf)
    raise Unsupported("; ".join(str(e) for e in errors), best.faces)


# ---------------------------------------------------------------------------
# Parts turned away from the main axes


def _frame(faces):
    """``(u, v, w)``: the part's own axes when its faces are not along the main axes, from
    the most common face normal or axis (``w``) and the most common one across it (``u``);
    None when every direction is a main axis."""
    count: dict = {}
    for f in faces:
        if f["type"] in (PLANE, *AXIAL) and geom.norm(f["dir"]) > 1e-12:
            d = geom.unit(f["dir"])
            k = next(i for i in range(3) if abs(d[i]) > 1e-6)
            d = geom.scale(d, -1.0) if d[k] < 0 else d
            key = tuple(round(v, 4) for v in d)
            count.setdefault(key, [d, 0])[1] += 1
    if all(any(_parallel(d, a) for a in DIRECTIONS) for d, _ in count.values()):
        return None
    ranked = sorted(count.values(), key=lambda c: -c[1])
    w = ranked[0][0]
    across = [d for d, _ in ranked if _perpendicular(d, w)]
    if across:
        u = across[0]
    else:  # a body of revolution: any axis across w
        base = DIRECTIONS[0] if abs(w[0]) < 0.9 else DIRECTIONS[1]
        u = geom.unit(geom.sub(base, geom.scale(w, geom.dot(base, w))))
    return u, geom.cross(w, u), w


def _into(v, frame):
    return [geom.dot(a, v) for a in frame]


def _out_of(v, frame):
    u, v2, w = frame
    return [u[i] * v[0] + v2[i] * v[1] + w[i] * v[2] for i in range(3)]


def _turn_face(f, frame):
    """A face record in the part's own axes (its box from its edges again)."""
    out = {**f, "point": _into(f["point"], frame), "dir": _into(f["dir"], frame)}
    edges = []
    for e in f["edges"]:
        e = dict(e)
        for k in ("start", "end", "center", "normal", "turn"):
            if e.get(k) is not None:
                e[k] = _into(e[k], frame)
        if e.get("poles"):
            e["poles"] = [_into(q, frame) for q in e["poles"]]
        edges.append(e)
    out["edges"] = edges
    pts = [q for e in edges for q in box_points(e)]
    if f.get("box") and f["type"] == CONE:  # a drill point: the axis through its old box
        lo, hi = f["box"][:3], f["box"][3:]
        corners = [_into([(lo, hi)[i][0], (lo, hi)[j][1], (lo, hi)[k][2]], frame)
                   for i in (0, 1) for j in (0, 1) for k in (0, 1)]  # fmt: skip
        d, p = out["dir"], out["point"]
        ts = [geom.dot(geom.sub(c, p), d) for c in corners]
        pts += [geom.add(p, geom.scale(d, t)) for t in (min(ts), max(ts))]
    if pts:
        out["box"] = [min(q[i] for q in pts) for i in range(3)] + [
            max(q[i] for q in pts) for i in range(3)
        ]
    return out


def _shift(feat, dx, dy):
    """Move a feature's sketch geometry by ``(dx, dy)`` in its sketch plane."""

    def mv(p):
        return [p[0] + dx, p[1] + dy]

    feat["loops"] = [[mv(p) for p in loop] for loop in feat["loops"]]
    feat["circles"] = [{**c, "center": mv(c["center"])} for c in feat.get("circles", [])]
    feat["arcs"] = [{**a, **{k: mv(a[k]) for k in ("a", "b", "center", "mid") if k in a}}
                    for a in feat.get("arcs", [])]  # fmt: skip


def _to_world(shape, frame):
    """``shape`` recognised in the part's own axes, back in part coordinates: each feature
    keeps its sketch plane's name for its 2D layout and gets the plane's ``normal``."""

    def vec(d, *keys):
        for k in keys:
            if d.get(k) is not None:
                d[k] = _out_of(d[k], frame)

    for feat in shape["features"]:
        x0, y0 = PLANES[feat["plane"]]
        n = feat.get("normal") or geom.cross(x0, y0)  # a slanted hole brings its own
        feat["normal"] = n
        # a sketch on a datum plane starts where the part's origin drops onto it
        at = geom.scale(n, geom.dot(feat["origin"], n))
        x = geom.unit(feat["x_axis"])
        off = geom.sub(feat["origin"], at)
        dx, dy = geom.dot(off, x), geom.dot(off, geom.cross(n, x))
        if abs(dx) > 1e-12 or abs(dy) > 1e-12:
            _shift(feat, dx, dy)
            feat["origin"] = at
        vec(feat, "origin", "x_axis", "direction", "normal")
        feat["x_axis"] = geom.unit(geom.sub(feat["x_axis"], geom.scale(
            feat["normal"], geom.dot(feat["x_axis"], feat["normal"]))))  # fmt: skip
        if feat.get("axis"):
            feat["axis"] = dict(feat["axis"])
            vec(feat["axis"], "origin", "direction")
    for row in [*shape.get("blends", []), *shape.get("chamfers", [])]:
        vec(row, "corner", "along")
        if row.get("around"):
            row["around"] = dict(row["around"])
            vec(row["around"], "origin", "direction")
    shape["frame"] = [list(a) for a in frame]
    return shape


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


def _constrain(shape, tol, step=0, inline=False):
    """``(curves, constraints, dimensions)`` of one feature's sketch (made by step ``step``
    of the plan): one closed polyline per loop, one circle per circle; rows are numbered in
    that order (a closed polyline of n points gives n lines, line j from point j to j+1)."""
    prefix = "$" if inline else f"${step}.data.curves."  # "$n": the n-th curve of the call
    curves, cons, dims = [], [], []
    verts = []  # (ref point, [x, y])
    lines = []  # (row, vertex a, vertex b)
    row = 0
    chords = {}
    for arc in shape.get("arcs") or []:
        chords[(_key(arc["a"], tol), _key(arc["b"], tol))] = arc
        chords[(_key(arc["b"], tol), _key(arc["a"], tol))] = arc
    for pts in shape["loops"]:
        n = len(pts)
        found = [chords.get((_key(pts[j], tol), _key(pts[(j + 1) % n], tol))) for j in range(n)]
        base = len(verts)
        if not any(found):
            curves.append({"type": "polyline", "points": [[_r(x), _r(y)] for x, y in pts],
                           "closed": True})  # fmt: skip
            for j, p in enumerate(pts):
                verts.append(({"curve": f"{prefix}{row + j}", "point": "start"}, p))
            for j in range(n):
                lines.append((row + j, base + j, base + (j + 1) % n))
            row += n
            continue
        # a loop with slot ends: one line or arc per side, ends joined. No tangent: NX 2512
        # already takes the arc as defined (a tangent opens a modal "Update Sketch" dialog)
        ends = []  # per side: (point name at vertex j, point name at vertex j + 1)
        for j in range(n):
            a, b, arc = pts[j], pts[(j + 1) % n], found[j]
            if arc is None:
                curves.append({"type": "line", "start": [_r(v) for v in a],
                               "end": [_r(v) for v in b]})  # fmt: skip
                ends.append(("start", "end"))
                lines.append((row + j, base + j, base + (j + 1) % n))
                continue
            c = arc["center"]

            def angle(p, c=c):
                return math.degrees(math.atan2(p[1] - c[1], p[0] - c[0])) % 360

            sa, sb, sm = angle(a), angle(b), angle(arc["mid"])
            ccw = (sm - sa) % 360 < (sb - sa) % 360  # from a to b counter-clockwise
            start = sa if ccw else sb
            sweep = (sb - sa) % 360 if ccw else (sa - sb) % 360
            curves.append({"type": "arc", "center": [_r(v) for v in c], "radius": _r(arc["radius"]),
                           "start_angle": _r(start), "end_angle": _r(start + sweep)})  # fmt: skip
            ends.append(("start", "end") if ccw else ("end", "start"))
        for j, p in enumerate(pts):
            verts.append(({"curve": f"{prefix}{row + j}", "point": ends[j][0]}, p))
        for j in range(n):
            k = (j + 1) % n
            cons.append({"type": "coincident", "points": [
                {"curve": f"{prefix}{row + j}", "point": ends[j][1]},
                {"curve": f"{prefix}{row + k}", "point": ends[k][0]}]})  # fmt: skip
        row += n
    centres = []
    for c in shape["circles"]:
        curves.append({"type": "circle", "center": [_r(v) for v in c["center"]],
                       "radius": _r(c["radius"])})  # fmt: skip
        ref = f"{prefix}{row}"
        centres.append(len(verts))
        verts.append(({"curve": ref, "point": "center"}, c["center"]))
        dims.append({"kind": "diameter", "first": ref, "value": _r(2 * c["radius"])})
        row += 1
    gx, gy = _Groups(), _Groups()
    for i in range(len(verts)):
        gx.find(i), gy.find(i)
    for line, va, vb in lines:
        (xa, ya), (xb, yb) = verts[va][1], verts[vb][1]
        ref = f"{prefix}{line}"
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


def _sketch_calls(args, sk, cons, dims) -> list[dict]:
    """A sketch too large for one call: create, constraints and dimensions in chunks, finish."""
    steps = [{"tool": "nx_create_sketch", "arguments": args}]
    for chunk in _chunks(cons):
        steps.append({"tool": "nx_create_sketch_constraints",
                      "arguments": {"sketch": sk, "constraints": chunk}})  # fmt: skip
    for chunk in _chunks(dims):
        steps.append({"tool": "nx_create_sketch_dimensions",
                      "arguments": {"sketch": sk, "dimensions": chunk}})  # fmt: skip
    steps.append({"tool": "nx_finish_sketch", "arguments": {"sketch": sk}})
    return steps


def plan(shape, name: str | None = None) -> list[dict]:
    """The ``nx_run_batch`` steps that rebuild ``shape``: per feature one nx_create_sketch with
    curves, constraints, dimensions and finish, then the revolve, extrude or subtracting
    extrude (a sketch with over ``INLINE`` rows of a kind takes four calls).
    ``$i`` placeholders count from the plan's first step."""
    steps: list[dict] = []
    body = None  # placeholder of the base feature's body
    for k, feat in enumerate(shape["features"]):
        # off the main axes NX revolves only about an axis exactly in the sketch plane
        # (671623 live): there the numbers keep their full precision
        tilted = feat.get("normal") is not None
        digits = 15 if tilted else 6
        placement: dict = {
            "principal": feat["plane"],
            "origin": [_r(v, digits) for v in feat["origin"]],
            "x_axis": [_r(v, digits) for v in feat["x_axis"]],
        }
        if tilted:  # a datum plane through the part, the sketch on it
            steps.append({"tool": "nx_create_datum_plane", "arguments": {
                "method": "point_normal", "origin": placement["origin"],
                "normal": [_r(v, digits) for v in feat["normal"]]}})  # fmt: skip
            placement = {"on": f"${len(steps) - 1}.data.datum_plane",
                         "x_direction": placement["x_axis"]}  # fmt: skip
        first = len(steps)
        sk = f"${first}.data.sketch"
        curves, cons, dims = _constrain(feat, shape["tol"], first, inline=True)
        inline = len(curves) <= INLINE and len(cons) <= INLINE and len(dims) <= INLINE
        if not inline:  # too many rows for one call
            curves, cons, dims = _constrain(feat, shape["tol"], first)
        args: dict = {"placement": placement, "curves": curves}
        if name:
            args["name"] = name if k == 0 else f"{name}_{k}"
        if inline:  # one call: curves, constraints, dimensions and finish
            args.update(constraints=cons, dimensions=dims, finish=True)
            steps.append({"tool": "nx_create_sketch", "arguments": args})
        else:
            steps += _sketch_calls(args, sk, cons, dims)
        if feat["op"] in ("revolve", "revolve_cut"):
            axis = {key: [_r(v, digits) for v in feat["axis"][key]]
                    for key in ("origin", "direction")}  # fmt: skip
            revolve: dict = {"sketch": sk, "axis": axis}
            if feat["op"] == "revolve_cut":
                if body is None:
                    raise Unsupported("A cut before the base feature")
                revolve["combine"] = {"operation": "subtract", "targets": [body]}
            steps.append({"tool": "nx_create_revolve", "arguments": revolve})
        else:
            extrude: dict = {"sketch": sk, "end": _r(feat["length"]),
                             "direction": [_r(v, digits) for v in feat["direction"]]}  # fmt: skip
            if feat["op"] == "cut":
                if body is None:
                    raise Unsupported("A cut before the base feature")
                extrude["combine"] = {"operation": "subtract", "targets": [body]}
            steps.append({"tool": "nx_create_extrude", "arguments": extrude})
        if body is None:
            body = f"${len(steps) - 1}.data.bodies.0"
    return steps
