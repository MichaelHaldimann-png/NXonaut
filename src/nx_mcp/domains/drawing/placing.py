"""Where the dimensions of a one-call drawing go (NX-free, pure), for ``recipe.py``.

Each view's straight dimensions stand in stacks outside its outline, shortest nearest
(ISO 129-1): lengths above, heights beside, shaft diameters at the shaft's ends. A side
that faces another view stays free when the opposite one is. A stack too tall for the
sheet becomes one row of ordinates. A text longer than its dimension line goes past the
line's end, where no extension line of the stack runs. Hole and arc sizes get a free place
around the view, circles about one centre at different angles.

``ViewPlan`` holds what one view gets; ``shift`` moves it with its view, ``origins`` gives
the text points. All coordinates are sheet mm; text sizes are estimates for 3.5 mm letters.
The points are the middles of the texts; NX takes a text's top left corner (``corner``).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from nx_mcp.domains.drawing import auto_dimensions, worth

FIRST = 10.0  # from the outline to the first dimension line
STEP = 8.0  # between dimension lines
TOLERANCE_STEP = 10.0  # when a line carries two-line deviations
CHAR = 2.7  # Arial 3.5 mm high, measured on NX 2512 sheets
ROUND_SIGN = 0.9  # a diameter sign is that much wider
SMALL_CHAR = 2.5  # of two deviations over each other: some parts draw them full height
FIT_GAP = 3.6  # NX's space between a size and its fit class
DEVIATIONS = 1.7 + 6 * SMALL_CHAR  # "+0,021" with the space before it
LETTER = 3.5
TEXT_HEIGHT = 5.0
CLEAR = 2.0
STUB = 5.0  # a callout's line under its text goes that far past it
UNDER = 1.0  # and stands that far below it
ROW = 18.0  # room of an ordinate row
RADIAL_ROOM = 16.0  # around a view with hole or arc sizes
PLAIN_ROOM = 6.0
MAX_ROWS = 8  # a taller stack is hard to read: ordinates
MAX_POINTS = auto_dimensions.MAX_POINTS
MAX_TURNED = 20  # diameters of one side view
SAME = 1e-3
ANGLES = (45, 135, 225, 315, 30, 150, 210, 330, 60, 120, 240, 300, 15, 165, 195, 345)
SIDES = ("top", "bottom", "left", "right")

Box = Sequence[float]


@dataclass
class Line:
    """One straight dimension in a stack. ``low``-``high``: its ends along the stack."""

    arguments: dict
    side: str
    low: float
    high: float
    text: float  # length of its text
    datum: bool = False  # measured from ``low``: nothing of the stack lies below it
    wide: bool = False  # two-line deviations
    count: int = 1
    feature: str = ""
    prefix: str = ""
    display: str = ""


@dataclass
class Circle:
    """``angles``: the directions (degrees) its leader may take."""

    ref: str
    center: list[float]
    radius: float
    angles: Sequence[float] = ANGLES


@dataclass
class Radial:
    """One hole or arc size; the leader may go to any of ``circles``. ``prefix``: only
    the slanted size of a pitch circle has one; ``arguments`` name both its circles."""

    arguments: dict
    circles: list[Circle]
    text: float
    count: int = 1
    threaded: bool = False
    prefix: str = ""


@dataclass
class ViewPlan:
    view: str
    box: list[float]  # the outline
    lines: list[Line] = field(default_factory=list)
    radials: list[Radial] = field(default_factory=list)
    ordinates: list[dict] = field(default_factory=list)  # nx_create_drawing_dimension calls
    pitches: list[list[str]] = field(default_factory=list)  # hole edges on a pitch circle
    axes: list[list[str]] = field(default_factory=list)  # end edges and faces of a shaft
    left_out: int = 0
    skipped: set[tuple[str, float]] = field(default_factory=set)  # sizes not worth one
    simplified: bool = False  # only bores, distances and outer sizes (``worth.py``)
    moved: tuple[float, float] = (0.0, 0.0)  # with its view, since the edges were read
    mark_room: float = 0.0  # height of its symbols and tolerance frames (``marks.py``)
    gap: dict[str, float] = field(default_factory=dict)  # side: its first line this far out
    below: float = 0.0  # room under it for section views

    def side(self, name: str) -> list[Line]:
        return [line for line in self.lines if line.side == name]


# ---- reading the edges -----------------------------------------------------------------------


def outline(edges: list[dict], bounds: Box) -> list[float]:
    """The extent of the drawn edges; the view border when there are none."""
    xs, ys = [], []
    for e in edges:
        points = [e["start"], e["end"]]
        if e["type"] == "circle":
            r = math.dist(e["center"], e["start"])
            points += [[e["center"][0] - r, e["center"][1] - r],
                       [e["center"][0] + r, e["center"][1] + r]]  # fmt: skip
        xs += [min(max(p[0], bounds[0]), bounds[2]) for p in points]
        ys += [min(max(p[1], bounds[1]), bounds[3]) for p in points]
    return [min(xs), min(ys), max(xs), max(ys)] if xs else [float(v) for v in bounds]


def closed(edge: dict) -> bool:
    return edge["type"] == "circle" and math.dist(edge["start"], edge["end"]) <= 1e-6


def pitch_circles(edges: list[dict]) -> list[dict]:
    """Equal holes evenly spaced about the centre of another circle: ``edges`` (in turn
    around it), ``middle`` (that circle), ``center``, ``radius`` (sheet mm). Their positions are given by the pitch
    circle, not one by one."""
    circles = [e for e in edges if closed(e) and "radius" in e]
    groups: dict[tuple, list[dict]] = {}
    for e in circles:
        key = (round(e["radius"], 4), bool(e.get("threaded")))
        row = groups.setdefault(key, [])
        if all(math.dist(e["center"], o["center"]) > SAME for o in row):
            row.append(e)
    out: list[dict[str, Any]] = []
    for key, holes in groups.items():
        for middle in circles:
            if round(middle["radius"], 4) == key[0]:
                continue
            c = middle["center"]
            rings: dict[float, list[dict]] = {}
            for h in holes:
                rings.setdefault(round(math.dist(h["center"], c), 2), []).append(h)
            for radius, ring in rings.items():
                if radius <= SAME or len(ring) < 3 or any(ring == o["edges"] for o in out):
                    continue

                def angle(h, c=c):
                    return math.atan2(h["center"][1] - c[1], h["center"][0] - c[0]) % math.tau

                ring.sort(key=angle)
                turns = [
                    (angle(b) - angle(a)) % math.tau
                    for a, b in zip(ring, ring[1:] + ring[:1], strict=True)
                ]
                if max(turns) - min(turns) <= 0.01 and not any(
                    h in o["edges"] for h in ring for o in out
                ):
                    out.append({"edges": ring, "middle": middle, "center": c, "radius": radius})
    return out


def _wanted(kind: str, value: float, feature: str, tolerances: list[dict]) -> dict | None:
    key = "diameter" if kind == "diameter" else "length"
    for want in tolerances:
        if key in want and abs(want[key] - value) <= SAME:
            fit = str(want.get("fit") or "")[:1]
            if fit and feature == "keyway":  # its length or place: a fit is for its width
                continue
            if not (fit.isupper() and feature == "shaft" or fit.islower() and feature == "bore"):
                return want
    return None


def even(want: dict) -> bool:
    """±x: also when both deviations were given, +x and -x."""
    return "lower" not in want or abs(want["upper"] + want["lower"]) <= 1e-9


def _text(value: float, sign: str, want: dict | None, room: float) -> tuple[float, bool, str]:
    """``(text length, two lines, fit display)``: the deviations only where they fit."""
    size = len(f"{sign}{value:.6g}") * CHAR + ROUND_SIGN * ("⌀" in sign)
    if want is None:
        return size, False, ""
    if want.get("fit"):
        size += FIT_GAP + len(want["fit"]) * CHAR
        full = size + DEVIATIONS
        if full + CLEAR <= room:
            return full, True, "symbol_and_deviations"
        return size, False, "symbol"
    if even(want):
        return size + len(f" ±{want['upper']:g}") * CHAR, False, ""
    signs = [f" {want[k]:+g}" for k in ("upper", "lower")]
    return size + max(map(len, signs)) * SMALL_CHAR, True, ""


# ---- planning one view -------------------------------------------------------------------------


def _stack(plan, points, horizontal, side, scale, tolerances):
    """Dimensions from the first of ``points`` (id, coordinate) to each of the others."""
    datum = points[0]
    for ref, at in points[1:]:
        value = (at - datum[1]) / scale
        length, wide, _ = _text(
            value, "", _wanted("linear", value, "", tolerances), at - datum[1]
        )  # fmt: skip
        plan.lines.append(Line(
            {"view": plan.view, "kind": "linear", "first": datum[0], "second": ref,
             "orientation": "horizontal" if horizontal else "vertical"},
            side, datum[1], at, length, datum=True, wide=wide,
        ))  # fmt: skip


def _pitch(plan, found, free, scale, tolerances):
    """The pitch circle's diameter between two opposite holes, or for an odd count its
    radius from the centre circle to a hole: in a stack when the two lie in line with the
    sheet, else slanted."""
    ring, count = found["edges"], len(found["edges"])
    if count % 2:
        value, prefix = found["radius"] / scale, "R"
        pairs = [(found["middle"], h) for h in ring]
        length, wide = _text(value, "R", None, 1e9)[:2]
    else:
        value, prefix = 2 * found["radius"] / scale, "<O>"
        pairs = [(ring[i], ring[i + count // 2]) for i in range(count // 2)]
        want = _wanted("diameter", value, "", tolerances)
        length, wide = _text(value, "⌀", want, 1e9)[:2]
    for k, side in ((0, free["x"]), (1, free["y"])):
        for a, b in pairs:
            if abs(a["center"][1 - k] - b["center"][1 - k]) <= SAME:
                low, high = sorted((a["center"][k], b["center"][k]))
                plan.lines.append(Line(
                    {"view": plan.view, "kind": "linear", "first": a["id"], "second": b["id"],
                     "orientation": "vertical" if k else "horizontal"},
                    side, low, high, length, wide=wide, prefix=prefix,
                ))  # fmt: skip
                return
    a, b = pairs[0]
    call = {"view": plan.view, "kind": "linear", "first": a["id"], "second": b["id"],
            "orientation": "aligned"}  # fmt: skip
    along = _direction(found["center"], b["center"])
    angles = (along,) if count % 2 else (along, along + 180)
    middle = Circle(a["id"], list(found["center"]), found["radius"], angles)
    plan.radials.append(Radial(call, [middle], length, prefix=prefix))


def _direction(a, b) -> float:
    return math.degrees(math.atan2(b[1] - a[1], b[0] - a[0]))


def _circle(edge: dict) -> Circle:
    """A circle row; the leader of an arc goes through the arc."""
    center = list(edge["center"])
    out = Circle(edge["id"], center, math.dist(center, edge["start"]))
    if not closed(edge):
        middle = [(edge["start"][i] + edge["end"][i]) / 2 for i in (0, 1)]
        if math.dist(middle, center) > SAME and not edge.get("eye"):  # a diameter: any way
            along = _direction(center, middle)
            out.angles = (along, along + 15, along - 15)
    return out


def turned_edges(edges: list[dict], faced=frozenset()) -> list[dict]:
    """One end edge per outside cylinder drawn from the side (rows with ``diameter`` and
    ``face``), smallest diameter first; the end farther from the shaft's middle, so its
    dimension goes to that side. Equal diameters at one side are given once. ``faced``:
    diameters another view gives."""
    rows = [e for e in edges if "diameter" in e and round(e["diameter"], 4) not in faced]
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


def _shaft(plan, edges, faced, scale, tolerances):
    turned = turned_edges(edges, faced)
    plan.left_out += max(0, len(turned) - MAX_TURNED)
    for edge in turned[:MAX_TURNED]:
        upright = edge["orientation"] == "vertical"  # the end's line: the shaft lies flat
        k = 0 if upright else 1
        after = edge["center"][k] >= (plan.box[k] + plan.box[k + 2]) / 2
        side = ("right" if after else "left") if upright else ("top" if after else "bottom")
        half = edge["diameter"] * scale / 2
        at = edge["center"][1 - k]
        want = _wanted("diameter", edge["diameter"], "shaft", tolerances)
        length, wide, display = _text(edge["diameter"], "⌀", want, 2 * half)
        plan.lines.append(Line(
            {"view": plan.view, "kind": "diameter", "first": edge["id"]},
            side, at - half, at + half, length, wide=wide, feature="shaft", display=display,
        ))  # fmt: skip
    # One axis per line the ends stand on: its outermost ends, then its faces.
    rows: dict[tuple, list[dict]] = {}
    for edge in (e for e in edges if "diameter" in e):
        k = 0 if edge["orientation"] == "vertical" else 1
        rows.setdefault((k, round(edge["center"][1 - k], 2)), []).append(edge)
    for (k, _), found in rows.items():
        found.sort(key=lambda e, k=k: e["center"][k])
        faces = list(dict.fromkeys(e["face"] for e in found))
        plan.axes.append([found[0]["id"], found[-1]["id"], *faces])


def plan_view(
    view: str, bounds: Box, edges: list[dict], scale: float, axes=(True, True), *,
    faced=frozenset(), tolerances: Sequence[dict] = (), blocked: Sequence[str] = (),
    near: float = 0.0,
) -> ViewPlan:  # fmt: skip
    """What one view gets. ``edges``: nx_list_view_edges rows; ``axes``: whether it gives
    x and y positions (a view that shows holes face on gives both); ``blocked``: its sides
    another view stands at; ``scale``: sheet mm per part unit; ``near``: positions closer
    than this on the sheet are one."""
    plan = ViewPlan(view, outline(edges, bounds))
    chosen = worth.choose(edges, bounds)
    plan.skipped, plan.simplified = chosen.left, chosen.simplified
    wants = list(tolerances)
    free = {
        "x": "bottom" if "top" in blocked and "bottom" not in blocked else "top",
        "y": "left" if "right" in blocked and "left" not in blocked else "right",
    }
    pitched = pitch_circles(chosen.sizes)
    on_pitch = {h["id"] for p in pitched for h in p["edges"]}
    rows = [(e["id"], {**e, "closed": closed(e)}) for e in chosen.positions]
    todo = auto_dimensions.plan([r for r in rows if r[0] not in on_pitch], ("positions",))
    if any(closed(e) for e in edges):
        axes = (True, True)
    for name, wanted, horizontal in (("x", axes[0], True), ("y", axes[1], False)):
        points = worth.merged(todo[name], chosen.positions, near)
        if not wanted or len(points) < 2:
            continue
        if len(points) - 1 > MAX_ROWS:
            _ordinates(plan, points, horizontal)
        else:
            _stack(plan, points, horizontal, free[name], scale, wants)
    for found in pitched:
        plan.pitches.append([h["id"] for h in found["edges"]])
        _pitch(plan, found, free, scale, wants)
    sizes: dict[tuple, list[dict]] = {}
    for e in chosen.sizes:
        if e["type"] == "circle" and "radius" in e:
            key = (closed(e) or bool(e.get("eye")), round(e["radius"], 4), bool(e.get("threaded")))
            sizes.setdefault(key, []).append(e)
    for (whole, radius, threaded), same in sorted(
        sizes.items(), key=lambda s: (not s[0][0], -s[0][1], s[0][2])
    ):
        places = [f for i, f in enumerate(same)
                  if all(math.dist(f["center"], o["center"]) > SAME for o in same[:i])]  # fmt: skip
        kind = "diameter" if whole else "radius"
        value = 2 * radius if whole else radius
        sign = ("⌀" if whole else "R") if len(places) == 1 or not whole else f"{len(places)}× ⌀"
        length, _, _ = _text(value, sign, _wanted(kind, value, "", wants) if whole else None, 1e9)
        plan.radials.append(Radial(
            {"view": view, "kind": kind},
            [_circle(f) for f in places],
            length + (12 * CHAR if threaded else 0), count=len(places) if whole else 1,
            threaded=threaded and whole,
        ))  # fmt: skip
    _shaft(plan, edges, faced, scale, wants)
    return plan


def _ordinates(plan: ViewPlan, points, horizontal: bool) -> None:
    refs = [p[0] for p in points[:MAX_POINTS]]
    plan.left_out += len(points) - len(refs)
    plan.ordinates.append(
        {"view": plan.view, "kind": "ordinate", "datum": refs[0], "objects": refs[1:],
         "direction": "horizontal" if horizontal else "vertical"}
    )  # fmt: skip


def flatten(plan: ViewPlan, side: str) -> bool:
    """Turn the lengths of a stack into one row of ordinates; False when it has too few."""
    rows = [n for n in plan.side(side) if n.datum]
    if len(rows) < 3:
        return False
    first = rows[0].arguments
    points = [(first["first"], 0.0)] + [(n.arguments["second"], 0.0) for n in rows]
    plan.lines = [n for n in plan.lines if n not in rows]
    _ordinates(plan, points, first["orientation"] == "horizontal")
    return True


# ---- room and position on the sheet -----------------------------------------------------------


def _ordered(plan: ViewPlan, side: str) -> list[Line]:
    return sorted(plan.side(side), key=lambda n: (n.high - n.low, n.low))


def _offsets(plan: ViewPlan, side: str) -> list[float]:
    out: list[float] = []
    at = max(FIRST, plan.gap.get(side, 0.0))
    for line in _ordered(plan, side):
        at += (TOLERANCE_STEP if line.wide else STEP) if out else 0.0
        out.append(at)
    return out


def rooms(plan: ViewPlan) -> dict[str, float]:
    """Clear space the view's dimensions need at each side of its outline."""
    out = {}
    for side in SIDES:
        offsets = _offsets(plan, side)
        need = offsets[-1] + TEXT_HEIGHT if offsets else max(PLAIN_ROOM, plan.gap.get(side, 0.0))
        if any((c["direction"] == "horizontal") == (side == "top") and side in ("top", "left")
               for c in plan.ordinates):  # fmt: skip
            need += ROW
        out[side] = max(need, RADIAL_ROOM) if plan.radials and not offsets else need
    if plan.mark_room:
        out["bottom" if plan.side("top") or not plan.side("bottom") else "top"] += plan.mark_room
    out["bottom"] += plan.below
    return out


