"""``nx_create_fasteners``: screw, washers and nut for a hole or hole pattern of an assembly.

One call reads the hole and every hole in line with it (all components), plans the set
(``fastener_plan``), models the missing standard parts next to the assembly file
(``fastener_parts``: parametric, public ISO sizes), adds the occurrences at their exact pose
and constrains each with align/lock (axis) and touch (seat).

- Parts are found again by file name and the attribute ``NXONAUT_STANDARD_PART``; each
  carries its ISO designation as ``DESCRIPTION``, so a second call, another assembly in the
  folder and the bill of materials share one part per size.
- All occurrences are added first and shown by one model update; then each is seated by a
  positioner network of its own, the only part free to move: it already sits right, so
  nothing else may move (read back).
- A part made once is reused: ``fastener_library`` copies it beside the next assembly.
- A new part is displayed once while it is modelled: the sketch tools need it displayed, so
  each of them would otherwise show it and go back to the assembly.
- Further occurrences are added from the loaded part object (``AddComponent`` with a
  ``BasePart``): a part made in this call has no file until it is saved.
- A hole face is a cylinder whose UF normal sign is negative (as in ``nx_create_thread``).
  Its seat is the planar face at its end; a chamfer between them belongs to the hole.
"""

from __future__ import annotations

import contextlib
from collections import Counter
from pathlib import Path
from typing import Annotated, Any, Literal, NamedTuple, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, FaceRef, Items
from nx_mcp.domains.assembly import common, constraints, fastener_parts, structure
from nx_mcp.domains.assembly import fastener_library as library
from nx_mcp.domains.assembly import fastener_plan as planner
from nx_mcp.domains.assembly import standard_parts as std
from nx_mcp.kit import args, builders, facts, geom, model, parts, readback, records, result, select
from nx_mcp.kit import bodies as kbodies
from nx_mcp.kit import pose as kpose

MARK = library.MARK
AXIS_TOL = 0.02  # mm: holes of one axis; clearance holes hide more, but then a nut binds
ANGLE_TOL = 1e-4
MAX_HOLES = 50


class FastenerPart(TypedDict, total=False):
    designation: str
    quantity: int
    part: result.Row
    part_path: str
    created: Annotated[bool, Doc("Modelled by this call; false: reused")]


class FastenerSet(TypedDict, total=False):
    hole: result.Row
    size: str
    screw: str
    grip: Annotated[float, Doc("Clamped thickness without washers, mm")]
    engagement: Annotated[float, Doc("Thread length in the nut or threaded hole, mm")]
    threaded: Annotated[bool, Doc("Screwed into a threaded hole: no nut")]
    components: Annotated[list[result.Row], Doc("From the head to the nut")]


class FastenerData(TypedDict, total=False):
    sets: list[FastenerSet]
    parts: list[FastenerPart]
    constraints: int
    skipped: Annotated[int, Doc("equal_holes: holes that already hold a shaft")]


# ---------------------------------------------------------------------------
# Reading the holes


class _Cylinder(TypedDict):
    component: Any  # the direct component of the work part that carries it
    face: Any
    point: list[float]
    axis: list[float]
    radius: float
    hole: bool


def _cylinder(tx, component, face) -> _Cylinder | None:
    data = tx.uf.Modeling.AskFaceData(face.Tag)
    if int(data[0]) != select.FACE_CYLINDER:
        return None
    axis = geom.unit([float(v) for v in data[2]])
    big = max(range(3), key=lambda i: abs(axis[i]) + 1e-9 * i)
    if axis[big] < 0:  # one sense for coaxial faces: the high end is 'up'
        axis = geom.scale(axis, -1.0)
    return {
        "component": component, "face": face, "point": [float(v) for v in data[1]],
        "axis": axis, "radius": float(data[4]), "hole": float(data[6]) < 0,
    }  # fmt: skip


