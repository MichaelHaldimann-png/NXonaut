"""Helpers shared by the drawing tools (private to the drawing domain).

Attribute names never change: drawings saved by earlier NX MCP versions keep their
managed detail boundaries, table kinds and construction state.
"""

from __future__ import annotations

import contextlib
import math
import re
from typing import Annotated

from nx_mcp.core.errors import fail
from nx_mcp.core.types import REF_PATTERN, Doc, Range, RefKind, Text
from nx_mcp.kit import builders, drawing, facts, geom, parts, records, select, sketch
from nx_mcp.kit.args import choice as choice  # natural option spellings

DETAIL = "NX_MCP_DETAIL_V1"  # managed detail-view boundary (parent handle, center, radius)
TABLE_KIND = "NX_MCP_DRAWING_TABLE_V1"  # "title_block" / "revision"
NATIVE_TABLE = "NX_MCP_NATIVE_TABLE_V1"  # title block -> handle of its tabular note
CONSTRUCTION = "NX_MCP_DRAWING_CONSTRUCTION_V1"  # "show" / "hide" / "partial"
CONSTRUCTION_LAYERS = "NX_MCP_DRAWING_CONSTRUCTION_LAYERS_V1"
VIEW_PARENT = "NX_MCP_VIEW_PARENT_V1"  # derived view -> handle of the view it came from
LEADER_STUB_MM = 5.0
DEFAULT_ORIGIN_OFFSET_MM = 20.0  # an omitted symbol/GD&T origin, from the leader point
ORIGIN_TOL_MM = 1e-3

# ---- natural argument values ----------------------------------------------------------

# A free spelling next to a Literal (``Literal[...] | Loose``): the schema still lists the
# canonical values, and ``choice`` maps 'A3', 'Front' or 'first angle' onto them.
Loose = Annotated[str, Text(32)]
ScaleArg = Annotated[
    Annotated[float, Range(gt=0)] | Annotated[str, Text(16)], Doc("2 or '2:1'; 0.5 or '1:2'")
]
MAX_SCALE = 1000.0
SheetRef = Annotated[str, Text(128, REF_PATTERN), RefKind("drawing_sheet")]
SheetArg = Annotated[SheetRef | Annotated[str, Text(64)], Doc("Sheet ref or name")]
ViewRef = Annotated[str, Text(128, REF_PATTERN), RefKind("drawing_view")]
ViewArg = Annotated[ViewRef | Annotated[str, Text(64)], Doc("View ref v:N, or name 'TOP@1'")]


def scale_value(value, field="/scale"):
    """A scale given as a number or a ratio string ('1:2', '2/1', '0.5') as a float (None
    kept)."""
    if value is None:
        return None
    try:
        terms = [float(v) for v in re.split(r"[:/]", str(value))]
        ratio = terms[0] / terms[1] if len(terms) == 2 else terms[0] if len(terms) == 1 else 0.0
    except (ValueError, ZeroDivisionError):
        ratio = 0.0
    if not 0 < ratio <= MAX_SCALE:
        fail(
            "NX_INVALID_ARGUMENT",
            f"scale {value!r} must be a positive number or ratio up to {MAX_SCALE:g}, such "
            "as 0.5 or '1:2' (half size) and 2 or '2:1' (twice size)",
            field=field,
        )
    return ratio


def scale_terms(ratio):
    """``(numerator, denominator)`` NX shows for a scale: 0.5 as 1:2, 2 as 2:1, 0.3 as 0.3:1."""
    inverse = 1.0 / ratio
    if ratio < 1 and abs(inverse - round(inverse)) <= 1e-9 * inverse:
        return 1.0, float(round(inverse))
    return float(ratio), 1.0


def sheet_of(tx, value, field="/sheet"):
    """A drawing sheet of the work part from its ref or its name (any case)."""
    return drawing.sheet(tx, value, field)


def view_of(tx, value, field="/view"):
    """``(view, sheet)`` for a drawing view of the work part from its ref or its name (any
    case; 'top' finds 'TOP@1' when one view has that name before the '@')."""
    return drawing.view(tx, value, field)


def on_sheet_point(sheet, position, field="/position", what=None):
    """Refuse a sheet point off the sheet before NX (the sheet-bounds gate,
    ``kit.drawing.check_on_sheet``); None passes."""
    drawing.check_on_sheet(sheet, position, field, what)


