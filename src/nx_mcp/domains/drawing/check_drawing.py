"""``nx_check_drawing``: the last look at a finished sheet, from what NX really drew.

Read back per dimension: its text box (UF ``Drf.AskAnnotationTextBox``), its position and
the edges it measures. Its extension and dimension lines follow from those edges and the
text; NX offers no call that lists them. ``legible.py`` decides what is wrong and where a
text would stand well. The sizes come from the drawn edges: a hole, arc or shaft step whose
size no dimension of the sheet gives, and an overall length nobody gives, are missing.
"""

from __future__ import annotations

import contextlib
import math
from typing import Annotated, Any, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc
from nx_mcp.domains.drawing import legible, placing, undrawn, worth
from nx_mcp.domains.drawing.common import (
    LEADER_STUB_MM,
    SheetArg,
    annotation_kind,
    associated,
    open_or_only_sheet,
    sheet_of,
)
from nx_mcp.domains.drawing.dimensions import _rebind_view
from nx_mcp.domains.drawing.legible import Label, Page, Span
from nx_mcp.domains.drawing.view_edges import _threaded, shown_edges
from nx_mcp.domains.drawing.views import orientation_of
from nx_mcp.kit import drawing, facts, parts, result

MAX_ROWS = 40
BORDER_MM = 7.0  # a view's border stands out of what the view shows
TIGHT_MM = 0.4  # a callout this close over its leader's stub looks struck through
MARK_MM = 12.0  # a centring mark or its arrow is no longer and stands no farther in
MAX_LINES = 50
LINE_DATA = 1  # UF annotation data type
SAME = 1e-3  # part units: two sizes are one
FLAT = ("front", "back", "top", "bottom", "left", "right")


class Fault(TypedDict, total=False):
    kind: Literal["covered", "off_middle", "outside_frame", "in_table", "views_overlap"]
    id: str
    text: str
    by: Annotated[list[str], Doc("What lies over it: refs, its own line, the part, the frame")]
    distance: Annotated[float, Doc("From the middle of its dimension line")]


class Move(TypedDict):
    annotation: str
    position: list[float]


class MissingSize(TypedDict, total=False):
    kind: Literal["diameter", "radius", "overall"]
    size: float
    view: str
    edge: str


class OpenSize(TypedDict):
    kind: Annotated[
        Literal["diameter", "radius", "slot", "chamfer", "step"],
        Doc("slot: its width; chamfer: 45 degrees; step: a plane's distance to the next one"),
    ]
    size: float
    faces: int


class CheckDrawingData(TypedDict, total=False):
    sheet: result.Row
    texts: Annotated[int, Doc("Dimensions and notes looked at")]
    faults: list[Fault]
    fixes: Annotated[list[Move], Doc("nx_edit_annotation arguments, in this order")]
    missing: Annotated[list[MissingSize], Doc("Sizes no dimension gives")]
    undimensioned: Annotated[
        list[OpenSize], Doc("Bores, slots, chamfers and plane faces of the part no dimension gives")
    ]
    unread: Annotated[int, Doc("Dimensions whose text NX does not locate")]


# ---- one dimension ---------------------------------------------------------------------------


def leader_lines(kind: str, text, bounds, mm: float) -> list[tuple[Any, Any]]:
    """The slanted line of an annotation's leader, from its text box and its whole extent:
    the extent reaches from the text to the arrow, and NX lists no lines of a symbol. None
    when the two boxes do not tell it."""
    if bounds is None:
        return []
    left, right = text[0] - bounds[0], bounds[2] - text[2]
    down, up = text[1] - bounds[1], bounds[3] - text[3]
    stub = LEADER_STUB_MM * mm
    sides = [s for s, more in ((-1, left), (1, right)) if more > mm]
    if max(down, up) <= mm:
        return []
    if not sides:  # no stub beside it: the leader leaves through the symbol's own texts
        if kind != "DraftingSurfaceFinishSymbol":
            return []
        middle = (text[0] + text[2]) / 2
        return [((middle, text[1]), (middle, bounds[1] if down > up else bounds[3]))]
    side = sides[0]
    if len(sides) == 2:  # the stub on one side, the arrow back past the other
        side = min(sides, key=lambda s: abs((left if s < 0 else right) - stub))
        if abs((left if side < 0 else right) - stub) > mm:
            return []
    far = left if side < 0 else right
    if len(sides) == 2:
        tip_x = bounds[2] if side < 0 else bounds[0]
    else:
        tip_x = (bounds[0] if side < 0 else bounds[2]) if far > stub + mm else None
    bend_x = text[0] - min(stub, far) if side < 0 else text[2] + min(stub, far)
    bend_y = text[1] if kind == "DraftingSurfaceFinishSymbol" else (text[1] + text[3]) / 2
    tip_y = bounds[1] if down > up else bounds[3]
    return [((bend_x, bend_y), (bend_x if tip_x is None else tip_x, tip_y))]


