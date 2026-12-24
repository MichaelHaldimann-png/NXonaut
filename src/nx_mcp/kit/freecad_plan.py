"""How a FreeCAD document is rebuilt in NX: its objects as ordered modelling steps.

    plan = freecad_plan.make(fcstd.read(path))
    for item in plan.items:         # one per finished object (a Body, a Cut, a shape)
        item.ops                    # sketch, extrude, revolve, hole, blend, pattern ...
        item.notes                  # what did not come over as a feature, and why
    plan.skipped                    # objects left out

NX-free and pure: ``domains/parts_files/freecad.py`` runs the steps. Three levels, best
first, for every FreeCAD feature:

1. **Native**: the NX feature of the same kind, with FreeCAD's numbers.
2. **Tool body**: FreeCAD stores what a feature adds or removes (``AddSubShape``). A
   feature without an NX form here (a helix, a scaled pipe) comes in as that exact solid and is
   united or subtracted, so everything before and after it stays parametric.
3. **Geometry**: the object's saved shape at that feature replaces what came before (an
   unusual pattern, say); features after it are native again.

Lofts, pipes, tapers, shells and drafts are native too, but two kernels may shape them
slightly differently. An item with one of them has a ``careful`` twin, planned without them
(levels 2 and 3), for when the rebuilt body turns out not to be FreeCAD's.

Nothing is guessed: extents come from the saved shapes and are checked to be straight
prisms, so an unusual option can only lead to level 2 or 3, not to another shape.

Frames: a feature's coordinates are local to its Body, a Body sits in an ``App::Part``;
``frame`` is the product of those placements and every step is in the part's coordinates.
Edges are found by FreeCAD's own numbering in the saved shape and handed on as points.

A number FreeCAD works out by a formula keeps it: ``op["formulas"]`` (and ``formula`` of a
sketch dimension) next to the number itself, and ``Plan.cells`` are the spreadsheet values
they use. The number always stands, so a formula NX does not take costs nothing else.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from nx_mcp.kit import brep, freecad_form, freecad_formula, freecad_sketch, geom
from nx_mcp.kit.brep import BrepError, apply, compose, turn
from nx_mcp.kit.fcstd import Document, Obj

NEAR = 1e-6
PRINCIPAL = {
    "xy": [0.0, 0.0, 1.0],
    "xz": [0.0, -1.0, 0.0],
    "yz": [1.0, 0.0, 0.0],
}  # nx_create_sketch's planes and their normals
CONTAINERS = ("App::Part", "App::DocumentObjectGroup", "Assembly::AssemblyObject")
# Properties through which a feature uses up another object.
CONSUMING = ("Base", "Tool", "Shapes", "Source", "Links", "Profile", "Sections", "Spine",
             "BaseFeature", "Objects", "Group")  # fmt: skip
HELPERS = ("PartDesign::ShapeBinder", "PartDesign::SubShapeBinder", "PartDesign::Plane",
           "PartDesign::Line", "PartDesign::Point", "PartDesign::CoordinateSystem",
           "Part::Datum", "Part::LocalCoordinateSystem")  # fmt: skip
REPEATS = ("PartDesign::LinearPattern", "PartDesign::PolarPattern", "PartDesign::Mirrored",
           "PartDesign::MultiTransform")  # fmt: skip
MAX_NESTING = 60
MAX_COPIES = 60  # copies of a pattern brought in as solids


class NotNative(Exception):
    """A feature has no native NX form here (the text says why)."""


@dataclass
class Item:
    """One finished object. ``model`` is its saved geometry in part coordinates, the
    reference the rebuilt body is compared with (and what comes in when a step fails)."""

    name: str
    label: str
    type: str
    ops: list[dict] = field(default_factory=list)
    models: list[tuple[str, brep.Model]] = field(default_factory=list)
    notes: list[dict] = field(default_factory=list)
    careful: Item | None = None

    @property
    def native(self) -> int:
        return sum(1 for op in self.ops if op["op"] not in ("body", "sketch"))


@dataclass
class Plan:
    items: list[Item] = field(default_factory=list)
    skipped: list[dict] = field(default_factory=list)
    cells: list[freecad_formula.Cell] = field(default_factory=list)


def make(doc: Document, only: list[str] | None = None, geometry: bool = False) -> Plan:
    """The plan of a document. ``only``: names or labels of the objects wanted;
    ``geometry``: every object as geometry, no features."""
    book = freecad_formula.Book(doc)
    plan = _Planner(doc, only, geometry, book).run()
    if any(_shaped(item) for item in plan.items):
        twins = _Planner(doc, only, geometry, book, careful=True).run().items
        for item, twin in zip(plan.items, twins, strict=True):
            if _shaped(item):
                item.careful = twin
    plan.cells = book.cells
    return plan


def _shaped(item: Item) -> bool:
    """Whether the item has a feature another kernel may shape differently."""
    return any(op["op"] in ("loft", "sweep", "shell", "draft") or op.get("draft")
               for op in item.ops)  # fmt: skip


def _close_to(a, b) -> bool:
    return geom.dist(a, b) <= NEAR


def _parallel(a, b) -> bool:
    return geom.norm(geom.cross(brep.unit(a), brep.unit(b))) <= 1e-7


def frame_of(m):
    """``(origin, x, y, z)`` of a placement matrix."""
    return ([m[i][3] for i in range(3)], *([m[i][k] for i in range(3)] for k in range(3)))


def _tidy(v) -> list[float]:
    return [round(x, 12) + 0.0 for x in v]


def sketch_frame(m) -> dict:
    """Where NX's sketch lies for FreeCAD's sketch placement ``m``: a principal plane
    (``mirrored`` when its normal is the opposite one), else a datum plane to be made, on
    which NX puts the origin at the part origin dropped onto it (``shift``)."""
    origin, x, _y, n = (_tidy(v) for v in frame_of(m))
    for name, normal in PRINCIPAL.items():
        if _parallel(n, normal):
            return {"principal": name, "origin": origin, "x_axis": x, "shift": [0.0, 0.0],
                    "mirrored": geom.dot(n, normal) < 0, "normal": n}  # fmt: skip
    foot = geom.scale(n, geom.dot(origin, n))
    offset = geom.sub(origin, foot)
    return {"plane": {"origin": origin, "normal": n}, "x_axis": x, "mirrored": False,
            "shift": [geom.dot(offset, x), geom.dot(offset, geom.cross(n, x))],
            "normal": n}  # fmt: skip


def prism(model: brep.Model, origin, n) -> tuple[float, float]:
    """``(start, end)`` along ``n`` from ``origin`` of a straight prism. Anything else (a
    taper, a face it stops at that is not flat and across) is :class:`NotNative`."""
    levels = []
    for face in model.faces():
        s = face["surface"]
        kind = s["kind"]
        if kind == "plane":
            normal = geom.cross(s["x"], s["y"])
            if _parallel(normal, n):
                levels.append(geom.dot(geom.sub(s["origin"], origin), n))
                continue
            along = abs(geom.dot(brep.unit(normal), n)) <= 1e-7
        elif kind == "cylinder":
            along = _parallel(s["z"], n)
        elif kind == "extrusion":
            along = _parallel(s["dir"], n)
        elif kind == "bspline_surface":
            along = _ruled(s, n)
        else:
            along = False
        if not along:
            raise NotNative("its sides are not straight along the sketch normal")
    if not levels:
        raise NotNative("it has no flat ends")
    low, high = min(levels), max(levels)
    if any(min(abs(v - low), abs(v - high)) > 1e-5 for v in levels) or high - low < 1e-6:
        raise NotNative("it does not end on two flat faces")
    return _snap(low), _snap(high)


def _ruled(s, n) -> bool:
    """A B-spline side wall swept straight along ``n``: its poles move along ``n`` only."""
    grid = [[[x / q[3] for x in q[:3]] for q in row] for row in s["poles"]]
    for lines in (grid, [list(c) for c in zip(*grid, strict=True)]):
        if all(geom.norm(geom.cross(geom.sub(p, line[0]), n)) <= 1e-6
               for line in lines for p in line):  # fmt: skip
            return True
    return False


def _snap(v: float) -> float:
    r = round(v, 6)
    return (r if abs(r - v) < 1e-7 else v) + 0.0


class _Planner:
    def __init__(self, doc: Document, only, geometry: bool, book, careful: bool = False) -> None:
        self.doc, self.geometry, self.careful = doc, geometry, careful
        self.book: freecad_formula.Book = book
        self.only = {str(o).casefold() for o in only} if only else None
        self.plan = Plan()
        self.item = Item("", "", "")
        self.count = 0
        self.used: set[str] = set()  # objects the current item has consumed

    # -- which objects -------------------------------------------------------------

    def run(self) -> Plan:
        found = False
        for obj, frame in self.leaves():
            names = {obj.name.casefold(), obj.label.casefold()}
            if self.only is not None and not names & self.only:
                continue
            found = True
            if self.only is None and obj.get("Visibility") is False:
                self.skip(obj, "hidden in FreeCAD (name it in objects to import it)")
                continue
            self.leaf(obj, frame)
        if self.only is not None and not found:
            known = [o.label for o, _ in self.leaves()][:30]
            raise LookupError(", ".join(known))
        return self.plan

    def skip(self, obj: Obj, reason: str) -> None:
        self.plan.skipped.append({"object": obj.label, "type": obj.type, "reason": reason})

    def leaves(self) -> list[tuple[Obj, Any]]:
        """The finished objects with the frame of the container each sits in."""
        objects = self.doc.objects
        consumed: set[str] = set()
        parent: dict[str, str] = {}
        for o in objects.values():
            if o.type in CONTAINERS:
                for name, _ in o.links("Group"):
                    parent.setdefault(name, o.name)
            elif o.type.startswith(("Part::", "PartDesign::")) and o.type not in HELPERS:
                for prop in CONSUMING:
                    consumed.update(name for name, _ in o.links(prop) if name != o.name)
        out = []
        for o in objects.values():
            solid = o.type == "PartDesign::Body" or o.type == "App::Link" or (
                o.type.startswith("Part::") and o.type not in HELPERS)  # fmt: skip
            if not solid or o.name in consumed:
                continue
            if o.type == "App::Link" and self.owner_is_assembly_joint(o):
                continue
            out.append((o, self.container_frame(o.name, parent)))
        return out

    @staticmethod
    def owner_is_assembly_joint(o: Obj) -> bool:
        return not o.links("LinkedObject")

    def container_frame(self, name: str, parent: dict[str, str]):
        m: Any = brep.IDENTITY
        seen = {name}
        while name in parent and parent[name] not in seen:
            name = parent[name]
            seen.add(name)
            m = compose(self.doc.objects[name].get("Placement", brep.IDENTITY), m)
        return m

    # -- one object ----------------------------------------------------------------

    def leaf(self, obj: Obj, frame) -> None:
        self.item = Item(obj.name, obj.label, obj.type)
        self.used = set()
        try:
            self.item.models = self.saved(obj, frame)
        except BrepError as error:
            self.item.notes.append(self.note(obj, f"its saved geometry cannot be read: {error}",
                                             "left_out"))  # fmt: skip
        models = self.item.models
        if not self.geometry:
            try:
                self.solid(obj, frame, 0)
            except NotNative as reason:
                self.item.ops.clear()
                if obj.type != "Part::Feature":  # a plain shape never had features
                    self.item.notes.append(self.note(obj, str(reason), "geometry"))
            except (BrepError, ValueError, KeyError, IndexError, TypeError) as error:
                self.item.ops.clear()
                self.item.notes.append(self.note(obj, f"not understood ({error})", "geometry"))
        if not self.item.ops and not models:
            kept = self.item.notes[-1]["reason"] if self.item.notes else "it has no solid"
            self.skip(obj, kept)
            return
        self.plan.items.append(self.item)

    @staticmethod
    def note(obj: Obj, reason: str, how: str) -> dict:
        return {"object": obj.label, "type": obj.type, "reason": reason, "as": how}

    def saved(self, obj: Obj, frame, depth: int = 0) -> list[tuple[str, brep.Model]]:
        """``[(label, model)]`` of the saved shapes of ``obj`` in part coordinates."""
        if depth > MAX_NESTING:
            raise BrepError("links are nested too deep")
        if obj.type == "App::Link":
            target = self.doc.objects.get(obj.link("LinkedObject") or "")
            if target is None:
                raise BrepError("it links to another file")
            if obj.number("ElementCount") > 0:
                raise BrepError("a link array")
            at = obj.get("LinkPlacement") or obj.get("Placement") or brep.IDENTITY
            if obj.get("LinkTransform") is not True:  # it replaces the target's own place
                at = compose(at, brep.invert(target.get("Placement", brep.IDENTITY)))
            return self.saved(target, compose(frame, at), depth + 1)
        if obj.type in CONTAINERS:
            inner = compose(frame, obj.get("Placement", brep.IDENTITY))
            out = []
            for name, _ in obj.links("Group"):
                child = self.doc.objects.get(name)
                if child is not None and child.get("Visibility") is not False:
                    out += self.saved(child, inner, depth + 1)
            return out
        model = self.doc.shape(obj)
        if model is None or not (model.solids() or list(model.walk("shell"))):
            return []
        return [(obj.label, model.placed(frame))]

    # -- steps -------------------------------------------------------------------------

    def key(self, obj: Obj) -> str:
        self.count += 1
        return f"{obj.name}#{self.count}"

    def step(self, obj: Obj, **op) -> str:
        """Append one step; returns its key (the body or feature later steps name)."""
        op.setdefault("key", self.key(obj))
        op["label"] = obj.label
        op["object"] = obj.name
        self.item.ops.append(op)
        return op["key"]

    def tie(self, key: str, obj: Obj, **values) -> None:
        """Give a step's numbers FreeCAD's formulas: ``end=("Length", 20.0, "length")``."""
        op = next(op for op in self.item.ops if op["key"] == key)
        for name, (path, value, dim) in values.items():
            found = self.book.tie(obj, path, obj.number(path), value, dim)
            if found is not None:
                op.setdefault("formulas", {})[name] = found

    def tie_limits(self, key: str, obj: Obj, low, high, first: str, second: str = "") -> None:
        """The formulas of an extrude's two limits; ``second`` is the length downwards."""
        up, down = (second or first, first) if obj.get("Reversed") is True else (first, second)
        self.tie(key, obj, start=(down or first, low, "length"), end=(up, high, "length"))

    def solid(self, obj: Obj, frame, depth: int) -> str:
        """Steps that build ``obj``; returns the key of its body."""
        if depth > MAX_NESTING:
            raise NotNative("objects are nested too deep")
        if obj.name in self.used:
            raise NotNative("a shape used twice")
        self.used.add(obj.name)
        if obj.type == "PartDesign::Body":
            return self.body(obj, frame)
        maker = getattr(self, "_" + obj.type.replace("::", "_").lower(), None)
        if maker is None:
            if obj.type == "Part::Feature":
                raise NotNative("it has no history in FreeCAD")
            raise NotNative(f"{obj.type} has no NX form here")
        return maker(obj, frame, depth)

    def part_object(self, obj: Obj, frame, depth: int) -> str:
        """An operand of a Part-workbench feature: rebuilt, else as its saved shape."""
        mark, notes = len(self.item.ops), len(self.item.notes)
        try:
            return self.solid(obj, frame, depth)
        except (NotNative, BrepError) as reason:
            del self.item.ops[mark:], self.item.notes[notes:]
            model = self.model(obj, frame)
            how = "it has no history in FreeCAD" if obj.type == "Part::Feature" else str(reason)
            self.item.notes.append(self.note(obj, how, "geometry"))
            return self.step(obj, op="body", model=model)

    def model(self, obj: Obj, frame, prop: str = "Shape") -> brep.Model:
        model = self.doc.shape(obj, prop)
        if model is None or not model.solids():
            raise NotNative("no solid is saved for it")
        if prop == "AddSubShape":  # saved in the feature's own placement, unlike Shape
            frame = compose(frame, obj.get("Placement", brep.IDENTITY))
        return model.placed(frame)

    # -- Part workbench ------------------------------------------------------------------

    def _boolean(self, obj: Obj, frame, depth: int, names, operation: str) -> str:
        frame = compose(frame, obj.get("Placement", brep.IDENTITY))
        parts = [self.doc.objects.get(n) for n in names]
        if len(parts) < 2 or any(p is None for p in parts):
            raise NotNative("an operand is missing")
        bodies = [self.part_object(p, frame, depth + 1) for p in parts if p is not None]
        return self.step(obj, op="boolean", operation=operation, target=bodies[0],
                         tools=bodies[1:])  # fmt: skip

    def _pair(self, obj, frame, depth, operation):
        names = [obj.link("Base") or "", obj.link("Tool") or ""]
        return self._boolean(obj, frame, depth, names, operation)

    def _part_cut(self, obj, frame, depth):
        return self._pair(obj, frame, depth, "subtract")

    def _part_fuse(self, obj, frame, depth):
        return self._pair(obj, frame, depth, "unite")

    def _part_common(self, obj, frame, depth):
        return self._pair(obj, frame, depth, "intersect")

    def _part_multifuse(self, obj, frame, depth):
        return self._boolean(obj, frame, depth, [n for n, _ in obj.links("Shapes")], "unite")

    def _part_multicommon(self, obj, frame, depth):
        names = [n for n, _ in obj.links("Shapes")]
        if len(names) != 2:  # NX intersects with all tools' union, FreeCAD with each
            raise NotNative("a common of more than two shapes")
        return self._boolean(obj, frame, depth, names, "intersect")

    def _part_extrusion(self, obj, frame, _depth):
        base = self.profile(obj, "Base")
        if obj.get("Solid") is not True:
            raise NotNative("it extrudes a surface, not a solid")
        at = compose(frame, base.get("Placement", brep.IDENTITY))
        origin, _x, _y, n = frame_of(at)
        low, high = prism(self.model(obj, frame), origin, n)
        sketch = self.sketch(base, frame)
        made = self.extrude(obj, sketch, n, low, high)
        back = "LengthRev" if obj.number("LengthRev") else ""
        self.tie_limits(made, obj, low, high, "LengthFwd", back)
        return made

    def _part_revolution(self, obj, frame, _depth):
        base = self.profile(obj, "Source")
        if obj.get("Solid") is not True or obj.links("AxisLink"):
            raise NotNative("a revolved surface or a linked axis")
        angle = obj.number("Angle", 360.0)
        sketch = self.sketch(base, frame)
        start = -angle / 2 if obj.get("Symmetric") else 0.0
        made = self.revolve(obj, sketch, frame, obj.get("Base"), obj.get("Axis"), start,
                            start + angle)  # fmt: skip
        self.tie(made, obj, start=("Angle", start, "angle"), end=("Angle", start + angle, "angle"))
        return made

    def _primitive(self, obj: Obj, frame, profile, axis=False) -> str:
        """A FreeCAD solid primitive as a dimensioned sketch and one feature.

        ``profile(names)`` gives the sketch in the primitive's own axes: on XY and
        extruded by ``Height``, or with ``axis`` a half-profile on XZ revolved about Z."""
        place = compose(frame, obj.get("Placement", brep.IDENTITY))
        if axis:  # sketch x, y = the primitive's x, z
            place = compose(place, ((1, 0, 0, 0), (0, 0, -1, 0), (0, 1, 0, 0)))
        lines = profile
        for rule in lines["constraints"]:  # "Diameter" is twice the Radius
            path = "Radius" if rule["name"] == "Diameter" else rule["name"]
            if path:
                found = self.book.tie(obj, path, obj.number(path), rule["value"], "length")
                rule["formula"] = found
        geometry = [{**g, "construction": False} for g in lines["geometry"]]
        sketch = self.draw(obj, geometry, lines["constraints"], [], place)
        if axis:
            z = [0.0, 0.0, 1.0]
            base = compose(frame, obj.get("Placement", brep.IDENTITY))
            return self.revolve(obj, sketch, base, [0.0, 0.0, 0.0], z, 0.0, 360.0)
        made = self.extrude(obj, sketch, frame_of(place)[3], 0.0, lines["height"])
        self.tie(made, obj, end=("Height", lines["height"], "length"))
        return made

    def _part_box(self, obj, frame, _depth):
        size = [obj.number(n) for n in ("Length", "Width", "Height")]
        if min(size) <= 0:
            raise NotNative("a box without a size")
        names = ("Length", "Width")
        return self._primitive(obj, frame, {**_rectangle(size[0], size[1], names),
                                            "height": size[2]})  # fmt: skip

    def _part_cylinder(self, obj, frame, _depth):
        if abs(obj.number("Angle", 360.0) - 360.0) > NEAR or any(
            abs(obj.number(n)) > NEAR for n in ("FirstAngle", "SecondAngle")
        ):
            raise NotNative("a part or slanted cylinder")
        circle = {"kind": "circle", "center": [0.0, 0.0], "radius": obj.number("Radius")}
        rules = [_rule("coincident", (0, 3), (-1, 1)),
                 _rule("diameter", (0, 0), value=2 * obj.number("Radius"), name="Diameter")]  # fmt: skip
        return self._primitive(
            obj, frame, {"geometry": [circle], "constraints": rules,
                         "height": obj.number("Height")})  # fmt: skip

    def _part_cone(self, obj, frame, _depth):
        r1, r2, h = (obj.number(n) for n in ("Radius1", "Radius2", "Height"))
        if abs(obj.number("Angle", 360.0) - 360.0) > NEAR or min(r1, r2) < 0 or h <= 0:
            raise NotNative("a part cone")
        points = [[0.0, 0.0], [r1, 0.0], [r2, h], [0.0, h]]
        points = [p for i, p in enumerate(points) if not _close_to(p, points[i - 1])]
        return self._primitive(obj, frame, _polygon(points), axis=True)

    def _part_sphere(self, obj, frame, _depth):
        r = obj.number("Radius")
        full = ((("Angle1",), -90.0), (("Angle2",), 90.0), (("Angle3", "Angle"), 360.0))
        for names, value in full:
            if any(abs(obj.number(n, value) - value) > NEAR for n in names):
                raise NotNative("a part sphere")
        arc = {"kind": "arc", "center": [0.0, 0.0], "radius": r,
               "start_angle": -math.pi / 2, "end_angle": math.pi / 2}  # fmt: skip
        line = {"kind": "line", "start": [0.0, r], "end": [0.0, -r]}
        rules = [_rule("coincident", (0, 2), (1, 1)), _rule("coincident", (0, 1), (1, 2)),
                 _rule("coincident", (0, 3), (-1, 1)), _rule("vertical", (1, 0)),
                 _rule("point_on", (0, 3), (1, 0)),
                 _rule("radius", (0, 0), value=r, name="Radius")]  # fmt: skip
        return self._primitive(obj, frame, {"geometry": [arc, line], "constraints": rules},
                               axis=True)  # fmt: skip

    def _part_torus(self, obj, frame, _depth):
        r1, r2 = obj.number("Radius1"), obj.number("Radius2")
        whole = {"Angle1": 180.0, "Angle2": 180.0, "Angle3": 360.0}
        if any(abs(abs(obj.number(n, v)) - v) > NEAR for n, v in whole.items()) or r2 >= r1:
            raise NotNative("a part torus")
        circle = {"kind": "circle", "center": [r1, 0.0], "radius": r2}
        rules = [_rule("point_on", (0, 3), (-1, 0)),
                 _rule("distance_x", (-1, 1), (0, 3), value=r1, name="Radius1"),
                 _rule("radius", (0, 0), value=r2, name="Radius2")]  # fmt: skip
        return self._primitive(obj, frame, {"geometry": [circle], "constraints": rules},
                               axis=True)  # fmt: skip

    def _part_fillet(self, obj, frame, depth, op="blend"):
        base = self.doc.objects.get(obj.link("Base") or "")
        if base is None:
            raise NotNative("its base is missing")
        rows = self.doc.filleted_edges(obj)
        if not rows:
            raise NotNative("its edges are not in the file")
        if any(abs(a - b) > NEAR for _, a, b in rows):
            raise NotNative("two sizes on one edge")
        frame = compose(frame, obj.get("Placement", brep.IDENTITY))
        edges = self.model(base, frame).edges()
        body = self.part_object(base, frame, depth + 1)
        for size in sorted({round(a, 9) for _, a, _ in rows}, reverse=True):
            picked = [i for i, a, _ in rows if round(a, 9) == size]
            points = self.edge_points(edges, [f"Edge{i}" for i in picked], [])
            body = self.step(obj, op=op, body=body, points=points, size=size)
        return body

    def _part_chamfer(self, obj, frame, depth):
        return self._part_fillet(obj, frame, depth, "chamfer")

    # -- sketches ------------------------------------------------------------------------

    def profile(self, obj: Obj, prop: str) -> Obj:
        links = obj.links(prop)
        base = self.doc.objects.get(links[0][0]) if links else None
        if base is None or base.type != "Sketcher::SketchObject":
            raise NotNative("its profile is no sketch")
        if len(links) > 1 or links[0][1]:
            raise NotNative("it uses only a part of its sketch")
        return base

    def sketch(self, obj: Obj, frame) -> str:
        place = compose(frame, obj.get("Placement", brep.IDENTITY))
        rules = []
        for i, c in enumerate(obj.get("Constraints", [])):
            if c["driving"] and c["value"]:
                value = math.degrees(c["value"]) if c["type"] == "angle" else c["value"]
                path = f"Constraints.{c['name']}" if c["name"] else f"Constraints[{i}]"
                if c["name"] and self.book.expression(obj, path) is None:
                    path = f"Constraints[{i}]"
                dim = "angle" if c["type"] == "angle" else "length"
                c = {**c, "formula": self.book.tie(obj, path, value, abs(value), dim),
                     "key": f"{obj.name}.{c['name']}" if c["name"] else ""}  # fmt: skip
            rules.append(c)
        return self.draw(obj, obj.get("Geometry", []), rules,
                         obj.get("ExternalGeo", []), place)  # fmt: skip

    def draw(self, obj: Obj, geometry, constraints, external, place) -> str:
        at = sketch_frame(place)
        try:
            made = freecad_sketch.convert(geometry, constraints, external, at["mirrored"],
                                          at["shift"])  # fmt: skip
        except freecad_sketch.Unmapped as reason:
            raise NotNative(str(reason)) from None
        return self.step(obj, op="sketch", at=at, **made)

    def extrude(self, obj, sketch, n, low, high, **more) -> str:
        return self.step(obj, op="extrude", sketch=sketch, direction=_tidy(n), start=low,
                         end=high, **more)  # fmt: skip

    def revolve(self, obj, sketch, frame, base, axis, start, end, **more) -> str:
        if not base or not axis or geom.norm(axis) < 1e-9 or not start < end <= start + 360:
            raise NotNative("its axis or angle is not in the file")
        origin, direction = apply(frame, base), brep.unit(turn(frame, axis))
        return self.step(obj, op="revolve", sketch=sketch, origin=_tidy(origin),
                         direction=_tidy(direction), start=start, end=end, **more)  # fmt: skip

    # -- Part Design ---------------------------------------------------------------------

    def body(self, obj: Obj, frame) -> str:
        """The features of a Body, following each one's base back from the tip."""
        inner = compose(frame, obj.get("Placement", brep.IDENTITY))
        chain: list[Obj] = []
        at = self.doc.objects.get(obj.link("Tip") or "")
        while at is not None and at not in chain:
            chain.append(at)
            at = self.doc.objects.get(at.link("BaseFeature") or "")
        chain.reverse()
        if not chain:
            raise NotNative("the body has no features")
        current: str | None = None
        lost: list[Obj] = []  # features inside a shape that came in as geometry
        done: dict[str, str] = {}  # feature -> its step, for patterns
        for n, feature in enumerate(chain):
            if feature.get("Suppressed") is True:
                self.item.notes.append(self.note(feature, "suppressed in FreeCAD", "left_out"))
                continue
            mark = len(self.item.ops)
            try:
                current = self.feature(feature, inner, current, done)
                done[feature.name] = current
                continue
            except NotNative as error:
                reason = str(error)
            except (BrepError, ValueError, KeyError, IndexError, TypeError) as error:
                reason = f"not understood ({error})"
            del self.item.ops[mark:]
            tool = self.tool_body(feature, inner, current)
            if tool is not None:
                current = tool
                self.item.notes.append(self.note(feature, reason, "tool_body"))
                continue
            model = self.model(feature, inner)  # NotNative here: the whole body fails
            lost = [f for f in chain[:n] if f.get("Suppressed") is not True]
            self.item.ops.clear()
            self.item.notes.clear()
            done.clear()
            current = self.step(feature, op="body", model=model)
            text = reason
            if lost:
                text += "; the features before it came in with it: " + ", ".join(
                    f.label for f in lost[:20]
                )
            self.item.notes.append(self.note(feature, text, "geometry"))
        if current is None:
            raise NotNative("the body has no features")
        return current

    @staticmethod
    def operation(feature: Obj) -> str | None:
        """What a feature does with its own solid: ``unite``, ``subtract`` or None."""
        kind = feature.type.removeprefix("PartDesign::")
        if kind in ("Pocket", "Groove", "Hole") or kind.startswith("Subtractive"):
            return "subtract"
        if kind in ("Pad", "Revolution") or kind.startswith("Additive"):
            return "unite"
        return None

    def tool_body(self, feature: Obj, frame, current) -> str | None:
        """Level 2: what the feature adds or removes, as exact solids."""
        mark = len(self.item.ops)
        try:
            if feature.type in REPEATS:
                return self.repeated_bodies(feature, frame, current)
            operation = self.operation(feature)
            if operation is None:
                return None
            if self.outcome(feature, 0) == 2:
                operation = "intersect"
            model = self.model(feature, frame, "AddSubShape")
        except (NotNative, BrepError):
            del self.item.ops[mark:]
            return None
        if current is None:
            return self.step(feature, op="body", model=model) if operation == "unite" else None
        tool = self.step(feature, op="body", model=model)
        return self.step(feature, op="boolean", operation=operation, target=current,
                         tools=[tool])  # fmt: skip

    def repeated_bodies(self, obj: Obj, frame, current) -> str:
        """The copies a pattern or mirror makes of its features' own solids."""
        originals = [self.doc.objects[n] for n, _ in obj.links("Originals")]
        if int(obj.number("TransformMode")) != 0 or not originals or current is None:
            raise NotNative("it repeats the whole body")
        copies = self.copies(obj, frame)
        if len(copies) * len(originals) > MAX_COPIES:
            raise NotNative("too many copies")
        for original in originals:
            operation = self.operation(original)
            if operation is None or self.outcome(original, 0) == 2:
                raise NotNative("it repeats a feature without a solid of its own")
            model = self.model(original, frame, "AddSubShape")
            tools = [self.step(obj, op="body", model=model.placed(m)) for m in copies]
            current = self.step(obj, op="boolean", operation=operation, target=current,
                                tools=tools)  # fmt: skip
        return current

    def copies(self, obj: Obj, frame) -> list:
        """The placements of the copies a pattern makes, the original's own left out."""
        parts = [obj]
        if obj.type == "PartDesign::MultiTransform":
            parts = [self.doc.objects[n] for n, _ in obj.links("Transformations")]
        found = [brep.IDENTITY]
        for part in parts:
            if part.type not in REPEATS or part.type == "PartDesign::MultiTransform":
                raise NotNative("it scales its features")
            found = [compose(m, k) for m in _placements(self.repeat(part, frame)) for k in found]
        return found[1:]

    @staticmethod
    def outcome(feature: Obj, default: int) -> int:
        """FreeCAD's newer ``Operation`` choice: 2 when the feature keeps the common part."""
        names = feature.enums.get("Operation") or []
        index = int(feature.number("Operation", default))
        return 2 if 0 <= index < len(names) and names[index] == "Common" else default

    def feature(self, obj: Obj, frame, current: str | None, done: dict) -> str:
        if self.outcome(obj, 0) == 2:
            raise NotNative("it keeps only what it has in common with the body")
        maker = getattr(self, "_f_" + obj.type.removeprefix("PartDesign::").lower(), None)
        if maker is not None:
            return maker(obj, frame, current, done)
        for word, cut in (("Additive", False), ("Subtractive", True)):
            shape = obj.type.removeprefix("PartDesign::" + word)
            if shape != obj.type and shape in ("Box", "Cylinder", "Cone", "Sphere", "Torus"):
                body = getattr(self, "_part_" + shape.lower())(obj, frame, 0)
                self.combine(cut, current)
                return body
        raise NotNative(f"{obj.type.removeprefix('PartDesign::')} has no NX form here")

    def combine(self, cut: bool, current: str | None) -> None:
        """The last step acts on the body so far."""
        if current is None:
            if cut:
                raise NotNative("it cuts before there is a body")
            return
        self.item.ops[-1]["combine"] = ("subtract" if cut else "unite", current)

    def _swept(self, obj, frame, current, cut: bool) -> str:
        """Pad and Pocket: the extent is read from the solid FreeCAD saved for it."""
        base = self.profile(obj, "Profile")
        origin, _x, _y, n = frame_of(compose(frame, base.get("Placement", brep.IDENTITY)))
        if any(abs(obj.number(n)) > 1e-9 for n in ("TaperAngle", "TaperAngle2")):
            return self._tapered(obj, base, frame, current, cut, origin, n)
        low, high = prism(self.model(obj, frame, "AddSubShape"), origin, n)
        sketch = self.sketch(base, frame)
        kind, side = int(obj.number("Type")), int(obj.number("SideType"))
        one_sided = side == 0 and obj.get("Midplane") is not True and kind != 4
        if cut and kind == 1 and one_sided and current is not None:  # through all
            way = n if low + high > 0 else geom.scale(n, -1.0)
            made = self.step(obj, op="extrude", sketch=sketch, direction=_tidy(way), start=0.0,
                             end=None)  # fmt: skip
        else:
            made = self.extrude(obj, sketch, n, low, high)
            if kind in (0, 4):
                two = side == 1 or kind == 4
                self.tie_limits(made, obj, low, high, "Length", "Length2" if two else "")
            if kind in (1, 2, 3, 5):
                self.item.notes.append(self.note(
                    obj, f"'up to' limit kept as a distance ({high - low:g} mm)", "fixed_limit"))  # fmt: skip
        self.combine(cut, current)
        return made

    def risky(self) -> None:
        if self.careful:
            raise NotNative("NX shapes it differently")

    def _tapered(self, obj, base, frame, current, cut: bool, origin, n) -> str:
        """A pad or pocket with sloping sides, from its sketch to one side."""
        self.risky()
        found = freecad_form.taper(self.model(obj, frame, "AddSubShape"), origin, n)
        if found is None:
            raise NotNative("it has a taper of a kind not covered here")
        low, high, angle = _snap(found[0]), _snap(found[1]), found[2]
        if low and high:
            raise NotNative("it has a taper and does not start at its sketch")
        if high == 0.0:  # downwards: turned round, the taper runs the other way
            n, low, high, angle = geom.scale(n, -1.0), 0.0, -low, -angle
        sketch = self.sketch(base, frame)
        self.outline(sketch)
        made = self.extrude(obj, sketch, n, low, high, draft=_snap(angle))
        self.tie(made, obj, end=("Length", high, "length"), draft=("TaperAngle", angle, "angle"))
        self.combine(cut, current)
        return made

    def drawn(self, key: str) -> list[dict]:
        """The profile curves of a sketch step."""
        op = next(op for op in self.item.ops if op["key"] == key)
        extra = set(op["construction"])
        return [c for i, c in enumerate(op["curves"]) if i not in extra]

    def outline(self, key: str) -> None:
        if not freecad_form.one_loop(self.drawn(key)):
            raise NotNative("its sketch is not one closed outline")

    def _lofted(self, obj, frame, current, cut: bool) -> str:
        self.risky()
        rows = obj.links("Sections")
        others = [self.doc.objects.get(n) for n, _ in rows]
        if obj.get("Closed") is True or (obj.get("Ruled") is True and len(rows) > 1):
            raise NotNative("a closed loft or one ruled over several sections")
        if any(sub for _, sub in rows) or any(
            o is None or o.type != "Sketcher::SketchObject" for o in others
        ):
            raise NotNative("it does not run through whole sketches")
        sketches = [self.sketch(s, frame) for s in [self.profile(obj, "Profile"), *others] if s]
        if len(sketches) < 2:
            raise NotNative("it has one section only")
        for key in sketches:
            self.outline(key)
        if len({len(self.drawn(key)) for key in sketches}) > 1:
            raise NotNative("its sections have different numbers of curves")
        made = self.step(obj, op="loft", sketches=sketches)
        self.combine(cut, current)
        return made

    def _f_additiveloft(self, obj, frame, current, _done):
        return self._lofted(obj, frame, current, False)

    def _f_subtractiveloft(self, obj, frame, current, _done):
        return self._lofted(obj, frame, current, True)

    def _piped(self, obj, frame, current, cut: bool) -> str:
        self.risky()
        rows = obj.links("Spine")
        spine = self.doc.objects.get(rows[0][0]) if rows else None
        if spine is None or spine.type != "Sketcher::SketchObject":
            raise NotNative("its path is no sketch")
        if (int(obj.number("Mode")) or int(obj.number("Transformation")) or obj.links("Sections")
                or obj.links("AuxiliarySpine")):  # fmt: skip
            raise NotNative("its section turns or changes along the path")
        section = self.sketch(self.profile(obj, "Profile"), frame)
        self.outline(section)
        guide = self.sketch(spine, frame)
        curves = self.drawn(guide)
        subs = {sub for _, sub in rows if sub}
        if subs and len(subs) != len(curves):
            raise NotNative("it follows only a part of its path sketch")
        smooth = freecad_form.path(curves)
        if smooth is None:
            raise NotNative("its path is no single chain of lines and arcs")
        if not smooth and int(obj.number("Transition")) != 1:
            raise NotNative("its path has corners that are not mitred")
        made = self.step(obj, op="sweep", sketch=section, guide=guide)
        self.combine(cut, current)
        return made

    def _f_additivepipe(self, obj, frame, current, _done):
        return self._piped(obj, frame, current, False)

    def _f_subtractivepipe(self, obj, frame, current, _done):
        return self._piped(obj, frame, current, True)

    def flat(self, model, sub: str) -> dict:
        found = freecad_form.flat_face(model, sub)
        if found is None:
            raise NotNative("one of its faces is not flat")
        return {"normal": _tidy(found["normal"]), "points": [_tidy(p) for p in found["points"]],
                "axis": found["axis"]}  # fmt: skip

    def walls(self, obj, frame, current):
        """The saved body a shell or draft starts from, and its faces as points."""
        self.risky()
        links = obj.links("Base")
        base = self.doc.objects.get(links[0][0]) if links else None
        if base is None or current is None:
            raise NotNative("its base is missing")
        model = self.model(base, frame)
        return base, model, [self.flat(model, sub) for _, sub in links if sub]

    def _f_thickness(self, obj, frame, current, _done):
        _base, _model, faces = self.walls(obj, frame, current)
        size, inward = obj.number("Value"), obj.get("Reversed") is True
        if size <= 0 or int(obj.number("Mode")) or not faces:
            raise NotNative("a shell of a kind not covered here")
        if not inward and int(obj.number("Join")) != 1:
            raise NotNative("a shell that rounds its outer edges")
        made = self.step(obj, op="shell", body=current, faces=faces, size=size,
                         outward=not inward)  # fmt: skip
        self.tie(made, obj, size=("Value", size, "length"))
        return made

    def _f_draft(self, obj, frame, current, _done):
        base, model, faces = self.walls(obj, frame, current)
        rows = obj.links("NeutralPlane")
        angle = obj.number("Angle")
        if not rows or rows[0][0] != base.name or obj.links("PullDirection"):
            raise NotNative("its neutral plane is no face of the body")
        if not faces or not 0 < abs(angle) < 45:
            raise NotNative("a draft without faces or angle")
        neutral = self.flat(model, rows[0][1])
        pull = neutral["axis"]
        if (obj.get("Reversed") is True) != (angle < 0):  # the same slope, pulled from behind
            pull = geom.scale(pull, -1.0)
        made = self.step(obj, op="draft", body=current, faces=faces, neutral=neutral,
                         direction=_tidy(pull), angle=abs(angle))  # fmt: skip
        self.tie(made, obj, angle=("Angle", abs(angle), "angle"))
        return made

    def _f_pad(self, obj, frame, current, _done):
        return self._swept(obj, frame, current, False)

    def _f_pocket(self, obj, frame, current, _done):
        return self._swept(obj, frame, current, True)

    def _turned(self, obj, frame, current, cut: bool) -> str:
        base = self.profile(obj, "Profile")
        side = int(obj.number("SideType"))
        if int(obj.number("Type")) != 0 or side == 1:
            raise NotNative("it turns up to a face or to two angles")
        angle = obj.number("Angle", 360.0)
        start, end, axis = 0.0, angle, obj.get("Axis")
        if side == 2 or obj.get("Midplane") is True:
            start, end = -angle / 2, angle / 2
        elif obj.get("Reversed") is True and axis:
            axis = geom.scale(axis, -1.0)
        if abs(angle - 360.0) <= NEAR:
            start, end = 0.0, 360.0
        sketch = self.sketch(base, frame)
        made = self.revolve(obj, sketch, frame, obj.get("Base"), axis, start, end)
        self.tie(made, obj, start=("Angle", start, "angle"), end=("Angle", end, "angle"))
        self.combine(cut, current)
        return made

    def _f_revolution(self, obj, frame, current, _done):
        return self._turned(obj, frame, current, False)

    def _f_groove(self, obj, frame, current, _done):
        return self._turned(obj, frame, current, True)

    def _f_hole(self, obj, frame, current, _done):
        base = self.profile(obj, "Profile")
        if current is None:
            raise NotNative("it cuts before there is a body")
        if obj.get("Tapered") is True or obj.get("ModelThread") is True:
            raise NotNative("a tapered hole or a modelled thread")
        place = compose(frame, base.get("Placement", brep.IDENTITY))
        n = frame_of(place)[3]
        spots = []
        for g in base.get("Geometry", []):
            if not g["construction"] and g["kind"] in ("circle", "arc", "point"):
                spot = apply(place, [*g["center"], 0.0])
                if not any(_close_to(spot, s) for s in spots):
                    spots.append(spot)
        if not spots or len(spots) > 100:
            raise NotNative("its sketch has no usable centres")
        op: dict[str, Any] = {
            "positions": [_tidy(s) for s in spots],
            "normal": _tidy(geom.scale(n, -1.0) if obj.get("Reversed") is True else n),
            "diameter": obj.number("Diameter"),
            "depth": None,
            "form": "simple",
            "body": current,
        }
        if abs(obj.number("StartOffset")) > NEAR or int(obj.number("StartType")) != 0:
            raise NotNative("it starts away from its sketch")
        limit = int(obj.number("DepthType"))
        if limit == 0:
            op["depth"] = obj.number("Depth")
            if int(obj.number("DrillPoint")) != 1 or obj.get("DrillForDepth") is True:
                raise NotNative("its bottom is flat or counted into the depth")
            op["tip_angle"] = obj.number("DrillPointAngle", 118.0)
        elif limit != 1:
            raise NotNative("it goes up to a face")
        self.hole_top(obj, op)
        model = self.model(self.doc.objects[obj.link("BaseFeature") or ""], frame)
        if not all(_on_face(model, s, op["normal"]) for s in op["positions"]):
            raise NotNative("a centre does not lie on a flat face of the body")
        if obj.get("Threaded") is True:
            names = obj.enums.get("ThreadSize") or []
            index = int(obj.number("ThreadSize"))
            size = f" {names[index]}" if 0 <= index < len(names) else ""
            self.item.notes.append(self.note(
                obj, f"thread{size}: the hole is there, its thread is not (nx_create_thread)",
                "without_thread"))  # fmt: skip
        made = self.step(obj, op="hole", **op)
        self.tie(made, obj, diameter=("Diameter", op["diameter"], "length"))
        if op["depth"] is not None:
            self.tie(made, obj, depth=("Depth", op["depth"], "length"))
        return made

    @staticmethod
    def hole_top(obj: Obj, op: dict) -> None:
        index = int(obj.number("HoleCutType"))
        names = obj.enums.get("HoleCutType") or ["None", "Counterbore", "Countersink"]
        name = names[index] if 0 <= index < len(names) else "?"
        if name == "None":
            return
        wide = obj.number("HoleCutDiameter")
        if name == "Counterbore":
            op["form"] = "counterbore"
            op["counterbore"] = {"diameter": wide, "depth": obj.number("HoleCutDepth")}
        elif name == "Countersink":
            op["form"] = "countersink"
            op["countersink"] = {"diameter": wide,
                                 "angle": obj.number("HoleCutCountersinkAngle", 90.0)}  # fmt: skip
        else:
            raise NotNative(f"a hole for a {name} screw head")

    def _dressed(self, obj: Obj, frame, current, op: str, size: float) -> str:
        links = obj.links("Base")
        base = self.doc.objects.get(links[0][0]) if links else None
        if base is None or current is None or size <= 0:
            raise NotNative("its base or size is missing")
        model = self.model(base, frame)
        edges = model.edges()
        if obj.get("UseAllEdges") is True:
            subs = [f"Edge{i + 1}" for i in range(len(edges))]
        else:
            subs = [s for _, s in links]
        points = self.edge_points(edges, subs, model.faces())
        made = self.step(obj, op=op, body=current, points=points, size=size)
        self.tie(made, obj, size=("Radius" if op == "blend" else "Size", size, "length"))
        return made

    @staticmethod
    def edge_points(edges, subs, faces) -> list[list[float]]:
        """A point on each named edge (``Edge7``, or all of ``Face2``). Edges NX has no
        counterpart of (seams, smooth joints: FreeCAD skips those too) are left out."""
        picked: dict = {}
        for sub in subs:
            kind, number = sub.rstrip("0123456789"), sub[len(sub.rstrip("0123456789")) :]
            index = int(number or 0) - 1
            if kind == "Edge" and 0 <= index < len(edges):
                chosen = [edges[index]]
            elif kind == "Face" and 0 <= index < len(faces):
                keys = {e["key"] for wire in faces[index]["wires"] for e in wire}
                chosen = [e for e in edges if e["key"] in keys]
            else:
                raise NotNative("one of its edges is not in the saved shape")
            picked.update({e["key"]: e for e in chosen})
        points = []
        for e in picked.values():
            if e["curve"] is None or e["seam"] or e["smooth"]:
                continue
            points.append(_tidy(brep.curve_at(e["curve"], (e["first"] + e["last"]) / 2)[0]))
        if not points:
            raise NotNative("none of its edges is a sharp edge")
        return points

    def _f_fillet(self, obj, frame, current, _done):
        return self._dressed(obj, frame, current, "blend", obj.number("Radius"))

    def _f_chamfer(self, obj, frame, current, _done):
        kind = int(obj.number("ChamferType"))
        even = abs(obj.number("Angle", 45.0) - 45.0) <= NEAR
        if kind != 0 and not (kind == 2 and even):
            raise NotNative("a chamfer with two sizes")
        return self._dressed(obj, frame, current, "chamfer", obj.number("Size"))

    # -- patterns ------------------------------------------------------------------------

    def originals(self, obj: Obj, current, done: dict) -> list[str]:
        names = [n for n, _ in obj.links("Originals")]
        steps = {op["key"]: op for op in self.item.ops}
        keys = [done.get(n) for n in names]
        if int(obj.number("TransformMode")) != 0 or not names:
            raise NotNative("it repeats the whole body")
        out = []
        for key in keys:
            op = steps.get(key or "")
            if op is None or op["op"] not in ("extrude", "revolve", "hole"):
                raise NotNative("it repeats a feature that is no NX feature of its own")
            if "combine" not in op and op["op"] != "hole":
                raise NotNative("it repeats the body's first feature")
            out.append(op["key"])
        return out

    def repeat(self, obj: Obj, frame) -> dict:
        """The step of a pattern or mirror, without the features it acts on."""
        if obj.type == "PartDesign::Mirrored":
            origin, n = self.plane(obj, "MirrorPlane", frame)
            return {"op": "mirror", "origin": _tidy(origin), "normal": _tidy(n)}
        if obj.type == "PartDesign::PolarPattern":
            count = int(obj.number("Occurrences", 1))
            if count < 2:
                raise NotNative("a pattern of one")
            origin, d = self.line(obj, "Axis", frame)
            if obj.get("Reversed") is True:
                d = geom.scale(d, -1.0)
            total = obj.number("Angle", 360.0)
            whole = abs(total - 360.0) <= NEAR
            step = obj.number("Offset") if int(obj.number("Mode")) == 1 \
                else total / (count if whole else count - 1)  # fmt: skip
            axis = {"origin": _tidy(origin), "direction": _tidy(d)}
            even = int(obj.number("Mode")) != 1
            return {"op": "pattern", "layout": "circular",
                    "formulas": self.spread(obj, "", "Angle" if even else "Offset", "angle",
                                            count, step, even, 0 if whole else 1),
                    "parameters": {"axis": axis, "count": count, "angle": _snap(step)}}  # fmt: skip
        layout: dict[str, Any] = {}
        formulas: dict[str, Any] = {}
        for tail in ("", "2"):
            count = int(obj.number("Occurrences" + tail, 1))
            if count < 2:
                if not tail:
                    raise NotNative("a pattern of one")
                continue
            _, d = self.line(obj, "Direction" + tail, frame)
            if obj.get("Reversed" + tail) is True:
                d = geom.scale(d, -1.0)
            spacing = obj.number("Offset" + tail) if int(obj.number("Mode" + tail)) == 1 \
                else obj.number("Length" + tail) / (count - 1)  # fmt: skip
            layout["direction" + tail] = _tidy(d)
            layout["count" + tail], layout["spacing" + tail] = count, _snap(spacing)
            even = int(obj.number("Mode" + tail)) != 1
            path = ("Length" if even else "Offset") + tail
            formulas.update(self.spread(obj, tail, path, "spacing", count, spacing, even, 1))
        return {"op": "pattern", "layout": "linear", "parameters": layout, "formulas": formulas}

    def spread(self, obj: Obj, tail: str, path: str, name: str, count: int, step: float,
               even: bool, less: int) -> dict:  # fmt: skip
        """The formulas of a pattern's count and step. FreeCAD's ``even`` patterns give the
        whole extent, NX takes the step: the extent over the count ``less`` one or none."""
        found = {}
        dim = "angle" if name == "angle" else "length"
        whole = self.book.of(obj, path, obj.number(path), dim)
        many = self.book.of(obj, "Occurrences" + tail, float(count), "count")
        if many is not None:
            found["count" + tail] = many
        if not even:
            made = whole
        elif many is not None:
            minus = "-1" if less else ""
            extent = whole or freecad_formula.Formula(f"{obj.number(path):.12g}", [], 0.0)
            made = freecad_formula.join(f"({{0}})/(({{1}}){minus}+0.0)", extent, many)
        else:
            made = whole and freecad_formula.join(f"({{0}})/{float(count - less)}", whole)
        if made is not None:
            made.value = step
            found[name + tail] = made
        return found

    def _repeat(self, obj, frame, current, done) -> str:
        features = self.originals(obj, current, done)
        return self.step(obj, features=features, body=current, **self.repeat(obj, frame))

    _f_linearpattern = _f_polarpattern = _f_mirrored = _repeat

    def reference(self, obj: Obj, prop: str):
        links = obj.links(prop)
        target = self.doc.objects.get(links[0][0]) if links else None
        if target is None:
            raise NotNative("its direction is not in the file")
        return target, links[0][1]

    @staticmethod
    def role(target: Obj) -> str:
        """``X_Axis``, ``XY_Plane`` ... of a body's or part's own origin."""
        return str(target.get("Role") or target.name).rstrip("0123456789")

    def line(self, obj: Obj, prop: str, frame):
        """``(point, direction)`` a pattern names: a sketch axis or line, an origin axis, a
        datum line, a straight edge or a flat face's normal."""
        target, sub = self.reference(obj, prop)
        place = compose(frame, target.get("Placement", brep.IDENTITY))
        origin, x, y, z = frame_of(place)
        if target.type == "Sketcher::SketchObject":
            named = {"H_Axis": x, "V_Axis": y, "N_Axis": z, "": z}
            if sub in named:
                return origin, named[sub]
            if sub.startswith("Axis") and sub[4:].isdigit():
                lines = [g for g in target.get("Geometry", [])
                         if g["construction"] and g["kind"] == "line"]  # fmt: skip
                if int(sub[4:]) < len(lines):
                    g = lines[int(sub[4:])]
                    a, b = (apply(place, [*g[k], 0.0]) for k in ("start", "end"))
                    return a, brep.unit(geom.sub(b, a))
        elif target.type == "App::Line":
            named = dict(zip(("X_Axis", "Y_Axis", "Z_Axis"), frame_of(frame)[1:], strict=True))
            if self.role(target) in named:
                return frame_of(frame)[0], named[self.role(target)]
        elif target.type == "PartDesign::Line":
            return origin, z
        elif sub.startswith(("Edge", "Face")) and sub[4:].isdigit():
            return self.shape_line(target, sub, frame)
        raise NotNative("its direction is given in a way not covered here")

    def shape_line(self, target: Obj, sub: str, frame):
        model, index = self.model(target, frame), int(sub[4:]) - 1
        if sub.startswith("Edge"):
            edges = model.edges()
            c = edges[index]["curve"] if 0 <= index < len(edges) else None
            if c is not None and c["kind"] == "line":
                return c["origin"], brep.unit(c["dir"])
        else:
            faces = model.faces()
            s = faces[index]["surface"] if 0 <= index < len(faces) else {"kind": ""}
            if s["kind"] == "plane":
                n = brep.unit(geom.cross(s["x"], s["y"]))
                return s["origin"], n if faces[index]["sign"] == "+" else geom.scale(n, -1.0)
        raise NotNative("its direction is no straight edge or flat face")

    def plane(self, obj: Obj, prop: str, frame):
        """``(point, normal)`` of a mirror plane."""
        target, sub = self.reference(obj, prop)
        place = compose(frame, target.get("Placement", brep.IDENTITY))
        origin, x, y, z = frame_of(place)
        if target.type == "Sketcher::SketchObject":
            named = {"H_Axis": y, "V_Axis": x, "N_Axis": z, "": z}
            if sub in named:
                return origin, named[sub]
        elif target.type == "App::Plane":
            o, bx, by, bz = frame_of(frame)
            named = {"XY_Plane": bz, "XZ_Plane": by, "YZ_Plane": bx}
            if self.role(target) in named:
                return o, named[self.role(target)]
        elif target.type == "PartDesign::Plane":
            return origin, z
        elif sub.startswith("Face"):
            return self.shape_line(target, sub, frame)
        raise NotNative("its mirror plane is given in a way not covered here")


