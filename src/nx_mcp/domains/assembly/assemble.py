"""``nx_create_assembly``: components and their constraints in one call.

One call per component, per face lookup and per constraint made an assembly slow: NX updated
the model and solved again after each. Here every component goes in first, the model updates
once, the poses are computed from the constraints (``placing``) and the components moved
there, then all constraints are created and solved together.

- Geometry is named in the part's own coordinates, so nothing has to be looked up first,
  and in one short string (an agent writes every character of a call): ``COVER/+z`` (the
  outermost planar face looking that way), ``COVER/axis`` (the one axis of a turned part),
  ``COVER/d9@20,0,0`` (the cylinder of diameter 9 nearest that point; for concentric the
  circular edge), ``COVER/fc:12`` (an id). It is read once per part and
  reference set, on the prototype, however many times the part is used
  (``Component.FindOccurrence`` gives each occurrence's face). Without an occurrence for a
  face, and for a subassembly or a part in other units, the occurrence's own faces are read.
- Only the components this call places may move: they are the network's moving group and
  everything else is grounded. In one ungrounded network NX moved a component that had no
  constraint of its own (live NX 2512, ``fasteners``).
- A linkage that ties back to the frame closes only when its parts move together
  (``closing``); joints the constraints leave free stay free.
- When NX does not solve them all together, they are solved component by component in the
  order they were placed, before the call gives up.
- NX's sign of a distance depends on the faces: a component that ends on the wrong side has
  the value's sign turned and is solved again.
- The result is proved from the final poses: every constraint reports Solved and its faces,
  axes or centres meet (``placing.gap``).
"""

from __future__ import annotations

import contextlib
import math
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import NXError, fail, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import QUANTITY_MAX, Doc, Items, PathTo, Text, forbid_extra
from nx_mcp.domains.assembly import closing, common, components, constraints, placing, structure
from nx_mcp.domains.assembly.placing import Geo, Link
from nx_mcp.kit import bodies as kbodies
from nx_mcp.kit import builders, expr, facts, geom, model, parts, readback, select
from nx_mcp.kit import pose as kpose
from nx_mcp.kit import units as kit_units

MAX_COMPONENTS = 200
MAX_CONSTRAINTS = 500
SECONDS_PER_ITEM = 5.0  # budget: a component or a constraint on a large assembly
DIAMETER_TOL = 0.01
SAME = 1e-3  # part units: faces, axes or centres this close are one place
GAP_TOL = 1e-3  # part units and radians a solved constraint may miss by
WORDS = {f"{sign}{axis}": geom.scale(v, float(sign + "1"))
         for axis, v in common.AXES.items() for sign in "+-"}  # fmt: skip
# Where a rule holds what ``nx_create_assembly_constraint`` calls: its field, and which of
# the geometries there.
FIELDS = {"geometry": ("a", 0), "geometry2": ("a", 1), "target_geometry": ("b", 0),
          "target_geometry2": ("b", 1), "target_component": ("b", 0)}  # fmt: skip
_NUMBER = r"[-+]?(?:\d+\.?\d*|\.\d+)"
_RULE = re.compile(
    rf"(?:axis|(?P<way>[+-][xyz])|d(?P<diameter>\d+\.?\d*|\.\d+)(?P<side>[+-][xyz])?)"
    rf"(?:@(?P<near>{_NUMBER},{_NUMBER},{_NUMBER}))?"
)
NAME = re.compile(str(common._NAME_TEXT.pattern))
_REF = re.compile(r"[a-z]+:\d+")
PICK_HINT = (
    "In the part's own coordinates: +z (outermost planar face looking that way), axis, "
    "d9@20,0,0 (cylinder or, for concentric, circular edge of diameter 9 nearest that "
    "point), d9+z (its circular edge on the +z side), +x@10,0,0 (the face nearest that "
    "point: a shoulder), or an id such as fc:12"
)


class _NewRequired(TypedDict):
    path: Annotated[str, PathTo("read", ".prt")]


class NewComponent(_NewRequired, total=False):
    name: Annotated[str, Text(64)]
    translation: Annotated[tuple[float, float, float], Doc("Start; constraints decide")]
    reference_set: Annotated[str, Text(132)]


class _RuleRequired(TypedDict):
    type: constraints.Kind
    a: Annotated[str, Text(200), Doc("Component/geometry")]