def open_or_only_sheet(tx, field="/sheet"):
    """The work part's open drawing sheet, else its only sheet (an omitted sheet)."""
    part = tx.part
    current = drawing.current(part)
    if current is not None:
        return current
    sheets = list(part.DrawingSheets)
    if len(sheets) == 1:
        return sheets[0]
    fail(
        "NX_INVALID_ARGUMENT",
        "sheet is required: no drawing sheet is open"
        + (f" and the part has {len(sheets)}" if sheets else " and the part has none"),
        field=field,
        hint="Pass sheet, open one with nx_activate_drawing_sheet"
        if sheets
        else "Create one with nx_create_drawing_sheet",
        details={"sheets": [tx.ref(s, "drawing_sheet") for s in sheets]},
    )


def uf_types(tx):
    """The ``NXOpen.UF`` module (structs such as ``Drf.Object``)."""
    tx.uf  # noqa: B018 - imports NXOpen.UF on first use
    return tx.nx.UF


def quiet_sheet_sketch(tx):
    """Deactivate a drafting sketch NX re-activated on opening a sheet (NX 2406 activates a
    sheet's last sheet sketch whenever the sheet is opened from the modeling display); a
    model sketch is left alone. Returns whether one was deactivated."""
    return sketch.release_drafting_sketch(tx.session, tx.nx)


def update(tx):
    """Model update inside the call's undo mark (annotations, tables, PMI)."""
    errors = tx.session.UpdateManager.DoUpdate(tx.mark)
    if errors:
        fail("NX_UPDATE_FAILED", f"{errors} native update errors after the change")


def attribute(tx, obj, name):
    """A string user attribute of ``obj`` or None."""
    try:
        return records.get_text(tx, obj, name)
    except AttributeError:  # objects without attributes
        return None


def geometry(tx, ref, kinds, field):
    """An edge or face of the work part, or an occurrence in the work assembly."""
    obj = select.resolve(tx, ref, *kinds, field=field)
    if getattr(obj, "IsOccurrence", False):
        tags = {int(c.Tag) for c, _ in parts.components(tx.part)}
        owner = getattr(obj, "OwningComponent", None)
        if owner is None or int(owner.Tag) not in tags:
            fail("NX_WRONG_OWNER", "Select geometry in the work assembly", field=field)
    elif getattr(obj, "OwningPart", None) != tx.part:
        fail("NX_WRONG_OWNER", "Select geometry owned by the work part", field=field)
    return obj


def kind_of_geometry(obj):
    return "edge" if hasattr(obj, "SolidEdgeType") or type(obj).__name__ == "Edge" else "face"


def edge_facts(tx, edge, field, want=None):
    """Curve facts of a dimensioned edge; ``want`` = "line"/"arc" refuses others."""
    found = facts.edge(tx, edge)
    if want == "arc" and found["kind"] != "arc":
        fail("NX_WRONG_GEOMETRY", f"Select a circular edge or arc; this edge is a "
             f"{found['kind']}", field=field, details={"edge_type": found["kind"]},
             hint="nx_list_view_edges with geometry_type circle lists the view's circles")  # fmt: skip
    if want == "line" and found["kind"] != "line":
        fail("NX_WRONG_GEOMETRY", f"Select a straight edge; this edge is a {found['kind']}",
             field=field, details={"edge_type": found["kind"]},
             hint="nx_list_view_edges with geometry_type line lists the view's lines")  # fmt: skip
    return found


def true_shape(view, info, field):
    """Refuse an arc whose plane is not parallel to the drawing plane of ``view``."""
    normal = info.get("normal")
    if normal is None or not drawing.seen_true_shape(normal, drawing.axes(view)[2]):
        fail(
            "NX_UNSUPPORTED_GEOMETRY",
            "The circle is seen edge-on or as an ellipse in this view: use a view that looks "
            "along its axis",
            field=field,
        )


def sheet_xy(sh, obj):
    """An annotation's origin on its sheet, ``[x, y]`` in sheet units."""
    return sh.to_sheet(obj.AnnotationOrigin)


def verify_origin(sh, obj, point, check="origin"):
    actual = sheet_xy(sh, obj)
    tol = ORIGIN_TOL_MM / (25.4 if sh.units == "in" else 1.0)
    if any(
        abs(a - float(b)) > tol * max(1.0, abs(float(b)))
        for a, b in zip(actual, point, strict=True)
    ):
        fail(
            "NX_VERIFICATION_FAILED",
            f"NX put the annotation at {actual}, not at {list(point)}",
            details={"check": check, "actual": actual, "requested": list(point)},
        )
    return actual


