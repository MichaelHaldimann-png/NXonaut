"""Whether the texts of a finished sheet can be read, and where to move those that cannot
(NX-free, pure), for ``nx_check_drawing``.

``Label``: a text with the lines NX draws for it, as read back from the sheet. A text must
stand in the middle of its dimension line when it fits there, clear of every other text,
line and drawn edge, inside the frame and out of the title block. ``repair`` finds each bad
text the nearest good place, one after the other, so two of them never take the same one.
Sheet units; ``mm`` is one millimetre in them.
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field, replace

from nx_mcp.domains.drawing.placing import crosses, elbow, overlap

OFF_MM = 0.75  # from the middle of the dimension line
CLEAR_MM = 1.5  # between a text beside its dimension line and the line's end
GAP_MM = 1.0  # from a text to the dimension line under it
OVERSHOOT_MM = 1.5  # an extension line past the dimension line
SHRINK_MM = 0.2  # NX's text boxes touch their neighbours' without a fault
STEP_MM = 4.0
ROWS = 10  # steps a dimension line may move out
RADII = 12  # steps a leader may grow

Point = Sequence[float]
Segment = tuple[Point, Point]


@dataclass
class Span:
    """What a straight dimension measures: ``low``-``high`` along sheet ``axis``; ``feet``:
    where its two extension lines start; ``out``: the side (+1, -1) its line stands on."""

    axis: int
    low: float
    high: float
    feet: tuple[Point, Point]
    out: float


@dataclass
class Label:
    ref: str
    text: str
    center: list[float]
    width: float
    height: float
    angle: float = 0.0  # degrees the text reads along
    origin: list[float] = field(default_factory=lambda: [0.0, 0.0])  # NX's position of it
    span: Span | None = None
    pivot: Point | None = None  # the circle's centre of a radius, diameter or callout
    level: bool = False  # a callout: its text stays level wherever the leader goes
    note: bool = False
    lines: list[Segment] = field(default_factory=list)  # its leader and frame

    def box(self, grow: float = 0.0) -> list[float]:
        """The text in its own directions, about its centre."""
        w, h = self.width / 2 + grow, self.height / 2 + grow
        return [-w, -h, w, h]

    def corners(self) -> list[list[float]]:
        return [turned([x, y], self.angle, self.center)
                for x in self.box()[::2] for y in self.box()[1::2]]  # fmt: skip

    def extent(self) -> list[float]:
        xs, ys = zip(*self.corners(), strict=True)
        return [min(xs), min(ys), max(xs), max(ys)]


@dataclass
class Page:
    """``frame``: the inner frame; ``marks``: the frame's marks that reach into it;
    ``blocks``: tables and other solid areas; ``edges`` and ``circles`` (centre, radius):
    drawn geometry; ``views``: outlines and picture borders."""

    frame: Sequence[float]
    blocks: list[Sequence[float]] = field(default_factory=list)
    edges: list[Segment] = field(default_factory=list)
    circles: list[tuple[Point, float]] = field(default_factory=list)
    views: list[Sequence[float]] = field(default_factory=list)
    marks: list[Segment] = field(default_factory=list)
    mm: float = 1.0


def turned(point: Point, angle: float, about: Point = (0.0, 0.0)) -> list[float]:
    c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    return [about[0] + c * point[0] - s * point[1], about[1] + s * point[0] + c * point[1]]


def _local(label: Label, point: Point) -> list[float]:
    return turned([point[0] - label.center[0], point[1] - label.center[1]], -label.angle)


def reading(angle: float) -> float:
    """The angle a text along ``angle`` reads at: from below or from the right."""
    return (angle + 90 - 1e-6) % 180 - 90


# ---- the lines NX draws for a label ----------------------------------------------------------


def line_at(label: Label, mm: float) -> float:
    """Where the dimension line of a straight dimension stands, across its axis: under the
    text as it reads, or through it when the text does not read along the line."""
    assert label.span is not None
    across = 1 - label.span.axis
    along = abs(label.angle) < 45 if label.span.axis == 0 else abs(label.angle) > 45
    if not along:
        return label.center[across]
    under = label.height / 2 + GAP_MM * mm
    return label.center[across] + (-under if label.span.axis == 0 else under)


def drawn_lines(label: Label, mm: float) -> tuple[list[Segment], list[Segment]]:
    """``(own, line)``: lines its own text may not touch either (extension lines), and the
    dimension line or leader, which belongs beside its text."""
    if label.span is not None:
        span, at = label.span, line_at(label, mm)

        def spot(along: float, across: float) -> Point:
            return (along, across) if span.axis == 0 else (across, along)

        past = at + span.out * OVERSHOOT_MM * mm
        ends = ((span.low, span.feet[0]), (span.high, span.feet[1]))
        own: list[Segment] = [(foot, spot(v, past)) for v, foot in ends]
        return own, [(spot(span.low, at), spot(span.high, at))]
    if label.pivot is not None:
        end: Point = tuple(label.center)
        if label.level:
            end = elbow(label.center, label.width, label.height, label.pivot, mm)
        return [], [(label.pivot, end)]
    return ([], list(label.lines)) if label.note else (list(label.lines), [])


def hits(label: Label, segment: Segment, mm: float) -> bool:
    a, b = (_local(label, p) for p in segment)
    return crosses(a, b, label.box(-SHRINK_MM * mm))


def _on_circle(label: Label, center: Point, radius: float, mm: float) -> bool:
    x, y = (abs(v) for v in _local(label, center))
    _, _, w, h = label.box(-SHRINK_MM * mm)
    near = math.hypot(max(x - w, 0.0), max(y - h, 0.0))
    return near < radius < math.hypot(x + w, y + h)


def touching(a: Label, b: Label, mm: float) -> bool:
    """Whether two texts overlap (separating axes of both)."""
    for one, two in ((a, b), (b, a)):
        points = [_local(one, p) for p in two.corners()]
        box = one.box(-SHRINK_MM * mm)
        for i in (0, 1):
            if max(p[i] for p in points) <= box[i] or min(p[i] for p in points) >= box[i + 2]:
                return False
    return True


# ---- finding ----------------------------------------------------------------------------------


def fits(label: Label, mm: float) -> bool:
    span = label.span
    return span is not None and label.width + 2 * GAP_MM * mm <= span.high - span.low


def off_middle(label: Label, mm: float) -> float:
    """How far a text that fits on its dimension line stands from the line's middle."""
    span = label.span
    if span is None or not fits(label, mm):
        return 0.0
    return abs(label.center[span.axis] - (span.low + span.high) / 2)