def _placements(repeat: dict) -> list:
    """The placement of every instance of a :meth:`_Planner.repeat`, the original first."""
    if repeat["op"] == "mirror":
        n, o = repeat["normal"], repeat["origin"]
        far = 2 * geom.dot(n, o)
        rows = tuple((*((i == j) - 2 * n[i] * n[j] for j in range(3)), far * n[i])
                     for i in range(3))  # fmt: skip
        return [brep.IDENTITY, rows]
    p = repeat["parameters"]
    if repeat["layout"] == "circular":
        return [_rotation(p["axis"]["origin"], p["axis"]["direction"], k * p["angle"])
                for k in range(p["count"])]  # fmt: skip
    made = []
    for j in range(p.get("count2", 1)):
        for i in range(p["count"]):
            d = geom.scale(p["direction"], i * p["spacing"])
            if j:
                d = geom.add(d, geom.scale(p["direction2"], j * p["spacing2"]))
            made.append(tuple((*(float(r == c) for c in range(3)), d[r]) for r in range(3)))
    return made


def _rotation(origin, axis, degrees: float):
    """The placement that turns about ``axis`` (a unit vector) through ``origin``."""
    c, s = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    cross = ((0, -axis[2], axis[1]), (axis[2], 0, -axis[0]), (-axis[1], axis[0], 0))
    r = [[c * (i == j) + s * cross[i][j] + (1 - c) * axis[i] * axis[j] for j in range(3)]
         for i in range(3)]  # fmt: skip
    return tuple((*r[i], origin[i] - geom.dot(r[i], origin)) for i in range(3))


