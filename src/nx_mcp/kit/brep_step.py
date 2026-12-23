"""A BREP shape (``kit/brep.py``) written as a STEP AP214 file NX's importer reads.

    text = brep_step.write([("Frame", model), ("Wheel", other)])

Each item becomes one product with its solids (or, without solids, its open shells) as
exact geometry: lines, conics and B-splines; planes, cylinders, cones, spheres, tori,
swept, B-spline and offset surfaces. No triangles, no approximation. NX-free.

Points where STEP and OpenCASCADE differ:

- OCC allows left-handed surface axes (after mirroring), STEP does not: the axes are made
  right-handed and the face's ``same_sense`` turns over instead.
- OCC keeps "degenerated" edges at a sphere's pole or a cone's tip; STEP has none.
- A periodic B-spline becomes a clamped one, and an edge's spline is cut to the edge, so
  no edge runs across a spline's start.
- STEP wants a loop's edges in order; OCC does not promise it (``_ordered``).
"""

from __future__ import annotations

import math
from collections.abc import Iterable

from nx_mcp.kit import brep, geom
from nx_mcp.kit.brep import BrepError

HEADER = """ISO-10303-21;
HEADER;
FILE_DESCRIPTION(('NXonaut geometry from a FreeCAD file'),'2;1');
FILE_NAME('','2000-01-01T00:00:00',(''),(''),'NXonaut','NXonaut','');
FILE_SCHEMA(('AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }'));
ENDSEC;
DATA;
"""
FOOTER = "ENDSEC;\nEND-ISO-10303-21;\n"


def _number(v: float) -> str:
    if not math.isfinite(v):
        raise BrepError("a number is not finite")
    text = repr(float(v) + 0.0)
    if "e" in text:
        mantissa, exponent = text.split("e")
        return f"{mantissa if '.' in mantissa else mantissa + '.'}E{int(exponent)}"
    return text


def _text(value: str) -> str:
    """A STEP string: quotes doubled, everything outside printable ASCII as \\X2\\."""
    out = []
    for ch in value[:200]:
        code = ord(ch)
        if ch in "'\\":
            out.append(ch * 2)
        elif 32 <= code < 127:
            out.append(ch)
        elif code > 0xFFFF:
            out.append("?")
        elif code >= 32:
            out.append(f"\\X2\\{code:04X}\\X0\\")
    return "'" + "".join(out) + "'"


def _refs(ids: Iterable[int]) -> str:
    return "(" + ",".join(f"#{i}" for i in ids) + ")"


def _numbers(values) -> str:
    return "(" + ",".join(_number(v) for v in values) + ")"


def _knots(flat) -> tuple[list[float], list[int]]:
    knots: list[float] = []
    mults: list[int] = []
    for f in flat:
        if knots and f == knots[-1]:
            mults[-1] += 1
        else:
            knots.append(f)
            mults.append(1)
    return knots, mults