class Rule(_RuleRequired, total=False):
    b: Annotated[str, Text(200), Doc("All but fix; center: b/-x|+x")]
    value: Annotated[float | Annotated[str, Text(QUANTITY_MAX)], Doc("distance, angle")]
    alignment: constraints.Alignment


forbid_extra(NewComponent, Rule)


class Placed(TypedDict):
    id: str
    name: str
    translation: list[float]


class AssemblyData(TypedDict, total=False):
    components: list[Placed]
    constraints: Annotated[list[str], Doc("Ids in the order given")]
    fixed: Annotated[str, Doc("The component fixed because none was")]
    moved: Annotated[list[str], Doc("Components there before that moved")]
    unconstrained: Annotated[list[str], Doc("New components no constraint holds")]
    max_gap: Annotated[float, Doc("Largest distance left between constrained geometry")]


# ---------------------------------------------------------------------------
# Geometry by rule


@dataclass
class _Source:
    """The bodies one or more occurrences show: the prototype's (``pose`` identity) or an
    occurrence's own (assembly coordinates, ``pose`` the occurrence's)."""

    bodies: list
    pose: placing.Pose
    _planes: list | None = None
    _axes: list | None = None
    _circles: list | None = None

    def _faces(self, tx, *kinds) -> list:
        out = []
        for body in self.bodies:
            tx.checkpoint()
            for face in body.GetFaces():
                with native():
                    if int(tx.uf.Modeling.AskFaceType(face.Tag)) not in kinds:
                        continue
                    out.append((face, tx.uf.Modeling.AskFaceData(face.Tag)))
        return out

    def planes(self, tx) -> list:
        """``(face, point, unit normal, None)``"""
        if self._planes is None:
            self._planes = [
                (f, [float(v) for v in d[1]], geom.unit([float(v) for v in d[2]]), None)
                for f, d in self._faces(tx, select.FACE_PLANE)
            ]
        return self._planes

    def axes(self, tx) -> list:
        """``(face, point, unit axis, diameter)`` of the cylinders."""
        if self._axes is None:
            self._axes = [
                (f, [float(v) for v in d[1]], geom.unit([float(v) for v in d[2]]), 2 * float(d[4]))
                for f, d in self._faces(tx, select.FACE_CYLINDER)
            ]
        return self._axes

    def circles(self, tx) -> list:
        """``(edge, centre, unit normal, diameter)`` of the circular edges."""
        if self._circles is None:
            found, seen = [], set()
            circular = tx.nx.Edge.EdgeType.Circular
            for body in self.bodies:
                tx.checkpoint()
                for edge in body.GetEdges():
                    if int(edge.Tag) in seen or edge.SolidEdgeType != circular:
                        continue
                    seen.add(int(edge.Tag))
                    row = facts.edge(tx, edge)
                    if row["kind"] == "arc" and row["normal"] is not None:
                        found.append((edge, row["center"], geom.unit(row["normal"]),
                                      2 * float(row["radius"])))  # fmt: skip
            self._circles = found
        return self._circles


def _local(pose, kind, point, direction) -> Geo:
    t, r = kpose.inverse(pose)
    return Geo(
        kind,
        tuple(geom.add(geom.matvec(r, point), t)),
        tuple(geom.matvec(r, direction)),
    )


def _box(tx, obj) -> list[float]:
    with native():
        return [float(v) for v in tx.uf.ModlGeneral.AskBoundingBox(obj.Tag)]


def _box_distance(tx, obj, point) -> float:
    box = _box(tx, obj)
    return math.sqrt(sum(max(box[i] - point[i], point[i] - box[i + 3], 0.0) ** 2
                         for i in range(3)))  # fmt: skip


def _off_axis(point, on_axis, direction) -> float:
    return geom.norm(geom.cross(geom.sub(point, on_axis), direction))