def _cylinders(tx) -> list[_Cylinder]:
    """Every cylindrical face the assembly shows, by direct component."""
    out = []
    for component in structure.direct_children(tx.part):
        tx.checkpoint()
        if component.IsSuppressed:
            continue
        found = []
        with contextlib.suppress(Exception):  # an unloaded component shows no faces
            found = kbodies.of(tx, component)
        for body in found:
            for face in body.GetFaces():
                with contextlib.suppress(Exception):
                    row = _cylinder(tx, component, face)
                    if row is not None:
                        out.append(row)
    return out


def _coaxial(a: _Cylinder, b: _Cylinder) -> bool:
    if not geom.parallel(a["axis"], b["axis"], ANGLE_TOL):
        return False
    off = geom.sub(b["point"], a["point"])
    return geom.norm(geom.sub(off, geom.scale(a["axis"], geom.dot(off, a["axis"])))) <= AXIS_TOL


def _span(tx, face, origin, axis) -> tuple[float, float]:
    """``(lo, hi)`` of a coaxial face along ``axis`` from ``origin``."""
    ts = []
    for edge in face.GetEdges():
        row = facts.edge(tx, edge)
        ts += [geom.dot(geom.sub(row[k], origin), axis) for k in ("start", "end")]
    if not ts:
        fail("NX_WRONG_GEOMETRY", "The cylindrical face has no edges")
    return min(ts), max(ts)


def _level(tx, edge, origin, axis) -> float | None:
    """The axial position of an edge lying in one plane across the axis, else None."""
    row = facts.edge(tx, edge)
    if row["kind"] == "line":
        return None
    ts = [geom.dot(geom.sub(row[k], origin), axis) for k in ("start", "end")]
    ts += [geom.dot(geom.sub(p, origin), axis) for p in row.get("samples") or ()]
    return ts[0] if max(ts) - min(ts) <= planner.TOUCH else None


def _seat(tx, cylinder: _Cylinder, end: float, up: int, origin, axis) -> tuple[Any, float]:
    """``(planar face, its position)`` at the ``up`` end of a hole that looks away from it,
    past a mouth chamfer; ``(None, end)`` when there is none."""
    face, radius = cylinder["face"], cylinder["radius"]
    seen = {int(face.Tag)}
    todo = [(face, end)]
    while todo:
        current, level = todo.pop()
        for edge in current.GetEdges():
            at = _level(tx, edge, origin, axis)
            if at is None or abs(at - level) > planner.TOUCH:
                continue
            for other in edge.GetFaces():
                if int(other.Tag) in seen:
                    continue
                seen.add(int(other.Tag))
                kind, _point, direction = select.face_data(tx, other)
                if kind == select.FACE_PLANE:
                    if geom.dot(geom.unit(direction), axis) * up > 1 - 1e-6:
                        return other, at
                elif kind == select.FACE_CONE:
                    lo, hi = _span(tx, other, origin, axis)
                    far = hi if up > 0 else lo
                    if (far - at) * up > 0 and abs(far - at) <= 0.5 * radius:
                        todo.append((other, far))
    return None, end


def _layer(tx, cylinder: _Cylinder, origin, axis) -> planner.Layer:
    lo, hi = _span(tx, cylinder["face"], origin, axis)
    seat_lo, lo = _seat(tx, cylinder, lo, -1, origin, axis)
    seat_hi, hi = _seat(tx, cylinder, hi, 1, origin, axis)
    return planner.Layer(
        owner=int(cylinder["component"].Tag), lo=lo, hi=hi,
        diameter=round(2 * cylinder["radius"], 6), seat_lo=seat_lo, seat_hi=seat_hi,
        face=cylinder["face"],
    )  # fmt: skip