def extent(plans: Sequence[ViewPlan]) -> list[float]:
    """The views with the room for their dimensions."""
    boxes = []
    for plan in plans:
        need, b = rooms(plan), plan.box
        boxes.append([b[0] - need["left"], b[1] - need["bottom"],
                      b[2] + need["right"], b[3] + need["top"]])  # fmt: skip
    return [min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes)]  # fmt: skip


def arrange(plans: Sequence[ViewPlan], areas: Sequence[Box]) -> tuple[list[float], bool]:
    """``(shift, fits)``: how far to move the views together so they stand centred, with
    their dimensions, in the best of the free ``areas``. Stacks that make them too large
    become ordinates first."""
    while True:
        box = extent(plans)
        spare = [
            (min((a[2] - a[0]) - (box[2] - box[0]), (a[3] - a[1]) - (box[3] - box[1])), a)
            for a in areas
        ]
        room, area = max(spare, key=lambda s: s[0])
        if room >= 0:
            break
        tall = (box[3] - box[1]) > (area[3] - area[1])
        sides = ("top", "bottom") if tall else ("left", "right")
        stacks = [(len(p.side(s)), i, s) for i, p in enumerate(plans) for s in sides]
        for _count, i, side in sorted(stacks, reverse=True):
            if flatten(plans[i], side):
                break
        else:
            break
    shift = [(area[i] + area[i + 2] - box[i] - box[i + 2]) / 2 for i in (0, 1)]
    return shift, room >= 0