@dataclass
class _Shapes:
    """The geometry of the components a call constrains, read once per part."""

    tx: Any
    sources: dict = field(default_factory=dict)

    def _prototype(self, component) -> _Source | None:
        part = component.Prototype
        if part is None:
            fail("NX_NOT_LOADED", f"The part of {component.Name} is not loaded",
                 hint="Load it with nx_update_assembly")  # fmt: skip
        key = (int(part.Tag), components._set_of(component))
        if key not in self.sources:
            shown = []
            same_units = kit_units.part_units(self.tx, part) == self.tx.units.get("length")
            if same_units:
                shown = [b for b in part.Bodies if component.FindOccurrence(b) is not None]
            self.sources[key] = _Source(shown, _origin()) if shown else None
        return self.sources[key]

    def _occurrence(self, component) -> _Source:
        key = int(component.Tag)
        if key not in self.sources:
            shown = kbodies.of(self.tx, component)
            if not shown:
                fail("NX_NOT_FOUND", f"{component.Name} shows no bodies",
                     hint="Use a reference set that holds the body, or load the part")  # fmt: skip
            self.sources[key] = _Source(shown, structure.pose(component))
        return self.sources[key]

    def pick(self, component, rule: _Pick, *, circles: bool) -> tuple[Any, Geo]:
        """The occurrence's face or edge that ``rule`` names, and its ``Geo``."""
        source = self._prototype(component)
        if source is not None:
            obj, geo = _choose(self.tx, source, rule, circles)
            occurrence = component.FindOccurrence(obj)
            if occurrence is not None:
                return occurrence, geo
        return _choose(self.tx, self._occurrence(component), rule, circles)


def _origin() -> placing.Pose:
    return [0.0, 0.0, 0.0], kpose.identity()


@dataclass(frozen=True)
class _Pick:
    """A geometry text, read: ``way`` a direction word, ``near`` a point, own coordinates."""

    text: str
    way: str | None = None
    diameter: float | None = None
    near: tuple[float, ...] | None = None


def _read(text: str) -> _Pick:
    found = _RULE.fullmatch(text.replace(" ", "").casefold())
    if found is None:
        fail("NX_INVALID_ARGUMENT", f"{text!r} names no geometry", hint=PICK_HINT)
    near, diameter = found["near"], found["diameter"]
    return _Pick(text, found["way"] or found["side"], float(diameter) if diameter else None,
                 tuple(float(v) for v in near.split(",")) if near else None)  # fmt: skip


def _choose(tx, source: _Source, pick: _Pick, circles: bool) -> tuple[Any, Geo]:
    """The one face or edge of ``source`` that ``pick`` names: several places that fit
    equally are refused with their positions."""
    t, r = source.pose
    near, diameter = None, pick.diameter
    if pick.near is not None:
        near = geom.add(geom.matvec(r, pick.near), t)
    way = geom.matvec(r, WORDS[pick.way]) if pick.way is not None else None
    if circles:
        kind, what, rows = "circle", "circular edge", source.circles(tx)
    elif diameter is not None or way is None:
        if way is not None:
            fail("NX_INVALID_ARGUMENT", f"{pick.text}: a side is for circular edges (concentric)",
                 hint=PICK_HINT)  # fmt: skip
        kind, what, rows = "axis", "cylindrical face", source.axes(tx)
    else:
        kind, what = "plane", f"planar face looking {pick.way}"
        rows = [row for row in source.planes(tx) if geom.dot(row[2], way) > 1 - 1e-6]
    if diameter is not None:
        what += f" of diameter {diameter:g}"
        found = sorted({round(row[3], 4) for row in rows})
        rows = [row for row in rows if abs(row[3] - diameter) <= DIAMETER_TOL]
        if not rows:
            fail("NX_NOT_FOUND", f"The part has no {what}", details={"diameters": found[:30]})
    if not rows:
        fail("NX_NOT_FOUND", f"The part has no {what}")

    def score(row) -> float:
        if near is not None:
            if kind == "circle":
                return geom.dist(row[1], near)
            off = _off_axis(near, row[1], row[2]) if kind == "axis" else 0.0
            return off + _box_distance(tx, row[0], near)
        return -geom.dot(row[1], way) if way is not None else 0.0

    ranked = [(score(row), row) for row in rows]
    best = min(rank for rank, _row in ranked)
    tied = [row for rank, row in ranked if rank - best <= SAME]
    first = tied[0]
    if not all(_one_place(kind, first, row) for row in tied):
        texts = []
        for row in tied:
            at = _local(source.pose, kind, row[1], row[2]).point
            name = f"d{round(row[3], 4):g}" if row[3] else pick.way
            texts.append(f"{name}@" + ",".join(f"{round(v, 3) + 0.0:g}" for v in at))
        fail("NX_AMBIGUOUS_REFERENCE", f"{pick.text}: several places fit",
             hint="Use one of details.candidates",
             details={"candidates": list(dict.fromkeys(texts))[:20]})  # fmt: skip
    if len(tied) > 1 and kind != "circle":  # one plane or axis in several faces: the largest
        first = max(tied, key=lambda row: _size(tx, row[0]))
    return first[0], _local(source.pose, kind, first[1], first[2])


