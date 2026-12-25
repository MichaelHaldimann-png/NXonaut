"""A linear dimension from an edge to the far side of a round: a keyway's floor to the
opposite side of its shaft (d - t1), or of its bore (d + t2).

The far side is no edge, so NX has to take a tangent point. Two ways are tried and one counts
only when NX measures the model's distance (live on NX 2512, 2026-12-25, in a section view):

1. the round's own curve of the view (its parent is the cylinder's face) with the snap type
   ``Quadrant`` at the far point; the model edge itself is measured at its centre instead;
2. UF ``Drf.CreateVerticalDim``/``CreateHorizontalDim`` with ``TANGENCY`` on the round's edge:
   the modifier picks the side, and which one gives the far side was only seen once.

The round end of a keyway is an arc: its outermost point is the arc's own middle, taken with
the snap type ``Mid`` or as the tangent point halfway along it (not seen on live NX yet).
"""

from __future__ import annotations

from typing import Any

from nx_mcp.core.errors import fail
from nx_mcp.domains.drawing import side_diameter
from nx_mcp.domains.drawing.common import true_shape, uf_types
from nx_mcp.kit import builders, drawing, facts, geom

METHODS = {"horizontal": "Horizontal", "vertical": "Vertical"}
MODIFIERS = (0, 50, 25, 75)  # % around the circle


def reach(tx, view, start, edge, orientation: str, field: str) -> tuple[Any, list[float], float]:
    """``(cylinder, far point, distance)`` from the model point ``start`` to the far side of
    the full circle ``edge``, along the sheet's ``orientation``."""
    found = facts.edge(tx, edge)
    turned = side_diameter.cylinder(tx, edge, found, inside=True)
    if turned is None:
        fail("NX_WRONG_GEOMETRY", "far_side needs a full circular edge of a cylinder",
             field=field)  # fmt: skip
    true_shape(view, found, field)
    if orientation not in METHODS:
        fail("NX_INVALID_ARGUMENT", "far_side needs orientation horizontal or vertical",
             field="/orientation")  # fmt: skip
    axis = drawing.axes(view, tx)[0 if orientation == "horizontal" else 1]
    gap = geom.dot(geom.sub(turned.center, start), axis)
    if abs(gap) <= 1e-9:
        fail("NX_INVALID_ARGUMENT", "The first edge lies at the circle's centre: neither side "
             "is the far one", field="/first")  # fmt: skip
    sign = 1.0 if gap > 0 else -1.0
    far = [c + sign * turned.radius * a for c, a in zip(turned.center, axis, strict=True)]
    return turned, far, abs(gap) + turned.radius


def middle(tx, view, edge, found, orientation: str, field: str) -> list[float]:
    """The outermost point along the sheet's ``orientation`` of a round end: the middle of
    the arc ``edge``."""
    true_shape(view, found, field)
    if orientation not in METHODS:
        fail("NX_INVALID_ARGUMENT", "far_side needs orientation horizontal or vertical",
             field="/orientation")  # fmt: skip
    a, b = found["samples"]
    way = geom.unit(geom.sub(geom.scale(geom.add(a, b), 0.5), found["center"]))
    axis = drawing.axes(view, tx)[0 if orientation == "horizontal" else 1]
    if abs(geom.dot(way, axis)) < 1 - 1e-6:
        fail("NX_WRONG_GEOMETRY", f"The middle of this arc is not its outermost point in the "
             f"{orientation} direction", field=field)  # fmt: skip
    return geom.add(found["center"], geom.scale(way, found["radius"]))


def between(tx, view, sh, first, second, wanted: float, orientation: str, origin):
    """The dimension between two ``(edge, model point, snap name)``, one a round end."""
    at = sh.point(origin)
    ways: list[tuple[str, Any]] = [
        ("middle", lambda: _snapped(tx, view, first, second, orientation, at)),
        ("tangent", lambda: _with_ends(tx, view, _end(first), _end(second), orientation, at)),
    ]
    made, tried = side_diameter.first_right(tx, ways, wanted)
    if made is None:
        fail("NX_UNSUPPORTED_GEOMETRY", f"NX made no dimension of {wanted:g} to this round end",
             field="/second", details={"tried": tried},
             hint="Dimension to the arc's centre: nx_create_centerline, or two straight edges")  # fmt: skip
    return made


def _with_curve(tx, view, first, curve, orientation, at):
    return _snapped(tx, view, first, (*curve, "Quadrant"), orientation, at)


def _snapped(tx, view, first, second, orientation, at):
    snap = tx.nx.InferSnapType.SnapType
    empty = tx.nx.Point3d(0.0, 0.0, 0.0)
    edge, start, start_snap = first
    target, far, far_snap = second
    with builders.build(tx, tx.part.Dimensions.CreateLinearDimensionBuilder, None) as b:
        b.FirstAssociativity.SetValue(
            getattr(snap, start_snap), edge, view, tx.nx.Point3d(*start), None, None, empty
        )
        b.SecondAssociativity.SetValue(
            getattr(snap, far_snap), target, view, tx.nx.Point3d(*far), None, None, empty
        )
        b.Measurement.Method = getattr(b.Measurement.MeasurementMethod, METHODS[orientation])
        b.Origin.OriginPoint = at
        return b.commit()


def _end(point) -> tuple[Any, str, int]:
    """``(edge, UF association, modifier)`` of an ``(edge, model point, snap name)``."""
    kinds = {"Center": ("ARC_CENTER", 0), "Start": ("END_POINT", 1), "Mid": ("TANGENCY", 50)}
    return (point[0], *kinds[point[2]])


def _with_edge(tx, view, first, edge, modifier, orientation, at):
    return _with_ends(tx, view, _end(first), (edge, "TANGENCY", modifier), orientation, at)


def _with_ends(tx, view, first, second, orientation, at):
    U = uf_types(tx)
    ends = []
    for obj, assoc, value in (first, second):
        end = U.Drf.Object()
        end.ObjectTag, end.ObjectViewTag = obj.Tag, view.Tag
        end.ObjectAssocType = getattr(U.Drf.AssocType, assoc)
        end.ObjectAssocModifier = value
        ends.append(end)
    make = getattr(tx.uf.Drf, f"Create{METHODS[orientation]}Dim")
    return tx.nx.TaggedObjectManager.GetTaggedObject(make(*ends, U.Drf.Text(), [at.X, at.Y, 0.0]))


def create(tx, view, sh, first, edge, reached, orientation: str, origin):
    """The dimension at sheet point ``origin``. ``first``: (edge, model point, snap name);
    ``reached``: what :func:`reach` gave."""
    turned, far, wanted = reached
    at = sh.point(origin)
    curves = side_diameter.silhouettes(tx, view, turned.face)[: side_diameter.MAX_CURVES]
    ways: list[tuple[str, Any]] = [
        ("curve", lambda c=c: _with_curve(tx, view, first, (c, far), orientation, at))
        for c in curves
    ]
    ways += [
        (f"tangent {m}", lambda m=m: _with_edge(tx, view, first, edge, m, orientation, at))
        for m in MODIFIERS
    ]
    made, tried = side_diameter.first_right(tx, ways, wanted)
    if made is None:
        fail(
            "NX_UNSUPPORTED_GEOMETRY",
            f"NX made no dimension of {wanted:g} to the far side of this circle",
            field="/second",
            hint="Dimension to the circle's centre (without far_side) or in a section view",
            details={"tried": tried[:8]},
        )
    return made