def shift(plan: ViewPlan, dx: float, dy: float) -> None:
    """Move the plan with its view."""
    plan.moved = (plan.moved[0] + dx, plan.moved[1] + dy)
    plan.box = [plan.box[0] + dx, plan.box[1] + dy, plan.box[2] + dx, plan.box[3] + dy]
    for line in plan.lines:
        d = dx if line.side in ("top", "bottom") else dy
        line.low, line.high = line.low + d, line.high + d
    for radial in plan.radials:
        for circle in radial.circles:
            circle.center = [circle.center[0] + dx, circle.center[1] + dy]


# ---- text points --------------------------------------------------------------------------------


def overlap(a: Box, b: Box) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def around(point: Sequence[float], width: float, height: float) -> list[float]:
    return [point[0] - width / 2, point[1] - height / 2, point[0] + width / 2,
            point[1] + height / 2]  # fmt: skip


def corner(point: Sequence[float], width: float, angle: float = 0.0) -> list[float]:
    """The origin NX needs for a text of ``width`` whose middle is ``point`` and that reads
    along ``angle`` (degrees): its top left corner, turned with the text (seen on NX 2512)."""
    turn = math.radians((angle + 90 - 1e-6) % 180 - 90)  # read from below or from the right
    along, up = (math.cos(turn), math.sin(turn)), (-math.sin(turn), math.cos(turn))
    return [round(point[i] - along[i] * width / 2 + up[i] * LETTER / 2, 3) for i in (0, 1)]