class _Hole:
    """One picked hole with its axis, the holes on it and what already fills it."""

    def __init__(self, tx, cylinder: _Cylinder, every: list[_Cylinder]):
        self.cylinder = cylinder
        self.origin, self.axis = cylinder["point"], cylinder["axis"]
        here = [c for c in every if _coaxial(cylinder, c)]
        self.layers = [_layer(tx, c, self.origin, self.axis) for c in here if c["hole"]]
        self.picked = _layer(tx, cylinder, self.origin, self.axis)
        self.filled = None
        for c in here:
            if c["hole"] or c["radius"] > cylinder["radius"] + 1e-3:
                continue
            lo, hi = _span(tx, c["face"], self.origin, self.axis)
            if min(hi, self.picked.hi) - max(lo, self.picked.lo) > planner.TOUCH:
                self.filled = c["component"]

    def at(self, t: float) -> list[float]:
        return geom.add(self.origin, geom.scale(self.axis, t))


def _alike(tx, first: _Cylinder, every: list[_Cylinder]) -> list[_Cylinder]:
    """The holes of the same component equal to ``first``: parallel, same diameter, same
    start and end; one row per axis, ``first`` leading."""
    want = _span(tx, first["face"], first["point"], first["axis"])
    out = [first]
    for c in every:
        if (
            not c["hole"]
            or int(c["component"].Tag) != int(first["component"].Tag)
            or abs(c["radius"] - first["radius"]) > 1e-3
            or not geom.parallel(c["axis"], first["axis"], ANGLE_TOL)
            or any(_coaxial(c, o) for o in out)
        ):
            continue
        got = _span(tx, c["face"], first["point"], first["axis"])
        if max(abs(a - b) for a, b in zip(got, want, strict=True)) <= planner.TOUCH:
            out.append(c)
    return out


def _picked(tx, refs, every) -> list[_Cylinder]:
    by_tag = {int(c["face"].Tag): c for c in every}
    out: list[_Cylinder] = []
    for i, ref in enumerate(refs):
        field = f"/holes/{i}"
        face = select.resolve(tx, ref, "face", field=field)
        row = by_tag.get(int(face.Tag))
        if row is None or not row["hole"]:
            fail("NX_WRONG_GEOMETRY", "Pick the cylindrical face of a hole in a component of the "
                 "work assembly", field=field, hint="nx_find_geometry(owner=<component>, "
                 "kind='face', geometry_type='cylinder', radius=r)")  # fmt: skip
        if any(_coaxial(row, o) for o in out):
            fail("NX_INVALID_ARGUMENT", "Two of the holes share one axis: one fastener set goes "
                 "through all holes in line", field=field)  # fmt: skip
        out.append(row)
    return out


# ---------------------------------------------------------------------------
# The standard parts


