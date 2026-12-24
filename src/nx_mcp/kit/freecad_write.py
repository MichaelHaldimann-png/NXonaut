"""A FreeCAD document written from modelling steps, without FreeCAD: ``freecad_plan`` back.

    made = freecad_write.document("bracket", steps)
    made.save(path)       # an .FCStd (ZIP with Document.xml)
    made.job              # what an installed FreeCAD still has to fill in (freecad_finish)
    made.notes            # steps that could not be written, and why

``steps`` use the shapes of ``freecad_plan`` (``op``, ``key``, ``label`` and per op the
fields below); positions are part coordinates in mm, directions unit vectors:

- ``sketch``: ``frame`` (origin, x, y, normal), ``made`` (``freecad_constraints.back``)
- ``extrude``: sketch, direction, start, end (None: through all), combine, draft (degrees,
  narrowing away from the sketch)
- ``revolve``: sketch, origin, direction, start, end (degrees), combine
- ``hole``: body, positions, normal, diameter, depth, tip_angle, form, counterbore, ...
- ``boolean``: target, tools, operation; ``pattern``/``mirror``: body, features, ...
- ``blend``/``chamfer``: body, points (one on each edge), size
- ``loft``: sketches, combine; ``sweep``: sketch, guide, combine
- ``shell``: body, faces (the open ones), size, outward; ``draft``: body, faces, neutral,
  direction, angle; a face is ``{"normal", "points"}``, points on it
  (``faces`` None: not looked up yet)
- ``fixed``: ``file`` (a STEP file with the solid), ``body`` (the state it replaces)

A number that carries an NX formula (``core.types.Formula``) becomes a FreeCAD expression,
with the values it uses in a spreadsheet (``expressions``, see ``freecad_expressions``).

``combine`` is None (a body of its own) or ``(operation, key)``; a key names a body as it
is after that step. Every NX body becomes a Part Design Body. The file carries no
geometry: FreeCAD computes it (one recompute). A blend or shell needs edge or face numbers and
a fixed body needs a shape, which only FreeCAD can give, so without ``finish`` those are left out.
"""

from __future__ import annotations

import math
import re
import zipfile
from dataclasses import dataclass, field
from xml.sax.saxutils import quoteattr

from nx_mcp.core.types import Formula
from nx_mcp.kit import freecad_form, geom
from nx_mcp.kit.freecad_expressions import Book

NEAR = 1e-6
CODES = {"coincident": 1, "horizontal": 2, "vertical": 3, "parallel": 4, "tangent": 5,
         "distance": 6, "distance_x": 7, "distance_y": 8, "angle": 9, "perpendicular": 10,
         "radius": 11, "equal": 12, "point_on": 13, "symmetric": 14, "block": 17,
         "diameter": 18}  # fmt: skip
NOTHING = -2000  # FreeCAD's "no geometry"
HALF = math.sqrt(0.5)
ORIGIN: dict[str, tuple[str, tuple[float, float, float, float]]] = {
    "X_Axis": ("App::Line", (0, 0, 0, 1)),
    "Y_Axis": ("App::Line", (0, 0, HALF, HALF)),
    "Z_Axis": ("App::Line", (0, -HALF, 0, HALF)),
    "XY_Plane": ("App::Plane", (0, 0, 0, 1)),
    "XZ_Plane": ("App::Plane", (HALF, 0, 0, HALF)),
    "YZ_Plane": ("App::Plane", (0.5, 0.5, 0.5, 0.5)),
}
BOOLEANS = {"unite": 0, "subtract": 1, "intersect": 2}


class Unwritable(Exception):
    """A step has no FreeCAD form here (the text says why)."""


@dataclass
class _Object:
    name: str
    type: str
    label: str
    props: list[str] = field(default_factory=list)


@dataclass
class _Body:
    object: _Object
    origin: dict[str, str]
    group: list[str] = field(default_factory=list)
    tip: str | None = None
    base: str | None = None


@dataclass
class Made:
    """The written document. ``bodies``: step key -> object name of its Body."""

    xml: str
    files: dict[str, str]
    objects: dict[str, str]
    bodies: dict[str, str]
    notes: list[dict]
    job: list[dict]
    formulas: int = 0
    numbers: int = 0  # NX formulas that are only their values here

    def save(self, path) -> None:
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("Document.xml", self.xml)
            for name, text in self.files.items():
                z.writestr(name, text)


# ---------------------------------------------------------------------------
# Properties


def _prop(name: str, kind: str, content: str) -> str:
    return f'<Property name="{name}" type="{kind}">{content}</Property>'


def _num(v: float) -> str:
    return repr(float(v) + 0.0)


def _length(name: str, v: float) -> str:
    return _prop(name, "App::PropertyLength", f'<Float value="{_num(v)}"/>')


def _size(name: str, v: float) -> str:
    return _prop(name, "App::PropertyQuantityConstraint", f'<Float value="{_num(v)}"/>')