def crosses(a: Sequence[float], b: Sequence[float], box: Box) -> bool:
    """Whether the segment ``a``-``b`` passes through ``box``."""
    low, high = 0.0, 1.0
    for i in (0, 1):
        d = b[i] - a[i]
        if abs(d) < 1e-9:
            if not box[i] < a[i] < box[i + 2]:
                return False
            continue
        t = sorted(((box[i] - a[i]) / d, (box[i + 2] - a[i]) / d))
        low, high = max(low, t[0]), min(high, t[1])
    return low < high


def stacked(plan: ViewPlan, taken: list[list[float]]) -> list[tuple[Line, list[float]]]:
    """Each straight dimension with its text point; ``taken`` grows by the stacks."""
    out = []
    for side in SIDES:
        lines = _ordered(plan, side)
        flat = side in ("top", "bottom")
        away = 1.0 if side in ("top", "right") else -1.0
        edge = plan.box[{"left": 0, "bottom": 1, "right": 2, "top": 3}[side]]
        for i, (line, offset) in enumerate(zip(lines, _offsets(plan, side), strict=True)):
            at = edge + away * offset
            along = (line.low + line.high) / 2
            if line.text + CLEAR > line.high - line.low:
                # Past the end: no extension line of a longer dimension may run through it.
                ends = [n.low for n in lines[i:]]
                low = line.low if line.datum else min(ends)
                below = [e for e in ends if low - CLEAR - line.text - CLEAR < e < low]
                low = min([low, *below]) if below else low
                along = low - CLEAR - line.text / 2
            point = [along, at] if flat else [at, along]
            out.append((line, [round(v, 3) for v in point]))
            size = (line.text, TEXT_HEIGHT) if flat else (TEXT_HEIGHT, line.text)
            taken.append(around(point, *size))
            band = sorted((edge, at))
            taken.append([line.low, band[0], line.high, band[1]] if flat else
                         [band[0], line.low, band[1], line.high])  # fmt: skip
    return out