class _Library:
    """The standard parts of this call: found (loaded or beside the assembly) or modelled."""

    def __init__(self, tx, folder: Path):
        self.tx, self.folder = tx, folder
        self.rows: dict[str, dict] = {}

    def check(self, standard, size, length) -> None:
        """Refuse a file name another part uses, before anything is built."""
        path = self._path(standard, size, length)
        loaded = self._loaded(path)
        if loaded is None:
            return
        wanted = std.designation(standard, size, length)
        if records.get_text(self.tx, loaded, MARK) != wanted:
            fail("NX_NAME_CONFLICT", f"A loaded part named {path.name} is not the {wanted} "
                 "NXonaut makes", hint="Close or rename that part",
                 details={"loaded_part_path": parts.file_of(loaded)})  # fmt: skip

    def _path(self, standard, size, length) -> Path:
        return self.folder / (std.part_name(standard, size, length) + ".prt")

    def _loaded(self, path):
        """The loaded part with this file name (NX allows one, whatever its folder)."""
        stem = path.stem.casefold()
        return next((p for p in self.tx.session.Parts
                     if Path(parts.file_of(p)).stem.casefold() == stem), None)  # fmt: skip

    def add(self, standard, size, length, pose):
        """An occurrence of the part at ``pose``."""
        tx = self.tx
        name = std.designation(standard, size, length)
        path = self._path(standard, size, length)
        row = self.rows.get(name)
        if row is None:
            row = self.rows[name] = {"quantity": 0, "part": self._loaded(path), "created": False}
            if row["part"] is not None:
                with contextlib.suppress(Exception):  # saved since: the library may want it
                    library.keep(tx, row["part"])
        if row["part"] is not None:
            component = self._occurrence(row["part"], path.stem, pose)
        elif path.is_file() or library.fetch(tx, path):
            made = tx.run("nx_create_component", {
                "mode": "from_file", "path": str(path), "pose": _pose_args(pose)}, mode="batch")  # fmt: skip
            component = tx.resolve(made["data"]["component"]["id"], "component")
            row["part"] = component.Prototype
            self.check(standard, size, length)  # the file may be another part
            _show_body(tx, component)
        else:
            component = self._model(standard, size, length, path, pose)
            row.update(part=component.Prototype, created=True)
        row["quantity"] += 1
        return component

    def _occurrence(self, part, name, pose):
        tx = self.tx
        sets = [str(r.Name) for r in part.GetAllReferenceSets()]
        shown = fastener_parts.REFERENCE_SET
        with native(default="NX_BUILD_FAILED"):
            made = tx.part.ComponentAssembly.AddComponent(
                part, shown if shown in sets else "Entire Part",
                common.free_name(name, common.sibling_names(tx.part)),
                tx.nx.Point3d(*pose[0]), builders.matrix(tx, pose[1]), -1,
            )  # fmt: skip
        component = made[0] if isinstance(made, (tuple, list)) else made
        readback.expect(component is not None, "component", "NX added no component")
        structure.expect_pose(structure.pose(component), pose)
        return component

    def _model(self, standard, size, length, path, pose):
        """Model the part in a new file, as a component at ``pose``."""
        tx = self.tx
        made = tx.run("nx_create_component", {
            "mode": "new_in_context", "new_path": str(path), "units": "mm",
            "pose": _pose_args(pose)}, mode="batch")  # fmt: skip
        component = tx.resolve(made["data"]["component"]["id"], "component")
        part = component.Prototype
        where = made["data"]["part"]["id"]
        done: list[dict] = []
        with _working_in(tx, part):
            for step in fastener_parts.steps(standard, size, length):
                tx.checkpoint()
                arguments = {**step["arguments"], "part": where}
                done.append(tx.run(step["tool"], arguments, prior=done, mode="batch"))
        name = std.designation(standard, size, length)
        with native(default="NX_BUILD_FAILED"):
            library.sign(tx, part, name)
        readback.expect(records.get_text(tx, part, MARK) == name, "attributes")
        _show_body(tx, component)
        return component

    def data(self) -> list[FastenerPart]:
        tx = self.tx
        return [
            {
                "designation": name,
                "quantity": row["quantity"],
                "part": tx.ref(row["part"], "part"),
                "part_path": common.relative_path(tx, parts.file_of(row["part"])),
                "created": row["created"],
            }
            for name, row in self.rows.items()
        ]


@contextlib.contextmanager
def _working_in(tx, part):
    """``part`` displayed and the work part for several steps. The work part alone is not
    enough: the sketch tools are display-bound, and each would switch there and back (24 times
    a part, a third of the time in live NX 2512)."""
    switch = tx.services.switch(part, "display")
    try:
        yield
    finally:
        failure = switch.restore() if switch is not None else None
        if failure:
            tx.warn("NX_UPDATE_WARNING", f"NX did not take the assembly back: {failure}")


def _pose_args(pose) -> dict:
    return {"translation": list(pose[0]), "rotation": [list(row) for row in pose[1]]}


def _show_body(tx, component) -> None:
    """The occurrence shows the part's body only, not its sketches."""
    with native(default="NX_BUILD_FAILED"):
        tx.part.ComponentAssembly.ReplaceReferenceSet(component, fastener_parts.REFERENCE_SET)


# ---------------------------------------------------------------------------
# Placing


def _pose(origin, z) -> tuple[list[float], list]:
    axes = geom.frame_from_normal(z)
    return list(origin), geom.transpose(axes)