def _angle(name: str, v: float) -> str:
    return _prop(name, "App::PropertyAngle", f'<Float value="{_num(v)}"/>')


def _count(name: str, v: int) -> str:
    return _prop(name, "App::PropertyIntegerConstraint", f'<Integer value="{int(v)}"/>')


def _enum(name: str, v: int) -> str:
    return _prop(name, "App::PropertyEnumeration", f'<Integer value="{int(v)}"/>')


def _bool(name: str, v: bool) -> str:
    return _prop(name, "App::PropertyBool", f'<Bool value="{"true" if v else "false"}"/>')


def _string(name: str, v: str) -> str:
    return _prop(name, "App::PropertyString", f"<String value={quoteattr(v)}/>")


def _link(name: str, target: str) -> str:
    return _prop(name, "App::PropertyLink", f'<Link value="{target}"/>')


def _links(name: str, targets: list[str]) -> str:
    rows = "".join(f'<Link value="{t}"/>' for t in targets)
    return _prop(
        name, "App::PropertyLinkList", f'<LinkList count="{len(targets)}">{rows}</LinkList>'
    )


def _sub(name: str, target: str, *subs: str) -> str:
    rows = "".join(f'<Sub value="{s}"/>' for s in subs)
    return _prop(name, "App::PropertyLinkSub",
                 f'<LinkSub value="{target}" count="{len(subs)}">{rows}</LinkSub>')  # fmt: skip


def _subs(name: str, targets: list[str]) -> str:
    rows = "".join(f'<Link obj="{t}" sub=""/>' for t in targets)
    return _prop(name, "App::PropertyLinkSubList",
                 f'<LinkSubList count="{len(targets)}">{rows}</LinkSubList>')  # fmt: skip


def _placement(origin, q) -> str:
    where = " ".join(f'P{a}="{_num(v)}"' for a, v in zip("xyz", origin, strict=True))
    turn = " ".join(f'Q{i}="{_num(v)}"' for i, v in enumerate(q))
    return _prop("Placement", "App::PropertyPlacement", f"<PropertyPlacement {where} {turn}/>")


def _engine(rows: list[tuple[str, str]]) -> str:
    items = "".join(f"<Expression path={quoteattr(p)} expression={quoteattr(e)}/>" for p, e in rows)
    return _prop("ExpressionEngine", "App::PropertyExpressionEngine",
                 f'<ExpressionEngine count="{len(rows)}">{items}</ExpressionEngine>')  # fmt: skip


def _cells(rows: list[tuple[str, str, str]]) -> str:
    """Column A: NX's name, column B: the value, called by its alias."""
    items = "".join(f"<Cell address=\"A{i}\" content={quoteattr(chr(39) + name)}/>"
                    f"<Cell address=\"B{i}\" content={quoteattr('=' + text)} alias=\"{alias}\"/>"
                    for i, (name, alias, text) in enumerate(rows, 1))  # fmt: skip
    return _prop("cells", "Spreadsheet::PropertySheet",
                 f'<Cells Count="{2 * len(rows)}">{items}</Cells>')  # fmt: skip


def _both(form: str, *parts):
    """A number made of others, with the formula made of theirs where one has a formula."""
    texts = [getattr(p, "formula", None) or repr(float(p)) for p in parts]
    value = {"{0}*2": lambda: parts[0] * 2, "{0}*({1}-1)": lambda: parts[0] * (parts[1] - 1)}[
        form
    ]()
    if not any(getattr(p, "formula", None) for p in parts):
        return value
    return Formula(float(value), form.format(*(f"({t})" for t in texts)))


# A sketch without a saved shape is solved while FreeCAD opens the file, which puts it back
# at the origin; an empty compound that carries the placement keeps it where it is.
PLACED = """
CASCADE Topology V1, (c) Matra-Datavision
Locations 1
1
{rows}
Curve2ds 0
Curves 0
Polygon3D 0
PolygonOnTriangulations 0
Surfaces 0
Triangulations 0

TShapes 1
Co
1100000
*

+1 1
"""  # noqa: W291 (OpenCASCADE writes that blank)


def quaternion(x, y, z) -> tuple[float, float, float, float]:
    """``(qx, qy, qz, qw)`` of the rotation whose columns are the unit vectors x, y, z."""
    trace = x[0] + y[1] + z[2]
    options = [
        (x[0] - y[1] - z[2], (None, y[0] + x[1], z[0] + x[2], y[2] - z[1])),
        (y[1] - x[0] - z[2], (y[0] + x[1], None, z[1] + y[2], z[0] - x[2])),
        (z[2] - x[0] - y[1], (z[0] + x[2], z[1] + y[2], None, x[1] - y[0])),
        (trace, (y[2] - z[1], z[0] - x[2], x[1] - y[0], None)),
    ]
    best, row = max(options, key=lambda o: o[0])
    s = 2.0 * math.sqrt(1.0 + best)
    a, b, c, d = (s / 4.0 if v is None else v / s for v in row)
    return a, b, c, d