class _Writer:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self.points: dict = {}
        self.vertices: dict = {}
        self.edges: dict = {}

    def add(self, text: str) -> int:
        self.lines.append(text)
        return len(self.lines)

    # -- geometry --------------------------------------------------------------------

    def point(self, p) -> int:
        key = tuple(p)
        if key not in self.points:
            self.points[key] = self.add(f"CARTESIAN_POINT('',{_numbers(p)})")
        return self.points[key]

    def direction(self, d) -> int:
        return self.add(f"DIRECTION('',{_numbers(brep.unit(d))})")

    def axes(self, origin, z, x) -> int:
        return self.add(
            f"AXIS2_PLACEMENT_3D('',#{self.point(origin)},#{self.direction(z)},"
            f"#{self.direction(x)})"
        )

    def vector(self, d) -> int:
        return self.add(f"VECTOR('',#{self.direction(d)},{_number(geom.norm(d))})")

    def curve(self, c) -> int:
        kind = c["kind"]
        if kind == "line":
            return self.add(f"LINE('',#{self.point(c['origin'])},#{self.vector(c['dir'])})")
        if kind in ("circle", "ellipse", "parabola", "hyperbola"):
            at = self.axes(c["origin"], geom.cross(c["x"], c["y"]), c["x"])
            if kind == "circle":
                return self.add(f"CIRCLE('',#{at},{_number(c['r1'])})")
            if kind == "parabola":
                return self.add(f"PARABOLA('',#{at},{_number(c['r1'])})")
            return self.add(f"{kind.upper()}('',#{at},{_number(c['r1'])},{_number(c['r2'])})")
        if kind == "bspline":
            return self.spline(c)
        raise BrepError(f"a curve of type {kind} has no STEP form here")

    def spline(self, c) -> int:
        poles = c["poles"]
        ids = _refs([self.point([x / q[3] for x in q[:3]]) for q in poles])
        knots, mults = _knots(c["flat"])
        closed = ".T." if geom.dist(*[[x / q[3] for x in q[:3]] for q in (poles[0], poles[-1])]) \
            < 1e-7 else ".F."  # fmt: skip
        body = f"{c['degree']},{ids},.UNSPECIFIED.,{closed},.F."
        table = f"({','.join(map(str, mults))}),{_numbers(knots)},.UNSPECIFIED."
        weights = [q[3] for q in poles]
        if max(weights) - min(weights) <= 1e-12 * max(weights):
            return self.add(f"B_SPLINE_CURVE_WITH_KNOTS('',{body},{table})")
        return self.add(
            f"(BOUNDED_CURVE()B_SPLINE_CURVE({body})B_SPLINE_CURVE_WITH_KNOTS({table})"
            f"CURVE()GEOMETRIC_REPRESENTATION_ITEM()"
            f"RATIONAL_B_SPLINE_CURVE({_numbers(weights)})REPRESENTATION_ITEM(''))"
        )

    def surface(self, s) -> tuple[int, bool]:
        """``(id, flipped)``: flipped when STEP's normal runs against OCC's."""
        kind = s["kind"]
        if kind in ("plane", "cylinder", "cone", "sphere", "torus"):
            flipped = geom.dot(geom.cross(s["x"], s["y"]), s["z"]) < 0
            z, origin, x = s["z"], s["origin"], s["x"]
            if kind == "plane":
                return self.add(f"PLANE('',#{self.axes(origin, z, x)})"), flipped
            r = s["radius"]
            if kind == "cone":
                angle = s["angle"]
                if angle < 0:  # STEP: a cone opens along its axis
                    z, angle = geom.scale(z, -1.0), -angle
                at = self.axes(origin, z, x)
                return (self.add(f"CONICAL_SURFACE('',#{at},{_number(r)},{_number(angle)})"),
                        flipped)  # fmt: skip
            at = self.axes(origin, z, x)
            if kind == "torus":
                return (self.add(f"TOROIDAL_SURFACE('',#{at},{_number(r)},{_number(s['minor'])})"),
                        flipped)  # fmt: skip
            name = "CYLINDRICAL" if kind == "cylinder" else "SPHERICAL"
            return self.add(f"{name}_SURFACE('',#{at},{_number(r)})"), flipped
        if kind == "extrusion":
            curve = self.curve(s["curve"])
            return (self.add(f"SURFACE_OF_LINEAR_EXTRUSION('',#{curve},#{self.vector(s['dir'])})"),
                    False)  # fmt: skip
        if kind == "revolution":
            curve = self.curve(s["curve"])
            axis = self.add(
                f"AXIS1_PLACEMENT('',#{self.point(s['origin'])},#{self.direction(s['z'])})"
            )
            return self.add(f"SURFACE_OF_REVOLUTION('',#{curve},#{axis})"), False
        if kind == "bspline_surface":
            return self.spline_surface(s), False
        if kind == "offset":
            basis, flipped = self.surface(s["basis"])
            distance = -s["distance"] if flipped else s["distance"]
            return self.add(f"OFFSET_SURFACE('',#{basis},{_number(distance)},.F.)"), flipped
        raise BrepError(f"a surface of type {kind} has no STEP form here")

    def spline_surface(self, s) -> int:
        grid = s["poles"]
        ids = ",".join(_refs([self.point([x / q[3] for x in q[:3]]) for q in row]) for row in grid)
        ku, mu = _knots(s["fu"])
        kv, mv = _knots(s["fv"])
        closed_u = ".T." if s["period_u"] else ".F."
        closed_v = ".T." if s["period_v"] else ".F."
        body = f"{s['pu']},{s['pv']},({ids}),.UNSPECIFIED.,{closed_u},{closed_v},.F."
        table = (f"({','.join(map(str, mu))}),({','.join(map(str, mv))}),"
                 f"{_numbers(ku)},{_numbers(kv)},.UNSPECIFIED.")  # fmt: skip
        weights = [q[3] for row in grid for q in row]
        if max(weights) - min(weights) <= 1e-12 * max(weights):
            return self.add(f"B_SPLINE_SURFACE_WITH_KNOTS('',{body},{table})")
        rows = ",".join(_numbers([q[3] for q in row]) for row in grid)
        return self.add(
            f"(BOUNDED_SURFACE()B_SPLINE_SURFACE({body})B_SPLINE_SURFACE_WITH_KNOTS({table})"
            f"GEOMETRIC_REPRESENTATION_ITEM()RATIONAL_B_SPLINE_SURFACE(({rows}))"
            f"REPRESENTATION_ITEM('')SURFACE())"
        )

    # -- topology --------------------------------------------------------------------

    def vertex(self, model, node) -> int:
        key = (id(model.shapes), model.key(node))
        if key not in self.vertices:
            self.vertices[key] = self.add(f"VERTEX_POINT('',#{self.point(model.point(node))})")
        return self.vertices[key]

    def edge(self, model, e) -> int:
        key = (id(model.shapes), e["key"])
        if key not in self.edges:
            start, end = e["vertices"]
            c = e["curve"]
            if start is None or end is None:
                raise BrepError("an edge without ends has no STEP form here")
            if c["kind"] == "bspline":
                c = brep.cut(c, e["first"], e["last"])
            a, b = self.vertex(model, start), self.vertex(model, end)
            self.edges[key] = self.add(f"EDGE_CURVE('',#{a},#{b},#{self.curve(c)},.T.)")
        return self.edges[key]

    def face(self, model, face) -> int:
        bounds = []
        for wire in face["wires"]:
            real = [e for e in wire if not e["degenerated"] and e["sign"] in "+-"]
            if not real:
                continue
            if any(e["curve"] is None for e in real):
                raise BrepError("an edge has no 3D curve")
            made = []
            for e in _ordered(model, real, face):
                sense = ".T." if e["sign"] == "+" else ".F."
                made.append(self.add(f"ORIENTED_EDGE('',*,*,#{self.edge(model, e)},{sense})"))
            loop = self.add(f"EDGE_LOOP('',{_refs(made)})")
            bounds.append(self.add(f"FACE_BOUND('',#{loop},.T.)"))
        if not bounds:
            raise BrepError("a face has no edges")
        surface, flipped = self.surface(face["surface"])
        sense = ".T." if (face["sign"] == "+") != flipped else ".F."
        return self.add(f"ADVANCED_FACE('',{_refs(bounds)},#{surface},{sense})")

    def shell(self, model, node, kind: str) -> int:
        faces = [self.face(model, f) for f in model.faces(node) if f["sign"] in "+-"]
        if not faces:
            raise BrepError("a shell has no faces")
        return self.add(f"{kind}('',{_refs(faces)})")

    def solid(self, model, node, name: str) -> int:
        shells = list(model.walk("shell", node))
        if not shells:
            raise BrepError("a solid has no shell")
        if len(shells) > 1:  # the outer shell first
            shells.sort(key=lambda n: -_span([model.point(v) for v in model.walk("vertex", n)]))
        outer, *inner = [self.shell(model, s, "CLOSED_SHELL") for s in shells]
        if not inner:
            return self.add(f"MANIFOLD_SOLID_BREP({_text(name)},#{outer})")
        voids = [self.add(f"ORIENTED_CLOSED_SHELL('',*,#{s},.T.)") for s in inner]
        return self.add(f"BREP_WITH_VOIDS({_text(name)},#{outer},{_refs(voids)})")