def set_origin(tx, origin_builder, sh, point):
    """Place an annotation origin on the sheet (no inference from geometry)."""
    origin_builder.SetInferRelativeToGeometry(False)
    origin_builder.Plane.PlaneMethod = tx.nx.Annotations.PlaneBuilder.PlaneMethodType.XyPlane
    origin_builder.Origin.SetValue(None, None, sh.point(point))


def default_origin(sh, anchor, view=None):
    """An omitted annotation origin: DEFAULT_ORIGIN_OFFSET_MM outside ``view``'s border,
    away from the view's centre through the leader's attachment point, or across or
    opposite when that spot is off the sheet or in another view (without a view: up and
    right of that point)."""
    step = DEFAULT_ORIGIN_OFFSET_MM / (25.4 if sh.units == "in" else 1.0)
    if view is None:
        return drawing.snap([float(anchor[0]) + step, float(anchor[1]) + step], sh.grid(), (1, 1))
    box = drawing.borders(sh.tx, view)
    out = drawing.outward(box, anchor)
    # That side first, then the sides across it, then the far side: the first spot on the
    # sheet and clear of the other views (a projected view often sits right beyond).
    sides = [out, [out[1], -out[0]], [-out[1], out[0]], [-out[0], -out[1]]]
    sheet = [0.0, 0.0, *drawing.size(sh.sheet)]
    others = [
        drawing.borders(sh.tx, v)
        for v in sh.sheet.GetDraftingViews()
        if int(v.Tag) != int(view.Tag)
    ]
    spots = [drawing.snap(drawing.clear_of(box, anchor, d, step), sh.grid(), d) for d in sides]
    for spot in spots:
        if drawing.contains(sheet, spot) and not any(
            drawing.contains(b, spot, step / 4) for b in others
        ):
            return spot
    return spots[0]


def outline_of(tx, view, face) -> list[tuple[list[float], list[float]]]:
    """The two outlines ``view`` draws of a cylinder seen from the side, as model segments a
    little short of its ends; [] for other faces and for a bore (only a section shows it)."""
    data = tx.uf.Modeling.AskFaceData(face.Tag)
    if int(data[0]) != select.FACE_CYLINDER:
        return []
    if float(data[6]) <= 0 and type(view).__name__ != "SectionView":
        return []
    toward = drawing.axes(view, tx)[2]
    axis = geom.unit([float(v) for v in data[2]])
    if abs(geom.dot(axis, toward)) > EDGE_ON_TOL:
        return []
    centre, radius = [float(v) for v in data[1]], float(data[4])
    across = geom.unit(geom.cross(axis, toward))
    arcs = [e for e in (facts.edge(tx, edge) for edge in face.GetEdges()) if e["kind"] == "arc"]
    ends = [geom.dot(geom.sub(e["center"], centre), axis) for e in arcs]
    if len(ends) < 2:
        ends = [geom.dot(geom.sub(facts.face_point(tx, face), centre), axis)]
    margin = (max(ends) - min(ends)) / 10
    out = []
    for side in (1.0, -1.0):
        a, b = (
            [c + t * u + side * radius * w for c, u, w in zip(centre, axis, across, strict=True)]
            for t in (min(ends) + margin, max(ends) - margin)
        )
        out.append((a, b))
    return out