def covered(label: Label, labels: Sequence[Label], page: Page) -> list[str]:
    """What lies over the text of ``label``: refs of other labels, ``its own line``, ``the
    part``, ``the frame``."""
    mm, out = page.mm, []
    if any(hits(label, s, mm) for s in drawn_lines(label, mm)[0]):
        out.append("its own line")
    for other in labels:
        if other.ref == label.ref:
            continue
        if touching(label, other, mm) or any(
            hits(label, s, mm) for part in drawn_lines(other, mm) for s in part
        ):
            out.append(other.ref)
    if any(hits(label, s, mm) for s in page.edges) or any(
        _on_circle(label, c, r, mm) for c, r in page.circles
    ):
        out.append("the part")
    if any(hits(label, s, mm) for s in page.marks):
        out.append("the frame")
    return out


def marked(box: Sequence[float], page: Page) -> bool:
    """Whether a mark of the frame lies over the table ``box``."""
    grow = SHRINK_MM * page.mm
    inner = [box[0] + grow, box[1] + grow, box[2] - grow, box[3] - grow]
    return any(crosses(a, b, inner) for a, b in page.marks)


def outside(label: Label, page: Page) -> str:
    """``frame`` or ``table`` when the text leaves the frame or lies in a table."""
    box, frame, tol = label.extent(), page.frame, 1e-6 * page.mm
    if (box[0] < frame[0] - tol or box[1] < frame[1] - tol
            or box[2] > frame[2] + tol or box[3] > frame[3] + tol):  # fmt: skip
        return "frame"
    return "table" if any(overlap(box, b) for b in page.blocks) else ""


def faults(label: Label, labels: Sequence[Label], page: Page) -> list[dict]:
    """What is wrong with one label: rows of ``kind``, ``id``, ``text`` and ``by``."""
    row = {"id": label.ref, "text": label.text}
    out: list[dict] = []
    where = outside(label, page)
    if where:
        out.append({"kind": f"outside_{where}" if where == "frame" else "in_table", **row})
    by = covered(label, labels, page)
    if by:
        out.append({"kind": "covered", **row, "by": by[:5]})
    off = off_middle(label, page.mm)
    if off > OFF_MM * page.mm:
        out.append({"kind": "off_middle", **row, "distance": round(off, 2)})
    return out