# ---------------------------------------------------------------------------
# Sketch contents


def _geometry(curves: list[dict], construction) -> str:
    rows = []
    for i, c in enumerate(curves):
        kind = c["type"]
        if kind == "line":
            (a, b), (x, y) = c["start"], c["end"]
            name = "LineSegment"
            values = (f'StartX="{_num(a)}" StartY="{_num(b)}" StartZ="0" '
                      f'EndX="{_num(x)}" EndY="{_num(y)}" EndZ="0"')  # fmt: skip
        else:
            x, y = c["center"]
            values = (f'CenterX="{_num(x)}" CenterY="{_num(y)}" CenterZ="0" '
                      'NormalX="0" NormalY="0" NormalZ="1" ')  # fmt: skip
            if kind == "ellipse":
                name = "Ellipse"
                values += (f'MajorRadius="{_num(c["major_radius"])}" '
                           f'MinorRadius="{_num(c["minor_radius"])}" '
                           f'AngleXU="{_num(math.radians(c["rotation"]))}"')  # fmt: skip
            else:
                name = "ArcOfCircle" if kind == "arc" else "Circle"
                values += f'AngleXU="0" Radius="{_num(c["radius"])}"'
            if kind == "arc":
                values += (f' StartAngle="{_num(math.radians(c["start_angle"]))}" '
                           f'EndAngle="{_num(math.radians(c["end_angle"]))}"')  # fmt: skip
        flags = ("1" if i in construction else "0").rjust(2, "0") + "0"
        rows.append(
            f'<Geometry type="Part::Geom{name}" id="{i + 1}"><GeoExtensions count="1">'
            f'<GeoExtension type="Sketcher::SketchGeometryExtension" id="{i + 1}" '
            f'internalGeometryType="0" geometryModeFlags="{flags.rjust(32, "0")}"/>'
            f"</GeoExtensions><{name} {values}/>"
            f'<Construction value="{int(i in construction)}"/></Geometry>'
        )
    return _prop("Geometry", "Part::PropertyGeometryList",
                 f'<GeometryList count="{len(rows)}">{"".join(rows)}</GeometryList>')  # fmt: skip


def _constraints(items: list[dict]) -> str:
    rows, names = [], set()
    for c in items:
        name = c.get("name") or ""
        name = "" if name in names else name
        names.add(name)
        refs = [r or (NOTHING, 0) for r in c["refs"]]
        at = " ".join(f'{w}="{i}" {w}Pos="{p}"'
                      for w, (i, p) in zip(("First", "Second", "Third"), refs, strict=True))  # fmt: skip
        rows.append(
            f'<Constrain Name={quoteattr(name)} Type="{CODES[c["type"]]}" '
            f'Value="{_num(c.get("value", 0.0))}" {at} LabelDistance="10" LabelPosition="0" '
            'IsDriving="1" IsInVirtualSpace="0" IsActive="1"/>'
        )
    return _prop("Constraints", "Sketcher::PropertyConstraintList",
                 f'<ConstraintList count="{len(rows)}">{"".join(rows)}</ConstraintList>')  # fmt: skip


def positions(points: list) -> dict:
    """A sketch of centre points: small circles, dimensioned from the sketch origin."""
    from nx_mcp.kit.freecad_constraints import back

    curves = [{"type": "circle", "center": p, "radius": 1.0} for p in points]
    rules = [{"type": "equal_radius", "curves": [0, i]} for i in range(1, len(points))]
    made = back(curves, rules, [{"kind": "radius", "first": 0}])
    for i, p in enumerate(points):
        for k, kind in enumerate(("distance_x", "distance_y")):
            if abs(p[k]) < 1e-9:
                refs: tuple = ((i, 3), (-2 + k, 0), None)
                made["constraints"].append({"type": "point_on", "refs": refs})
                continue
            pair = [(-1, 1), (i, 3)] if p[k] > 0 else [(i, 3), (-1, 1)]
            made["constraints"].append({"type": kind, "refs": (*pair, None), "value": abs(p[k])})
    return made


# ---------------------------------------------------------------------------
# The document


def document(
    label: str, steps: list[dict], finish: bool = False, expressions: dict | None = None
) -> Made:
    """The FreeCAD document of the steps (module doc). ``finish``: write blends, chamfers
    and fixed bodies too, for ``freecad_finish`` to complete."""
    return _Writer(label, steps, finish, expressions or {}).run()


def _parallel(a, b) -> bool:
    return geom.norm(geom.cross(a, b)) < 1e-7