def _nearest_rim(tx, view, obj, origin, at=None):
    """Where a leader from ``origin`` belongs on a cylinder seen from the side or a full
    circle seen face on (a model point): on the outline nearest to it, so the arrow stands
    on the drawn line; None for anything else. A point inside a cylinder's face would land
    in the middle of the shaft, on nothing the view draws. ``at``: the wanted end (sheet);
    the point of the outline nearest to it."""
    origin = at if at is not None else origin
    toward = drawing.axes(view, tx)[2]
    if facts.is_edge(obj):
        found = facts.edge(tx, obj)
        normal = found.get("normal")
        if found["kind"] != "arc" or not found.get("closed") or normal is None:
            return None
        if abs(geom.dot(normal, toward)) < 1 - EDGE_ON_TOL:
            return None
        centre, radius = found["center"], float(found["radius"])
        middle = drawing.to_sheet(tx, view, centre)
        way = [float(origin[i]) - middle[i] for i in (0, 1)]
        if math.hypot(*way) <= 1e-9:
            return None
        x_axis, y_axis = drawing.axes(view, tx)[:2]
        size = math.hypot(*way)
        return [
            c + radius * (way[0] * x + way[1] * y) / size
            for c, x, y in zip(centre, x_axis, y_axis, strict=True)
        ]
    spots = []
    for a, b in outline_of(tx, view, obj):
        steps = [part / OUTLINE_STEPS for part in range(OUTLINE_STEPS + 1)]
        if at is not None:  # its foot on the outline
            p2, q2 = (drawing.to_sheet(tx, view, p)[:2] for p in (a, b))
            way = [q2[i] - p2[i] for i in (0, 1)]
            size = way[0] ** 2 + way[1] ** 2 or 1.0
            foot = sum((float(at[i]) - p2[i]) * way[i] for i in (0, 1)) / size
            steps.append(min(1.0, max(0.0, foot)))
        for f in steps:
            spot = [p + f * (q - p) for p, q in zip(a, b, strict=True)]
            spots.append((math.dist(drawing.to_sheet(tx, view, spot)[:2], origin[:2]), spot))
    for _far, spot in sorted(spots, key=lambda s: s[0]):
        if int(tx.uf.Modeling.AskPointContainment(spot, obj.Tag)) != OUTSIDE_FACE:
            return spot
    return None


def add_leader(
    tx, leader_builder, obj, view, origin=None, head="FilledArrow", *, at=None, foot=False
):
    """Append one leader attached to ``obj`` as shown in ``view``, ending in ``head`` (an
    ``ArrowheadType`` member). ``at``: where on ``obj`` it shall end (sheet). ``foot``: the
    annotation stands on the stub (a surface symbol), so a leader from the right end would
    run up through its texts: only for a target beyond that end.

    Returns the attachment point on the sheet (sheet units). The selection point is
    a model point (part units) on the edge or inside the face, clear of holes; with an
    ``origin``, a cylinder seen from the side and a circle seen face on take it on their
    outline, nearest to the annotation. With the
    annotation's sheet ``origin`` the stub sits on the side that faces the attachment
    point (NX's inferred side is always the left one, so a leader to geometry on the
    right ran under the frame or symbol).
    """
    A = tx.nx.Annotations
    rim = None
    if origin is not None:
        with contextlib.suppress(Exception):  # geometry NX cannot evaluate: any point of it
            rim = _nearest_rim(tx, view, obj, origin, at)
    model = rim if rim is not None else facts.on_object(tx, obj)
    data = tx.part.Annotations.CreateLeaderData()
    data.StubSize = LEADER_STUB_MM * (1.0 if _part_mm(tx) else 1 / 25.4)
    heads = A.LeaderData.ArrowheadType
    data.Arrowhead = getattr(heads, head, heads.FilledArrow)
    data.VerticalAttachment = A.LeaderVerticalAttachment.Center
    leader_builder.Leaders.Append(data)
    if head == "FilledDatum":  # a plain leader draws an ordinary arrow, whatever its head
        kinds = getattr(A.LeaderData, "LeaderType", None)
        # Without it the triangle leans towards the box, wherever that stands (NX 2512).
        if hasattr(data, "Perpendicular"):
            data.Perpendicular = True
        if hasattr(kinds, "Datum"):
            data.TerminatorType = kinds.Datum
            data.Arrowhead = getattr(heads, head, heads.FilledArrow)
    anchor = drawing.to_sheet(tx, view, model)
    past = FOOT_MM * (1.0 if _part_mm(tx) else 1 / 25.4) if foot else 0.0
    data.StubSide = stub_side(A.LeaderSide, anchor, origin and [float(origin[0]) + past])
    data.Leader.SetValue(obj, view, tx.nx.Point3d(*model))
    if rim is None or facts.is_edge(obj):
        warn_unseen(tx, obj, view)
    return anchor


def stub_side(sides, anchor, origin):
    """The leader stub side: Inferred without an ``origin``, else Right when the
    attachment point lies right of the annotation's origin and Left otherwise."""
    if origin is None or anchor is None:
        return sides.Inferred
    return sides.Right if float(anchor[0]) > float(origin[0]) + 1e-2 else sides.Left


