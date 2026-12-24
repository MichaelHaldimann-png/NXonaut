"""``nx_import_freecad``: a FreeCAD document rebuilt in the work part with its features.

``kit.fcstd`` reads the file (NX-free; nothing in it is executed), ``kit.freecad_plan``
turns its objects into modelling steps, and this module runs the steps as child calls of
the catalogue's own tools, so every step has their checks and read-back.

Each object is one attempt under an inner undo mark:

1. its features, with the sketches' constraints and dimensions;
2. with a loft, pipe, taper, shell or draft that NX refuses or shapes differently: the
   same with FreeCAD's exact solid for those features;
3. when NX refuses that, its features on plain sketches (curves only);
4. when that fails too, or the finished body is not FreeCAD's (volume, and FreeCAD's
   corner points on the body), its exact geometry.

So an object either matches the file or comes in as the file's own geometry, and the
result says which, with the reason. Geometry travels as STEP written by ``kit.brep_step``
through the importer of ``nx_import_model``; objects without features share one file.

FreeCAD's formulas stay formulas: the spreadsheet cells and named dimensions they use are
NX expressions, and NX works each formula out before it is used. One that gives another
value, or that NX cannot read, stays the number it is; so does all of an object's when NX
refuses its features with them.

Not carried over: threads, colours, assembly structure (everything lands in the work part,
in place).
"""

from __future__ import annotations

import contextlib
import re
from pathlib import Path
from typing import Annotated, Any, Literal, TypedDict

from nx_mcp.core import kernel, parking
from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import NXError, fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import QUANTITY_MAX, Doc, Items, PathTo, Text
from nx_mcp.domains.parts_files import importing
from nx_mcp.kit import (
    brep,
    brep_step,
    curve,
    expr,
    fcstd,
    freecad_formula,
    freecad_plan,
    geom,
    measure,
    readback,
    result,
)
from nx_mcp.kit import units as kit_units

MATCH_REL = 1e-3  # relative volume difference of a rebuild that still counts as the same
NEAR_EDGE = 0.01  # mm: how far an edge may lie from the point FreeCAD has on it
CORNERS = 24  # corner points of the FreeCAD shape checked on the rebuilt body
MAX_ROWS = 200
# Never swallowed by the next attempt.
STOP = ("NX_CANCELLED", "NX_CALL_EXPIRED", "NX_OUTCOME_UNKNOWN", "NX_ROLLBACK_FAILED")


class NotRebuilt(TypedDict, total=False):
    object: str
    type: str
    reason: str
    # ``as`` is a Python keyword: the key is ``came_as``
    came_as: Annotated[
        Literal["tool_body", "geometry", "fixed_limit", "without_thread", "left_out"],
        Doc("tool_body: its exact solid united or subtracted; fixed_limit: up-to is a distance"),
    ]


class ObjectRow(TypedDict, total=False):
    object: str
    type: str
    result: Annotated[
        Literal["features", "mixed", "geometry"],
        Doc("mixed: features, some of them (not_rebuilt) as imported solids"),
    ]
    steps: Annotated[list[str], Doc("build false: the planned steps")]
    sketches: Literal["constrained", "curves_only"]
    bodies: list[result.Row]
    volume: float
    volume_freecad: float


class FreecadData(TypedDict, total=False):
    objects: list[ObjectRow]
    features: Annotated[int, Doc("Native NX features made, sketches not counted")]
    sketches: int
    formulas: Annotated[int, Doc("Values driven by an NX formula, as in FreeCAD")]
    geometry_bodies: list[result.Row]
    not_rebuilt: Annotated[list[NotRebuilt], Doc("What is not a feature in NX, and why")]
    dropped_constraints: Annotated[list[str], Doc("Sketch rules NX has no form for")]
    left_out: list[NotRebuilt]
    freecad_version: str