def _size(tx, obj) -> float:
    box = _box(tx, obj)
    return geom.dist(box[:3], box[3:6])


def _one_place(kind, a, b) -> bool:
    if kind == "circle":
        return geom.dist(a[1], b[1]) <= SAME
    if kind == "plane":
        return abs(geom.dot(geom.sub(a[1], b[1]), a[2])) <= SAME
    return geom.parallel(a[2], b[2], 1e-6) and _off_axis(b[1], a[1], a[2]) <= SAME


def _given(tx, component, ref, field_, type) -> tuple[Any, Geo]:
    """A face or edge given by id."""
    obj = constraints._geometry(tx, ref, component, field_, type)
    pose = structure.pose(component)
    if tx.kind_of(obj) == "edge":
        row = facts.edge(tx, obj)
        if row["kind"] == "arc" and row["normal"] is not None:
            return obj, _local(pose, "circle", row["center"], geom.unit(row["normal"]))
        if row["kind"] == "line":
            return obj, _local(pose, "axis", row["start"],
                               geom.unit(geom.sub(row["end"], row["start"])))  # fmt: skip
        return obj, _local(pose, "other", row["start"], [0.0, 0.0, 1.0])
    code, point, direction = select.face_data(tx, obj)
    kinds = {select.FACE_PLANE: "plane", select.FACE_CYLINDER: "axis", select.FACE_CONE: "axis"}
    if code not in kinds:
        return obj, _local(pose, "other", point, [0.0, 0.0, 1.0])
    return obj, _local(pose, kinds[code], point, geom.unit(direction))


# ---------------------------------------------------------------------------
# Adding


@contextlib.contextmanager
def _at(prefix: str) -> Iterator[None]:
    """Errors inside point at the list item ``prefix``."""
    try:
        yield
    except NXError as error:
        if not (error.field or "").startswith(prefix):
            error.field = prefix + (error.field or "")
        raise


def _named(tx, rows) -> list[str]:
    """The component names of the new ``rows``: given ones must be free, the others are
    numbered after the file."""
    taken: dict[str, Any] = dict(common.sibling_names(tx.part))
    names: list[str | None] = [None] * len(rows)
    for i, row in enumerate(rows):
        name = row.get("name")
        if name is None:
            continue
        with _at(f"/components/{i}"):
            if not NAME.fullmatch(name):
                fail("NX_INVALID_ARGUMENT", f"{name!r} is no component name", field="/name",
                     hint="Letters, digits, spaces, _ . and -, at most 64")  # fmt: skip
            common.unique_name(tx, name, "/name")
            if name.casefold() in taken:
                fail("NX_INVALID_ARGUMENT", f"Two components are named {name}", field="/name")
        taken[name.casefold()] = None
        names[i] = name
    for i, row in enumerate(rows):
        if names[i] is None:
            names[i] = common.free_name(Path(str(row["path"])).stem, taken)
            taken[names[i].casefold()] = None  # type: ignore[union-attr]
    return [str(n) for n in names]


def _insert(tx, row, name, start, loaded: dict):
    """One occurrence; a part used again is added from the loaded part, not its file."""
    path = str(row["path"])
    known = loaded.get(path.casefold())
    wanted = row.get("reference_set")
    with native(default="NX_BUILD_FAILED"):
        made = tx.part.ComponentAssembly.AddComponent(
            known if known is not None else path, "Entire Part", name,
            tx.nx.Point3d(*start[0]), builders.matrix(tx, start[1]), -1,
        )  # fmt: skip
    component, status = made if isinstance(made, (tuple, list)) else (made, None)
    if status is not None and hasattr(status, "Dispose"):
        status.Dispose()
    readback.expect(component is not None, "component", "NX added no component")
    if known is None:
        file = parts.file_of(component.Prototype)
        readback.expect(parts.same_file(file, path), "prototype",
                        "The component uses another file", actual=file)  # fmt: skip
        loaded[path.casefold()] = component.Prototype
    if wanted is not None:
        components._use_set(
            tx, component, components._resolve_set(component, wanted, "/reference_set")
        )
    return component


# ---------------------------------------------------------------------------
# Constraining


@dataclass
class _Job:
    """One constraint of the call."""

    index: int
    type: str
    moving: Any
    target: Any = None
    refs: list = field(default_factory=list)  # (component, NX object)
    link: Link | None = None
    alignment: str = "infer"
    value: float | None = None
    made: Any = None