class _Writer:
    def __init__(self, label: str, steps: list[dict], finish: bool, expressions: dict) -> None:
        self.label, self.steps, self.finish = label, steps, finish
        self.objects: list[_Object] = []
        self.names: set[str] = set()
        self.labels: set[str] = set()
        self.bodies: list[_Body] = []
        self.state: dict[str, _Body] = {}  # step key -> the body it leaves
        self.sketches: dict[str, dict] = {}
        self.drawn: dict[str, tuple[_Body | None, _Object]] = {}
        self.made: dict[str, str] = {}
        self.notes: list[dict] = []
        self.job: list[dict] = []
        self.files: dict[str, str] = {}
        self.sheet = self.object("Spreadsheet::Sheet", "Expressions")
        self.book = Book(expressions, self.sheet.name)
        self.book.pending = {c["name"] for s in steps if s["op"] == "sketch"
                             for c in s["made"]["constraints"] if c.get("name")}  # fmt: skip
        self.lost: dict[str, str] = {}  # keys of steps left out, with the reason

    def run(self) -> Made:
        for step in self.steps:
            try:
                getattr(self, "_" + step["op"])(step)
            except Unwritable as reason:
                self.lost[step["key"]] = str(reason)
                self.notes.append({"key": step["key"], "label": step["label"],
                                   "reason": str(reason)})  # fmt: skip
                before = step.get("body") or step.get("target") or (step.get("combine") or "  ")[1]
                if before in self.state:  # what follows goes on without it
                    self.state[step["key"]] = self.state[before]
        for key, step in self.sketches.items():  # used by no feature: still worth having
            if key not in self.drawn:
                self.draw(step, None)
        if self.book.cells:
            self.sheet.props.append(_cells(self.book.cells))
        else:
            self.objects.remove(self.sheet)
        for b in self.bodies:
            b.object.props += [_links("Group", b.group), _link("Origin", b.origin[""])]
            if b.tip:
                b.object.props.append(_link("Tip", b.tip))
            if b.base:
                b.object.props.append(_link("BaseFeature", b.base))
        tips = {b.tip for b in self.bodies}
        for o in self.objects:
            hidden = o.type.startswith(("Sketcher::", "PartDesign::", "Part::", "App::")) and (
                o.name not in tips and o.type != "PartDesign::Body"
            )
            if hidden and not (o.type.startswith("Sketcher::") and self.standalone(o)):
                o.props.append(_bool("Visibility", False))
        bodies = {k: b.object.name for k, b in self.state.items()}
        return Made(self.xml(), self.files, dict(self.made), bodies, self.notes, self.job,
                    self.book.made, self.book.kept)  # fmt: skip

    def standalone(self, o: _Object) -> bool:
        return any(b is None and s is o for b, s in self.drawn.values())

    def xml(self) -> str:
        head = "".join(f'<Object type="{o.type}" name="{o.name}" id="{i}" Touched="1"/>\n'
                       for i, o in enumerate(self.objects, 1))  # fmt: skip
        data = "".join(
            f'<Object name="{o.name}"><Properties Count="{len(o.props) + 1}" '
            f'TransientCount="0">{_string("Label", o.label)}{"".join(o.props)}'
            "</Properties></Object>\n"
            for o in self.objects
        )
        n = len(self.objects)
        return (
            '<?xml version="1.0" encoding="utf-8"?>\n'
            # 0.21 is the oldest version tested: newer ones convert what they changed since
            '<Document SchemaVersion="4" ProgramVersion="0.21R33771 (Git)" FileVersion="1">\n'
            f'<Properties Count="1" TransientCount="0">{_string("Label", self.label)}'
            f'</Properties>\n<Objects Count="{n}">\n{head}</Objects>\n'
            f'<ObjectData Count="{n}">\n{data}</ObjectData>\n</Document>\n'
        )

    # -- objects ---------------------------------------------------------------------

    def object(self, kind: str, name: str, label: str | None = None) -> _Object:
        base = re.sub(r"[^A-Za-z0-9_]", "", name) or "Object"
        n, unique = 0, base
        while unique in self.names:
            n += 1
            unique = f"{base}{n:03d}"
        self.names.add(unique)
        text = " ".join("".join(c if c.isprintable() else " " for c in label or unique).split())
        n, shown = 0, text or unique
        while shown in self.labels:
            n += 1
            shown = f"{text} ({n})"
        self.labels.add(shown)
        made = _Object(unique, kind, shown)
        self.objects.append(made)
        return made

    def body(self, label: str) -> _Body:
        o = self.object("PartDesign::Body", "Body", label)
        origin = self.object("App::Origin", "Origin")
        names = {"": origin.name}
        for role, (kind, q) in ORIGIN.items():
            part = self.object(kind, role)
            part.props += [_string("Role", role), _placement((0, 0, 0), q)]
            names[role] = part.name
        origin.props.append(_links("OriginFeatures", [n for r, n in names.items() if r]))
        made = _Body(o, names)
        self.bodies.append(made)
        return made

    def of(self, key: str) -> _Body:
        found = self.state.get(key)
        if found is None:
            raise Unwritable("the body it works on was not written"
                             + (f" ({self.lost[key]})" if key in self.lost else ""))  # fmt: skip
        return found

    def feature(self, step: dict, body: _Body, kind: str, *props: str, **ties) -> _Object:
        """A feature at the end of ``body``. ``ties``: numbers that may carry a formula."""
        o = self.object("PartDesign::" + kind, kind, step["label"])
        o.props += [_link("BaseFeature", body.tip)] if body.tip else []
        o.props += [*props, *self.tied(ties)]
        body.group.append(o.name)
        body.tip = o.name
        self.state[step["key"]] = body
        self.made[step["key"]] = o.name
        return o

    def tied(self, ties: dict) -> list[str]:
        found = [(k, text) for k, v in ties.items() if (text := self.book.tie(v))]
        return [_engine(found)] if found else []

    # -- sketches --------------------------------------------------------------------

    def _sketch(self, step: dict) -> None:
        if not step["made"]["geometry"]:
            raise Unwritable("the sketch has no curves FreeCAD can hold")
        self.sketches[step["key"]] = step

    def draw(self, step: dict, body: _Body | None, shift=(0.0, 0.0, 0.0), extra=None) -> _Object:
        """The sketch in ``body``: drawn once, and again for another body or offset."""
        plain = extra is None and geom.norm(shift) < NEAR
        done = self.drawn.get(step["key"])
        if plain and done is not None and done[0] is body:
            return done[1]
        f, made = step["frame"], step["made"]
        curves, construction = list(made["geometry"]), set(made["construction"])
        if extra is not None:
            construction.add(len(curves))
            curves.append(extra)
        rules = list(made["constraints"])
        if extra is not None:
            rules.append({"type": "block", "refs": ((len(curves) - 1, 0), None, None)})
        o = self.object("Sketcher::SketchObject", "Sketch", step["label"])
        o.props += [
            _geometry(curves, construction),
            _constraints(rules),
            *self.placed(o, geom.add(f["origin"], shift), f["x"], f["y"], f["normal"]),
        ]
        o.props += self.sizes(o, rules)
        if body is not None:
            body.group.append(o.name)
        if step["key"] not in self.drawn:
            self.drawn[step["key"]] = (body, o)
            self.made[step["key"]] = o.name
        return o

    def sizes(self, o: _Object, rules: list[dict]) -> list[str]:
        """The formulas of a sketch's named dimensions, which other formulas may use."""
        own = {}
        for c in rules:
            row = self.book.known.get(c.get("name") or "")
            if row is None or c["name"] in own:
                continue
            angle = c["type"] == "angle"
            value = math.degrees(c["value"]) if angle else c["value"]
            if row["units"] == ("deg" if angle else "mm") and abs(value - row["value"]) < 1e-6:
                own[c["name"]] = (value, (o.name, row["units"]))
        first = {name: at for name, (_, at) in own.items() if name not in self.book.dims}
        before = dict(self.book.dims)
        self.book.dims.update({name: at for name, (_, at) in own.items()})
        found = [(f"Constraints.{name}", text) for name, (value, _) in own.items()
                 if (text := self.book.dimension(name, value, o.name))]  # fmt: skip
        self.book.dims = {**before, **first}
        return [_engine(found)] if found else []

    def placed(self, o: _Object, origin, x, y, z) -> list[str]:
        """The placement of a sketch, and the empty shape that keeps it (``PLACED``)."""
        name = f"{o.name}.Shape.brp"
        rows = "\n".join(" ".join(_num(v) for v in (x[i], y[i], z[i], origin[i])) for i in range(3))
        self.files[name] = PLACED.format(rows=rows)
        return [_enum("MapMode", 0), _placement(origin, quaternion(x, y, z)),
                _prop("Shape", "Part::PropertyPartShape", f'<Part file="{name}"/>')]  # fmt: skip

    def helper(self, body: _Body, label: str, origin, normal, points=()) -> _Object:
        """A sketch that only gives a line, a plane or centres to a feature."""
        x, y, z = geom.frame_from_normal(normal)
        local = [[geom.dot(geom.sub(p, origin), a) for a in (x, y)] for p in points]
        empty: dict = {"geometry": [], "construction": set(), "constraints": []}
        made = positions(local) if points else empty
        o = self.object("Sketcher::SketchObject", "Sketch", label)
        o.props += [_geometry(made["geometry"], made["construction"]),
                    _constraints(made["constraints"]),
                    *self.placed(o, origin, x, y, z)]  # fmt: skip
        body.group.append(o.name)
        return o

    def profile(self, step: dict) -> dict:
        found = self.sketches.get(step["sketch"])
        if found is None:
            raise Unwritable("its sketch was not written")
        return found

    def host(self, step: dict) -> tuple[_Body, str]:
        """``(body, operation)``: where a sketched feature goes."""
        combine = step.get("combine")
        if combine is None:
            return self.body(step.get("body_label") or step["label"]), "unite"
        if combine[0] == "intersect":
            raise Unwritable("FreeCAD has no feature that keeps only the common volume")
        return self.of(combine[1]), combine[0]

    # -- features --------------------------------------------------------------------

    def _extrude(self, step: dict) -> None:
        sketch = self.profile(step)
        n, d = sketch["frame"]["normal"], step["direction"]
        if not _parallel(n, d):
            raise Unwritable("it runs at an angle to its sketch")
        low, high = step["start"], step["end"]
        if high is None and low is None:
            if step.get("combine") is None:
                raise Unwritable("a new body without an end")
        elif high is None or low is None or high < NEAR:  # look along the other direction
            if high is not None:
                d, low, high = geom.scale(d, -1.0), -high, None if low is None else -low
            if high is None and (step.get("combine") is None or low < -NEAR):
                raise Unwritable("it goes through all from a point behind its sketch")
        draft = step.get("draft") or 0.0
        if draft and (high is None or low is None or abs(low) > NEAR):
            raise Unwritable("a draft on an extrude that does not start at its sketch")
        shift = geom.scale(d, low) if low is not None and low > NEAR else [0.0, 0.0, 0.0]
        body, operation = self.host(step)
        cut = operation == "subtract"
        drawn = self.draw(sketch, body, shift)
        props = [_sub("Profile", drawn.name), _bool("Reversed", (geom.dot(n, d) > 0) == cut)]
        ties = {}
        if high is None:
            props += [_enum("Type", 1), _bool("Midplane", low is None)]
        elif low > -NEAR:
            props += [_enum("Type", 0), _length("Length", high - low)]
            props += [_angle("TaperAngle", -draft)] if draft else []
            ties = {"Length": high if abs(low) < NEAR else None, "TaperAngle": -draft}
        elif abs(low + high) < NEAR:
            props += [_enum("Type", 0), _length("Length", high - low), _bool("Midplane", True)]
            ties = {"Length": _both("{0}*2", high)}
        else:
            props += [_enum("Type", 4), _length("Length", high), _length("Length2", -low)]
            ties = {"Length": high, "Length2": -low}
        self.feature(step, body, "Pocket" if cut else "Pad", *props, **ties)

    def _revolve(self, step: dict) -> None:
        sketch = self.profile(step)
        f = sketch["frame"]
        away = geom.sub(step["origin"], f["origin"])
        start = [geom.dot(away, f[a]) for a in "xy"]
        way = [geom.dot(step["direction"], f[a]) for a in "xy"]
        if abs(geom.dot(away, f["normal"])) > 1e-5 or abs(geom.norm(way) - 1.0) > 1e-7:
            raise Unwritable("its axis is not in the plane of its sketch")
        low, high = step["start"], step["end"]
        whole, middle = high - low > 360.0 - NEAR, abs(low + high) < NEAR
        if not (whole or middle or abs(low) < NEAR or abs(high) < NEAR):
            raise Unwritable("it starts at an angle to its sketch")
        body, operation = self.host(step)
        extra, axis = None, None
        for name, k in (("H_Axis", 0), ("V_Axis", 1)):
            if abs(start[1 - k]) < 1e-9 and abs(way[1 - k]) < 1e-12:
                axis, back = name, way[k] < 0
        if axis is None:
            size = max(1.0, geom.norm(start))
            extra = {"type": "line", "start": start,
                     "end": geom.add(start, geom.scale(way, size))}  # fmt: skip
            axis, back = f"Axis{len(sketch['made']['construction'])}", False
        drawn = self.draw(sketch, body, extra=extra)
        if not whole and not middle and abs(high) < NEAR:
            back = not back
        props = [_sub("Profile", drawn.name), _sub("ReferenceAxis", drawn.name, axis),
                 _angle("Angle", 360.0 if whole else high - low), _enum("Type", 0),
                 _bool("Midplane", middle and not whole), _bool("Reversed", back)]  # fmt: skip
        angle = (
            None if whole else _both("{0}*2", high) if middle else high if abs(low) < NEAR else -low
        )
        self.feature(step, body, "Groove" if operation == "subtract" else "Revolution", *props,
                     Angle=angle)  # fmt: skip

    def sections(self, step: dict, keys: list[str]) -> list[dict]:
        return [self.profile({"sketch": key}) for key in keys]

    def _loft(self, step: dict) -> None:
        sketches = self.sections(step, step["sketches"])
        body, operation = self.host(step)
        first, *others = [self.draw(s, body).name for s in sketches]
        self.feature(step, body, ("Subtractive" if operation == "subtract" else "Additive") + "Loft",
                     _sub("Profile", first), _subs("Sections", others), _bool("Ruled", False),
                     _bool("Closed", False))  # fmt: skip

    def _sweep(self, step: dict) -> None:
        section, guide = self.sections(step, [step["sketch"], step["guide"]])
        made = guide["made"]
        curves = [c for i, c in enumerate(made["geometry"]) if i not in made["construction"]]
        smooth = freecad_form.path(curves)
        if smooth is None:
            raise Unwritable("its path is no single chain of lines and arcs")
        body, operation = self.host(step)
        profile, spine = (self.draw(s, body).name for s in (section, guide))
        self.feature(step, body, ("Subtractive" if operation == "subtract" else "Additive") + "Pipe",
                     _sub("Profile", profile), _sub("Spine", spine), _subs("Sections", []),
                     _enum("Mode", 0), _enum("Transformation", 0),
                     _enum("Transition", 0 if smooth else 1))  # fmt: skip

    def _shell(self, step: dict) -> None:
        if step["faces"] == [] and self.finish:
            raise Unwritable("a closed hollow: FreeCAD's shell needs an open face")
        self.dressed(step, "Thickness", _length("Value", step["size"]), _enum("Mode", 0),
                     _enum("Join", 1), _bool("Reversed", not step["outward"]),
                     Value=step["size"])  # fmt: skip

    def _draft(self, step: dict) -> None:
        if self.finish and step["faces"] is not None and not (step["faces"] and step["neutral"]):
            raise Unwritable("its faces were not found")
        self.dressed(step, "Draft", _angle("Angle", abs(step["angle"])), _bool("Reversed", False),
                     Angle=step["angle"] if step["angle"] > 0 else -step["angle"])  # fmt: skip

    def _hole(self, step: dict) -> None:
        body = self.of(step["body"])
        n = step["normal"]
        origin = geom.scale(n, geom.dot(step["positions"][0], n))
        centres = self.helper(body, f"{step['label']} centres", origin, n, step["positions"])
        form = step["form"]
        props = [_sub("Profile", centres.name), _length("Diameter", step["diameter"]),
                 _enum("ThreadType", 0), _bool("Threaded", False),
                 _enum("DepthType", 0 if step["depth"] else 1), _enum("DrillPoint", 1),
                 _angle("DrillPointAngle", step.get("tip_angle") or 118.0),
                 _enum("HoleCutType", {"counterbore": 1, "countersink": 2}.get(form, 0))]  # fmt: skip
        ties = {"Diameter": step["diameter"], "Depth": step["depth"]}
        if step["depth"]:
            props.append(_length("Depth", step["depth"]))
        if form in ("counterbore", "countersink"):
            top = step[form]
            props += [
                _bool("HoleCutCustomValues", True),
                _length("HoleCutDiameter", top["diameter"]),
            ]
            props.append(_length("HoleCutDepth", top["depth"]) if form == "counterbore"
                         else _angle("HoleCutCountersinkAngle", top["angle"]))  # fmt: skip
            ties["HoleCutDiameter"] = top["diameter"]
            ties["HoleCutDepth"] = top.get("depth")
        self.feature(step, body, "Hole", *props, **ties)

    def _boolean(self, step: dict) -> None:
        body = self.of(step["target"])
        tools = [self.of(t) for t in step["tools"]]
        if body in tools or len({id(t) for t in tools}) != len(tools):
            raise Unwritable("a body is used twice")
        for t in tools:
            t.object.props.append(_bool("Visibility", False))
        self.feature(step, body, "Boolean", _links("Group", [t.object.name for t in tools]),
                     _enum("Type", BOOLEANS[step["operation"]]))  # fmt: skip

    def originals(self, step: dict, body: _Body) -> str:
        names = [self.made.get(k) for k in step["features"]]
        if not names or any(n not in body.group for n in names):
            raise Unwritable("a feature it repeats was not written in the same body")
        return _links("Originals", [n for n in names if n])

    def axis(self, body: _Body, label: str, direction, origin=None) -> tuple[str, str, bool]:
        """``(object, sub, reversed)`` of a line along ``direction`` (through ``origin``)."""
        for k, role in enumerate(("X_Axis", "Y_Axis", "Z_Axis")):
            unit = [float(i == k) for i in range(3)]
            on = origin is None or geom.norm(geom.cross(origin, unit)) < NEAR
            if _parallel(direction, unit) and on:
                return body.origin[role], "", geom.dot(direction, unit) < 0
        made = self.helper(body, label, origin or [0.0, 0.0, 0.0], direction)
        return made.name, "N_Axis", False

    def _pattern(self, step: dict) -> None:
        body, p = self.of(step["body"]), step["parameters"]
        originals = self.originals(step, body)
        note = f"{step['label']} axis"
        if step["layout"] == "circular":
            count, angle = p["count"], p["angle"]
            target, sub, back = self.axis(body, note, p["axis"]["direction"], p["axis"]["origin"])
            whole = abs(abs(angle) * count - 360.0) < 1e-6
            total = 360.0 if whole else abs(angle) * (count - 1)
            if total > 360.0 + NEAR:
                raise Unwritable("a pattern of more than one turn")
            self.feature(step, body, "PolarPattern", originals, _sub("Axis", target, sub),
                         _bool("Reversed", back != (angle < 0)), _angle("Angle", total),
                         _count("Occurrences", count), Occurrences=count,
                         Angle=None if whole or angle < 0 else _both("{0}*({1}-1)", angle, count),
                         )  # fmt: skip
            return
        rows = []
        for tail in ("", "2"):
            count = p.get("count" + tail, 1)
            if count > 1:
                d, spacing = p["direction" + tail], p["spacing" + tail]
                target, sub, back = self.axis(body, note, d)
                rows.append((_sub("Direction", target, sub), _bool("Reversed", back != (spacing < 0)),
                             _length("Length", abs(spacing) * (count - 1)),
                             _count("Occurrences", count),
                             {"Occurrences": count, "Length": None if spacing < 0
                              else _both("{0}*({1}-1)", spacing, count)}))  # fmt: skip
        if len(rows) == 1:
            self.feature(step, body, "LinearPattern", originals, *rows[0][:-1], **rows[0][-1])
            return
        inner = []
        for i, row in enumerate(rows, 1):
            o = self.object("PartDesign::LinearPattern", "LinearPattern", f"{step['label']} {i}")
            o.props += [*row[:-1], _links("Originals", []), *self.tied(row[-1])]
            inner.append(o.name)
        body.group += inner
        self.feature(step, body, "MultiTransform", originals, _links("Transformations", inner))

    def _mirror(self, step: dict) -> None:
        body = self.of(step["body"])
        originals = self.originals(step, body)
        target, sub = None, ""
        for role, k in (("YZ_Plane", 0), ("XZ_Plane", 1), ("XY_Plane", 2)):
            unit = [float(i == k) for i in range(3)]
            if _parallel(step["normal"], unit) and abs(step["origin"][k]) < NEAR:
                target = body.origin[role]
        if target is None:  # a sketch stands for the plane through its upright axis
            x, y, z = geom.frame_from_normal(step["normal"])
            o = self.object("Sketcher::SketchObject", "Sketch", f"{step['label']} plane")
            o.props += [_geometry([], ()), _constraints([]),
                        *self.placed(o, step["origin"], z, x, y)]  # fmt: skip
            body.group.append(o.name)
            target, sub = o.name, "V_Axis"
        self.feature(step, body, "Mirrored", originals, _sub("MirrorPlane", target, sub))

    def _blend(self, step: dict) -> None:
        self.dressed(step, "Fillet", _size("Radius", step["size"]), Radius=step["size"])

    def _chamfer(self, step: dict) -> None:
        second, angle = step.get("size2"), step.get("angle")
        if angle is not None or (second is not None and abs(second - step["size"]) > NEAR):
            raise Unwritable("a chamfer with two sizes: FreeCAD may swap its sides")
        self.dressed(step, "Chamfer", _size("Size", step["size"]), _enum("ChamferType", 0),
                     Size=step["size"])  # fmt: skip

    def dressed(self, step: dict, kind: str, *props: str, **ties) -> None:
        body = self.of(step["body"])
        if not self.finish:
            what = "faces" if "faces" in step else "edges"
            raise Unwritable(f"its {what} can only be named with FreeCAD installed")
        if body.tip is None:
            raise Unwritable("there is no body before it")
        base = body.tip
        o = self.feature(step, body, kind, _sub("Base", base), *props, **ties)
        if "faces" not in step:
            self.job.append({"do": "edges", "object": o.name, "base": base,
                             "points": step["points"]})  # fmt: skip
            return
        task = {"do": "faces", "object": o.name, "base": base, "faces": step["faces"]}
        if step["op"] == "draft":
            pull = geom.scale(step["direction"], -1.0 if step["angle"] < 0 else 1.0)
            task.update(neutral=step["neutral"], pull=pull)
        self.job.append(task)

    def _fixed(self, step: dict) -> None:
        if not self.finish:
            raise Unwritable(step.get("reason") or "it needs FreeCAD installed")
        shape = self.object("Part::Feature", "Solid", f"{step['label']} (geometry)")
        old = self.state.get(step.get("body") or "")
        body = self.body(old.object.label if old else step.get("body_label") or step["label"])
        body.base = shape.name
        base = self.object("PartDesign::FeatureBase", "BaseFeature", step["label"])
        base.props.append(_link("BaseFeature", shape.name))
        body.group.append(base.name)
        body.tip = base.name
        if old is not None:  # what led here stays in the file, hidden, in the old body
            old.object.props.append(_bool("Visibility", False))
            for key, b in list(self.state.items()):
                if b is old:
                    self.state[key] = body
        self.state[step["key"]] = body
        self.made[step["key"]] = base.name
        self.job.append({"do": "shape", "object": shape.name, "file": step.get("file"),
                         "volume": step.get("volume"), "center": step.get("center")})  # fmt: skip