@tool(
    effect="model",
    label="Import FreeCAD file",
    summary="Import FreeCAD {path}",
    keywords=(
        "freecad",
        "fcstd",
        "convert freecad to nx",
        "feature tree",
        "import with features",
        "parametric import",
    ),  # fmt: skip
    requires=("work_part", "no_active_sketch"),
    cost="long",
    invalidates="deleted",
    example={"path": "inbox/bracket.FCStd"},
)
def nx_import_freecad(
    tx: Tx,
    *,
    path: Annotated[str, PathTo("read", ".fcstd")],
    objects: Annotated[
        list[Annotated[str, Text(200)]],
        Items(1, 200),
        Doc("Names or labels to import; default: every visible finished object"),
    ]
    | None = None,
    mode: Annotated[
        Literal["features", "geometry"], Doc("geometry: exact bodies, no features")
    ] = "features",
    build: Annotated[bool, Doc("false: return the plan only")] = True,
) -> FreecadData:
    """Import a FreeCAD .FCStd file into the work part (mm) and rebuild its feature tree.
    Sketches keep constraints and dimensions, formulas and spreadsheet values stay NX
    expressions; pads, pockets, revolutions, holes, fillets, chamfers, shells, drafts, lofts,
    pipes, patterns and booleans become NX features. The rest comes in as exact geometry,
    listed in not_rebuilt; each rebuilt body is compared with FreeCAD's. Threads and assembly
    structure are not carried over."""
    with tx.checks():
        if kit_units.part_units(tx) != "mm":
            fail("NX_UNSUPPORTED_OPTION", "FreeCAD files are in mm; the work part is not",
                 hint="Create an mm part (nx_create_part) and import into it")  # fmt: skip
        try:
            doc = fcstd.read(path)
            plan = freecad_plan.make(doc, objects, mode == "geometry")
        except fcstd.FcstdError as error:
            fail("NX_INVALID_ARGUMENT", f"Not a readable FreeCAD file: {error}", field="/path",
                 hint="Save the document again in FreeCAD and upload the .FCStd")  # fmt: skip
        except LookupError as error:
            fail("NX_NOT_FOUND", f"No such finished object in the file; it has: {error}",
                 field="/objects")  # fmt: skip
        if not plan.items:
            fail("NX_INVALID_ARGUMENT", "The file has no solid to import", field="/path",
                 details={"left_out": plan.skipped[:20]},
                 hint="Recompute and save it in FreeCAD, or name a hidden object in objects")  # fmt: skip
    data: FreecadData = {"objects": [], "features": 0, "sketches": 0, "formulas": 0,
                         "geometry_bodies": [],
                         "not_rebuilt": [], "dropped_constraints": [],
                         "left_out": [_note(n) for n in plan.skipped[:MAX_ROWS]],
                         "freecad_version": doc.version}  # fmt: skip
    if not build:
        for item in plan.items[:MAX_ROWS]:
            steps = [f"{op['op']} {op['label']}" for op in item.ops] or ["geometry"]
            data["objects"].append({"object": item.label, "type": item.type,
                                    "result": _kind(item), "steps": steps})  # fmt: skip
            data["not_rebuilt"] += [_note(n) for n in item.notes]
        return data
    _build(tx, plan, data)
    numbers = _formulas(doc, plan) - data["formulas"]
    if numbers > 0:
        tx.warn("NX_NOTE", f"{numbers} FreeCAD formulas came over as their present values")
    if data["not_rebuilt"]:
        tx.warn("NX_NOTE", "Not everything is a feature in NX: see not_rebuilt")
    for key in ("objects", "not_rebuilt", "dropped_constraints", "geometry_bodies"):
        del data[key][MAX_ROWS:]
    return data


def _note(n: dict) -> NotRebuilt:
    row: NotRebuilt = {"object": n["object"], "type": n["type"], "reason": n["reason"][:300]}
    if "as" in n:
        row["came_as"] = n["as"]
    return row


def _kind(item: freecad_plan.Item) -> Any:
    if not item.native:
        return "geometry"
    return "mixed" if any(op["op"] == "body" for op in item.ops) else "features"


def _formulas(doc: fcstd.Document, plan: freecad_plan.Plan) -> int:
    """How many values of the imported features FreeCAD works out by a formula."""
    names = {op["object"] for item in plan.items for op in item.ops}
    return sum(len(doc.objects[n].get("ExpressionEngine") or []) for n in names)