def _split(text: str) -> tuple[str, list[str]]:
    """``COVER/+z`` -> ``("COVER", ["+z"])``; the pair of a center type is ``-x|+x``."""
    name, _slash, geometry = text.partition("/")
    return name.strip(), [part.strip() for part in geometry.split("|")] if geometry else []


def _geometry_of(rule) -> list[tuple[str, str]]:
    """``(field, geometry text)`` rows of ``rule``, ``a``'s first."""
    return [(name, text) for name in "ab" if rule.get(name) is not None
            for text in _split(rule[name])[1]]  # fmt: skip


def _check_rule(rule) -> None:
    """The geometry the constraint type needs, and no other, before anything is added."""
    texts = {name: [t for n, t in _geometry_of(rule) if n == name] for name in "ab"}
    given = {
        name: texts[letter][i] if i < len(texts[letter]) else None
        for name, (letter, i) in FIELDS.items()
    }
    given["target_component"] = _split(rule["b"])[0] if rule.get("b") is not None else None
    given["value"] = rule.get("value")
    for name, found in texts.items():
        if len(found) > 2:
            fail("NX_INVALID_ARGUMENT", "At most two geometries: b/-x|+x", field="/" + name)
    try:
        constraints._arguments(rule["type"], given, rule.get("alignment") or "infer")
    except NXError as error:
        name = (error.field or "").lstrip("/")
        if name not in FIELDS:
            raise
        letter, i = FIELDS[name]
        what = "component" if name == "target_component" else ("geometry", "second geometry")[i]
        need = "needs a" if given[name] is None else "takes no"
        fail("NX_INVALID_ARGUMENT", f"{rule['type']} {need} {what} in {letter}",
             field="/" + letter, hint=PICK_HINT)  # fmt: skip
    for name, text in _geometry_of(rule):
        if not _REF.fullmatch(text):
            with _at("/" + name):
                _read(text)


def _job(tx, index, rule, number, find, shapes: _Shapes) -> _Job:
    type_ = rule["type"]
    moving = find(_split(rule["a"])[0], "/a")
    job = _Job(index, type_, moving, value=number)
    if type_ == "fix":
        job.refs = [(moving, moving)]
        return job
    target = job.target = find(_split(rule["b"])[0], "/b")
    if int(target.Tag) == int(moving.Tag):
        fail("NX_INVALID_ARGUMENT", "Use two different components", field="/b")
    if type_ == "bond":
        job.refs = [(moving, moving), (target, target)]
        job.link = Link(int(moving.Tag), int(target.Tag), type_)
        return job
    found = []
    for name, text in _geometry_of(rule):
        owner = moving if name == "a" else target
        with _at("/" + name):
            if _REF.fullmatch(text):
                obj, geo = _given(tx, owner, text, "", type_)
            else:
                obj, geo = shapes.pick(owner, _read(text), circles=type_ == "concentric")
            if type_ == "concentric" and geo.kind != "circle":
                fail("NX_WRONG_GEOMETRY", "Concentric needs circular edges",
                     hint="d9@20,0,0 names one; for faces use align_lock + touch")  # fmt: skip
        found.append((name, owner, obj, geo))
    # NX pairs the first two references of center_1_2: the target's.
    pairs = sorted(found, key=lambda row: row[0] == "a") if type_ == "center_1_2" else found
    job.refs = [row[1:3] for row in pairs]
    job.link = Link(
        int(moving.Tag), int(target.Tag), type_,
        tuple(row[3] for row in found if row[0] == "a"),
        tuple(row[3] for row in found if row[0] == "b"),
        rule.get("alignment") or "infer", number,
    )  # fmt: skip
    # Planes say which way they look; a cylinder's axis has no sense of its own, so NX
    # infers it from the pose computed before.
    planes = {g.kind for g in (*job.link.ga, *job.link.gb)} == {"plane"}
    job.alignment = job.link.alignment
    if planes and job.alignment == "infer" and type_ in ("touch", "distance", "align"):
        job.alignment = "same" if type_ == "align" else "opposite"
    return job


def _create(tx, positioner, job: _Job):
    cls = constraints._cls(tx)
    with native(default="NX_BUILD_FAILED"):
        c = positioner.CreateConstraint(True)
        c.ConstraintType = getattr(cls.Type, constraints.TYPES[job.type])
        c.ConstraintAlignment = getattr(cls.Alignment, constraints.ALIGNMENTS[job.alignment])
        for owner, obj in job.refs:
            c.CreateConstraintReference(
                owner, obj, constraints._uses_axis(tx, job.type, obj), False
            )
        if job.value is not None:
            c.SetExpression(expr.rhs(job.value))
    job.made = c


