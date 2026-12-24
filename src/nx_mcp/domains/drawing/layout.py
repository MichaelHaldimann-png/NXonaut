"""What a one-call drawing decides before NX does anything (NX-free, pure).

Sheet layout, which dimensions a view gets, which of them a wanted tolerance belongs to
and the title-block texts, for ``recipe.py``. Sheet coordinates are mm from the bottom
left corner.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

from nx_mcp.domains.drawing import auto_dimensions, view_plan
from nx_mcp.domains.drawing.sheets import SIZES

GAP = view_plan.GAP_MM  # between views and to the frame: room for dimensions
FRAME = 10.0
BINDING = 20.0  # filing margin on the left
TITLE_WIDTH, TITLE_HEIGHT = view_plan.TITLE_BLOCK_MM
TITLE_COLUMNS = (25.0, 65.0, 30.0, 60.0)
TITLE_ROW = 7.0
SAME = 0.5  # mm: view centres closer than this along an axis are aligned
MAX_POINTS = auto_dimensions.MAX_POINTS
MAX_TURNED = 20  # diameters of one side view
SAME_SIZE = 1e-3  # part units: a wanted tolerance names a size to this accuracy

CAPTIONS = {
    "en": {
        "title": "Title", "number": "Drawing no.", "material": "Material", "scale": "Scale",
        "tolerance": "Tolerances", "projection": "Projection", "author": "Drawn by",
        "date": "Date", "sheet": "Sheet", "revision": "Revision",
    },
    "de": {
        "title": "Benennung", "number": "Zeichnungsnr.", "material": "Werkstoff",
        "scale": "Massstab", "tolerance": "Toleranzen", "projection": "Projektion",
        "author": "Gezeichnet", "date": "Datum", "sheet": "Blatt", "revision": "Index",
    },
}  # fmt: skip
# Captions of a title block already on the sheet (lower case, no punctuation at the end).
KNOWN = {
    "title": ("title", "part name", "description", "benennung", "titel"),
    "number": ("drawing no", "drawing number", "dwg no", "part no", "part number",
               "zeichnungsnr", "zeichnungsnummer"),
    "material": ("material", "werkstoff"),
    "scale": ("scale", "massstab", "maßstab"),
    "tolerance": ("tolerances", "general tolerance", "toleranzen", "allgemeintoleranzen"),
    "projection": ("projection", "projektion"),
    "author": ("drawn by", "created by", "gezeichnet", "erstellt"),
    "date": ("date", "drawn date", "datum"),
    "sheet": ("sheet", "blatt"),
}  # fmt: skip


def drawing_layout(low, high) -> dict[str, Any]:
    """Views, sheet and scale for a box ``low``-``high`` (mm): ``shape``, ``sheet`` (a4...),
    ``scale``, ``views`` (``view_plan`` rows) and ``front``, the front view's centre. The
    views stand centred in the sheet area the title block leaves free."""
    ext = [max(0.0, float(b) - float(a)) for a, b in zip(low, high, strict=True)]
    shape = view_plan.shape_of(ext)
    rows = view_plan.views_of(ext, shape)
    name, scale, _others = view_plan.choose(rows)
    sheet = name.lower()
    width, height = SIZES[sheet]
    need_w, need_h = view_plan._needed(rows, scale)
    area = [BINDING, FRAME, width - FRAME, height - FRAME]
    if need_h + TITLE_HEIGHT <= area[3] - area[1]:
        area[1] += TITLE_HEIGHT  # above the title block
    else:
        area[2] -= TITLE_WIDTH  # left of it
    left = area[0] + (area[2] - area[0] - need_w) / 2 + GAP
    top = area[3] - (area[3] - area[1] - need_h) / 2 - GAP
    w, h = (v * scale for v in rows[0]["size"])
    return {
        "shape": shape,
        "extents": ext,
        "sheet": sheet,
        "size": (width, height),
        "scale": scale,
        "views": rows,
        "front": [round(left + w / 2, 3), round(top - h / 2, 3)],
    }


def _overlap(a, b) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def pictorial(layout: dict, taken: Sequence[Sequence[float]]) -> tuple[list[float], float] | None:
    """Centre and scale of the small isometric view: the free place nearest the top right,
    at the largest scale at least one step under the drawing's; None when no place is free.
    ``taken`` are the borders of the views on the sheet; each keeps room for dimensions."""
    x, y, z = layout["extents"]
    width, height = layout["size"]
    blocked = [(b[0] - 5, b[1] - 5, b[2] + GAP, b[3] + GAP) for b in taken]
    blocked.append((width - FRAME - TITLE_WIDTH, 0.0, width, FRAME + TITLE_HEIGHT))
    for scale in (s for s in view_plan.SCALES if s < layout["scale"]):
        w = (x + y) * math.sqrt(0.5) * scale + 10
        h = ((x + y) * math.sqrt(1 / 6) + z * math.sqrt(2 / 3)) * scale + 10
        if min(w, h) < 25:
            return None  # too small to show anything
        top = height - FRAME - 10
        while top - h >= FRAME:
            right = width - FRAME - 5
            while right - w >= BINDING:
                box = (right - w, top - h, right, top)
                if not any(_overlap(box, b) for b in blocked):
                    return [round(right - w / 2, 3), round(top - h / 2, 3)], scale
                right -= 10
            top -= 10
    return None


def _nearest(point, views) -> dict | None:
    def distance(view):
        b = view["details"]["bounds"]
        dx = max(b[0] - point[0], 0.0, point[0] - b[2])
        dy = max(b[1] - point[1], 0.0, point[1] - b[3])
        return math.hypot(dx, dy)

    return min(views, key=distance) if views else None


def undimensioned(views: list[dict], dimensions: list[dict]) -> list[dict]:
    """The ``views`` of one sheet no dimension stands beside (rows of nx_list_objects)."""
    used = set()
    for row in dimensions:
        found = _nearest(row["details"].get("origin") or (0.0, 0.0), views)
        if found is not None:
            used.add(found["id"])
    return [v for v in views if v["id"] not in used]


def _area(view) -> float:
    b = view["details"]["bounds"]
    return (b[2] - b[0]) * (b[3] - b[1])


def axes_of(views: list[dict], main: dict | None = None) -> dict[str, tuple[bool, bool]]:
    """``{view id: (x, y)}``: along which sheet axes each view gets positions, so a size
    two aligned views share is given once. The largest view gets both, a view in line above
    or below it only y, a view beside it only x, unless another view gave that depth."""
    if not views:
        return {}
    main = main or max(views, key=_area)
    out = {main["id"]: (True, True)}
    center = main["details"]["center"]
    depth = False
    for view in views:
        if view["id"] == main["id"]:
            continue
        cx, cy = view["details"]["center"]
        if abs(cx - center[0]) <= SAME:
            out[view["id"]], depth = (False, not depth), True
        elif abs(cy - center[1]) <= SAME:
            out[view["id"]], depth = (not depth, False), True
        else:
            out[view["id"]] = (True, True)
    return out


def _diameter_key(diameter) -> float:
    return round(float(diameter), 4)


def face_on_diameters(edges: list[dict]) -> set[float]:
    """The diameters of the full circles among nx_list_view_edges rows."""
    return {
        _diameter_key(2 * e["radius"])
        for e in edges
        if e["type"] == "circle" and "radius" in e and math.dist(e["start"], e["end"]) <= 1e-6
    }


def turned_edges(edges: list[dict], faced=frozenset()) -> list[dict]:
    """One edge per outside cylinder drawn from the side (rows with ``diameter`` and
    ``face``), smallest diameter first so the dimension lines of larger ones lie further
    out. Of a cylinder's two ends the one farther from the view's middle is taken: its
    dimension goes to that side. ``faced``: diameters another view gives."""
    rows = [e for e in edges if "diameter" in e and _diameter_key(e["diameter"]) not in faced]
    if not rows:
        return []
    middle = [
        (min(e["center"][i] for e in rows) + max(e["center"][i] for e in rows)) / 2 for i in (0, 1)
    ]
    ends: dict[str, dict] = {}
    for edge in rows:
        found = ends.get(edge["face"])
        if found is None or math.dist(edge["center"], middle) > math.dist(found["center"], middle):
            ends[edge["face"]] = edge
    return sorted(ends.values(), key=lambda e: (e["diameter"], e["center"]))


def dimension_calls(
    view: str, edges: list[dict], axes=(True, True), faced=frozenset()
) -> list[dict]:
    """``nx_create_drawing_dimension`` arguments for one view: positions as baseline sets
    from the left and bottom edge, a diameter per hole size (``count`` holes) and a radius
    per arc size. ``edges`` are nx_list_view_edges rows. A view that shows holes face on
    gets both axes: only it can place them. Outside cylinders seen from the side get their
    diameter (``feature`` shaft) unless it is in ``faced`` (:func:`face_on_diameters`)."""
    rows = []
    for edge in edges:
        found = dict(edge)
        if found["type"] == "circle":
            found["closed"] = math.dist(edge["start"], edge["end"]) <= 1e-6
        rows.append((edge["id"], found))
    todo = auto_dimensions.plan(rows, auto_dimensions.ALL_PARTS)
    if todo["holes"]:
        axes = (True, True)
    out: list[dict] = []
    for points, wanted, direction in (
        (todo["x"], axes[0], "horizontal"),
        (todo["y"], axes[1], "vertical"),
    ):
        refs = [p[0] for p in points[:MAX_POINTS]]
        if not wanted or len(refs) < 2:
            continue
        if len(refs) == 2:
            call = {"kind": "linear", "first": refs[0], "second": refs[1],
                    "orientation": direction}  # fmt: skip
        else:
            call = {"kind": "baseline", "datum": refs[0], "objects": refs[1:],
                    "direction": direction}  # fmt: skip
        out.append({"arguments": {"view": view, **call}, "left_out": len(points) - len(refs)})
    for kind, found in (("diameter", todo["holes"]), ("radius", todo["radii"])):
        for ref, _radius, count in found:
            out.append({"arguments": {"view": view, "kind": kind, "first": ref}, "count": count})
    turned = turned_edges(edges, faced)
    for i, edge in enumerate(turned[:MAX_TURNED]):
        call = {"view": view, "kind": "diameter", "first": edge["id"]}
        rest = len(turned) - MAX_TURNED if i == 0 else 0
        out.append({"arguments": call, "feature": "shaft", "left_out": max(0, rest)})
    return out


# ---- tolerances ------------------------------------------------------------------------------


def tolerance_name(want: dict) -> str:
    """``⌀25 k6``, ``40 +0.1/-0.05`` or ``40 ±0.1``: a wanted tolerance for a report."""
    size = f"⌀{want['diameter']:g}" if "diameter" in want else f"{want['length']:g}"
    if want.get("fit"):
        return f"{size} {want['fit']}"
    if "lower" not in want:
        return f"{size} ±{want['upper']:g}"
    return f"{size} {want['upper']:+g}/{want['lower']:+g}"


def tolerance_of(want: dict) -> dict:
    """The ``tolerance`` of nx_edit_dimension for a wanted one."""
    if want.get("fit"):
        side = "hole" if want["fit"][0].isupper() else "shaft"
        return {"type": "fit", side: want["fit"], "display": "symbol_and_deviations"}
    if "lower" not in want:
        return {"type": "symmetric", "upper": want["upper"]}
    return {"type": "bilateral", "upper": want["upper"], "lower": want["lower"]}


def toleranced(dimensions: list[dict], want: dict) -> tuple[list[dict], str]:
    """The dimensions a wanted tolerance belongs to, and why there are none. A diameter
    takes every dimension of that size (a hole class never one on a shaft); a length must
    be the only one of its size, or the tolerance could land on the wrong one."""
    kind = "diameter" if "diameter" in want else "length"
    rows = [
        d
        for d in dimensions
        if d["kind"] == kind and d.get("id") and d.get("value") is not None
        and abs(d["value"] - want[kind]) <= SAME_SIZE
    ]  # fmt: skip
    if str(want.get("fit") or "")[:1].isupper():
        rows = [d for d in rows if d.get("feature") != "shaft"]
    if not rows:
        return [], "no such dimension on the drawing"
    if kind == "length" and len(rows) > 1:
        return [], f"{len(rows)} dimensions have this length: set it with nx_edit_dimension"
    return rows, ""


def language(profile: str) -> str:
    """The title block's language for a design-rule profile (``ch``, ``de``: German)."""
    return "de" if profile in ("ch", "de") else "en"