def _span(points) -> float:
    if not points:
        return 0.0
    return sum(max(p[i] for p in points) - min(p[i] for p in points) for i in range(3))


def _ends(model, e):
    a, b = (model.key(v) if v is not None else None for v in e["vertices"])
    return (a, b) if e["sign"] == "+" else (b, a)


def _by_face_curves(model, edges: list, face) -> list | None:
    """The loop followed on the face's own (u, v) plane, where the two sides of a seam are
    apart: the order of a loop that passes a vertex twice (a whole torus). None where the
    edges have no such curves (planes)."""
    try:
        ends = []
        for e in edges:
            c, a, b = model.face_curve(face, e)
            pair = [brep.curve_at(c, t)[0] for t in (a, b)]
            ends.append(pair if e["sign"] == "+" else pair[::-1])
    except BrepError:
        return None
    left = list(range(1, len(edges)))
    order = [0]
    while left:
        here = ends[order[-1]][1]
        best = min(left, key=lambda i: geom.dist(ends[i][0], here))
        left.remove(best)
        order.append(best)
    return [edges[i] for i in order]


def _ordered(model, edges: list, face) -> list:
    """The edges of one closed loop head to tail: as stored, reversed, else re-chained
    (an Euler circuit: each vertex is left as often as it is entered)."""
    starts = [_ends(model, e)[0] for e in edges]
    if len(set(starts)) < len(starts):
        followed = _by_face_curves(model, edges, face)
        if followed is not None:
            ends = [_ends(model, e) for e in followed]
            if all(ends[i][1] == ends[(i + 1) % len(ends)][0] for i in range(len(ends))):
                return followed
    for order in (edges, edges[::-1]):
        ends = [_ends(model, e) for e in order]
        if all(ends[i][1] == ends[(i + 1) % len(ends)][0] for i in range(len(ends))):
            return order
    leaving: dict = {}
    for e in reversed(edges):
        leaving.setdefault(_ends(model, e)[0], []).append(e)
    stack: list = [(_ends(model, edges[0])[0], None)]
    out = []
    while stack:
        at, came = stack[-1]
        if leaving.get(at):
            e = leaving[at].pop()
            stack.append((_ends(model, e)[1], e))
        else:
            stack.pop()
            if came is not None:
                out.append(came)
    out.reverse()
    ends = [_ends(model, e) for e in out]
    if len(out) != len(edges) or any(
        ends[i][1] != ends[(i + 1) % len(ends)][0] for i in range(len(ends))
    ):
        raise BrepError("a face boundary does not close")
    return out