def _build(tx: Tx, plan: freecad_plan.Plan, data: FreecadData) -> None:
    names = _Names(tx)
    names.cells(tx, plan.cells)
    plain: list[tuple[str, brep.Model]] = []
    total = len(plan.items)
    for n, item in enumerate(plan.items):
        tx.checkpoint(done=n, total=total)
        row: ObjectRow = {"object": item.label, "type": item.type, "result": "geometry"}
        run = None
        reasons: list[str] = []
        made = [p for p in (item, item.careful) if p is not None and p.native]
        # (plan, sketch rules, formulas): without formulas only when some were used
        attempts = [*((p, True, True) for p in made), *((p, True, False) for p in made),
                    *((p, False, False) for p in made[-1:])]  # fmt: skip
        driven = False
        for used, constrained, formulas in attempts:
            if constrained and not formulas and not driven:
                continue
            run = _Run(tx, used, names, constrained, formulas)
            failure = _attempt(tx, run)
            if failure is None:
                names.values.update(run.values)
                break
            driven = driven or run.formulas > 0
            run = None
            if failure not in reasons:
                reasons.append(failure)
        if run is not None:
            row.update({"result": _kind(used), "bodies": run.rows(), "volume": run.volume,
                        "sketches": "constrained" if constrained else "curves_only"})  # fmt: skip
            if run.expected is not None:
                row["volume_freecad"] = result.denoise(run.expected)
            data["features"] += used.native
            data["sketches"] += run.sketches
            data["formulas"] += run.formulas
            data["dropped_constraints"] += run.dropped
            data["not_rebuilt"] += [_note(x) for x in used.notes]
            if used is not item:
                tx.warn("NX_NOTE", f"{item.label}: some features came as exact solids, because "
                        f"as NX features: {reasons[0]}")  # fmt: skip
            if not constrained:
                data["dropped_constraints"].append(
                    f"{item.label}: every sketch rule (NX refused them: {reasons[-1]})")  # fmt: skip
        else:
            plain += item.models
            for reason in reasons[:1]:
                data["not_rebuilt"].append({"object": item.label, "type": item.type,
                                            "reason": reason, "came_as": "geometry"})  # fmt: skip
            if not reasons:
                data["not_rebuilt"] += [_note(x) for x in item.notes]
            if not item.models:
                fail("NX_BUILD_FAILED", f"{item.label}: {reasons[0] if reasons else 'empty'}",
                     hint="Its saved geometry cannot be read either; leave it out (objects)")  # fmt: skip
        data["objects"].append(row)
    if plain:
        data["geometry_bodies"] = [tx.ref(b, "body") for b in _geometry(tx, plain)]


def _attempt(tx: Tx, run: _Run) -> str | None:
    """Run one object under an inner undo mark; the reason when it was undone."""
    services = tx.services
    part = tx.part
    mark = services.set_mark("NX MCP: FreeCAD object", visible=False)
    children, warnings = len(tx.children), len(tx.warnings)
    try:
        run.go()
        reason = run.differs()
    except NXError as error:
        if error.code in STOP:
            raise
        reason = f"{run.at}: {error.message}"[:300]
    except brep.BrepError as error:
        reason = f"{run.at}: {error}"[:300]
    if reason is None:
        services.delete_mark(mark)
        return None
    services.undo_to(mark)
    services.delete_mark(mark)
    services.clear_update_errors()
    parking.unpark(services, part)  # a sketch the failed step left open is gone
    del tx.children[children:], tx.warnings[warnings:]
    kernel.rebind_after_undo(services, parts=kernel.call_parts(services, tx, part))
    return reason


def _geometry(tx: Tx, models: list[tuple[str, brep.Model]]) -> list:
    """Import the models as exact bodies; the NX bodies, all solids of the file."""
    root = Path(tx.workspace.root)
    part = tx.part
    folder = importing._staging(tx, root / "imports", tx.operation_id or "import")
    try:
        text = brep_step.write(models)
        before = importing._inventory(part)
        folder.mkdir(parents=True, exist_ok=False)
        staged = folder / "input.step"
        staged.write_text(text, encoding="ascii")
        importing._translate(tx, "step", part, staged, folder, {}, True, root)
        made = importing._new_objects(part, before)["bodies"]
        want = sum(len(m.solids()) for _, m in models)
        solids = [b for b in made if b.IsSolidBody]
        if len(solids) != want:
            fail("NX_INCOMPLETE_RESULT", f"NX made {len(solids)} of {want} solids",
                 details=importing._diagnostics(folder, root, "step"))  # fmt: skip
    except BaseException:
        importing._undo_import(tx, None, (None, None), folder)
        raise
    importing._drop_finished(tx, folder)
    return made


