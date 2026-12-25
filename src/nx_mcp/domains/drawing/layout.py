"""What a one-call drawing decides before NX does anything (NX-free, pure).

Sheet layout, which dimensions a view gets, which of them a wanted tolerance belongs to
and the title-block texts, for ``recipe.py``. Sheet coordinates are mm from the bottom
left corner.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

from nx_mcp.domains.drawing import placing, view_plan
from nx_mcp.domains.drawing.sheets import SIZES

GAP = view_plan.GAP_MM  # between views and to the frame: room for dimensions
FRAME = 10.0
BINDING = 20.0  # filing margin on the left
TITLE_WIDTH, TITLE_HEIGHT = view_plan.TITLE_BLOCK_MM
TITLE_COLUMNS = (25.0, 65.0, 30.0, 60.0)
TITLE_ROW = 7.0
TITLE_ROWS = 5
FINISH_HIGH = 14.0
MARK_HALF, MARK_HIGH = 4.5, 7.0  # NX's centring arrow: 3.5 mm to each side, 6 mm in
CELL_CHAR, CELL_PAD = 2.1, 3.0  # a table cell's text per character, and beside it
VIEW_MARGIN = 14.0  # a view border stands out of its geometry
INSIDE = 6.0  # from the frame: its centring marks reach 5 mm in
SAME = 0.5  # mm: view centres closer than this along an axis are aligned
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


def drawing_layout(low, high, extra=view_plan.no_more, opens=None) -> dict[str, Any]:
    """Views, sheet and scale for a box ``low``-``high`` (mm): ``shape``, ``sheet`` (a4...),
    ``scale``, ``views`` (``view_plan`` rows) and ``front``, the front view's centre. ``extra``:
    ``(width, height)`` at a scale of each view under them (``sections.rooms``); ``opens``: see ``view_plan.views_of``. The views stand centred in the sheet area the title block leaves free."""
    ext = [max(0.0, float(b) - float(a)) for a, b in zip(low, high, strict=True)]
    shape = view_plan.shape_of(ext)
    rows = view_plan.views_of(ext, shape, opens)
    name, scale, _others = view_plan.choose(rows, extra=extra)
    sheet = name.lower()
    width, height = SIZES[sheet]
    need_w, need_h = view_plan._needed(rows, scale, extra)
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


def pictorial(layout: dict, taken: Sequence[Sequence[float]]) -> tuple[list[float], float] | None:
    """Centre and scale of the small isometric view: the free place nearest the top right,
    at the largest scale at least one step under the drawing's; None when no place is free.
    ``taken``: what is on the sheet (views, dimensions)."""
    x, y, z = layout["extents"]
    for scale in (s for s in view_plan.SCALES if s < layout["scale"]):
        w = (x + y) * math.sqrt(0.5) * scale + VIEW_MARGIN
        h = ((x + y) * math.sqrt(1 / 6) + z * math.sqrt(2 / 3)) * scale + VIEW_MARGIN
        if min(w, h) < 15 + VIEW_MARGIN:
            return None  # too small to show anything
        place = free_place(layout["size"], taken, w, h)
        if place is not None:
            return place, scale
    return None


def _marked(size: Sequence[float]) -> bool:
    """Whether a full-width title block reaches the centring mark in the middle of the
    bottom side (A4)."""
    return size[0] - FRAME - TITLE_WIDTH < size[0] / 2 + MARK_HALF


def title_box(size: Sequence[float]) -> list[float]:
    """The room of a title block of :func:`title_rows`, wherever :func:`title_place` puts it."""
    top = FRAME + TITLE_ROWS * TITLE_ROW + (MARK_HIGH if _marked(size) else 0.0)
    return [size[0] - FRAME - TITLE_WIDTH, 0.0, size[0], top]


def title_place(size: Sequence[float], rows: list[list[str]]) -> tuple[list[float], list[float]]:
    """``(position, widths)`` of the title block ``rows``: its lower right corner in the
    frame's. Where the full width would cover the centring mark, the columns shrink to
    their texts; texts too long for that leave the block full width, above the mark."""
    corner = [size[0] - FRAME, FRAME]
    if not _marked(size):
        return corner, list(TITLE_COLUMNS)
    room = corner[0] - size[0] / 2 - MARK_HALF
    need = [max(len(row[i]) for row in rows) * CELL_CHAR + CELL_PAD for i in range(4)]
    spare = room - sum(need)
    if spare < 0:
        return [corner[0], FRAME + MARK_HIGH], list(TITLE_COLUMNS)
    widths = [math.floor(10 * (n + (i % 2) * spare / 2)) / 10 for i, n in enumerate(need)]
    return corner, widths


def free_place(
    size: Sequence[float], taken: Sequence[Sequence[float]], w: float, h: float, low: bool = False
) -> list[float] | None:
    """Centre of a free ``w`` x ``h`` rectangle inside the frame, nearest the top right
    corner (``low``: the bottom left one); None when there is none."""
    blocked = [(b[0] - 4, b[1] - 4, b[2] + 4, b[3] + 4) for b in [*taken, title_box(size)]]
    x0, y0 = BINDING + INSIDE + w / 2, FRAME + INSIDE + h / 2
    x1, y1 = size[0] - FRAME - INSIDE - w / 2, size[1] - FRAME - INSIDE - h / 2
    for i in range(int((y1 - y0) // 5) + 1 if y1 >= y0 else 0):
        for j in range(int((x1 - x0) // 5) + 1 if x1 >= x0 else 0):
            point = [x0 + 5 * j, y0 + 5 * i] if low else [x1 - 5 * j, y1 - 5 * i]
            if not any(placing.overlap(placing.around(point, w, h), b) for b in blocked):
                return [round(v, 3) for v in point]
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


def face_on_diameters(edges: list[dict]) -> set[float]:
    """The diameters of the full circles among nx_list_view_edges rows."""
    return {round(2 * e["radius"], 4) for e in edges if placing.closed(e) and "radius" in e}


def neighbours(views: list[dict]) -> dict[str, list[str]]:
    """``{view id: sides}`` where another view in line with it stands."""
    out: dict[str, list[str]] = {}
    for view in views:
        cx, cy = view["details"]["center"]
        sides = out.setdefault(view["id"], [])
        for other in views:
            x, y = other["details"]["center"]
            if other is view:
                continue
            if abs(x - cx) <= SAME:
                sides.append("top" if y > cy else "bottom")
            elif abs(y - cy) <= SAME:
                sides.append("right" if x > cx else "left")
    return out


def finish_box(size: Sequence[float]) -> list[float]:
    """The room of the general surface symbol, right above the title block."""
    x0, _y0, x1, y1 = title_box(size)
    return [x0 + (x1 - FRAME - x0) / 3, y1, x1 - FRAME, y1 + FINISH_HIGH]


def free_areas(size: Sequence[float], finish: bool = False) -> list[list[float]]:
    """Where views may stand on a sheet with the title block of :func:`title_rows`: above
    it over the full width, or beside it over the full height. Clear of the frame's
    centring marks. ``finish``: a general surface symbol stands above the title block."""
    width, height = size
    left, low, right, high = (BINDING + INSIDE, FRAME + INSIDE, width - FRAME - INSIDE,
                              height - FRAME - INSIDE)  # fmt: skip
    return [
        [left, FRAME + TITLE_ROWS * TITLE_ROW + INSIDE + finish * FINISH_HIGH, right, high],
        [left, low, width - FRAME - TITLE_WIDTH - INSIDE, high],
    ]


# ---- tolerances ------------------------------------------------------------------------------


def tolerance_name(want: dict) -> str:
    """``⌀25 k6``, ``40 +0.1/-0.05`` or ``40 ±0.1``: a wanted tolerance for a report."""
    size = f"⌀{want['diameter']:g}" if "diameter" in want else f"{want['length']:g}"
    if want.get("fit"):
        return f"{size} {want['fit']}"
    if placing.even(want):
        return f"{size} ±{want['upper']:g}"
    return f"{size} {want['upper']:+g}/{want['lower']:+g}"


def tolerance_of(want: dict, display: str = "") -> dict:
    """The ``tolerance`` of nx_edit_dimension for a wanted one."""
    if want.get("fit"):
        side = "hole" if want["fit"][0].isupper() else "shaft"
        return {"type": "fit", side: want["fit"], "display": display or "symbol_and_deviations"}
    if placing.even(want):
        return {"type": "symmetric", "upper": want["upper"]}
    return {"type": "bilateral", "upper": want["upper"], "lower": want["lower"]}


def deviation_text(want: dict, held: dict) -> str:
    """``<O>20 k6  +0.015 / +0.002`` from the tolerance NX read back; "" when it has none."""
    keys = ("upper", "lower") if want["fit"][0].isupper() else ("shaft_upper", "shaft_lower")
    if any(held.get(k) is None for k in keys):
        return ""
    upper, lower = (f"{held[k]:+.3f}" if abs(held[k]) > 5e-7 else "0" for k in keys)
    return f"<O>{want['diameter']:g} {want['fit']}  {upper} / {lower}"


def toleranced(dimensions: list[dict], want: dict) -> tuple[list[dict], str]:
    """The dimensions a wanted tolerance belongs to, and why there are none. A diameter
    takes every dimension of that size (a hole class never one on a shaft, nor the reverse); a length must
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
    elif want.get("fit"):
        rows = [d for d in rows if d.get("feature") != "bore"]
    if want.get("fit"):  # it belongs to a keyway's width, not to its length or place
        rows = [d for d in rows if d.get("feature") != "keyway"]
    if not rows:
        return [], "no such dimension on the drawing"
    if kind == "length" and len(rows) > 1:
        return [], f"{len(rows)} dimensions have this length: set it with nx_edit_dimension"
    return rows, ""


def language(profile: str) -> str:
    """The title block's language for a design-rule profile (``ch``, ``de``: German)."""
    return "de" if profile in ("ch", "de") else "en"


def through_word(profile: str) -> str:
    return "durchgehend" if language(profile) == "de" else "through"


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