def _on_face(model: brep.Model, p, normal) -> bool:
    """Whether ``p`` lies in a flat face that looks along ``normal``: on its plane and
    inside its outline (a ray in the plane crosses it an odd number of times)."""
    for face in model.faces():
        s = face["surface"]
        if s["kind"] != "plane":
            continue
        n = brep.unit(geom.cross(s["x"], s["y"]))
        out = n if face["sign"] == "+" else geom.scale(n, -1.0)
        if geom.dot(out, normal) < 1 - 1e-7 or abs(geom.dot(geom.sub(p, s["origin"]), n)) > 1e-5:
            continue
        x = brep.unit(s["x"])
        y = geom.cross(n, x)
        turns = 0.0  # the outline's winding about p
        for wire in face["wires"]:
            for e in wire:
                if e["curve"] is None:
                    continue
                angles = []
                for i in range(33):
                    t = e["first"] + (e["last"] - e["first"]) * i / 32
                    r = geom.sub(brep.curve_at(e["curve"], t)[0], p)
                    angles.append(math.atan2(geom.dot(r, y), geom.dot(r, x)))
                way = 1.0 if e["sign"] == face["sign"] else -1.0
                for a, b in zip(angles, angles[1:], strict=False):
                    turns += way * math.remainder(b - a, 2 * math.pi)
        if abs(turns) > math.pi:
            return True
    return False


