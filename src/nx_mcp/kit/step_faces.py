"""The solids of a STEP file as face records for ``kit.recognize``, read in Python (NX-free).

    solids = step_faces.read(data, units="mm")   # [{"name", "faces": [face records]}]

Reverse engineering does not need the file in NX first: the recogniser plans from these
records and NX only builds the features, which saves NX's STEP translator (an outside
process that takes 15 to 20 s to start even for a tiny file).

Read: ``MANIFOLD_SOLID_BREP`` / ``BREP_WITH_VOIDS`` shells of ``ADVANCED_FACE`` s on planes,
cylinders, cones, spheres and tori, bounded by lines and circles (``SURFACE_CURVE`` and
``SEAM_CURVE`` unwrapped). Any other surface or curve gets type 0 or kind ``other``, which
the recogniser refuses with its face. Assemblies (``MAPPED_ITEM``, placed components) are
refused with ``ValueError``: import those with nx_import_model.

The records match ``recognize.read_faces``: a plane's ``dir`` is its outward normal, an
axial face's ``dir`` its axis and ``sense`` -1 when it faces the axis (a hole); ``box`` is
the face's box ``[x0, y0, z0, x1, y1, z1]``; an edge's ``tag`` is its ``EDGE_CURVE``, so
faces sharing an edge share the tag. Coordinates are multiplied by ``scale`` (file units
to the part's units). Angles: a ``PLANE_ANGLE_UNIT`` in degrees is converted.
"""

from __future__ import annotations

import math
import re

from nx_mcp.kit import geom

PLANE, CYLINDER, CONE, SPHERE, TORUS = 22, 16, 17, 18, 19  # as kit.recognize (UF types)
BLEND = 23  # NX's own blend face (UF): its radius is the blend's
SOLIDS = ("MANIFOLD_SOLID_BREP", "BREP_WITH_VOIDS")
ASSEMBLY = ("MAPPED_ITEM", "NEXT_ASSEMBLY_USAGE_OCCURRENCE")
_ENTITY = re.compile(r"#(\d+)\s*=\s*(.*?);\s*(?=#\d+\s*=|ENDSEC)", re.S)
_TOKEN = re.compile(
    r"\s*(?:(#\d+)|('(?:[^']|'')*')|(\.[A-Z_0-9]+\.)|([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)"
    r"|([A-Z_][A-Z_0-9]*)|(\()|(\))|(,)|(\$)|(\*))",
    re.I,
)


class Ref(int):
    """``#n``: a reference to another entity."""


def _parse_args(text: str):
    """The parameter list of one record: refs, numbers, strings, enums (``".T."``), None
    (``$``, ``*``), lists and typed values (``("LENGTH_MEASURE", [1.0])``)."""
    stack: list[list] = [[]]
    names: list[str | None] = [None]
    pending: str | None = None
    pos = 0
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m or m.end() == pos:
            if text[pos:].strip() == "":
                break
            raise ValueError(f"cannot read STEP parameters near {text[pos : pos + 30]!r}")
        pos = m.end()
        ref, string, enum, number, word, opened, closed, _comma, dollar, star = m.groups()
        if ref:
            stack[-1].append(Ref(ref[1:]))
        elif string is not None:
            stack[-1].append(string[1:-1].replace("''", "'"))
        elif enum:
            stack[-1].append(enum)
        elif number:
            stack[-1].append(float(number))
        elif word:
            pending = word.upper()
        elif opened:
            stack.append([])
            names.append(pending)
            pending = None
        elif closed:
            items, name = stack.pop(), names.pop()
            stack[-1].append((name, items) if name else items)
        elif dollar or star:
            stack[-1].append(None)
    return stack[0]


def _records(text: str) -> dict[int, tuple[str, list]]:
    """``{id: (TYPE, params)}``; a complex record ``(A(..) B(..))`` keeps its parts as
    ``("", [(A, [..]), (B, [..])])``."""
    out: dict[int, tuple[str, list]] = {}
    for m in _ENTITY.finditer(text):
        body = m.group(2).strip()
        if body.startswith("("):
            parts = _parse_args(body)
            out[int(m.group(1))] = ("", parts[0] if parts else [])
            continue
        name, _, rest = body.partition("(")
        params = _parse_args("(" + rest)
        out[int(m.group(1))] = (name.strip().upper(), params[0] if params else [])
    return out