def write(items: list[tuple[str, brep.Model]]) -> str:
    """The STEP text of the named shapes (millimetres). Raises :class:`BrepError` when a
    shape has no solid or shell, or geometry STEP cannot hold."""
    w = _Writer()
    app = w.add("APPLICATION_CONTEXT('core data for automotive mechanical design processes')")
    w.add(
        f"APPLICATION_PROTOCOL_DEFINITION('international standard','automotive_design',2000,#{app})"
    )
    product_context = w.add(f"PRODUCT_CONTEXT('',#{app},'mechanical')")
    definition_context = w.add(f"PRODUCT_DEFINITION_CONTEXT('part definition',#{app},'design')")
    length = w.add("(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT(.MILLI.,.METRE.))")
    angle = w.add("(NAMED_UNIT(*)PLANE_ANGLE_UNIT()SI_UNIT($,.RADIAN.))")
    solid_angle = w.add("(NAMED_UNIT(*)SI_UNIT($,.STERADIAN.)SOLID_ANGLE_UNIT())")
    accuracy = w.add(
        f"UNCERTAINTY_MEASURE_WITH_UNIT(LENGTH_MEASURE(1.E-7),#{length},"
        "'distance_accuracy_value','confusion accuracy')"
    )
    context = w.add(
        "(GEOMETRIC_REPRESENTATION_CONTEXT(3)"
        f"GLOBAL_UNCERTAINTY_ASSIGNED_CONTEXT((#{accuracy}))"
        f"GLOBAL_UNIT_ASSIGNED_CONTEXT((#{length},#{angle},#{solid_angle}))"
        "REPRESENTATION_CONTEXT('Context #1','3D Context with UNIT and UNCERTAINTY'))"
    )
    for name, model in items:
        world = w.axes([0.0, 0.0, 0.0], [0.0, 0.0, 1.0], [1.0, 0.0, 0.0])
        solids = [w.solid(model, s, name) for s in model.solids()]
        if solids:
            shape = w.add(
                f"ADVANCED_BREP_SHAPE_REPRESENTATION({_text(name)},"
                f"{_refs([world, *solids])},#{context})"
            )
        else:
            shells = [w.shell(model, s, "OPEN_SHELL") for s in model.walk("shell")]
            if not shells:
                raise BrepError("the shape has no solid and no shell")
            surface = w.add(f"SHELL_BASED_SURFACE_MODEL({_text(name)},{_refs(shells)})")
            shape = w.add(
                f"MANIFOLD_SURFACE_SHAPE_REPRESENTATION({_text(name)},"
                f"{_refs([world, surface])},#{context})"
            )
        product = w.add(f"PRODUCT({_text(name)},{_text(name)},'',(#{product_context}))")
        w.add(f"PRODUCT_RELATED_PRODUCT_CATEGORY('part',$,(#{product}))")
        formation = w.add(f"PRODUCT_DEFINITION_FORMATION('','',#{product})")
        definition = w.add(f"PRODUCT_DEFINITION('design','',#{formation},#{definition_context})")
        holder = w.add(f"PRODUCT_DEFINITION_SHAPE('','',#{definition})")
        w.add(f"SHAPE_DEFINITION_REPRESENTATION(#{holder},#{shape})")
    body = "".join(f"#{i}={line};\n" for i, line in enumerate(w.lines, 1))
    return HEADER + body + FOOTER