def date_text(profile: str, day) -> str:
    return day.strftime("%d.%m.%Y" if profile in ("ch", "de") else "%Y-%m-%d")


def scale_text(scale: float) -> str:
    return view_plan._ratio(scale)


def title_rows(values: dict[str, str], lang: str = "en") -> list[list[str]]:
    """Rows of a new title block (:data:`TITLE_COLUMNS`), captions beside their values."""
    names = CAPTIONS[lang]
    pairs = [("title", "number"), ("material", "scale"), ("tolerance", "projection"),
             ("author", "date"), ("sheet", "revision")]  # fmt: skip
    return [[names[a], values.get(a, ""), names[b], values.get(b, "")] for a, b in pairs]


def _meaning(text) -> str | None:
    key = " ".join(str(text or "").split()).casefold().rstrip(" .:")
    return next((name for name, words in KNOWN.items() if key in words), None)


def title_edits(cells: list[dict], values: dict[str, str]) -> list[dict]:
    """``cells`` edits that fill the empty, unlocked cells of an existing title block whose
    label, or whose caption to the left, is known. A filled or locked cell stays as it is."""
    at = {(c["section"], c["row"], c["column"]): c for c in cells}
    out = []
    for cell in cells:
        if cell.get("locked") or str(cell.get("value") or cell.get("text") or "").strip():
            continue
        beside = at.get((cell["section"], cell["row"], cell["column"] - 1), {})
        meaning = _meaning(cell["label"]) or _meaning(beside.get("value") or beside.get("text"))
        if meaning and values.get(meaning):
            out.append({"label": cell["label"], "text": values[meaning]})
    return out