def _solve(tx, jobs: list[_Job], movers: list) -> None:
    """Create (once) and solve ``jobs`` in one network in which only ``movers`` may move.
    A solve NX refuses leaves the constraints unsolved; the caller looks at their status."""
    if not jobs:
        return
    tx.checkpoint()
    with constraints.network(tx) as (positioner, net):
        if movers:
            with native(default="NX_BUILD_FAILED"):
                net.SetMovingGroup(movers)
                net.NonMovingGroupGrounded = True
        for job in jobs:
            if job.made is None:
                _create(tx, positioner, job)
            with native(default="NX_BUILD_FAILED"):
                net.AddConstraint(job.made)
        with (
            contextlib.suppress(NXError),
            native(codes=None, default="NX_CONSTRAINT_UNSATISFIED"),
        ):
            net.Solve()
            net.ApplyToModel()


def _unsolved(tx, jobs) -> list[_Job]:
    return [job for job in jobs if not constraints.solved(tx, job.made)]


def _solve_all(tx, jobs, movers: list, order: list[int]) -> None:
    """Every constraint solved: fixes first, then the rest together, else component by
    component in the order they were placed."""
    fixes = [job for job in jobs if job.type == "fix"]
    rest = [job for job in jobs if job.type != "fix"]
    _solve(tx, fixes, [])
    _solve(tx, rest, movers)
    if _unsolved(tx, rest):
        rank = {key: i for i, key in enumerate(order)}
        by_tag = {int(c.Tag): c for c in movers}
        groups: dict[int, list[_Job]] = {}
        for job in rest:
            last = max((int(job.moving.Tag), int(job.target.Tag)), key=lambda k: rank.get(k, -1))
            groups.setdefault(last, []).append(job)
        for key in sorted(groups, key=lambda k: rank.get(k, -1)):
            _solve(tx, groups[key], [by_tag[key]] if key in by_tag else [])
        tx.warn("NX_NOTE", "NX did not solve the constraints together; they were solved "
                "component by component")  # fmt: skip


def _misses(jobs, poses) -> list[tuple[_Job, float, float]]:
    """The constraints whose geometry does not meet at ``poses``."""
    out = []
    for job in jobs:
        if job.link is not None:
            length, angle = placing.gap(job.link, poses[job.link.a], poses[job.link.b])
            if length > GAP_TOL or angle > GAP_TOL:
                out.append((job, length, angle))
    return out


def _turn_signs(tx, jobs, movers, live) -> None:
    """Distances NX measured to the other side: the value's sign turned, solved again."""
    turned = []
    for job, _length, _angle in _misses(jobs, _poses(live)):
        if job.type == "distance" and job.link is not None and job.value:
            other = Link(job.link.a, job.link.b, "distance", job.link.ga, job.link.gb,
                         job.link.alignment, -job.value)  # fmt: skip
            now = _poses(live)
            if max(placing.gap(other, now[other.a], now[other.b])) <= GAP_TOL:
                turned.append(job)
    if turned:
        with native(default="NX_BUILD_FAILED"):
            for job in turned:
                assert job.value is not None
                job.made.SetExpression(expr.rhs(-job.value))
        _solve(tx, [job for job in jobs if job.type != "fix"], movers)


def _poses(live: dict) -> dict:
    return {key: structure.pose(c) for key, c in live.items()}


def _refuse(tx, jobs, bad, planned) -> None:
    """Fail naming each unsolved constraint and those that contradict each other."""
    status = []
    for job in bad[:20]:
        row = {"constraint": job.index, "type": job.type, "component": str(job.moving.Name)}
        with contextlib.suppress(Exception):
            row["status"] = constraints.status_name(tx, job.made)
        status.append(row)
    details: dict[str, Any] = {"unsolved": status}
    hint = "constraint is the index in constraints; check its geometry pair"
    if planned:
        details["contradicting"] = [
            {"constraint": job.index, "distance": round(length, 4),
             "angle": round(math.degrees(angle), 3)}
            for job, length, angle in planned[:20]
        ]  # fmt: skip
        hint = (
            "details.contradicting: constraints the others leave no room for, with how far "
            "their geometry stays apart; correct or drop one of them"
        )
    if any(job.type == "concentric" for job in jobs):
        hint += "; " + constraints.CONCENTRIC_HINT
    if any(job.type == "align_lock" for job in jobs):
        hint += "; align_lock also locks the turn about the axis: use align for a hinge"
    fail("NX_CONSTRAINT_UNSATISFIED",
         f"{len(bad)} of {len(jobs)} constraints did not solve; nothing was kept",
         field=f"/constraints/{bad[0].index}" if bad[0].index >= 0 else None,
         hint=hint, details=details)  # fmt: skip


