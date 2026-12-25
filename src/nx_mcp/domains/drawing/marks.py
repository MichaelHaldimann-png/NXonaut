"""Surface symbols, datum letters and tolerance frames of a one-call drawing (NX-free,
pure), for ``recipe.py``.

The caller names each functional surface by its diameter or face and gives what its function
asks for (``surfaces`` of nx_create_part_drawing); nothing is chosen here. ``plan`` finds the
view that shows a surface best: a cylinder on its outline or a plane edge-on, then a hole
face on, then an open face. ``place`` finds each mark a spot outside the view whose leader
arrives from outside the material and crosses least. Sheet mm.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field

from nx_mcp.domains.drawing import placing
from nx_mcp.domains.drawing.placing import CHAR, ViewPlan

VALUE_HIGH = 7.9  # its value above the foot (middle of the text, NX 2512)
FINISH_HEIGHT = 9.0  # of a surface symbol, foot to bar
# A sheet with a decimal comma is an ISO one; a US part keeps its own standard.
SYMBOL: dict[bool, dict] = {True: {"standard": "iso_21920"}, False: {}}
STUB = 5.0  # the level piece of a leader beside its text
END = 4.0  # an arrow keeps this from the end of its surface
PASSES = 3
MANY = 8  # marks of one view
GRID = 4.0
REACH = 60.0  # a mark stands no farther from its surface
CLEAR = 2.0
APART = 6.0  # between two arrows on one surface
SAME = 1e-3
BEST = {"outline": 0, "edge_on": 0, "circle": 1, "open": 2}
# A tolerance of an axis or median plane: on the outline of a shaft its leader would name
# the surface instead (ISO 1101), and NX has no other place for it there.
DERIVED = ("position", "concentricity", "symmetry")


@dataclass
class Target:
    """Where a leader may end: on a segment, or (``radius``) anywhere on a circle.
    ``out``: the direction out of the material, None for a face seen open."""

    ref: str
    a: list[float]
    b: list[float]
    out: list[float] | None = None
    radius: float = 0.0


@dataclass
class Mark:
    """One symbol; ``call``: its tool and arguments without ``origin``; ``surface``: the
    index of the wanted surface; ``letters``: datums its frame names."""

    kind: str  # finish, datum, frame
    surface: int
    view: str
    tool: str
    call: dict
    targets: list[Target]
    width: float
    height: float
    letters: list[str] = field(default_factory=list)
    shared: bool = False  # a frame ends on the same surface


def name(want: dict) -> str:
    return f"⌀{want['diameter']:g}" if "diameter" in want else str(want["face"])


def finish_text(ra: float, comma: bool) -> str:
    text = f"{ra:g}"
    return text.replace(".", ",") if comma else text


def used_letters(frame: dict) -> list[str]:
    """``["A-B", "C"]`` -> A, B, C."""
    return [letter for datum in frame.get("datums") or [] for letter in datum.split("-")]


# ---- which view shows a surface ----------------------------------------------------------------


def _cylinders(edges: list[dict], diameter: float) -> list[tuple[str, list[Target]]]:
    """Per outside cylinder of ``diameter`` drawn from the side: its two outlines."""
    ends: dict[str, list[dict]] = {}
    for e in edges:
        if "diameter" in e and abs(e["diameter"] - diameter) <= SAME:
            ends.setdefault(e["face"], []).append(e)
    out = []
    for face, rows in ends.items():
        first = rows[0]
        k = 0 if first["orientation"] == "vertical" else 1  # the axis along sheet x or y
        at = sorted(e["center"][k] for e in rows)
        margin = min(max((at[-1] - at[0]) / 10, END), (at[-1] - at[0]) / 3)
        targets = []
        for corner in (first["start"], first["end"]):
            across = corner[1 - k]
            way = 1.0 if across > first["center"][1 - k] else -1.0
            points = [[v, across] if k == 0 else [across, v]
                      for v in (at[0] + margin, at[-1] - margin)]  # fmt: skip
            targets.append(Target(face, points[0], points[1], [0.0, way] if k == 0 else [way, 0.0]))
        out.append((face, targets))
    return out


def _circles(edges: list[dict], diameter: float) -> list[Target]:
    """The full circles of ``diameter``, largest leader freedom: any point of the rim."""
    return [
        Target(e["id"], list(e["center"]), list(e["center"]), None,
               math.dist(e["center"], e["start"]))
        for e in edges
        if placing.closed(e) and abs(2 * e.get("radius", -1.0) - diameter) <= SAME
    ]  # fmt: skip


def _shown(want: dict, view: str, edges: list[dict], faces: dict[str, dict]):
    """``(rank, [targets per surface])`` of a wanted surface in one view, or None."""
    if "diameter" in want:
        turned = _cylinders(edges, want["diameter"])
        if turned:
            return 0, [targets for _face, targets in turned]
        rims = _circles(edges, want["diameter"])
        return (BEST["circle"], [rims]) if rims else None
    row = faces.get(want["face"])
    if row is None or row["seen"] not in BEST:
        return None
    if row["seen"] == "circle":
        rims = _circles(edges, row["diameter"])
        return (BEST["circle"], [rims]) if rims else None
    outs = row.get("out") or [None] * len(row["lines"])
    targets = [Target(row["id"], list(a), list(b), out)
               for (a, b), out in zip(row["lines"], outs, strict=True)]  # fmt: skip
    return BEST[row["seen"]], [targets]


# ---- the marks a drawing gets ------------------------------------------------------------------


def _marks(want, index, view, targets, comma) -> list[Mark]:
    out = []
    if want.get("datum"):
        out.append(Mark("datum", index, view, "nx_create_gdt",
                        {"view": view, "kind": "view_datum_feature", "letter": want["datum"]},
                        targets, 7.0, 7.0))  # fmt: skip
    if want.get("ra") is not None:
        text = finish_text(want["ra"], comma)
        call = {"view": view, "symbol": "surface_finish", "roughness_ra": text, **SYMBOL[comma]}
        if want.get("process"):
            call["process"] = want["process"]
        width = 10 + max(len(text) + 3, len(want.get("process") or "")) * CHAR
        height = FINISH_HEIGHT + 4.0 * bool(want.get("process"))  # the process, over the bar
        out.append(Mark("finish", index, view, "nx_create_drawing_symbol", call, targets,
                        width, height, shared=bool(want.get("geometry"))))  # fmt: skip
    for frame in want.get("geometry") or []:
        text = f"{frame['tolerance']:g}"
        width = 13 + (len(text) + bool(frame.get("zone"))) * CHAR
        width += sum(4 + len(d) * CHAR for d in frame.get("datums") or [])
        out.append(Mark("frame", index, view, "nx_create_gdt",
                        {"view": view, "kind": "view_fcf",
                         "frame": {**frame, "comma": True} if comma else frame},
                        targets, width, 7.0,
                        used_letters(frame)))  # fmt: skip
    return out


def plan(
    surfaces: Sequence[dict], plans: Sequence[ViewPlan], edges: dict[str, list[dict]],
    faces: dict[str, dict[str, dict]], comma: bool,
) -> tuple[list[Mark], list[str]]:  # fmt: skip
    """The marks of all wanted ``surfaces``, datums first, and what cannot be drawn."""
    marks: list[Mark] = []
    problems = []
    for index, want in enumerate(surfaces):
        found = [
            (seen[0], i, p.view, seen[1])
            for i, p in enumerate(plans)
            if (seen := _shown(want, p.view, edges[p.view], faces.get(p.view, {})))
        ]
        if not found:
            problems.append(f"{name(want)}: no view shows this surface, its symbols are missing")
            continue
        rank, _i, view, places = min(found, key=lambda f: f[:3])
        want = dict(want)
        if want.get("datum") and len(places) > 1:
            problems.append(f"{name(want)}: {len(places)} surfaces have this diameter, so datum "
                            f"{want.pop('datum')} is missing: name its face")  # fmt: skip
        frames = want.get("geometry") or []
        axial = [f for f in frames if rank == 0 and places[0][0].radius == 0
                 and len(places[0]) == 2
                 and (f["characteristic"] in DERIVED or f.get("zone"))]  # fmt: skip
        if axial:
            want["geometry"] = [f for f in frames if f not in axial]
            names = ", ".join(f["characteristic"] for f in axial)
            problems.append(f"{name(want)}: {names} belongs to the axis and has no place on the "
                            "outline: use circular_runout or total_runout")  # fmt: skip
        for targets in places:
            marks += _marks(want, index, view, targets, comma)
    known = {m.call["letter"] for m in marks if m.kind == "datum"}
    for mark in [m for m in marks if m.kind == "frame"]:
        missing = [x for x in mark.letters if x not in known]
        if missing:
            marks.remove(mark)
            problems.append(f"{name(surfaces[mark.surface])}: "
                            f"{mark.call['frame']['characteristic']} left out, datum "
                            f"{missing[0]} is not on the drawing")  # fmt: skip
    marks.sort(key=lambda m: m.kind != "datum")
    return marks, list(dict.fromkeys(problems))


def room(marks: Sequence[Mark], view_plan: ViewPlan) -> float:
    """The height of the rows the marks of a view need beside it."""
    mine = [m for m in marks if m.view == view_plan.view]
    if not mine:
        return 0.0
    width = max(view_plan.box[2] - view_plan.box[0], 80.0)
    rows = math.ceil(sum(m.width + STUB + 4 for m in mine) / width)
    return 8.0 + rows * 14.0


def shift(marks: Sequence[Mark], view: str, dx: float, dy: float) -> None:
    done: set[int] = set()  # marks of one surface share their targets
    for target in (t for m in marks if m.view == view for t in m.targets):
        if id(target) not in done:
            done.add(id(target))
            target.a = [target.a[0] + dx, target.a[1] + dy]
            target.b = [target.b[0] + dx, target.b[1] + dy]


# ---- places --------------------------------------------------------------------------------------


@dataclass
class Placed:
    target: Target
    box: list[float]
    arrow: list[float]
    stub: list[float]  # where the leader leaves the text
    cost: float = 0.0


def _arrow(target: Target, stub: Sequence[float]) -> list[float]:
    """The point of ``target`` nearest to ``stub``: where the arrow stands."""
    if target.radius:
        size = math.dist(target.a, stub) or 1.0
        return [target.a[i] + target.radius * (stub[i] - target.a[i]) / size for i in (0, 1)]
    way = [target.b[i] - target.a[i] for i in (0, 1)]
    size = way[0] ** 2 + way[1] ** 2
    if size <= 1e-12:
        return list(target.a)
    f = sum((stub[i] - target.a[i]) * way[i] for i in (0, 1)) / size
    f = min(1.0, max(0.0, f))
    return [target.a[i] + f * way[i] for i in (0, 1)]


def _steep(target: Target, arrow, stub) -> bool:
    """Whether the leader comes from outside the material, not along the surface."""
    if target.out is None:
        return True
    way = [stub[i] - arrow[i] for i in (0, 1)]
    size = math.hypot(*way) or 1.0
    return (way[0] * target.out[0] + way[1] * target.out[1]) / size >= 0.6


def _stubs(mark: Mark, x: float, y: float) -> list[list[float]]:
    """Where the leader of a mark whose box starts at ``x``, ``y`` may bend. A surface
    symbol stands on its leader: from the right it would run up through its own texts."""
    if mark.kind == "finish":
        return [[x - STUB, y]]
    return [[x - STUB, y + mark.height / 2], [x + mark.width + STUB, y + mark.height / 2]]


def _datum_spots(mark: Mark, used: Sequence[Placed]):
    """A datum's letter box stands straight off the surface (NX keeps its leader square):
    points along the surface, each at growing distances."""
    w, h = mark.width, mark.height
    for target in mark.targets:
        r = target.radius
        if target.out is not None:
            ways = [target.out]
        elif r or target.a == target.b:
            ways = [[0.0, -1.0], [0.0, 1.0], [1.0, 0.0], [-1.0, 0.0]]
        else:
            continue
        for way in ways:
            if min(abs(way[0]), abs(way[1])) > SAME:
                continue
            for part in range(1, 12) if target.a != target.b else (6,):
                f = part / 12
                foot = [target.a[i] + f * (target.b[i] - target.a[i]) + r * way[i] for i in (0, 1)]
                for far in range(10, int(REACH), 2):
                    stub = [foot[i] + far * way[i] for i in (0, 1)]
                    # NX draws the line square to the surface and, above or below it, bends
                    # it level into the box on the right (origin = foot + stub, NX 2512).
                    x = stub[0] + STUB if way[1] else stub[0] - w / 2 + way[0] * w / 2
                    y = stub[1] - h / 2
                    crowd = APART * 4 * sum(math.dist(foot, u.arrow) < APART for u in used)
                    # Beside the middle of a surface: its other symbols need room too.
                    yield far + crowd + 4 * min(f, 1 - f), x, y, target, foot, stub


def _near(box: Sequence[float]) -> list[float]:
    """``box`` with the air a leader keeps from it."""
    return [box[0] - 1.0, box[1] - 1.0, box[2] + 1.0, box[3] + 1.0]


def grown(placed: Placed, got: Sequence[float] | None) -> None:
    """Take the size NX drew when it is larger than planned: the next marks keep clear."""
    if got:
        for i in (0, 1):
            more = ((got[i + 2] - got[i]) - (placed.box[i + 2] - placed.box[i])) / 2
            if more > 0:
                placed.box[i] -= more
                placed.box[i + 2] += more


def _side(placed: Placed) -> list[float]:
    """Where the level piece of a leader meets the text."""
    box, stub = placed.box, placed.stub
    return [box[0] if stub[0] < box[0] else box[2], stub[1]]


def place_all(
    marks: Sequence[Mark], outline: Sequence[float], edges: Sequence[tuple],
    taken: Sequence[Sequence[float]], area: Sequence[float],
) -> list[Placed | None]:  # fmt: skip
    """The marks of one view, in the order that gives the tidiest sheet: each at its best
    spot in turn, then each once more now that the others stand, since the first ones did
    not know who comes."""
    turns = [list(range(len(marks)))]
    turns.append(turns[0][::-1])
    for kind in ("frame", "finish"):
        first = [i for i in turns[0] if marks[i].kind == kind]
        turns.append(first + [i for i in turns[0] if i not in first])
    best: tuple[float, list[Placed | None]] | None = None
    if len(marks) > MANY:  # each turn takes its time
        turns = turns[:2]
    for turn in dict.fromkeys(map(tuple, turns)):
        out: list[Placed | None] = [None] * len(marks)
        for _ in range(PASSES):
            before = [p and p.box for p in out]
            for i in turn:
                others = [p for j, p in enumerate(out) if p and j != i]
                out[i] = place(marks[i], outline, edges, taken, others, area) or out[i]
            if [p and p.box for p in out] == before:
                break
        total = sum(p.cost if p else 100 * REACH for p in out)
        if best is None or total < best[0]:
            best = (total, out)
    return best[1] if best else []


def place(
    mark: Mark, outline: Sequence[float], edges: Sequence[tuple], taken: Sequence[Sequence[float]],
    used: Sequence[Placed], area: Sequence[float],
) -> Placed | None:  # fmt: skip
    """The best spot for ``mark`` outside the view's ``outline`` and clear of ``taken``;
    ``edges``: the segments the view draws; ``used``: the marks placed before."""
    w, h = mark.width, mark.height
    blocked = [[b[0] - CLEAR, b[1] - CLEAR, b[2] + CLEAR, b[3] + CLEAR]
               for b in [outline, *taken, *(u.box for u in used)]]  # fmt: skip
    low = [max(area[0], outline[0] - REACH - w), max(area[1], outline[1] - REACH - h)]
    high = [min(area[2] - w, outline[2] + REACH), min(area[3] - h, outline[3] + REACH)]
    spots = list(_datum_spots(mark, used)) if mark.kind == "datum" else []
    for i in range(int((high[1] - low[1]) // GRID) + 1 if high[1] >= low[1] and not spots else 0):
        for j in range(int((high[0] - low[0]) // GRID) + 1 if high[0] >= low[0] else 0):
            x, y = low[0] + j * GRID, low[1] + i * GRID
            for target in mark.targets:
                for stub in _stubs(mark, x, y):
                    arrow = _arrow(target, stub)
                    far = math.dist(arrow, stub)
                    left = stub[0] < x
                    if far > REACH or not _steep(target, arrow, stub):
                        continue
                    if (arrow[0] > stub[0] + CLEAR) if left else (arrow[0] < stub[0] - CLEAR):
                        continue  # the leader would run back under its own text
                    cost = far + 20 * sum(
                        max(0.0, APART - math.dist(arrow, u.arrow)) for u in used)  # fmt: skip
                    right = max(target.a[0], target.b[0])
                    long = right - min(target.a[0], target.b[0])
                    if mark.shared and long > SAME:
                        # Its text stands right of its leader: room for others on the left.
                        cost += 2 * APART * (right - arrow[0]) / long
                    spots.append((cost, x, y, target, arrow, stub))
    spots.sort(key=lambda s: s[:3])
    best: tuple[float, Placed] | None = None
    for cost, x, y, target, arrow, stub in spots:
        if best is not None and cost >= best[0]:
            break
        box = [x, y, x + w, y + h]
        if box[0] < area[0] or box[1] < area[1] or box[2] > area[2] or box[3] > area[3]:
            continue
        if any(placing.overlap(box, b) for b in blocked):
            continue
        # A little short of the arrow: it stands on its own edge.
        end = [arrow[i] + 0.8 * (stub[i] - arrow[i]) / max(math.dist(arrow, stub), 0.8)
               for i in (0, 1)]  # fmt: skip
        edge = [x if stub[0] < x else x + w, stub[1]]
        cost += 20.0 * sum(placing.crosses(end, stub, t) for t in taken)
        # Over a text only when no spot within reach is free of it.
        cost += 4 * REACH * sum(placing.crosses(end, stub, _near(u.box)) for u in used)
        cost += 12.0 * sum(placing._cut(end, stub, a, b) for a, b in edges)
        cost += 60.0 * sum(placing._cut(end, stub, u.arrow, u.stub) for u in used)
        cost += 60.0 * sum(placing._cut(end, stub, u.stub, _side(u)) for u in used)
        whole = _near([min(edge[0], stub[0], x), y, max(edge[0], stub[0], x + w), y + h])
        cost += 4 * REACH * sum(placing.crosses(u.arrow, u.stub, whole) for u in used)
        if best is None or cost < best[0]:
            best = (cost, Placed(target, box, arrow, stub, cost))
    return best[1] if best else None