def elbow(center: Sequence[float], width: float, height: float, mm: float = 1.0) -> list[float]:
    """Where the leader of a level callout leaves the line under its text: at the left end,
    also when the hole lies to the right of the text (NX 2512, three sheets)."""
    return [center[0] - width / 2 - STUB * mm, center[1] - height / 2 - UNDER * mm]


def radial_points(
    plan: ViewPlan, taken: list[list[float]], area: Box
) -> list[tuple[Radial, str, list[float]]]:
    """Each hole and arc size with the circle it names and its text point: outside the
    view, clear of ``taken`` (which grows), with the shortest leader that crosses least."""
    used: list[tuple[list[float], float]] = []  # centres and directions of the ones placed
    leaders: list[tuple[list[float], list[float]]] = []
    every = [c for r in plan.radials for c in r.circles if not r.prefix]
    out: list[tuple[Radial, str, list[float]]] = []
    for radial in plan.radials:
        best: tuple[float, Circle, list[float], float] | None = None
        for circle in radial.circles:
            center = circle.center
            others = [around(c.center, 2 * c.radius, 2 * c.radius) for c in every
                      if math.dist(c.center, center) > c.radius]  # fmt: skip
            for angle in circle.angles:
                if any(math.dist(c, center) <= SAME and
                       min((angle - a) % 180, (a - angle) % 180) < 25 for c, a in used):  # fmt: skip
                    continue  # two diameters of one centre nearly on one line
                size = _room(radial, angle)
                point = _free(center, angle, circle.radius, size, plan.box, taken, area)
                if point is None:
                    continue
                end = point
                cost = math.dist(center, point)
                if radial.threaded:
                    end = elbow(point, radial.text, LETTER)
                    text = around(point, radial.text, LETTER + CLEAR)
                    cost += 200.0 * crosses(center, end, text)  # through its own text
                cost += 30.0 * sum(crosses(center, end, o) for o in others)
                cost += 40.0 * sum(crosses(center, end, t) for t in taken)
                cost += 60.0 * sum(_cut(center, end, *seen) for seen in leaders)
                if best is None or cost < best[0] - 1e-9:
                    best = (cost, circle, point, angle)
        if best is None:  # no free place: NX's own default
            out.append((radial, radial.circles[0].ref, []))
            continue
        _cost, circle, point, angle = best
        used.append((circle.center, angle))
        end = elbow(point, radial.text, LETTER) if radial.threaded else point
        leaders.append((circle.center, end))
        taken.append(around(point, *_room(radial, angle)))
        out.append((radial, circle.ref, [round(v, 3) for v in point]))
    return out