# ---------------------------------------------------------------------------
# The tool


def _summary(a, say) -> str:
    n, m = len(a.get("components") or []), len(a.get("constraints") or [])
    return (
        f"Assemble {n} component{'s' if n != 1 else ''} with {m} constraint{'s' if m != 1 else ''}"
    )


@tool(
    effect="model",
    label="Create assembly",
    summary=_summary,
    keywords=(
        "build assembly",
        "assemble parts",
        "components with constraints",
        "whole assembly in one call",
        "Baugruppe",
    ),
    requires=("work_part", "no_active_sketch"),
    cost="heavy",
    batchable=True,
    invalidates="deleted",
    example={
        "components": [{"path": "base.prt"}, {"path": "lid.prt"}],
        "constraints": [{"type": "touch", "a": "LID/-z", "b": "BASE/+z"}],
    },  # fmt: skip
)
def nx_create_assembly(
    tx: Tx,
    *,
    components: Annotated[list[NewComponent], Items(0, MAX_COMPONENTS)],
    constraints: Annotated[list[Rule], Items(0, MAX_CONSTRAINTS)],
) -> AssemblyData:
    """Add saved parts to the work assembly and constrain them in one call and one solve.
    a and b: COVER/-z, geometry in the part's coordinates: +z (outermost face that way),
    +z@0,0,5 (nearest that point), axis, d9@20,0,0 (diameter 9), fc:12. Constraints set the
    poses: touch, distance: faces look at each other; align: the same way. Hinge: align axes
    + touch; align_lock also locks the turn. An empty assembly's first part is fixed. Call
    again to add; what is there stays unless it is an a."""
    return _assemble(tx, components, constraints)


def _assemble(tx, rows, rules) -> AssemblyData:
    if not rows and not rules:
        fail("NX_INVALID_ARGUMENT", "Give components, constraints or both", field="/components")
    tx.scale_budget(len(rows) + len(rules), per_item=SECONDS_PER_ITEM)
    part = tx.part
    numbers = []
    with tx.checks():
        starts = [
            ([float(v) for v in row.get("translation") or (0, 0, 0)], kpose.identity())
            for row in rows
        ]
        names = _named(tx, rows)
        for path in dict.fromkeys(str(row["path"]) for row in rows):
            i = next(i for i, row in enumerate(rows) if str(row["path"]) == path)
            components._check_file(tx, path, f"/components/{i}/path")
        there = structure.direct_children(part)
        known = {str(c.Name).casefold(): c for c in there}
        for i, rule in enumerate(rules):
            with _at(f"/constraints/{i}"):
                _check_rule(rule)
                numbers.append(constraints._value(tx, rule["type"], rule.get("value")))
                for name in ("a", "b"):
                    if rule.get(name) is not None:
                        _existing(tx, _split(rule[name])[0], known, names, "/" + name)
    before = {int(c.Tag): (c, structure.pose(c)) for c in there}
    loaded: dict[str, Any] = {}
    made = []
    for i, row in enumerate(rows):
        tx.checkpoint(done=i, total=len(rows) + len(rules))
        with _at(f"/components/{i}"):
            made.append(_insert(tx, row, names[i], starts[i], loaded))
    if made:
        model.update(tx)  # the occurrences show their faces
    known.update({name.casefold(): c for name, c in zip(names, made, strict=True)})

    def find(wanted, field_):
        return _existing(tx, wanted, known, (), field_)

    shapes, jobs = _Shapes(tx), []
    for i, rule in enumerate(rules):
        with _at(f"/constraints/{i}"):
            jobs.append(_job(tx, i, rule, numbers[i], find, shapes))
    fixed = None
    if made and not there and not any(job.type == "fix" for job in jobs):
        fixed = made[0]
        jobs.append(_Job(-1, "fix", fixed, refs=[(fixed, fixed)]))
    live = {int(c.Tag): c for c in (*there, *made)}
    movers, order, planned = _place(tx, jobs, live, before)
    _solve_all(tx, jobs, movers, order)
    if jobs:
        model.update(tx)
    bad = _unsolved(tx, jobs)
    if bad:
        _refuse(tx, jobs, bad, planned)
    _turn_signs(tx, jobs, movers, live)
    if _unsolved(tx, jobs):
        _refuse(tx, jobs, _unsolved(tx, jobs), planned)
    return _proved(tx, jobs, made, movers, live, before, fixed)


