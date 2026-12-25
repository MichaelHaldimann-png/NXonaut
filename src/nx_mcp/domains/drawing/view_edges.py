"""The model edges a drawing view draws, in sheet coordinates (to pick dimension edges).

NX 2406 findings encoded here (``kit.drawing.visible_edges``): a view's curves are its
drafting bodies' drafting curves, each with its model edge as parent. Hidden edges and
switched-off smooth (tangent) edges have drafting curves too, whole and in the visible
font, so each edge is traced toward the viewer (UF ``Modeling.TraceARay``) and smooth
edges are dropped when the view hides them. A detail view's curves run past its boundary
circle: they are clipped to it. A circle seen edge-on is drawn as a line.
"""

from __future__ import annotations

import contextlib
import json
import math
from typing import Annotated, Any, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, FaceRef, Items, Offset, PageLimit
from nx_mcp.domains.drawing import side_diameter
from nx_mcp.domains.drawing import style as view_style
from nx_mcp.domains.drawing.common import DETAIL, ViewArg, attribute, outline_of, view_of
from nx_mcp.kit import drawing, facts, features, geom, result, select


class EdgeRow(result.Row, total=False):
    type: str
    start: list[float]
    end: list[float]
    center: list[float]
    length: Annotated[float, Doc("Drawn length, sheet units")]
    model_length: Annotated[float, Doc("Length seen, part units: an aligned dimension's value")]
    orientation: str | None
    radius: float
    turn: Annotated[float, Doc("How far an arc goes round, degrees")]
    partial: bool
    hidden: bool
    edge_on: bool
    diameter: Annotated[float, Doc("Edge-on end of an outside cylinder: its diameter")]
    face: Annotated[str, Doc("That cylinder's face")]
    tangent: Annotated[
        bool, Doc("A fillet or draft runs out here: no size of the part, do not dimension it")
    ]
    sloped: Annotated[bool, Doc("Ends no wall along the view: a chamfer or draft edge")]
    threaded: Annotated[bool, Doc("Rim of a threaded hole: use kind hole_callout")]


class FaceInView(TypedDict, total=False):
    id: str
    seen: Annotated[
        str, Doc("outline (cylinder from the side), edge_on, open, circle (bore face on), hidden")
    ]
    lines: Annotated[list[list[list[float]]], Doc("Sheet segments a leader may end on")]
    out: Annotated[list[list[float]], Doc("Per segment: the direction out of the material")]
    diameter: float


class _Stale(TypedDict, total=False):
    stale: Annotated[bool, Doc("The view may show an older model: nx_update_annotations")]
    faces: list[FaceInView]


class ViewEdgesData(_Stale):
    view: result.Row
    scale: float
    units: Annotated[str, Doc("Sheet units of start, end, center and length")]
    items: list[EdgeRow]
    page: dict


def _rank(row):
    """Lines first, longest first; then circles, largest first; ties left to right, then
    bottom to top (stable across sessions, unlike tags)."""
    size = -row["length"] if row["type"] == "line" else -row.get("radius", 0.0)
    return (row["type"] != "line", round(size, 6), *(round(v, 6) for v in row["center"]))


def cut_away(view):
    """True for a view that shows the model cut (section views)."""
    return type(view).__name__ == "SectionView"


def boundary(tx, view):
    """``(center, radius)`` on the sheet of a detail view's boundary circle, else None:
    the recorded boundary (center and radius in the model), or the circle inside the
    view's border for a detail view made in NX."""
    if type(view).__name__ != "DetailView":
        return None
    record = attribute(tx, view, DETAIL)
    if record:
        found = json.loads(record)
        center = drawing.to_sheet(tx, view, found["center"])
        x_axis = drawing.axes(view, tx)[0]
        rim = [c + found["radius"] * a for c, a in zip(found["center"], x_axis, strict=True)]
        return center, math.dist(center, drawing.to_sheet(tx, view, rim))
    box = drawing.borders(tx, view)
    middle = [(box[0] + box[2]) / 2, (box[1] + box[3]) / 2]
    return middle, min(box[2] - box[0], box[3] - box[1]) / 2


def _clip_other(row, center, radius, tol):
    """A circle or other curve: kept whole when it reaches inside the boundary, flagged
    ``partial`` when it also reaches outside; None when it lies outside."""
    if row["type"] == "circle" and "radius" in row:
        r = math.dist(row["center"], row["start"])
        gap = math.dist(row["center"], center)
        if gap >= radius + r - tol:
            return None
        if gap + r > radius + tol:
            row["partial"] = True
        return row
    inside = [math.dist(p, center) <= radius + tol for p in (row["start"], row["end"])]
    if not any(inside):
        return None
    if not all(inside):
        row["partial"] = True
    return row