class _Names:
    """Free object and expression names of the part, from FreeCAD's labels."""

    def __init__(self, tx: Tx) -> None:
        part = tx.part
        self.used = {str(getattr(o, "Name", "")).casefold()
                     for group in ("Sketches", "Expressions") for o in getattr(part, group, [])}  # fmt: skip
        self.values: dict[str, str] = {}  # what a formula may name -> its NX expression

    def cells(self, tx: Tx, cells: list[freecad_formula.Cell]) -> None:
        """The spreadsheet values as NX expressions; one NX refuses stays unknown."""
        for cell in cells:
            if not all(r in self.values for r in cell.formula.refs):
                continue
            text = freecad_formula.fill(
                cell.formula.text, [self.values[r] for r in cell.formula.refs]
            )
            name = self.free(cell.name, "value")
            try:
                expr.create(tx, name, text, cell.units)
            except NXError as error:
                if error.code in STOP:
                    raise
                continue
            self.values[cell.key] = name

    def free(self, text: str, fallback: str) -> str:
        base = re.sub(r"[^A-Za-z0-9_]+", "_", text).strip("_")[:50] or fallback
        name, n = base, 1
        while name.casefold() in self.used:
            n += 1
            name = f"{base}_{n}"
        self.used.add(name.casefold())
        return name