def _rule(kind: str, first, second=None, third=None, value=0.0, name="") -> dict:
    """A sketch constraint as ``kit.fcstd`` reads one."""
    return {"type": kind, "refs": [first, second, third], "value": value, "name": name,
            "driving": True, "active": True}  # fmt: skip


def _polygon(points) -> dict:
    """A closed polygon with its first corner on the origin, level and upright lines held
    and one dimension per remaining coordinate."""
    n = len(points)
    lines = [{"kind": "line", "start": points[i], "end": points[(i + 1) % n]} for i in range(n)]
    rules = [_rule("coincident", (i, 2), ((i + 1) % n, 1)) for i in range(n)]
    rules.append(_rule("coincident", (0, 1), (-1, 1)))
    known: tuple[set, set] = ({0}, {0})  # corners whose x, y is held
    for axis, kind in ((1, "horizontal"), (0, "vertical")):
        for i in range(n):
            j = (i + 1) % n
            if abs(points[i][axis] - points[j][axis]) > NEAR:
                continue
            if i in known[axis] and j in known[axis]:
                continue
            rules.append(_rule(kind, (i, 0)))
            if i in known[axis] or j in known[axis]:
                known[axis].update((i, j))
            else:  # a pair not tied to the origin yet: its size comes below
                known[axis].add(max(i, j))
    for axis, kind in ((0, "distance_x"), (1, "distance_y")):
        for i in range(1, n):
            if i not in known[axis]:
                rules.append(_rule(kind, (-1, 1), (i, 1), value=points[i][axis]))
    return {"geometry": lines, "constraints": rules}


def _rectangle(width: float, depth: float, names) -> dict:
    made = _polygon([[0.0, 0.0], [width, 0.0], [width, depth], [0.0, depth]])
    for rule in made["constraints"]:
        if rule["type"] in ("distance_x", "distance_y"):
            rule["name"] = names[0] if rule["type"] == "distance_x" else names[1]
    return made