def clip(row, circle, view_scale, part_per_sheet):
    """``row`` cut to a detail boundary ``circle`` (``partial`` when cut), or None when it
    lies outside it. Lines are cut exactly."""
    center, radius = circle
    tol = 1e-9 * max(1.0, radius)
    if row["type"] != "line" or "length" not in row:
        return _clip_other(row, center, radius, tol)
    a, b = row["start"], row["end"]
    d = [b[0] - a[0], b[1] - a[1]]
    f = [a[0] - center[0], a[1] - center[1]]
    qa = d[0] ** 2 + d[1] ** 2
    if qa <= 1e-18:
        return row if math.dist(a, center) <= radius + tol else None
    qb = 2 * (f[0] * d[0] + f[1] * d[1])
    qc = f[0] ** 2 + f[1] ** 2 - radius**2
    disc = qb * qb - 4 * qa * qc
    if disc <= 0:
        return None
    root = math.sqrt(disc)
    t0, t1 = max(0.0, (-qb - root) / (2 * qa)), min(1.0, (-qb + root) / (2 * qa))
    if t1 - t0 <= 1e-12:
        return None
    if t0 > 1e-12 or t1 < 1 - 1e-12:
        start = [a[0] + t0 * d[0], a[1] + t0 * d[1]]
        end = [a[0] + t1 * d[0], a[1] + t1 * d[1]]
        row.update(start=start, end=end, center=[(start[0] + end[0]) / 2, (start[1] + end[1]) / 2])
        row.update(drawing.line_facts(start, end, view_scale, part_per_sheet))
        row["partial"] = True
    return row


def _threaded(tx) -> set[int]:
    """Tags of the edges the part's threaded holes made."""
    tags: set[int] = set()
    for feature in getattr(tx.part, "Features", None) or []:
        if features.is_thread(feature):
            with contextlib.suppress(Exception):  # a feature without an edge listing
                tags |= {int(e.Tag) for e in feature.GetEdges()}
    return tags


def _wall(tx, face, toward) -> bool:
    """Whether a face stands along the viewing direction: a plane seen edge-on or a cylinder
    seen along its axis. Where one ends, the drawn edge is a true outline of the part."""
    code, _point, direction = select.face_data(tx, face)
    along = abs(geom.dot(geom.unit(direction), toward))
    if code == select.FACE_PLANE:
        return along <= drawing.EDGE_ON_TOL
    return code == select.FACE_CYLINDER and along >= 1 - drawing.EDGE_ON_TOL


def edge_ends(tx, edge, toward, walls: dict[int, bool]) -> str:
    """``""`` for an edge a wall of the view ends at, else ``tangent`` (a smooth edge: where
    a fillet runs out) or ``sloped``. ``walls``: the faces looked at so far."""
    try:
        faces = list(edge.GetFaces())
        for face in faces:
            tag = int(face.Tag)
            if tag not in walls:
                walls[tag] = _wall(tx, face, toward)
            if walls[tag]:
                return ""
    except Exception:  # a face NX cannot evaluate: the edge counts as a true one
        return ""
    if len(faces) != 2:
        return ""
    return "tangent" if drawing.smooth(tx, edge) else "sloped"


def shown_edges(tx, shown, sheet, *, hidden=False, smooth=False):
    """``(edge, facts)`` of the model edges ``shown`` draws (sheet units), clipped to a
    detail boundary; lines seen end-on left out. ``hidden`` also keeps edges behind
    material (flagged), ``smooth`` the smooth edges the view has switched off (``off``)."""
    sh = drawing.Sheet(tx, sheet)
    settings = view_style.read_style(tx, shown)
    draws_smooth = bool(settings.get("smooth_edges", True))
    found = drawing.visible_edges(
        tx,
        shown,
        smooth_edges=smooth or draws_smooth,
        # A section view removes the material in front of its cut: a ray toward the viewer
        # would meet it, so only NX's drafting tells there.
        hidden_removal=bool(settings.get("hidden_lines", True)) and not cut_away(shown),
        keep_hidden=hidden,
    )
    tx.scale_budget(len(found))
    circle = boundary(tx, shown)
    view_scale = drawing.scale(tx, shown)
    rows = []
    threaded = _threaded(tx)
    toward = drawing.axes(shown, tx)[2]
    walls: dict[int, bool] = {}
    for edge, drawn, state in found:
        tx.checkpoint()
        facts = drawing.edge_in_view(tx, shown, edge, drawn, sh.scale)
        if state in ("partial", "hidden"):
            facts[state] = True
        if circle is not None:
            facts = clip(facts, circle, view_scale, sh.scale)
            if facts is None:
                continue
        if facts["type"] == "line" and facts["orientation"] is None:
            continue  # seen end-on: a point in this view
        ends = edge_ends(tx, edge, toward, walls)
        if ends:
            facts[ends] = True
            if ends == "tangent" and not draws_smooth:
                facts["off"] = True
        if facts.get("edge_on"):
            turned = side_diameter.cylinder(tx, edge)
            if turned is not None:
                facts["diameter"] = 2 * turned.radius
                facts["face"] = tx.ref(turned.face, "face")["id"]
        if facts["type"] == "circle" and int(edge.Tag) in threaded:
            facts["threaded"] = True
        rows.append((edge, facts))
    return rows