FOOT_MM = 8.0  # from the tip of a surface symbol to the right end of its stub
OUTLINE_STEPS = 16  # places tried along a cylinder's outline
OUTSIDE_FACE = 2  # UF Modeling.AskPointContainment
EDGE_ON_TOL = 1e-6  # |normal . view direction| of a plane seen edge-on
UNSEEN = {
    "hidden": "behind material",
    "end-on": "seen end-on, as a point",
    "edge-on": "seen edge-on, as a line: the leader lands on that line",
}


def warn_unseen(tx, obj, view):
    """Warn when a leader's edge or face is hidden in ``view`` (behind material), a planar
    face is seen edge-on (as a line: a ray along it would graze the body and read as
    hidden) or a straight edge is seen end-on (as a point): the leader then points at
    nothing the reader sees as that object."""
    what = kind_of_geometry(obj)
    if type(view).__name__ == "SectionView":  # its cut removed what a ray would meet
        return
    try:
        state = _edge_on_face(tx, obj, view) if what == "face" else None
        state = state or drawing.seen(tx, view, obj)
        if what == "edge" and state != "hidden":
            found = facts.edge(tx, obj)
            if found["kind"] == "line":
                a, b = (drawing.to_sheet(tx, view, found[k]) for k in ("start", "end"))
                if geom.dist([*a, 0.0], [*b, 0.0]) <= 1e-9 * max(1.0, *map(abs, a)):
                    state = "end-on"
    except Exception:  # an object NX cannot evaluate: no warning
        return
    if state in UNSEEN:
        tx.warn("NX_UPDATE_WARNING", f"The leader's {what} is {UNSEEN[state]} in view "
                f"{view.Name}: pick an edge or face nx_list_view_edges lists for that view, or "
                "a view that shows the face")  # fmt: skip


def _edge_on_face(tx, face, view):
    """``"edge-on"`` for a planar face whose plane contains the view direction, else None."""
    code, _point, normal = select.face_data(tx, face)
    if code != select.FACE_PLANE:
        return None
    toward = drawing.axes(view, tx)[2]
    return "edge-on" if abs(geom.dot(geom.unit(normal), toward)) <= EDGE_ON_TOL else None


def _part_mm(tx):
    return tx.part.PartUnits == tx.nx.BasePart.Units.Millimeters


def check_leader(reader, obj, view):
    """Read the first leader of a reopened builder and verify its attachment."""
    leaders = reader.Leader.Leaders
    attached = leaders.FindItem(0).Leader.GetValue() if leaders.Length else (None, None, None)
    first, seen = attached[0], attached[1]
    if (
        first is None
        or int(first.Tag) != int(obj.Tag)
        or seen is None
        or int(seen.Tag) != int(view.Tag)
    ):
        fail(
            "NX_VERIFICATION_FAILED",
            "The leader is not attached to the requested object in the view",
            details={"check": "leader"},
        )


def commit(builder, what):
    """Validate and commit an annotation builder; None from NX is a failure."""
    if hasattr(builder, "Validate") and not builder.Validate():
        fail("NX_BUILD_FAILED", f"NX rejected the {what} inputs")
    obj = builder.Commit()
    if obj is None:
        fail("NX_BUILD_FAILED", f"NX returned no {what}")
    return obj


def associated(obj):
    """Objects an annotation is natively associated with (read back)."""
    out = []
    count = int(getattr(obj, "NumberOfAssociativities", 0) or 0)
    for i in range(1, count + 1):
        try:
            first = obj.GetAssociativity(i).FirstObject
        except Exception:  # an associativity NX cannot report
            continue
        if first is not None:
            out.append(first)
    return out


def id_symbol_text(tx, symbol):
    """``[upper, lower]`` texts of an ID symbol or balloon (empty ones left out), read from a
    reopened ``IdSymbolBuilder``; None when NX cannot reopen it."""
    try:
        factory = tx.part.Annotations.IdSymbols.CreateIdSymbolBuilder
        with builders.build(tx, factory, symbol) as reader:
            texts = [str(reader.UpperText or ""), str(reader.LowerText or "")]
    except Exception:  # a symbol NX cannot reopen
        return None
    return [t for t in texts if t]


def leader_row(tx, obj, view, point):
    return {
        "object": tx.ref(obj, kind_of_geometry(obj)),
        "view": tx.ref(view, "drawing_view"),
        "point": point,
    }