class _File:
    def __init__(self, text: str, scale: float):
        start = text.upper().find("DATA;")
        if start < 0:
            raise ValueError("not a STEP file (no DATA section)")
        self.rec = _records(text[start + 5 :])
        self.scale = scale
        self.angle = 1.0
        for _type, params in self.rec.values():
            names = {q[0] for q in params if isinstance(q, tuple)} if _type == "" else set()
            if {"PLANE_ANGLE_UNIT", "CONVERSION_BASED_UNIT"} <= names:
                self.angle = math.pi / 180.0  # degrees
        self.edge_rows: dict[int, dict] = {}

    def get(self, ref) -> tuple[str, list]:
        if ref is None or int(ref) not in self.rec:
            raise ValueError(f"the STEP file names a missing record #{ref}")
        return self.rec[int(ref)]

    def point(self, ref) -> list[float]:
        _t, p = self.get(ref)
        if _t == "VERTEX_POINT":
            return self.point(p[1])
        return [float(v) * self.scale for v in (list(p[1]) + [0.0, 0.0])[:3]]

    def direction(self, ref) -> list[float]:
        _t, p = self.get(ref)
        if _t == "VECTOR":
            return self.direction(p[1])
        return geom.unit([float(v) for v in (list(p[1]) + [0.0, 0.0])[:3]])

    def placement(self, ref):
        """(origin, z axis, x axis) of an ``AXIS2_PLACEMENT_3D``."""
        _t, p = self.get(ref)
        origin = self.point(p[1])
        z = self.direction(p[2]) if p[2] is not None else [0.0, 0.0, 1.0]
        x = self.direction(p[3]) if len(p) > 3 and p[3] is not None else None
        if x is None:
            x = [1.0, 0.0, 0.0] if abs(z[0]) < 0.9 else [0.0, 1.0, 0.0]
        x = geom.unit(geom.sub(x, geom.scale(z, geom.dot(x, z))))
        return origin, z, x

    def curve(self, ref) -> tuple[str, list]:
        _t, p = self.get(ref)
        while _t in ("SURFACE_CURVE", "SEAM_CURVE", "INTERSECTION_CURVE"):
            _t, p = self.get(p[1])
        return _t, p

    def poles(self, kind, params) -> list:
        """The control points of a B-spline curve (they bound it), else none."""
        if kind.startswith("B_SPLINE_CURVE") and len(params) > 2:
            return [self.point(q) for q in params[2] or []]
        if kind == "":  # a rational B-spline is a complex record
            for name, args in (q for q in params if isinstance(q, tuple)):
                if name == "B_SPLINE_CURVE" and len(args) > 1:
                    return [self.point(q) for q in args[1] or []]
        return []

    def edge(self, ref) -> dict:
        key = int(ref)
        if key in self.edge_rows:
            return self.edge_rows[key]
        _t, p = self.get(ref)  # EDGE_CURVE(name, v1, v2, curve, same_sense)
        start, end = self.point(p[1]), self.point(p[2])
        kind, cp = self.curve(p[3])
        row: dict = {"kind": "other", "start": start, "end": end, "tag": key}
        if kind == "LINE":
            row["kind"] = "line"
        elif kind == "CIRCLE":
            center, normal, _x = self.placement(cp[1])
            radius = float(cp[2]) * self.scale
            closed = geom.norm(geom.sub(start, end)) <= 1e-9 * max(1.0, radius)
            # the arc turns about "turn" from start to end (against the circle if .F.)
            turn = normal if p[4] != ".F." else geom.scale(normal, -1.0)
            row.update(kind="arc", center=center, normal=normal, radius=radius,
                       closed=closed, turn=turn)  # fmt: skip
        else:
            row["poles"] = self.poles(kind, cp)
        self.edge_rows[key] = row
        return row

    def face(self, ref) -> dict:
        _t, p = self.get(ref)  # ADVANCED_FACE(name, bounds, surface, same_sense)
        same = p[3] != ".F."
        kind, sp = self.get(p[2])
        rec: dict = {"type": 0, "point": [0.0] * 3, "dir": [0.0] * 3, "radius": 0.0,
                     "minor": 0.0, "sense": 1 if same else -1}  # fmt: skip
        apex = None
        if kind == "PLANE":
            origin, z, _x = self.placement(sp[1])
            rec.update(type=PLANE, point=origin, dir=z if same else geom.scale(z, -1.0))
        elif kind == "CYLINDRICAL_SURFACE":
            origin, z, _x = self.placement(sp[1])
            rec.update(type=CYLINDER, point=origin, dir=z, radius=float(sp[2]) * self.scale)
        elif kind == "CONICAL_SURFACE":
            origin, z, _x = self.placement(sp[1])
            radius, half = float(sp[2]) * self.scale, float(sp[3]) * self.angle
            rec.update(type=CONE, point=origin, dir=z, radius=radius, minor=half)
            if math.tan(half) > 0:
                apex = geom.sub(origin, geom.scale(z, radius / math.tan(half)))
        elif kind == "TOROIDAL_SURFACE":
            origin, z, _x = self.placement(sp[1])
            rec.update(type=TORUS, point=origin, dir=z, radius=float(sp[2]) * self.scale,
                       minor=float(sp[3]) * self.scale)  # fmt: skip
        elif kind == "SPHERICAL_SURFACE":
            origin, z, _x = self.placement(sp[1])
            rec.update(type=SPHERE, point=origin, dir=z, radius=float(sp[2]) * self.scale)
        edges, loops = [], 0
        for bound in p[1] or []:
            _bt, bp = self.get(bound)  # FACE_(OUTER_)BOUND(name, loop, orientation)
            lt, lp = self.get(bp[1])
            if lt != "EDGE_LOOP":
                continue  # a VERTEX_LOOP (a cone's apex) has no edge
            loops += 1
            for oe in lp[1] or []:
                _ot, op = self.get(oe)  # ORIENTED_EDGE(name, *, *, edge, orientation)
                edges.append(dict(self.edge(op[3])))
        # A seam (the edge where a periodic surface closes) is used twice by its face;
        # NX's faces have none, so neither do these records.
        tags = [e["tag"] for e in edges]
        edges = [e for e in edges if tags.count(e["tag"]) == 1]
        rec["edges"] = edges
        pts = [_box_points(e) for e in edges]
        flat = [q for group in pts for q in group]
        if apex is not None and loops < 2:
            flat.append(apex)  # a drill point: the face runs to its apex
        if flat:
            rec["box"] = [min(q[i] for q in flat) for i in range(3)] + [
                max(q[i] for q in flat) for i in range(3)
            ]
        return rec