def _plane(tx, component, point, normal):
    """The occurrence's planar face through ``point`` with outward ``normal``."""
    for body in kbodies.of(tx, component):
        for face in body.GetFaces():
            kind, at, direction = select.face_data(tx, face)
            if (
                kind == select.FACE_PLANE
                and geom.dot(geom.unit(direction), normal) > 1 - 1e-6
                and abs(geom.dot(geom.sub(at, point), normal)) <= 1e-3
            ):
                return face
    return readback.expect(False, "seat_face", f"{component.Name} shows no face at its seat")


def _shank(tx, component, axis_like: _Cylinder):
    """A cylindrical face of the occurrence on the hole's axis."""
    for body in kbodies.of(tx, component):
        for face in body.GetFaces():
            row = _cylinder(tx, component, face)
            if row is not None and _coaxial(axis_like, row):
                return face
    return readback.expect(False, "axis_face", f"{component.Name} shows no face on the axis")


class _Placed(NamedTuple):
    """One new occurrence: its seat (``point``, outward ``normal``) and what it sits in."""

    component: Any
    side: str  # head or nut
    washer: bool
    point: list[float]
    normal: list[float]
    layer: planner.Layer
    seat: Any  # the planar face of the hole on that side
    hole: _Hole


def _insert(tx, stock: _Library, hole: _Hole, joint: planner.Joint, standard: str):
    """Add one set, head first."""
    head, tail = joint.core[0], joint.core[-1]
    ends = {
        "head": (hole.at(joint.head_seat), geom.scale(hole.axis, joint.up), head,
                 head.seat_hi if joint.up > 0 else head.seat_lo),
        "nut": (hole.at(joint.nut_seat), geom.scale(hole.axis, -joint.up), tail,
                tail.seat_lo if joint.up > 0 else tail.seat_hi),
    }  # fmt: skip
    out = []
    for role, kind, length, offset in planner.pieces(joint, standard):
        side = "nut" if role.startswith("nut") else "head"
        at, normal, layer, seat = ends[side]
        point = geom.add(at, geom.scale(normal, offset))
        component = stock.add(kind, joint.size, length, _pose(point, normal))
        washer = role.endswith("washer")
        out.append(_Placed(component, side, washer, point, normal, layer, seat, hole))
    return out


def _mates(tx, owners, placed: list[_Placed], joint: planner.Joint) -> list[tuple]:
    """The constraint rows ``(type, component, face, other, face)`` of one set. The model must
    be up to date: the occurrences show their faces only then."""
    rows: list[tuple] = []
    below: dict[str, tuple] = {}  # side -> (component, face) the next part sits on
    for p in placed:
        owner = owners[p.layer.owner]
        rows.append(("align_lock", p.component, _shank(tx, p.component, p.hole.cylinder),
                     owner, p.layer.face))  # fmt: skip
        other, face = below.get(p.side) or (owner, p.seat)
        under = _plane(tx, p.component, p.point, geom.scale(p.normal, -1.0))
        rows.append(("touch", p.component, under, other, face))
        if p.washer:
            thick = float(std.WASHER[joint.size][2])
            top = geom.add(p.point, geom.scale(p.normal, thick))
            below[p.side] = (p.component, _plane(tx, p.component, top, p.normal))
    return rows


def _constrain(tx, rows) -> None:
    """All constraints, one network per new part with that part alone as its moving group:
    NX moves a group as one rigid body, so several parts in one group cannot all seat, and
    without a group NX moved a component without constraints of its own (live NX 2512).
    A solve takes about 10 ms."""
    kinds = tx.nx.Positioning.Constraint
    made = []
    groups: dict[int, list] = {}
    for row in rows:
        groups.setdefault(int(row[1].Tag), []).append(row)
    rows[:] = [row for group in groups.values() for row in group]  # as ``made``
    for group in groups.values():
        with constraints.network(tx) as (positioner, net):
            with native(default="NX_BUILD_FAILED"):
                net.SetMovingGroup([group[0][1]])
                net.NonMovingGroupGrounded = True
                for kind, component, face, target, target_face in group:
                    c = positioner.CreateConstraint(True)
                    c.ConstraintType = getattr(kinds.Type, constraints.TYPES[kind])
                    c.ConstraintAlignment = kinds.Alignment.InferAlign
                    axis = kind == "align_lock"
                    c.CreateConstraintReference(component, face, axis, False)
                    c.CreateConstraintReference(target, target_face, axis, False)
                    net.AddConstraint(c)
                    made.append(c)
            constraints.solve(tx, net)
    bad = [i for i, c in enumerate(made) if not constraints.solved(tx, c)]
    if bad:
        fail(
            "NX_CONSTRAINT_UNSATISFIED",
            f"{len(bad)} of {len(made)} fastener constraints did not solve; rolled back",
            hint="Check the assembly's own constraints first (nx_check_model scope assembly)",
            details={"unsolved": [f"{rows[i][0]} of {rows[i][1].Name}" for i in bad[:10]]},
        )


