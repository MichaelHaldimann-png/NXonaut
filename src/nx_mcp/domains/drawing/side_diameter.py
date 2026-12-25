"""The diameter of a cylinder drawn from the side: a step of a shaft, a bore in a section.

The step is named by one of its circular end edges, which the view draws edge-on as a line.
NX has no edge at the two outlines, so two ways are tried in turn, and one counts only when
NX measures the model's diameter. A section view draws a bore's two walls the same way
(live on NX 2512, 2026-12-25: way 1 gives them, way 2 gave 0 for one of two bores):

1. a linear dimension with the ``Cylindrical`` method between the cylinder's two silhouette
   curves: drafting curves of the view whose parent (UF ``Draw.AskDraftingCurveParents``) is
   the cylinder's face;
2. UF ``Drf.CreateCylindricalDim`` on the end edge itself, tangent at its two outermost
   points (the association's modifier is the tangent point's place along the edge in %).
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass
from typing import Any

from nx_mcp.core.errors import NXError, fail
from nx_mcp.domains.drawing.common import uf_types, update
from nx_mcp.kit import builders, drawing, facts, geom, select

MAX_CURVES = 6  # silhouette pieces of one cylinder (keyways and cross holes cut them)
STOPS = ("NX_CANCELLED", "NX_CALL_EXPIRED", "NX_OUTCOME_UNKNOWN")  # never "try the next way"


@dataclass(frozen=True)
class Cylinder:
    """An outside cylinder and the full circular edge at one of its ends."""

    face: Any
    edge: Any
    center: list[float]
    radius: float
    normal: list[float]
    x_axis: list[float]

    def rim(self, toward) -> list[list[float]]:
        """The end circle's two outermost points for a viewer along ``toward``."""
        across = geom.unit(geom.cross(self.normal, toward))
        return [
            [c + s * self.radius * a for c, a in zip(self.center, across, strict=True)]
            for s in (1.0, -1.0)
        ]


def cut_away(view) -> bool:
    """True for a view that shows the model cut (section views)."""
    return type(view).__name__ == "SectionView"


def cylinder(tx, edge, found=None, inside=False) -> Cylinder | None:
    """The outside cylinder (``inside``: also a bore) the full circular ``edge`` ends, else
    None (a chamfer's outer edge, an edge NX cannot evaluate). ``found``: its
    ``facts.edge``, when known."""
    try:
        found = found or facts.edge(tx, edge)
        if found["kind"] != "arc" or not found.get("closed") or found.get("normal") is None:
            return None
        for face in edge.GetFaces():
            data = tx.uf.Modeling.AskFaceData(face.Tag)
            if (
                int(data[0]) == select.FACE_CYLINDER
                and (inside or float(data[6]) > 0)  # the normal points away from the axis
                and math.isclose(float(data[4]), found["radius"], rel_tol=1e-6)
            ):
                return Cylinder(face, edge, found["center"], float(found["radius"]),
                                found["normal"], found["x_axis"])  # fmt: skip
    except Exception:  # geometry NX cannot evaluate: not a step this module knows
        return None
    return None


def seen_from_side(tx, view, edge, found) -> Cylinder | None:
    """:func:`cylinder` when ``view`` draws the edge edge-on, else None."""
    normal = found.get("normal")
    toward = drawing.axes(view, tx)[2]
    if normal is None or abs(geom.dot(normal, toward)) > drawing.EDGE_ON_TOL:
        return None
    return cylinder(tx, edge, found, inside=cut_away(view))


def silhouettes(tx, view, face) -> list:
    """The view's drafting curves drawn for ``face`` itself (not for one of its edges)."""
    out = []
    for body in getattr(view, "DraftingBodies", None) or []:
        for drawn in body.DraftingCurves:
            _count, parents = tx.uf.Draw.AskDraftingCurveParents(drawn.Tag)
            if int(face.Tag) in {int(t) for t in parents or []}:
                out.append(drawn)
    return out


def _between_silhouettes(tx, view, curves, points, at):
    empty = tx.nx.Point3d(0.0, 0.0, 0.0)
    snap = tx.nx.InferSnapType.SnapType.NotSet
    with builders.build(tx, tx.part.Dimensions.CreateLinearDimensionBuilder, None) as b:
        for side, curve, point in zip(
            (b.FirstAssociativity, b.SecondAssociativity), curves, points, strict=True
        ):
            side.SetValue(snap, curve, view, tx.nx.Point3d(*point), None, None, empty)
        b.Measurement.Method = b.Measurement.MeasurementMethod.Cylindrical
        b.Origin.OriginPoint = at
        return b.commit()


def _on_end_edge(tx, view, turned, points, at):
    U = uf_types(tx)
    y_axis = geom.cross(turned.normal, turned.x_axis)
    ends = []
    for point in points:
        arm = geom.sub(point, turned.center)
        angle = math.atan2(geom.dot(arm, y_axis), geom.dot(arm, turned.x_axis))
        end = U.Drf.Object()
        end.ObjectTag, end.ObjectViewTag = turned.edge.Tag, view.Tag
        end.ObjectAssocType = U.Drf.AssocType.TANGENCY
        end.ObjectAssocModifier = round(100 * (angle / math.tau % 1.0))
        ends.append(end)
    tag = tx.uf.Drf.CreateCylindricalDim(*ends, U.Drf.Text(), [at.X, at.Y, 0.0])
    return tx.nx.TaggedObjectManager.GetTaggedObject(tag)


def first_right(tx, ways, wanted: float) -> tuple[Any, list[str]]:
    """The first of ``ways`` (name, make) whose dimension measures ``wanted``, and what the
    others gave: one with another value is deleted again."""
    tried: list[str] = []
    for name, make in ways:
        tx.checkpoint()
        try:
            made = make()
            size = float(made.ComputedSize)
        except NXError as error:
            if error.code in STOPS:
                raise
            tried.append(f"{name}: {error.message}")
            continue
        except Exception as error:  # an NX refusal of the UF call
            tried.append(f"{name}: {error}")
            continue
        if math.isclose(size, wanted, rel_tol=1e-6):
            return made, tried
        tried.append(f"{name}: NX measured {size:g}")
        tx.session.UpdateManager.AddToDeleteList([made])
        update(tx)
    return None, tried


def create(tx, view, sh, turned: Cylinder, origin):
    """The dimension at sheet point ``origin``, its value checked against the model."""
    points = turned.rim(drawing.axes(view, tx)[2])
    at = sh.point(origin)
    curves = silhouettes(tx, view, turned.face)[:MAX_CURVES]
    ways: list[tuple[str, Any]] = [
        ("silhouettes", lambda pair=pair: _between_silhouettes(tx, view, pair, points, at))
        for pair in itertools.combinations(curves, 2)
    ]
    ways.append(("end edge", lambda: _on_end_edge(tx, view, turned, points, at)))
    wanted = 2 * turned.radius
    made, tried = first_right(tx, ways, wanted)
    if made is not None:
        return made
    fail(
        "NX_UNSUPPORTED_GEOMETRY",
        f"NX made no diameter {wanted:g} for this cylinder seen from the side",
        field="/first",
        hint="Dimension it in a view that shows the circle, or in a section view",
        details={"tried": tried[:8]},
    )