def text_label(corner, length, height, origin, angle) -> tuple[list[float], float]:
    """``(centre, angle)`` of a text of ``length`` x ``height`` that reads along ``angle``.
    ``corner`` is NX's upper left corner of the text box. NX 2512 places a dimension by the
    upper left corner of its text, turned with it: when both agree, the box turns about it;
    else it is the corner of the upright rectangle around the text."""
    if abs(angle) < 1e-6 or math.dist(corner, origin) <= height:
        return legible.turned([length / 2, -height / 2], angle, corner), angle
    c, s = abs(math.cos(math.radians(angle))), abs(math.sin(math.radians(angle)))
    w, h = length * c + height * s, length * s + height * c
    return [corner[0] + w / 2, corner[1] - h / 2], angle


def _points(row: dict) -> list[list[float]]:
    if row["type"] == "circle":
        return [row["center"]]
    return [row["start"], row["end"]]


def _sides(row: dict) -> list[list[float]]:
    """The points a dimension to the outside of a round takes."""
    if row["type"] != "circle" or "radius" not in row:
        return _points(row)
    (x, y), r = row["center"][:2], row["radius"]
    return [[x - r, y], [x + r, y], [x, y - r], [x, y + r]]


def measured_span(kind: str, value: float, rows: list[dict], origin) -> Span | None:
    """The span of a straight dimension of ``value`` (on the sheet) between the measured
    edges; None when they do not give it along a sheet axis."""
    round_ = len(rows) == 2 and any(r["type"] == "circle" for r in rows)
    return _span(kind, value, [_points(r) for r in rows], origin) or (
        _span(kind, value, [_sides(r) for r in rows], origin) if round_ else None
    )


def _span(kind: str, value: float, groups: list[list[list[float]]], origin) -> Span | None:
    if len(groups) == 1 and len(groups[0]) == 2:
        groups = [[groups[0][0]], [groups[0][1]]]
    if len(groups) != 2:
        return None
    axes = {"HorizontalDimension": (0,), "VerticalDimension": (1,)}.get(kind, (0, 1))
    tol = max(1e-3, 1e-4 * value)
    for axis in axes:
        for p in groups[0]:
            for q in groups[1]:
                if abs(abs(p[axis] - q[axis]) - value) > tol:
                    continue
                if len(axes) == 2 and abs(p[1 - axis] - q[1 - axis]) > tol:
                    continue  # an aligned dimension on the slant
                # Of an edge across the dimension, the end nearer to it.
                feet = [
                    min((e for e in g if abs(e[axis] - at[axis]) <= tol),
                        key=lambda e: abs(e[1 - axis] - origin[1 - axis]))
                    for g, at in ((groups[0], p), (groups[1], q))
                ]  # fmt: skip
                a, b = sorted(feet, key=lambda e: e[axis])
                middle = (a[1 - axis] + b[1 - axis]) / 2
                out = 1.0 if origin[1 - axis] >= middle else -1.0
                return Span(axis, a[axis], b[axis], (a, b), out)
    return None


def _text(obj, value: float, kind: str) -> str:
    sign = {"DiameterDimension": "⌀", "RadiusDimension": "R", "CylindricalDimension": "⌀"}
    return f"{sign.get(kind, '')}{value:.6g}"