def _expect_seated(got, wanted, name) -> None:
    """The part stays on its seat, along the hole's axis. Its angle about that axis is
    NX's choice (align/lock turned washers by 90 degrees, live NX 2512): screws, washers
    and nuts sit the same at any angle."""
    readback.expect_close(got[0], wanted[0], f"{name}.translation", tol=geom.tol(wanted[0]))
    axis, want = ([row[2] for row in pose[1]] for pose in (got, wanted))
    readback.expect_close(axis, want, f"{name}.axis", 1e-6)


# ---------------------------------------------------------------------------
# The tool


def _summary(a, say) -> str:
    n = len(a.get("holes") or [])
    what = "the hole pattern" if a.get("equal_holes") else f"{n} hole{'s' if n != 1 else ''}"
    return f"Insert {a.get('size') or 'matching'} fasteners in {what}"


@tool(
    effect="model",
    label="Create fasteners",
    summary=_summary,
    keywords=(
        "insert screw",
        "bolt nut washer",
        "standard part",
        "fasten parts",
        "hole pattern bolts",
        "ISO 4762 4017",
        "Schrauben einfügen",
        "Normteile",
    ),
    requires=("work_part", "no_active_sketch", "assembly"),
    cost="heavy",
    invalidates="deleted",
    example={"holes": ["fc:21"], "equal_holes": True},
)
def nx_create_fasteners(
    tx: Tx,
    *,
    holes: Annotated[
        list[FaceRef],
        Items(1, MAX_HOLES),
        Doc("Cylindrical hole faces of components, one per axis"),
    ],
    equal_holes: Annotated[
        bool, Doc("Also every equal hole of that component (one hole given)")
    ] = False,
    standard: Annotated[
        Literal["ISO 4762", "ISO 4017"], Doc("4762 socket head, 4017 hexagon head")
    ] = "ISO 4762",
    size: Annotated[std.Size, Doc("Default: from the hole diameters (ISO 273)")] | None = None,
    length: Annotated[float, Doc("Screw length, mm; default: the shortest that holds")]
    | None = None,
    washers: Annotated[
        Literal["auto", "none", "head", "nut", "both"],
        Doc("auto: both sides, none in counterbores"),
    ] = "auto",
    flip: Annotated[bool, Doc("Head on the other side")] = False,
    insert: Annotated[bool, Doc("false: return the choice only, change nothing")] = True,
) -> FastenerData:
    """Bolt parts together: choose, model, place and constrain a screw with washers and nut in
    a hole. Follows all holes in line through the components; a tapped or tap-drill hole at the
    end takes the screw without a nut. Parts are parametric ISO parts beside the assembly file
    (threads not modelled), reused, and listed in the bill of materials (DESCRIPTION)."""
    args.distinct("/holes", holes, "holes")
    if equal_holes and len(holes) != 1:
        fail("NX_INVALID_ARGUMENT", "equal_holes takes one hole", field="/holes")
    if length is not None and not 0 < length <= 1000:
        fail("NX_INVALID_ARGUMENT", "length must be positive (mm)", field="/length")
    with tx.checks():
        if tx.units.get("length") not in (None, "mm"):
            fail("NX_UNSUPPORTED_OPTION", "ISO fasteners need an assembly in mm")
        file = parts.in_workspace(tx, tx.part, field=None)
        every = _cylinders(tx)
        picked = _picked(tx, holes, every)
        found = [
            _Hole(tx, c, every) for c in (_alike(tx, picked[0], every) if equal_holes else picked)
        ]
        free = [h for h in found if h.filled is None] if equal_holes else found
        skipped = len(found) - len(free)
        jobs = []
        for i, hole in enumerate(free or found):
            field = "/holes/0" if equal_holes else f"/holes/{i}"
            if hole.filled is not None:
                fail("NX_ALREADY_EXISTS", f"{hole.filled.Name} already sits in this hole",
                     field=field, details={"component": tx.ref(hole.filled, "component")})  # fmt: skip
            jobs.append((hole, _plan(tx, hole, field, standard=standard, size=size, length=length,
                                     washers=washers, flip=flip)))  # fmt: skip
        stock = _Library(tx, Path(file).parent)
        for _hole, joint in jobs:
            for _role, kind, long, _offset in planner.pieces(joint, standard):
                stock.check(kind, joint.size, long)
    for note in dict.fromkeys(n for _h, joint in jobs for n in joint.notes):
        tx.warn("NX_NOTE", note)
    sets = [_row(tx, hole, joint, standard) for hole, joint in jobs]
    if not insert:
        return {"sets": sets, "parts": _needed(jobs, standard), "skipped": skipped}
    before = constraints.poses(tx.part)
    owners = {tag: component for tag, (component, _pose_) in before.items()}
    added = []
    for i, (hole, joint) in enumerate(jobs):
        tx.checkpoint(done=i, total=len(jobs))
        added.append(_insert(tx, stock, hole, joint, standard))
        sets[i]["components"] = [tx.ref(p.component, "component") for p in added[-1]]
    model.update(tx)  # the occurrences show the parts as modelled
    placed = [(p.component, structure.pose(p.component)) for one in added for p in one]
    rows = [row for one, (_hole, joint) in zip(added, jobs, strict=True)
            for row in _mates(tx, owners, one, joint)]  # fmt: skip
    _constrain(tx, rows)
    for component, pose in placed:
        _expect_seated(structure.pose(component), pose, component.Name)
    for component, pose in before.values():
        readback.expect(kpose.close(structure.pose(component), pose, 1e-6), "moved",
                        f"The solver moved {component.Name}")  # fmt: skip
    if any(row["created"] for row in stock.rows.values()):
        tx.warn("NX_NOTE", "The new standard parts are not on disk yet: save each with "
                "nx_save_part(part=<parts[].part>), or all with nx_save_all")  # fmt: skip
    return {"sets": sets, "parts": stock.data(), "constraints": len(rows), "skipped": skipped}


def _plan(tx, hole: _Hole, field: str, **options) -> planner.Joint:
    try:
        return planner.plan(hole.layers, hole.picked, **options)
    except planner.Refused as error:
        fail(
            "NX_UNSUPPORTED_GEOMETRY" if error.field == "/holes" else "NX_INVALID_ARGUMENT",
            str(error),
            field=field if error.field == "/holes" else error.field,
            hint=error.hint,
            details={"hole": tx.ref(hole.cylinder["face"], "face")},
        )


def _row(tx, hole: _Hole, joint: planner.Joint, standard: str) -> FastenerSet:
    return {
        "hole": tx.ref(hole.cylinder["face"], "face"),
        "size": joint.size,
        "screw": std.designation(standard, joint.size, joint.length),
        "grip": joint.grip,
        "engagement": joint.engagement,
        "threaded": joint.threaded,
    }


def _needed(jobs, standard) -> list[FastenerPart]:
    count = Counter(
        std.designation(kind, joint.size, length)
        for _hole, joint in jobs
        for _role, kind, length, _offset in planner.pieces(joint, standard)
    )
    return [{"designation": name, "quantity": n} for name, n in count.items()]