def _existing(tx, wanted, known, coming, field_):
    """The component ``wanted`` names: an id, a name in ``known``, or one of the names
    ``coming`` with this call (None)."""
    if ":" in wanted:
        return common.component(tx, wanted, field_, unsuppressed=True)
    found = known.get(wanted.casefold())
    if found is None:
        if wanted.casefold() in {n.casefold() for n in coming}:
            return None
        fail("NX_NOT_FOUND", f"No component is named {wanted}", field=field_,
             details={"names": sorted([*(str(c.Name) for c in known.values()), *coming])[:50]})  # fmt: skip
    if found.IsSuppressed:
        fail("NX_INVALID_ARGUMENT", f"{wanted} is suppressed; unsuppress it first", field=field_)
    return found


def _place(tx, jobs, live, before):
    """Move the new components, and those there before that a constraint of this call names
    first (``a``), to the poses the constraints give; ``(movers, order, contradictions)``."""
    held = {int(job.moving.Tag) for job in jobs if job.type == "fix"}
    named = {int(job.moving.Tag) for job in jobs if job.type != "fix"}
    old_fixed, old_held = set(), set()
    for c in constraints.all_constraints(tx.part) if before else ():
        if c.Suppressed:
            continue
        tags = constraints._components(c)
        old_held |= tags
        if constraints.kind_name(tx, c) == "fix":
            old_fixed |= tags
    free = [k for k in live if k not in held and k not in old_fixed
            and (k not in before or k in named)]  # fmt: skip
    # Earlier constraints hold a component where it is: NX alone moves it.
    grounded = [k for k in live if k not in free or k in old_held]
    start = _poses(live)
    links = [job.link for job in jobs if job.link is not None]
    poses, order = placing.place(start, grounded, links)
    if not grounded and order:  # nothing stands still: the first one does
        free.remove(order[0])
    if _misses(jobs, poses):  # linkages: the parts of a loop only close it together
        poses = closing.close_loops(poses, [k for k in order if k in free], links)
    for key in order:
        if not kpose.close(poses[key], start[key], 1e-9):
            tx.checkpoint()
            structure.move(tx, live[key], poses[key])
    order += [k for k in free if k not in order]
    return [live[k] for k in order if k in free], order, _misses(jobs, poses)


def _proved(tx, jobs, made, movers, live, before, fixed) -> AssemblyData:
    """The result, after checking that every constraint's geometry meets."""
    poses = _poses(live)
    missed = _misses(jobs, poses)
    if missed:
        job, length, angle = missed[0]
        readback.expect(False, f"constraints[{job.index}]",
                        f"NX reports the {job.type} constraint solved, but its geometry is "
                        f"{length:.4g} and {math.degrees(angle):.3g} degrees off")  # fmt: skip
    may = {int(c.Tag) for c in movers}
    moved = [c for key, (c, was) in before.items() if not kpose.close(poses[key], was, 1e-6)]
    for c in moved:
        readback.expect(int(c.Tag) in may, "moved", f"The solver moved {c.Name}")
        tx.modified(tx.ref(c, "component"))
    gaps = [placing.gap(j.link, poses[j.link.a], poses[j.link.b])[0]
            for j in jobs if j.link is not None]  # fmt: skip
    held = {int(c.Tag) for job in jobs for c in (job.moving, job.target) if c is not None}
    data: AssemblyData = {
        "components": [
            {"id": tx.ref(c, "component")["id"], "name": str(c.Name),
             "translation": common.tidy(poses[int(c.Tag)][0])}
            for c in made
        ],
        "constraints": [
            tx.ref(job.made, "assembly_constraint")["id"] for job in jobs if job.index >= 0
        ],
        "max_gap": round(max(gaps, default=0.0), 9),
    }  # fmt: skip
    if fixed is not None:
        data["fixed"] = str(fixed.Name)
    if moved:
        data["moved"] = [str(c.Name) for c in moved]
    loose = [str(c.Name) for c in made if int(c.Tag) not in held]
    if loose:
        data["unconstrained"] = loose
    return data