def reads_along(radial: Radial, ref: str, point: Sequence[float]) -> float:
    """The angle a placed size's text reads along: its leader's; a callout's is level."""
    if radial.threaded:
        return 0.0
    return _direction(next(c.center for c in radial.circles if c.ref == ref), point)


def _room(radial: Radial, angle: float) -> tuple[float, float]:
    """The clear space of a size's text when its leader runs along ``angle``."""
    width, height = radial.text + 6, TEXT_HEIGHT + 3
    turn = 0.0 if radial.threaded else math.radians(angle)
    c, s = abs(math.cos(turn)), abs(math.sin(turn))
    return width * c + height * s, width * s + height * c


def _free(center, angle, radius, size, outline, taken, area) -> list[float] | None:
    """The nearest text point from ``center`` along ``angle`` outside the ``outline`` and
    clear of ``taken``; None when there is none on the sheet."""
    way = [math.cos(math.radians(angle)), math.sin(math.radians(angle))]
    far = max(radius, 1.0)
    while True:
        far += 4.0
        point = [center[0] + way[0] * far, center[1] + way[1] * far]
        box = around(point, *size)
        if box[0] < area[0] or box[1] < area[1] or box[2] > area[2] or box[3] > area[3]:
            return None
        if not overlap(box, outline) and not any(overlap(box, t) for t in taken):
            return point


def _cut(a, b, c, d) -> bool:
    """Whether segments ``a``-``b`` and ``c``-``d`` cross."""

    def turn(p, q, r):
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    return turn(a, b, c) * turn(a, b, d) < 0 and turn(c, d, a) * turn(c, d, b) < 0
