"""Reading round seats of an assembly and seating new standard parts on them.

Shared by the tools that insert standard parts (``nx_create_fasteners``,
``nx_create_bearings``): the cylindrical faces of the components, the pose on an axis and the
constraints, one positioner network per new part, checked afterwards.
"""

from __future__ import annotations

import contextlib
from typing import Any, NamedTuple, TypedDict

from nx_mcp.core.errors import fail, native
from nx_mcp.domains.assembly import constraints, structure
from nx_mcp.kit import bodies as kbodies
from nx_mcp.kit import expr, facts, geom, readback, select

AXIS_TOL = 0.02  # mm: holes of one axis; clearance holes hide more, but then a nut binds
ANGLE_TOL = 1e-4


class Cylinder(TypedDict):
    component: Any  # the direct component of the work part that carries it
    face: Any
    point: list[float]
    axis: list[float]
    radius: float
    hole: bool


def cylinder(tx, component, face) -> Cylinder | None:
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


def cylinders(tx) -> list[Cylinder]:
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
                    row = cylinder(tx, component, face)
                    if row is not None:
                        out.append(row)
    return out


def coaxial(a: Cylinder, b: Cylinder) -> bool:
    if not geom.parallel(a["axis"], b["axis"], ANGLE_TOL):
        return False
    off = geom.sub(b["point"], a["point"])
    return geom.norm(geom.sub(off, geom.scale(a["axis"], geom.dot(off, a["axis"])))) <= AXIS_TOL


def span(tx, face, origin, axis) -> tuple[float, float]:
    """``(lo, hi)`` of a coaxial face along ``axis`` from ``origin``."""
    ts = []
    for edge in face.GetEdges():
        row = facts.edge(tx, edge)
        ts += [geom.dot(geom.sub(row[k], origin), axis) for k in ("start", "end")]
    if not ts:
        fail("NX_WRONG_GEOMETRY", "The cylindrical face has no edges")
    return min(ts), max(ts)


def pose_at(origin, z) -> tuple[list[float], list]:
    axes = geom.frame_from_normal(z)
    return list(origin), geom.transpose(axes)


def plane(tx, component, point, normal):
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


def round_face(tx, component, axis_like: Cylinder):
    """A cylindrical face of the occurrence on the seat's axis."""
    for body in kbodies.of(tx, component):
        for face in body.GetFaces():
            row = cylinder(tx, component, face)
            if row is not None and coaxial(axis_like, row):
                return face
    return readback.expect(False, "axis_face", f"{component.Name} shows no face on the axis")


class Mate(NamedTuple):
    """A constraint between a new part's face and a face it sits on. ``align``: planes that
    look the same way; ``distance`` takes a ``value``."""

    kind: str
    component: Any
    face: Any
    target: Any
    target_face: Any
    value: float | None = None


def constrain(tx, rows: list[Mate]) -> None:
    """All constraints, one network per new part with that part alone as its moving group:
    NX moves a group as one rigid body, so several parts in one group cannot all seat, and
    without a group NX moved a component without constraints of its own (live NX 2512).
    A solve takes about 10 ms. A distance NX measured to the other side (its sign depends on
    the faces) is turned and solved again."""
    kinds = tx.nx.Positioning.Constraint
    made = []
    groups: dict[int, list[Mate]] = {}
    for row in rows:
        groups.setdefault(int(row.component.Tag), []).append(row)
    rows[:] = [row for group in groups.values() for row in group]  # as ``made``
    for group in groups.values():
        start = structure.pose(group[0].component)
        distances = []
        with constraints.network(tx) as (positioner, net):
            with native(default="NX_BUILD_FAILED"):
                net.SetMovingGroup([group[0].component])
                net.NonMovingGroupGrounded = True
                for kind, component, face, target, target_face, value in group:
                    c = positioner.CreateConstraint(True)
                    c.ConstraintType = getattr(kinds.Type, constraints.TYPES[kind])
                    c.ConstraintAlignment = (
                        kinds.Alignment.CoAlign if kind == "align" else kinds.Alignment.InferAlign
                    )
                    axis = kind == "align_lock"
                    c.CreateConstraintReference(component, face, axis, False)
                    c.CreateConstraintReference(target, target_face, axis, False)
                    if value is not None:
                        c.SetExpression(expr.rhs(value))
                        distances.append((c, value))
                    net.AddConstraint(c)
                    made.append(c)
            constraints.solve(tx, net)
            now = structure.pose(group[0].component)
            if distances and geom.norm(geom.sub(now[0], start[0])) > geom.tol(start[0]):
                with native(default="NX_BUILD_FAILED"):
                    for c, value in distances:
                        c.SetExpression(expr.rhs(-value))
                constraints.solve(tx, net)
    bad = [i for i, c in enumerate(made) if not constraints.solved(tx, c)]
    if bad:
        fail(
            "NX_CONSTRAINT_UNSATISFIED",
            f"{len(bad)} of {len(made)} constraints of the new parts did not solve; rolled back",
            hint="Check the assembly's own constraints first (nx_check_model scope assembly)",
            details={"unsolved": [f"{rows[i].kind} of {rows[i].component.Name}" for i in bad[:10]]},
        )


def expect_seated(got, wanted, name) -> None:
    """The part stays on its seat, along the hole's axis. Its angle about that axis is
    NX's choice (align/lock turned washers by 90 degrees, live NX 2512): screws, washers
    and nuts sit the same at any angle."""
    readback.expect_close(got[0], wanted[0], f"{name}.translation", tol=geom.tol(wanted[0]))
    axis, want = ([row[2] for row in pose[1]] for pose in (got, wanted))
    readback.expect_close(axis, want, f"{name}.axis", 1e-6)