class Sheet:
    """What one sheet shows: views with their drawn edges, dimensions, notes, tables."""

    def __init__(self, tx: Tx, sheet):
        self.tx, self.sheet = tx, sheet
        self.sh = drawing.Sheet(tx, sheet)
        self.mm = drawing.from_mm(self.sh.units, 1)[0]
        self.unread = 0
        self.flat: dict[int, list] = {}  # view tag -> (edge, facts)
        self.scales: dict[int, float] = {}
        self.views: dict[int, Any] = {}
        self.outlines: list[tuple[Any, list[float]]] = []  # what each view shows
        self.page = Page(self._frame(), mm=self.mm)
        self.page.marks = self._marks()
        for view in sheet.GetDraftingViews():
            tx.checkpoint()
            if orientation_of(drawing.axes(view, tx)[2]) not in FLAT:
                border = drawing.borders(tx, view)
                self.page.views.append(border)
                slack = min(BORDER_MM * self.mm, (border[2] - border[0]) / 4,
                            (border[3] - border[1]) / 4)  # fmt: skip
                self.outlines.append((view, [border[0] + slack, border[1] + slack,
                                             border[2] - slack, border[3] - slack]))  # fmt: skip
                continue
            tag = int(view.Tag)
            self.views[tag] = view
            self.scales[tag] = drawing.scale(tx, view) / self.sh.scale
            self.flat[tag] = shown_edges(tx, view, sheet, smooth=True)
            before = len(self.page.views)
            self._edges([row for _edge, row in self.flat[tag]])
            self.outlines += [(view, list(box)) for box in self.page.views[before:]]
        self.labels: list[Label] = []
        self.tight: list[Label] = []
        self.tables: list[tuple[Any, list[float]]] = []
        self.dimensions: list[tuple[Any, float, list[tuple[Any, dict]]]] = []
        self.rims: list[tuple[Any, float]] | None = None
        self.called: list[float] = []  # sizes a hole callout gives
        self._read()

    def _frame(self) -> list[float]:
        """The inner frame NX drew, else the sheet; ``self.short`` keeps the short lines."""
        width, height = drawing.size(self.sheet)
        long: tuple[list[float], list[float]] = ([], [])
        self.short: list[tuple[list[float], list[float]]] = []
        with contextlib.suppress(Exception):  # a sheet whose own view NX cannot list
            for obj in self.sheet.View.AskVisibleObjects():
                if type(obj).__name__ != "Line":
                    continue
                a, b = self.sh.to_sheet(obj.StartPoint), self.sh.to_sheet(obj.EndPoint)
                if abs(a[1] - b[1]) < 1e-6 and abs(a[0] - b[0]) > 0.8 * width:
                    long[1].append(a[1])
                elif abs(a[0] - b[0]) < 1e-6 and abs(a[1] - b[1]) > 0.8 * height:
                    long[0].append(a[0])
                elif math.dist(a, b) <= MARK_MM * self.mm:
                    self.short.append((a, b))
        xs, ys = long
        if len(xs) < 2 or len(ys) < 2:
            return [0.0, 0.0, width, height]
        return [max(v for v in xs if v < width / 2), max(v for v in ys if v < height / 2),
                min(v for v in xs if v > width / 2), min(v for v in ys if v > height / 2)]  # fmt: skip

    def _marks(self) -> list[tuple[Any, Any]]:
        """The centring marks and arrows: short lines at the middle of a side of the frame
        that reach into it."""
        low_x, low_y, high_x, high_y = self.page.frame
        width, height = drawing.size(self.sheet)
        if self.page.frame == [0.0, 0.0, width, height]:
            return []
        near = MARK_MM / 2 * self.mm
        out = []
        for a, b in self.short:
            points = (a, b)
            across = all(abs(p[0] - width / 2) <= near for p in points) and all(
                p[1] <= low_y + near * 2 or p[1] >= high_y - near * 2 for p in points)  # fmt: skip
            upright = all(abs(p[1] - height / 2) <= near for p in points) and all(
                p[0] <= low_x + near * 2 or p[0] >= high_x - near * 2 for p in points)  # fmt: skip
            inside = any(low_x < p[0] < high_x and low_y < p[1] < high_y for p in points)
            if inside and (across or upright):
                out.append((a, b))
        return out

    def _edges(self, rows: list[dict]) -> None:
        xs, ys = [], []
        for row in rows:
            points = [row["start"], row["end"]]
            if row["type"] == "circle" and "radius" in row:
                c, r = row["center"], math.dist(row["center"], row["start"])
                if math.dist(row["start"], row["end"]) <= 1e-6:
                    self.page.circles.append((c, r))
                    points = [[c[0] - r, c[1] - r], [c[0] + r, c[1] + r]]
                elif not row.get("off"):
                    self.page.edges.append((row["start"], row["end"]))
            elif row["type"] == "line" and not row.get("off"):
                self.page.edges.append((row["start"], row["end"]))
            xs += [p[0] for p in points]
            ys += [p[1] for p in points]
        if xs:
            self.page.views.append([min(xs), min(ys), max(xs), max(ys)])

    def _read(self) -> None:
        tx = self.tx
        dims = {int(d.Tag) for d in tx.part.Dimensions}
        try:
            shown = list(self.sheet.View.AskVisibleObjects())
        except Exception:  # a sheet whose own view NX cannot list
            shown = []
        seen = set()
        for obj in shown:
            tag = int(obj.Tag)
            if tag in seen:
                continue
            seen.add(tag)
            if tag in dims:
                self._dimension(obj)
            elif type(obj).__name__ == "TableSection" or not hasattr(obj, "AnnotationOrigin"):
                if type(obj).__name__ == "TableSection":
                    box = drawing.annotation_box(tx, obj, self.sh)[0]
                    if box is not None:
                        self.page.blocks.append(box)
                        self.tables.append((obj, box))
            else:
                self._annotation(obj)

    def _annotation(self, obj) -> None:
        """A note, or the lines of a centre line; the frame's own labels are left out."""
        bounds, text = drawing.annotation_box(self.tx, obj, self.sh)
        frame = self.page.frame
        if text is None:
            thin = bounds is not None and min(bounds[2] - bounds[0], bounds[3] - bounds[1])
            if bounds is not None and thin <= 0.5 * self.mm:
                self.page.edges.append((bounds[:2], bounds[2:]))
            return
        if not drawing.overlap(text, frame):
            return
        if annotation_kind(self.tx, obj) != "annotation":
            return
        words = " ".join(str(t) for t in obj.GetText()) if hasattr(obj, "GetText") else ""
        center = [(text[0] + text[2]) / 2, (text[1] + text[3]) / 2]
        self.labels.append(Label(
            self.tx.ref(obj, "annotation")["id"], words[:40], center,
            text[2] - text[0], text[3] - text[1],
            origin=self.sh.to_sheet(obj.AnnotationOrigin), note=type(obj).__name__ == "Note",
            lines=leader_lines(type(obj).__name__, text, bounds, self.mm),
        ))  # fmt: skip

    def _measured(self, obj, value: float) -> tuple[int | None, list[tuple[Any, dict]]]:
        """The view and the drawn edges a dimension measures. A shaft diameter between two
        silhouettes names no edge: the end of a step of that size stands for it."""
        tags = {int(o.Tag) for o in associated(obj)}
        named = None
        with contextlib.suppress(Exception):  # a dimension NX keeps on no view
            named = int(_rebind_view(obj).Tag)
        for view, rows in self.flat.items():
            if named in self.flat and view != named:
                continue  # the same edge shows in several views
            found = [(e, r) for e, r in rows if int(e.Tag) in tags]
            if found:
                return view, found
        if named in self.views and tags:  # an edge the view does not draw (switched off)
            with contextlib.suppress(Exception):
                shown = self.views[named]
                found = [(o, drawing.edge_in_view(self.tx, shown, o, None, self.sh.scale))
                         for o in associated(obj) if hasattr(o, "GetVertices")]  # fmt: skip
                if found:
                    return named, found
        origin = self.sh.to_sheet(obj.AnnotationOrigin)
        steps = [
            (math.dist(r["center"], origin), i, view, e, r)
            for view, rows in self.flat.items()
            for i, (e, r) in enumerate(rows)
            if (view == named or named not in self.flat)
            and abs(r.get("diameter", -1.0) - value) <= SAME
        ]
        if steps:
            _far, _i, view, edge, row = min(steps, key=lambda s: s[:2])
            return view, [(edge, row)]
        return self._bore(obj, value, named, origin)

    def _bore(self, obj, value: float, named, origin) -> tuple[int | None, list]:
        """A diameter between the two walls a section view draws of a bore: neither is an
        edge, so the nearest end of a cylinder of that size stands for them."""
        view = self.views.get(named)
        if type(obj).__name__ != "CylindricalDimension" or view is None:
            return None, []
        rows = []
        for edge, radius in self._rims():
            if abs(2 * radius - value) <= SAME:
                with contextlib.suppress(Exception):  # an edge NX cannot show there
                    row = drawing.edge_in_view(self.tx, view, edge, None, self.sh.scale)
                    if row.get("edge_on"):
                        rows.append((edge, row))
        if not rows:
            return None, []
        return named, [min(rows, key=lambda r: math.dist(r[1]["center"], origin))]

    def _rims(self) -> list[tuple[Any, float]]:
        """The full circular edges of the part's cylinders with their radii, read once."""
        if self.rims is None:
            self.rims = []
            with contextlib.suppress(Exception):  # NX does not list the faces
                for face in undrawn.read(self.tx):
                    if face.kind != "cylinder":
                        continue
                    for edge in face.obj.GetEdges():
                        if facts.edge(self.tx, edge).get("closed"):
                            self.rims.append((edge, face.radius))
        return self.rims

    def _dimension(self, obj) -> None:
        kind, value = type(obj).__name__, abs(float(obj.ComputedSize))
        view, rows = self._measured(obj, value)
        self.dimensions.append((obj, value, rows))
        origin = self.sh.to_sheet(obj.AnnotationOrigin)
        try:
            corner, length, height = self.tx.uf.Drf.AskAnnotationTextBox(obj.Tag)
            at = self.sh.to_sheet(corner)
            width, tall = float(length) / self.sh.scale, float(height) / self.sh.scale
        except Exception:  # a dimension NX does not locate
            width = tall = 0.0
        if width <= 0 or tall <= 0:
            self.unread += 1
            return
        facts = [r for _e, r in rows]
        span = pivot = None
        level = kind == "HoleDimension"
        turned = kind in ("DiameterDimension", "RadiusDimension", "FoldedRadiusDimension")
        if view is not None and not level:
            if not (turned and any(r["type"] == "circle" for r in facts)):
                span = measured_span(kind, value * self.scales[view], facts, origin)
            elif len(facts) == 1:
                pivot = facts[0]["center"]
        if level and facts and facts[0]["type"] == "circle":
            pivot = facts[0]["center"]
        angle = 0.0
        if span is not None and span.axis == 1:
            angle = 90.0
        elif pivot is not None and not level:
            angle = legible.reading(math.degrees(math.atan2(origin[1] - pivot[1],
                                                            origin[0] - pivot[0])))  # fmt: skip
        center, angle = text_label(at, width, tall, origin, angle)
        label = Label(
            self.tx.ref(obj, "dimension")["id"], _text(obj, value, kind), center, width, tall,
            angle, origin, span, pivot, level,
        )  # fmt: skip
        self.labels.append(label)
        near = label.extent()  # a line under the text, not one that ends beside it
        near[1] -= TIGHT_MM * self.mm
        near[3] += TIGHT_MM * self.mm
        if level and any(placing.crosses(a, b, near) for a, b in self._lines(obj)):
            self.tight.append(label)

    def _lines(self, obj) -> list[tuple[Any, Any]]:
        """The lines NX drew for an annotation; none when it cannot say."""
        out: list[tuple[Any, Any]] = []
        ask = self.tx.uf.Drf
        with contextlib.suppress(Exception):
            cycle, data = 0, [0] * 10
            for _ in range(MAX_LINES):
                cycle, data, kind, _form, count, *_rest = ask.AskAnnData(
                    obj.Tag, [1, 0, 0, 0], cycle, data
                )
                if not cycle or not kind:
                    break
                for i in range(1, int(count) + 1) if kind == LINE_DATA else ():
                    data, ends = ask.AskAnnLineSegEnds(i, data)
                    a, b = self.sh.to_sheet([*ends[:2], 0.0]), self.sh.to_sheet([*ends[2:4], 0.0])
                    out.append((a, b))
        return out

    def view_faults(self) -> list[dict]:
        """Views that lie over one another, on a table or outside the frame."""
        frame, tol, out = self.page.frame, 1e-3 * self.mm, []
        for i, (view, box) in enumerate(self.outlines):
            row = {"id": self.tx.ref(view, "drawing_view")["id"], "text": f"View {view.Name}"}
            over = [v for v, other in self.outlines[i + 1 :] if drawing.overlap(box, other)]
            if over:
                by = [self.tx.ref(v, "drawing_view")["id"] for v in over[:5]]
                out.append({"kind": "views_overlap", **row, "by": by})
            if any(drawing.overlap(box, b) for b in self.page.blocks):
                out.append({"kind": "in_table", **row})
            if (box[0] < frame[0] - tol or box[1] < frame[1] - tol
                    or box[2] > frame[2] + tol or box[3] > frame[3] + tol):  # fmt: skip
                out.append({"kind": "outside_frame", **row})
        return out

    def fixed_faults(self) -> list[dict]:
        """Callouts right on their own leader and tables under a mark of the frame: moving
        the text helps neither."""
        return [
            {"kind": "covered", "id": label.ref, "text": label.text, "by": ["its own line"]}
            for label in self.tight
        ] + [
            {"kind": "covered", "id": self.tx.ref(obj, "drawing_table")["id"],
             "text": "Table or title block", "by": ["the frame"]}
            for obj, box in self.tables if legible.marked(box, self.page)
        ]  # fmt: skip

    # ---- sizes ----

    def missing(self) -> list[dict]:
        """Sizes of drawn features no dimension of the sheet gives."""
        if not self.flat:
            return []
        given = [value for _d, value, _rows in self.dimensions]
        callouts = any(type(d).__name__ == "HoleDimension" for d, _v, _rows in self.dimensions)
        named = [r["center"] for d, _v, rows in self.dimensions
                 if type(d).__name__ == "HoleDimension" for _e, r in rows]  # fmt: skip
        sizes: dict[tuple[str, float], list[tuple[int, Any, dict]]] = {}
        for tag, rows in self.flat.items():
            # What a shape with fillets and drafts needs no size for, as when it was drawn.
            left = worth.choose(
                [{"id": str(i), **r} for i, (_e, r) in enumerate(rows)],
                drawing.borders(self.tx, self.views[tag]),
            ).left
            for edge, row in rows:
                if worth.size_of(row) in left or undrawn.breaks(self.tx, edge, row):
                    continue
                if "diameter" in row:
                    sizes.setdefault(("diameter", round(row["diameter"], 3)), []).append(
                        (tag, edge, row))  # fmt: skip
                elif row["type"] == "circle" and "radius" in row and not row.get("tangent"):
                    whole = math.dist(row["start"], row["end"]) <= 1e-6
                    key = ("diameter", 2 * row["radius"]) if whole else ("radius", row["radius"])
                    sizes.setdefault((key[0], round(key[1], 3)), []).append((tag, edge, row))
        out: list[dict] = []
        for (kind, size), found in sizes.items():
            other = size / 2 if kind == "diameter" else size * 2
            if any(abs(v - size) <= SAME or abs(v - other) <= SAME for v in given):
                continue
            if any(math.dist(r["center"], c) <= SAME for _t, _e, r in found for c in named) or (
                callouts and found[0][2].get("threaded")
            ):
                self.called.append(size)
                continue  # a callout gives it: thread, counterbore
            tag, edge, _row = found[0]
            out.append({"kind": kind, "size": size, "view": self._view(tag),
                        "edge": self.tx.ref(edge, "edge")["id"]})  # fmt: skip
        return out + self._overall(given + [m["size"] for m in out])

    def undimensioned(self) -> list[dict]:
        """Bores, slot ends and planes of the part without a size; call after missing()."""
        if not self.flat or parts.components(self.tx.part):
            return []
        given = [value for _d, value, _rows in self.dimensions] + self.called
        with contextlib.suppress(Exception):  # NX does not list the faces
            faces = undrawn.read(self.tx, _threaded(self.tx) if self.called else ())
            return undrawn.open_sizes(self.tx, faces, given)
        return []

    def _view(self, tag: int) -> str:
        return self.tx.ref(self.views[tag], "drawing_view")["id"]

    def _overall(self, given: list[float]) -> list[dict]:
        """The outer lengths of the views where straight edges end them."""
        out: list[dict] = []
        for tag, rows in self.flat.items():
            ends = [r for _e, r in rows if r["type"] == "line" and not r.get("tangent")]
            round_ = [r for _e, r in rows if r["type"] != "line"]
            smooth = [r for _e, r in rows if r["type"] == "line" and r.get("tangent")]
            for i in (0, 1):
                values = [p[i] for r in ends for p in (r["start"], r["end"])]
                if not values:
                    continue
                low, high = min(values), max(values)
                reach = [r["center"][i] + s * math.dist(r["center"], r["start"])
                         for r in round_ for s in (-1, 1)]  # fmt: skip
                reach += [r[k][i] for r in smooth for k in ("start", "end")]
                if any(v < low - 1e-6 or v > high + 1e-6 for v in reach):
                    continue  # rounded there: its arcs are dimensioned, or nothing is
                size = round((high - low) / self.scales[tag], 3)
                if size > SAME and not any(abs(v - size) <= SAME for v in given):
                    out.append({"kind": "overall", "size": size, "view": self._view(tag)})
                    given = [*given, size]
        return out