def distance_to_line(point, origin, direction):
    """Distance from a 2D point to the infinite line through ``origin`` along ``direction``."""
    length = geom.norm([direction[0], direction[1], 0.0])
    if length == 0:
        return geom.dist([point[0], point[1], 0.0], [origin[0], origin[1], 0.0])
    cross = (point[0] - origin[0]) * direction[1] - (point[1] - origin[1]) * direction[0]
    return abs(cross) / length


def table_tag(tx, obj):
    """The tabular-note tag behind a table object (parts list, bend table, section, title
    block), or None for other objects."""
    name = type(obj).__name__
    lists = {int(p.Tag) for p in tx.part.Annotations.PartsLists}
    if name in ("PartsList", "BendTable", "HoleTable") or int(obj.Tag) in lists:
        return obj.Tag
    if name == "TitleBlock":
        handle = attribute(tx, obj, NATIVE_TABLE)
        return int(tx.uf.Tag.AskTagOfHandle(handle)) if handle else None
    if name == "TableSection":
        return tx.uf.Tabnot.AskTabularNoteOfSection(obj.Tag)
    return None


def table_kind(tx, obj):
    """``parts_list``, ``bend``, ``hole``, ``title_block``, ``revision``, ``table`` or
    None."""
    name = type(obj).__name__
    tags = {int(p.Tag) for p in tx.part.Annotations.PartsLists}
    if int(obj.Tag) in tags:
        return "parts_list"
    if name == "BendTable":
        return "bend"
    if name == "HoleTable":
        return "hole"
    managed = attribute(tx, obj, TABLE_KIND)
    if managed in ("title_block", "revision"):
        return managed
    if name == "TitleBlock":
        return "title_block"
    if name in ("TableSection", "Table"):
        return "table"
    return None


def shown_table(tx, obj):
    """The table NX shows for ``obj``: a bare tabular note (``Table``, the cells behind a
    table section or title block, listed by NX apart) maps to its section or title block;
    any other object is returned as is."""
    if type(obj).__name__ != "Table":
        return obj
    tag = int(obj.Tag)
    part = tx.part
    for section in getattr(part.Annotations, "TableSections", None) or []:
        try:
            if int(tx.uf.Tabnot.AskTabularNoteOfSection(section.Tag)) == tag:
                return section
        except Exception:  # a section NX cannot answer for
            continue
    for block in getattr(getattr(part, "DraftingManager", None), "TitleBlocks", None) or []:
        handle = attribute(tx, block, NATIVE_TABLE)
        try:
            if handle and int(tx.uf.Tag.AskTagOfHandle(handle)) == tag:
                return block
        except Exception:  # a stale handle
            continue
    return obj


def annotation_kind(tx, obj):
    """The reference kind of a drafting object: ``dimension``, ``drawing_table`` or
    ``annotation``."""
    if int(obj.Tag) in {int(d.Tag) for d in tx.part.Dimensions}:
        return "dimension"
    return "drawing_table" if table_kind(tx, obj) else "annotation"


def report_bounds(tx, out, obj, sh, what="annotation", on_views=False):
    """Add ``bounds`` (the whole extent on the sheet, sheet units) to ``out`` and warn
    NX_VIEW_OVERLAP when the text block (a table: the whole extent) lies over a view's
    border or off the sheet. ``on_views``: the object belongs on view geometry (a target
    point, an intersection symbol): only off-sheet is warned."""
    bounds, text = drawing.annotation_box(tx, obj, sh)
    if bounds is None:
        return out
    out["bounds"] = bounds
    if text is not None and "leader" in out:
        out["box"] = text  # without the leader
    views, _off = drawing.crowding(tx, sh.sheet, text or bounds)
    if views and not on_views:
        names = ", ".join(str(r.get("name") or r.get("id")) for r in views[:5])
        tx.warn("NX_VIEW_OVERLAP", f"The {what} lies over view {names}: move it with "
                "nx_edit_annotation position (see bounds and the views' bounds)")  # fmt: skip
    drawing.warn_off_sheet(tx, what, text or bounds, sh.sheet)
    hits = drawing.clashes(tx, sh, obj)
    if hits:
        refs = [tx.ref(h, annotation_kind(tx, h)) for h in hits[:5]]
        names = ", ".join(str(r.get("id")) for r in refs)
        tx.warn("NX_VIEW_OVERLAP", f"The {what} lies over or crosses {names}: drawings must "
                "show no overlaps; move it with nx_edit_annotation position (see bounds)")  # fmt: skip
    return out