def _box_points(edge) -> list[list[float]]:
    if edge["kind"] != "arc":
        return [edge["start"], edge["end"], *edge.get("poles", [])]
    c, n, r = edge["center"], edge.get("turn", edge["normal"]), edge["radius"]
    if edge["closed"]:
        reach = [r * math.sqrt(max(0.0, 1.0 - n[i] * n[i])) for i in range(3)]
        return [[c[i] - reach[i] for i in range(3)], [c[i] + reach[i] for i in range(3)]]
    x = geom.unit(geom.sub(edge["start"], c))  # the arc turns about n from start to end
    y = geom.cross(n, x)
    v = geom.sub(edge["end"], c)
    sweep = math.atan2(geom.dot(v, y), geom.dot(v, x)) % (2 * math.pi) or 2 * math.pi
    steps = max(8, int(sweep / (math.pi / 90)))
    return [geom.add(c, geom.add(geom.scale(x, r * math.cos(t)), geom.scale(y, r * math.sin(t))))
            for t in (sweep * k / steps for k in range(steps + 1))]  # fmt: skip


SI_MM = {"": 1000.0, ".MILLI.": 1.0, ".CENTI.": 10.0, ".MICRO.": 1e-3, ".KILO.": 1e6}
NAMED_MM = {"INCH": 25.4, "FOOT": 304.8, "MILLIMETRE": 1.0, "MILLIMETER": 1.0}
PART_MM = {"mm": 1.0, "in": 25.4}


def _length_mm(rec) -> float:
    """Millimetres per length unit of the file (1 when it states none)."""
    for kind, params in rec.values():
        parts = [q for q in params if isinstance(q, tuple)] if kind == "" else []
        if not any(q[0] == "LENGTH_UNIT" for q in parts):
            continue
        for name, args in parts:
            if name == "SI_UNIT" and ".METRE." in args:
                return SI_MM.get(args[0] or "", 1.0)
            if name == "CONVERSION_BASED_UNIT" and args and isinstance(args[0], str):
                return NAMED_MM.get(args[0].upper(), 1.0)
    return 1.0


def read(data: bytes, units: str = "mm") -> list[dict]:
    """``[{"name", "faces"}]``: one entry per solid of a single-part STEP file, in the
    part's ``units`` (``mm`` or ``in``)."""
    text = data.decode("latin-1")
    if not text.lstrip("\ufeff \t\r\n").upper().startswith("ISO-10303-21"):
        raise ValueError("not a STEP file (no ISO-10303-21 marker)")
    f = _File(text, 1.0)
    f.scale = _length_mm(f.rec) / PART_MM.get(units, 1.0)
    if any(t in ASSEMBLY for t, _p in f.rec.values()):
        raise ValueError("the STEP file is an assembly (placed components)")
    out: list[dict] = []
    for key in sorted(f.rec):
        kind, p = f.rec[key]
        if kind not in SOLIDS:
            continue
        shells = [p[1]] + (list(p[2]) if kind == "BREP_WITH_VOIDS" and len(p) > 2 else [])
        faces = []
        for shell in shells:
            _st, sp = f.get(shell)  # CLOSED_SHELL / ORIENTED_CLOSED_SHELL
            if _st == "ORIENTED_CLOSED_SHELL":
                _st, sp = f.get(sp[2])
            faces += [f.face(ref) for ref in sp[1] or []]
        out.append({"name": p[0] or f"solid {len(out) + 1}", "faces": faces})
    return out