class _Run:
    """The steps of one object, run in order; ``made`` maps a step to its NX references."""

    def __init__(self, tx: Tx, item: freecad_plan.Item, names: _Names, constrained: bool,
                 driven: bool = True) -> None:  # fmt: skip
        self.tx, self.item, self.names, self.constrained = tx, item, names, constrained
        self.bodies: dict[str, list[str]] = {}
        self.features: dict[str, str] = {}
        self.sketch_of: dict[str, str] = {}
        self.dropped: list[str] = []
        self.sketches = 0
        self.driven, self.formulas = driven, 0
        self.values = dict(names.values)
        self.at = item.label
        self.last = ""
        self.volume = 0.0
        self.expected: float | None = None

    def call(self, tool_name: str, /, **arguments) -> dict:
        return self.tx.run(tool_name, arguments, mode="script")["data"]

    def go(self) -> None:
        for op in self.item.ops:
            self.tx.checkpoint()
            self.at = op["label"]
            getattr(self, "_" + op["op"])(op)
            self.last = op["key"]
        self.at = self.item.label

    # -- the check against FreeCAD -----------------------------------------------------

    def solids(self) -> list:
        return [self.tx.resolve(r, "body") for r in self.bodies[self.last]]

    def rows(self) -> list[result.Row]:
        return [self.tx.ref(b, "body") for b in self.solids()]

    def differs(self) -> str | None:
        """Why the rebuilt body is not FreeCAD's, or None."""
        found = self.solids()
        self.volume = result.denoise(measure.volume(self.tx, found))
        models = [m for _, m in self.item.models]
        if not models:
            return None
        sizes = [m.volume() for m in models]
        if all(v is not None for v in sizes):
            self.expected = sum(v for v in sizes if v is not None)
            if abs(self.volume - self.expected) > MATCH_REL * self.expected:
                return (f"the rebuilt body has {self.volume:.6g} mm3, FreeCAD's "
                        f"{self.expected:.6g} mm3")  # fmt: skip
        corners = [p for m in models for p in m.vertices()]
        step = max(1, len(corners) // CORNERS)
        for p in corners[::step]:
            gap = min(curve.point_distance(self.tx, b, p)[0] for b in found)
            if gap > NEAR_EDGE:
                return f"the rebuilt body misses a corner of FreeCAD's by {gap:.3g} mm"
        return None

    # -- steps ---------------------------------------------------------------------------

    def keep(self, op: dict, data: dict) -> None:
        """Note the bodies and the feature a step made, and name the feature."""
        self.bodies[op["key"]] = [b["id"] for b in data["bodies"]]
        feature = data.get("feature")
        if feature:
            self.features[op["key"]] = feature["id"]
            with contextlib.suppress(Exception):  # a name is only a courtesy
                made = self.tx.resolve(feature["id"], "feature")
                result.rename(self.tx, made, self.names.free(op["label"], "FREECAD"))

    def formula(self, found: freecad_formula.Formula | None, dim: str) -> str | None:
        """The formula in NX's names when NX gives it FreeCAD's value, else None."""
        if found is None or not self.driven or any(r not in self.values for r in found.refs):
            return None
        text = freecad_formula.fill(found.text, [self.values[r] for r in found.refs])
        if len(text) > QUANTITY_MAX:
            return None
        unit = {"length": "mm", "angle": "deg", "count": "unitless"}[dim]
        try:
            value = self.tx.services.evaluate_formula(text, dim, unit, scratch=True)
        except NXError as error:
            if error.code in STOP:
                raise
            return None
        if abs(value - found.value) > 1e-6 * max(1.0, abs(found.value)):
            return None
        self.formulas += 1
        return text

    def size(self, op: dict, name: str, value: Any, dim: str = "length") -> Any:
        """A number of a step, or the formula behind it."""
        return self.formula(op.get("formulas", {}).get(name), dim) or value

    def combine(self, op: dict) -> dict:
        if "combine" not in op:
            return {}
        operation, key = op["combine"]
        return {"combine": {"operation": operation, "targets": self.bodies[key]}}

    def _sketch(self, op: dict) -> None:
        at = op["at"]
        if "principal" in at:
            placement = {"principal": at["principal"], "origin": at["origin"],
                         "x_axis": at["x_axis"]}  # fmt: skip
            normal = freecad_plan.PRINCIPAL[at["principal"]]
        else:
            plane = self.call("nx_create_datum_plane", method="point_normal", **at["plane"])
            placement = {"on": plane["datum_plane"]["id"], "x_direction": at["x_axis"]}
            normal = at["plane"]["normal"]
        made = self.call("nx_create_sketch", placement=placement,
                         name=self.names.free(op["label"], "SKETCH"))  # fmt: skip
        sketch, frame = made["sketch"]["id"], made["frame"]
        if "plane" in at:
            foot = geom.scale(normal, geom.dot(at["plane"]["origin"], normal))
            if (geom.dot(frame["normal"], normal) < 0.999999
                    or geom.dist(frame["origin"], foot) > 1e-4
                    or geom.dot(frame["x_axis"], at["x_axis"]) < 0.999999):  # fmt: skip
                fail("NX_BUILD_FAILED", "NX laid the sketch the other way round")
        extra = set(op["construction"])
        refs: dict[int, str] = {}
        for construction in (False, True):
            if construction and not self.constrained:
                break
            wanted = [i for i in range(len(op["curves"])) if (i in extra) is construction]
            for part in _chunks(wanted, 100):
                rows = self.call("nx_create_sketch_curves", sketch=sketch,
                                 curves=[op["curves"][i] for i in part],
                                 construction=construction)["curves"]  # fmt: skip
                if len(rows) != len(part):
                    fail("NX_INCOMPLETE_RESULT", "NX drew another number of sketch curves")
                refs.update(zip(part, (r["curve"]["id"] for r in rows), strict=True))
        if self.constrained:
            for part in _chunks(op["constraints"], 50):
                self.call("nx_create_sketch_constraints", sketch=sketch,
                          constraints=[_named(c, refs) for c in part])  # fmt: skip
            self.dimensions(sketch, op["dimensions"], refs)
            self.dropped += [f"{op['label']}: {d}" for d in op["dropped"]]
        self.call("nx_finish_sketch", sketch=sketch)
        self.sketch_of[op["key"]] = sketch
        self.sketches += 1

    def dimensions(self, sketch: str, wanted: list[dict], refs: dict[int, str]) -> None:
        """The dimensions, one whose formula names another after that one."""
        waiting = wanted
        while waiting:
            due = {d["key"] for d in waiting if d.get("key")}
            now = [d for d in waiting
                   if not (self.driven and "formula" in d and due & set(d["formula"].refs))]  # fmt: skip
            now = now or waiting  # they name each other: numbers
            for part in _chunks(now, 50):
                items = []
                for d in part:
                    item = _named({k: v for k, v in d.items() if k not in ("formula", "key")}, refs)
                    if "name" in item:
                        item["name"] = self.names.free(item["name"], "d")
                    text = self.formula(
                        d.get("formula"), "angle" if d["kind"] == "angle" else "length"
                    )
                    items.append({**item, "value": text or item["value"]})
                self.call("nx_create_sketch_dimensions", sketch=sketch, dimensions=items)
                self.values.update({d["key"]: item["name"] for d, item in zip(part, items, strict=True)
                                    if d.get("key") and "name" in item})  # fmt: skip
            waiting = [d for d in waiting if not any(d is n for n in now)]

    def _extrude(self, op: dict) -> None:
        end = {"type": "through_all"} if op["end"] is None else self.size(op, "end", op["end"])
        limits: dict[str, Any] = {"end": end}
        if op["end"] is not None and abs(op["start"] + op["end"]) < 1e-9:
            limits["symmetric"] = True
        else:
            limits["start"] = self.size(op, "start", op["start"])
        if op.get("draft"):
            limits["draft"] = self.size(op, "draft", op["draft"], "angle")
        self.keep(op, self.call("nx_create_extrude", sketch=self.sketch_of[op["sketch"]],
                                direction=op["direction"], **limits, **self.combine(op)))  # fmt: skip

    def _revolve(self, op: dict) -> None:
        axis = {"origin": op["origin"], "direction": op["direction"]}
        self.keep(op, self.call("nx_create_revolve", sketch=self.sketch_of[op["sketch"]],
                                axis=axis, start_angle=self.size(op, "start", op["start"], "angle"),
                                end_angle=self.size(op, "end", op["end"], "angle"),
                                **self.combine(op)))  # fmt: skip

    def _loft(self, op: dict) -> None:
        self.keep(op, self.call("nx_create_loft", **self.combine(op),
                                sections=[self.sketch_of[k] for k in op["sketches"]]))  # fmt: skip

    def _sweep(self, op: dict) -> None:
        self.keep(op, self.call("nx_create_sweep_along_guide", **self.combine(op),
                                section=self.sketch_of[op["sketch"]],
                                guide=self.sketch_of[op["guide"]]))  # fmt: skip

    def _hole(self, op: dict) -> None:
        optional = {k: op[k] for k in ("counterbore", "countersink", "tip_angle") if k in op}
        targets = self.bodies[op["body"]]
        if len(targets) == 1:
            optional["target"] = targets[0]
        self.keep(op, self.call("nx_create_hole", positions=op["positions"],
                                face_normal=op["normal"], diameter=self.size(op, "diameter", op["diameter"]),
                                depth="through_all" if op["depth"] is None
                                else self.size(op, "depth", op["depth"]),
                                form=op["form"], **optional))  # fmt: skip

    def _body(self, op: dict) -> None:
        self.bodies[op["key"]] = [self.tx.ref(b, "body")["id"]
                                  for b in _geometry(self.tx, [(op["label"], op["model"])])]  # fmt: skip

    def _boolean(self, op: dict) -> None:
        targets = self.bodies[op["target"]]
        if len(targets) != 1:
            fail("NX_UNSUPPORTED_OPTION", "it acts on a body of several pieces")
        tools = [r for key in op["tools"] for r in self.bodies[key]]
        self.keep(op, self.call("nx_create_boolean", operation=op["operation"],
                                target=targets[0], tools=tools))  # fmt: skip

    def _edges(self, op: dict) -> list[str]:
        edges = [e for r in self.bodies[op["body"]] for e in self.tx.resolve(r, "body").GetEdges()]
        found: dict[int, Any] = {}
        for p in op["points"]:
            gap, _, edge = min(((curve.point_distance(self.tx, e, p)[0], i, e)
                                for i, e in enumerate(edges)), key=lambda t: t[:2])  # fmt: skip
            if gap > NEAR_EDGE:
                fail("NX_NOT_FOUND", "an edge of FreeCAD's is not on the NX body")
            found[int(edge.Tag)] = edge
        return [self.tx.ref(e, "edge")["id"] for e in found.values()]

    def _faces(self, op: dict, wanted: list[dict]) -> list[str]:
        """The flat NX faces that hold the outline points FreeCAD's faces have."""
        faces = []
        for r in self.bodies[op["body"]]:
            for face in self.tx.resolve(r, "body").GetFaces():
                frame = readback.face_frame(self.tx, face)
                if frame is not None and frame["type"] == readback.PLANE:
                    faces.append((face, frame["dir"]))
        found = []
        for want in wanted:
            for face, direction in faces:
                if geom.parallel(direction, want["normal"], 1e-6) and all(
                        curve.point_distance(self.tx, face, p)[0] <= NEAR_EDGE
                        for p in want["points"]):  # fmt: skip
                    found.append(self.tx.ref(face, "face")["id"])
                    break
            else:
                fail("NX_NOT_FOUND", "a face of FreeCAD's is not on the NX body")
        return list(dict.fromkeys(found))

    def one_body(self, op: dict) -> str:
        bodies = self.bodies[op["body"]]
        if len(bodies) != 1:
            fail("NX_UNSUPPORTED_OPTION", "it acts on a body of several pieces")
        return bodies[0]

    def _shell(self, op: dict) -> None:
        self.keep(op, self.call("nx_create_shell", body=self.one_body(op),
                                thickness=self.size(op, "size", op["size"]),
                                remove_faces=self._faces(op, op["faces"]),
                                outward=op["outward"]))  # fmt: skip

    def _draft(self, op: dict) -> None:
        self.one_body(op)
        (neutral,) = self._faces(op, [op["neutral"]])
        self.keep(op, self.call("nx_create_draft", faces=self._faces(op, op["faces"]),
                                stationary_face=neutral, direction=op["direction"],
                                angle=self.size(op, "angle", op["angle"], "angle")))  # fmt: skip

    def _blend(self, op: dict) -> None:
        self.keep(op, self.call("nx_create_blend", edges=self._edges(op),
                                radius=self.size(op, "size", op["size"]),
                                chain=True))  # fmt: skip

    def _chamfer(self, op: dict) -> None:
        self.keep(op, self.call("nx_create_chamfer", edges=self._edges(op),
                                offset=self.size(op, "size", op["size"]),
                                chain=True))  # fmt: skip

    def _repeated(self, op: dict, name: str, **arguments) -> None:
        """A pattern or mirror cuts or adds in the body its features act on."""
        features = [self.features[key] for key in op["features"]]
        data = self.call(name, features=features, **arguments)
        self.keep(op, {**data, "bodies": [{"id": r} for r in self.bodies[op["body"]]]})

    def _pattern(self, op: dict) -> None:
        given = dict(op["parameters"])
        for name in op.get("formulas", {}):
            dim = "count" if name.startswith("count") else "angle" if name == "angle" else "length"
            given[name] = self.size(op, name, given[name], dim)
        self._repeated(op, "nx_create_pattern", layout=op["layout"], parameters=given)

    def _mirror(self, op: dict) -> None:
        plane = {"origin": op["origin"], "normal": op["normal"]}
        self._repeated(op, "nx_create_mirror", target="features", plane=plane)


def _chunks(items: list, size: int) -> list[list]:
    return [items[i : i + size] for i in range(0, len(items), size)]


def _named(item: dict, refs: dict[int, str]) -> dict:
    """A constraint or dimension with curve references in place of curve numbers."""

    def name(value):
        if isinstance(value, dict):
            return {"curve": refs[value["curve"]], "point": value["point"]}
        return refs[value]

    out = dict(item)
    for key in ("curves", "points"):
        if key in out:
            out[key] = [name(v) for v in out[key]]
    for key in ("first", "second"):
        if key in out:
            out[key] = name(out[key])
    return out