def _way(tx, view, direction) -> list[float]:
    """A model direction as a unit direction on the sheet."""
    x_axis, y_axis = drawing.axes(view, tx)[:2]
    x, y = geom.dot(direction, x_axis), geom.dot(direction, y_axis)
    size = math.hypot(x, y) or 1.0
    return [x / size, y / size]


def face_in_view(tx, view, face, shown: set[int]) -> dict:
    """How ``view`` shows a model face and where a leader may end on it. ``shown``: tags of
    the edges the view draws."""
    out: dict[str, Any] = {"id": tx.ref(face, "face")["id"]}
    code, _point, direction = select.face_data(tx, face)
    toward = drawing.axes(view, tx)[2]
    if code == select.FACE_CYLINDER:
        out["diameter"] = 2 * float(tx.uf.Modeling.AskFaceData(face.Tag)[4])
        if abs(geom.dot(geom.unit(direction), toward)) >= 1 - drawing.EDGE_ON_TOL:
            return {**out, "seen": "circle"}
    if not any(int(e.Tag) in shown for e in face.GetEdges()):
        return {**out, "seen": "hidden"}
    outlines = outline_of(tx, view, face)
    if outlines:
        lines = [[drawing.to_sheet(tx, view, p) for p in pair] for pair in outlines]
        a, b = ([(p[i] + q[i]) / 2 for i in (0, 1)] for p, q in lines)
        size = math.dist(a, b) or 1.0
        way = [(a[i] - b[i]) / size for i in (0, 1)]
        return {**out, "seen": "outline", "lines": lines, "out": [way, [-way[0], -way[1]]]}
    point = facts.face_point(tx, face)
    at = drawing.to_sheet(tx, view, point)
    if code == select.FACE_PLANE and abs(geom.dot(geom.unit(direction), toward)) <= (
        drawing.EDGE_ON_TOL
    ):
        normal = _outward(tx, face, point, direction)
        return {**out, "seen": "edge_on", "lines": [[at, at]], "out": [_way(tx, view, normal)]}
    if drawing.seen(tx, view, face) == "hidden":
        return {**out, "seen": "hidden"}
    return {**out, "seen": "open", "lines": [[at, at]]}


def _outward(tx, face, point, direction) -> list[float]:
    """The normal of a planar face that points out of its body."""
    modeling = tx.uf.Modeling
    with contextlib.suppress(Exception):  # NX cannot evaluate it: AskFaceData's direction
        uv, _on = modeling.AskFaceParm(face.Tag, [float(v) for v in point])
        return [float(v) for v in modeling.AskFaceProps(face.Tag, uv)[5]]
    return direction


@tool(
    effect="read",
    label="List view edges",
    summary="Edges drawn in {view}",
    keywords=(
        "edges in drawing view",
        "visible edges",
        "pick edge for dimension",
        "overall length edge",
        "view geometry sheet coordinates",
        "hidden edges",
    ),
    requires=("work_part",),
    cost="light",
    example={"view": "v:7", "orientation": "horizontal", "limit": 5},
)
def nx_list_view_edges(
    tx: Tx,
    *,
    view: ViewArg,
    geometry_type: Literal["any", "line", "circle"] = "any",
    orientation: Literal["any", "horizontal", "vertical"] = "any",
    hidden: Annotated[
        bool, Doc("Also list edges behind material, flagged hidden: true (same order)")
    ] = False,
    faces: Annotated[list[FaceRef], Items(1, 30), Doc("Also tell how the view shows these faces")]
    | None = None,
    offset: Offset = 0,
    limit: PageLimit = 50,
) -> ViewEdgesData:
    """List model edges a drawing view draws visible, longest lines first, then circles
    (geometry_type circle: holes). Sheet start, end, center, length and orientation, cut to
    a detail view's boundary. Hidden, switched-off smooth and point-like edges are left out;
    a circle seen edge-on is a line (diameter: a shaft step). Pick dimension and centerline edges here:
    nx_find_geometry does not search drawing views."""
    shown, sheet = view_of(tx, view)
    wanted = select.faces(tx, faces) if faces else []
    lagging = drawing.stale_note(tx, [shown])
    drawn = shown_edges(tx, shown, sheet, hidden=hidden)
    rows = [
        (edge, found)
        for edge, found in drawn
        if (geometry_type == "any" or found["type"] == geometry_type)
        and (orientation == "any" or found.get("orientation") == orientation)
    ]
    rows.sort(key=lambda item: (_rank(item[1]), int(item[0].Tag)))
    selected, page = result.page(rows, offset, limit)
    items = [{**tx.ref(edge, "edge"), **facts} for edge, facts in selected]
    out: ViewEdgesData = {
        "view": tx.ref(shown, "drawing_view"),
        "scale": drawing.scale(tx, shown),
        "units": drawing.Sheet(tx, sheet).units,
        "items": items,  # type: ignore[typeddict-item]  # a row plus the edge facts
        "page": page,
    }
    if wanted:
        tags = {int(edge.Tag) for edge, _found in drawn}
        out["faces"] = [face_in_view(tx, shown, f, tags) for f in wanted]  # type: ignore[misc]
    if lagging:
        out["stale"] = True
    return out