def surfaces(faces: list[dict]) -> list[tuple]:
    """The surfaces of a solid, one per face: ``(type, *numbers)`` with the type, the
    direction (made to point the same way), the position (a plane's offset along its normal,
    an axis' point nearest the origin, a sphere's or torus' centre) and the size."""
    out: list[tuple] = []
    for face in faces:
        t, n = face["type"], face["dir"]
        if t == BLEND:
            out.append((t, face["radius"], face.get("minor", 0.0)))
            continue
        if t == 0 or geom.norm(n) == 0:
            out.append((0,))
            continue
        n = geom.unit(n)
        k = next(i for i in range(3) if abs(n[i]) > 1e-6)
        if n[k] < 0:
            n = geom.scale(n, -1.0)
        p = face["point"]
        if t == PLANE:
            out.append((t, *n, geom.dot(p, n)))
        elif t == TORUS:  # NX gives a point on the axis, not always the centre
            foot = geom.sub(p, geom.scale(n, geom.dot(p, n)))
            out.append((t, *n, *foot, face["radius"], face["minor"], *_along(face, n)))
        elif t == SPHERE:
            out.append((t, *n, *p, face["radius"], 0.0))
        else:  # NX and STEP give a cone's size differently: its axis is enough
            foot = geom.sub(p, geom.scale(n, geom.dot(p, n)))
            out.append((t, *n, *foot, face["radius"] if t == CYLINDER else 0.0))
    return out


def _along(face: dict, n: list) -> tuple:
    """The face's extent along ``n``: from its circular edges about the axis (exact on both
    sides), else from its box corners (NX's box may be loose: then only overlap counts)."""
    levels = [geom.dot(e["center"], n) for e in face.get("edges", [])
              if e.get("kind") == "arc" and e.get("normal") is not None
              and geom.norm(geom.cross(geom.unit(e["normal"]), n)) < 1e-6]  # fmt: skip
    if levels:
        return (min(levels), max(levels), 1.0)
    box = face.get("box")
    if not box or len(box) != 6:
        return (-math.inf, math.inf, 0.0)
    ends = [geom.dot([box[i], box[j], box[k]], n) for i in (0, 3) for j in (1, 4) for k in (2, 5)]
    return (min(ends), max(ends), 0.0)


def same_surfaces(a: list[dict], b: list[dict], tol: float) -> bool:
    """Whether two solids have the same surfaces (however their faces are split)."""
    return not differing_surfaces(a, b, tol)


def differing_surfaces(a: list[dict], b: list[dict], tol: float) -> list[tuple]:
    """The surfaces of ``a`` not in ``b`` and of ``b`` not in ``a``. NX may describe a
    fillet face only as a blend (its radii): that matches a cylinder or sphere of one of
    them, or a torus of that minor radius."""
    sa, sb = surfaces(a), surfaces(b)

    def radius_of(x):  # a torus' minor radius, a cylinder's or sphere's radius
        if x[0] == TORUS:
            return x[8]
        return {CYLINDER: x[-1], SPHERE: x[-2]}.get(x[0])

    def found(x, pool):
        if x == (0,):
            return False
        for y in pool:
            if BLEND in (x[0], y[0]):
                r = radius_of(y if x[0] == BLEND else x)
                blend = x if x[0] == BLEND else y
                if r is not None and min(abs(r - v) for v in blend[1:]) <= tol:
                    return True
            elif x[0] == y[0] == TORUS:  # same axis and radii, overlapping along the axis
                same = all(abs(u - v) <= tol for u, v in zip(x[1:9], y[1:9], strict=True))
                if x[11] and y[11]:  # both from edges: the same ends
                    same = same and abs(x[9] - y[9]) <= tol and abs(x[10] - y[10]) <= tol
                else:  # a box: overlapping is all it can tell
                    same = same and x[9] <= y[10] + tol and y[9] <= x[10] + tol
                if same:
                    return True
            elif (
                len(x) == len(y)
                and x[0] == y[0]
                and all(abs(u - v) <= tol for u, v in zip(x[1:], y[1:], strict=True))
            ):
                return True
        return False

    return [x for x in sa if not found(x, sb)] + [y for y in sb if not found(y, sa)]