# ---- repairing --------------------------------------------------------------------------------


def _moved(label: Label, center: list[float], angle: float | None = None) -> Label:
    """``label`` with its text at ``center``; NX's position turns with the text."""
    angle = label.angle if angle is None else angle
    arm = [label.origin[i] - label.center[i] for i in (0, 1)]
    return replace(label, center=center, angle=angle,
                   origin=turned(arm, angle - label.angle, center))  # fmt: skip


def places(label: Label, page: Page) -> Iterator[Label]:
    """Where the text of ``label`` may go, best first."""
    mm = page.mm
    if label.span is not None:
        span = label.span
        beside = label.width / 2 + CLEAR_MM * mm
        spots = [(span.low + span.high) / 2]
        if not fits(label, mm):
            spots = [span.low - beside, span.high + beside]
        for row in range(ROWS + 1):
            for along in spots:
                center = list(label.center)
                center[span.axis] = along
                center[1 - span.axis] += span.out * row * STEP_MM * mm
                yield _moved(label, center)
    elif label.pivot is not None:
        px, py = label.pivot
        now = math.degrees(math.atan2(label.center[1] - py, label.center[0] - px))
        far = math.dist(label.center, label.pivot)
        spots_ = sorted(
            ((abs(turn) / 15 + step, turn, step) for turn in range(-165, 181, 15)
             for step in range(-2, RADII + 1)),
        )  # fmt: skip
        for _cost, turn, step in spots_:
            reach = far + step * STEP_MM * mm
            if reach <= label.height:
                continue
            center = turned([reach, 0.0], now + turn, label.pivot)
            yield _moved(label, center, label.angle if label.level else reading(now + turn))
    elif label.note:
        steps = range(-RADII, RADII + 1)
        for i, j in sorted(((i, j) for i in steps for j in steps), key=lambda s: math.hypot(*s)):
            yield _moved(label, [label.center[0] + i * STEP_MM * mm,
                                 label.center[1] + j * STEP_MM * mm])  # fmt: skip


def _cost(label: Label, labels: Sequence[Label], page: Page, home: Sequence[bool]) -> int:
    """How many faults a label at this place has or gives others."""
    mm = page.mm
    out = len(covered(label, labels, page)) + 2 * bool(outside(label, page))
    parts = drawn_lines(label, mm)
    out += label.level and any(hits(label, s, mm) for s in parts[1])  # its leader
    out += sum(
        any(hits(o, s, mm) for part in parts for s in part) for o in labels if o.ref != label.ref
    )
    box = label.extent()  # a text outside a view stays outside it
    return out + sum(not was and overlap(box, v) for was, v in zip(home, page.views, strict=True))


def repair(labels: Sequence[Label], page: Page, movable=None) -> list[Label]:
    """The bad labels at better places, in the order to move them; ``movable``: the refs
    that may move (None: all). A label no place improves stays."""
    now = {label.ref: label for label in labels}
    moved: list[str] = []
    # The one off its own line first: it may be what covers the others.
    order = sorted(labels, key=lambda a: -off_middle(a, page.mm))
    for ref in (a.ref for a in order):
        label = now[ref]
        if movable is not None and ref not in movable:
            continue
        if not faults(label, list(now.values()), page):
            continue
        rest = [o for o in now.values() if o.ref != ref]
        box = label.extent()  # a text wholly inside a view may stay there
        home = [v[0] < box[0] and v[1] < box[1] and v[2] > box[2] and v[3] > box[3]
                for v in page.views]  # fmt: skip
        here = _cost(label, rest, page, home) + (off_middle(label, page.mm) > OFF_MM * page.mm)
        best: tuple[int, Label] | None = None
        for place in places(label, page):
            cost = _cost(place, rest, page, home)
            if cost < (best[0] if best else here):
                best = (cost, place)
                if cost == 0:
                    break
        if best is not None:
            now[ref] = best[1]
            moved.append(ref)
    return [now[ref] for ref in moved]