@tool(
    effect="read",
    label="Check drawing",
    summary="Check the finished drawing",
    keywords=(
        "check drawing",
        "overlapping dimensions",
        "dimension text centred",
        "missing dimension",
        "zeichnung prüfen",
    ),
    requires=("work_part",),
    cost="light",
    example={"sheet": "sh:1"},
)
def nx_check_drawing(
    tx: Tx,
    *,
    sheet: SheetArg | None = None,
) -> CheckDrawingData:
    """Check a finished sheet from the positions NX drew. Faults: texts covered by other
    texts, lines or the part, off the middle of their dimension line, outside the frame or
    in a table; views or frame marks over something; missing: sizes no dimension gives (undimensioned: from the part's faces). fixes holds nx_edit_annotation arguments:
    apply them in one nx_run_batch, then check once more. nx_create_part_drawing does this
    itself."""
    target = sheet_of(tx, sheet) if sheet is not None else open_or_only_sheet(tx)
    if not list(target.GetDraftingViews()):
        fail("NX_INVALID_ARGUMENT", "The sheet has no views to check", field="/sheet")
    found = Sheet(tx, target)
    labels, page = found.labels, found.page
    faults = [f for label in labels for f in legible.faults(label, labels, page)]
    moves = legible.repair(labels, page) if faults else []
    faults += found.fixed_faults() + found.view_faults()
    out: CheckDrawingData = {
        "sheet": tx.ref(target, "drawing_sheet"),
        "texts": len(labels),
        "faults": faults[:MAX_ROWS],  # type: ignore[typeddict-item]
        "fixes": [
            {"annotation": m.ref, "position": [round(v, 4) for v in m.origin]}
            for m in moves[:MAX_ROWS]
        ],
        "missing": found.missing()[:MAX_ROWS],  # type: ignore[typeddict-item]
    }
    open_ = found.undimensioned()
    if open_:
        out["undimensioned"] = open_[:MAX_ROWS]  # type: ignore[typeddict-item]
    if found.unread:
        out["unread"] = found.unread
    return out
