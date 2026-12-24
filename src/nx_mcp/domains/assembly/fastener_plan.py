"""Which fastener fits a hole: pure planning for ``nx_create_fasteners`` (no NX).

The NX side (``fasteners.py``) describes the coaxial holes of an assembly as
:class:`Layer` rows along one axis (mm, ascending coordinate ``t``). :func:`plan` follows
the holes that touch each other from the picked one, and returns a :class:`Joint`:

- size: every hole must be an ISO 273 clearance hole of it; the hole farthest from the head
  may be its tap drill or thread (then the screw goes into it and there is no nut). A
  diameter that reads both ways (17.5: M16 clearance, M20 tap drill) is settled by the
  other holes, else by the closest nominal diameter;
- head side: opposite a threaded hole, at a counterbore, else on the picked part's outer
  side, else upwards; ``flip`` takes the other side;
- length: the shortest preferred length that holds. With a nut two thread pitches stick
  out; in a threaded hole one diameter engages and a blind one keeps a pitch of clearance.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from nx_mcp.domains.assembly import standard_parts as std

TOUCH = 0.05  # mm: holes of clamped parts meet within this
SIZES = tuple(std.PITCH)
# ISO 273 clearance holes: fine and coarse series (medium: std.CLEARANCE).
FINE = {"M3": 3.2, "M4": 4.3, "M5": 5.3, "M6": 6.4, "M8": 8.4, "M10": 10.5, "M12": 13,
        "M16": 17, "M20": 21}  # fmt: skip
COARSE = {"M3": 3.6, "M4": 4.8, "M5": 5.8, "M6": 7, "M8": 10, "M10": 12, "M12": 14.5,
          "M16": 18.5, "M20": 24}  # fmt: skip
WASHERS = ("auto", "none", "head", "nut", "both")


class Refused(Exception):
    """No fastener fits; ``field`` is the argument to change."""

    def __init__(self, message: str, *, field: str = "/holes", hint: str | None = None):
        super().__init__(message)
        self.field, self.hint = field, hint


@dataclass(frozen=True)
class Layer:
    """One cylindrical hole from ``lo`` to ``hi`` along the axis. ``seat_lo``/``seat_hi``: the
    planar face around that end that looks away from the hole (None: blind or not flat)."""

    owner: int
    lo: float
    hi: float
    diameter: float
    seat_lo: Any = None
    seat_hi: Any = None
    face: Any = None


@dataclass(frozen=True)
class Joint:
    """One planned fastener set. ``up``: +1 when the head is at the high end of the axis."""

    size: str
    length: float
    up: int
    core: tuple[Layer, ...]  # head side first; the threaded hole, if any, last
    threaded: bool
    head_washer: bool
    nut_washer: bool
    grip: float  # clamped thickness, washers not included
    engagement: float  # thread length in the nut or the threaded hole
    notes: tuple[str, ...] = field(default=())

    @property
    def head_seat(self) -> float:
        return self.core[0].hi if self.up > 0 else self.core[0].lo

    @property
    def nut_seat(self) -> float:
        return self.core[-1].lo if self.up > 0 else self.core[-1].hi


def chain(layers: list[Layer], picked: Layer) -> list[Layer]:
    """The holes that touch ``picked`` and each other end to end, ascending."""
    found = [picked]
    rest = [x for x in _distinct(layers) if not _same(x, picked)]
    lo, hi = picked.lo, picked.hi
    while True:
        above = [x for x in rest if abs(x.lo - hi) <= TOUCH]
        below = [x for x in rest if abs(x.hi - lo) <= TOUCH]
        if not above and not below:
            break
        for near, at_top in ((above, True), (below, False)):
            if not near:
                continue
            if len({x.owner for x in near}) > 1:
                raise Refused("Two parts have a hole at the same place on this axis",
                              hint="Check the parts for overlap with nx_check_interference")  # fmt: skip
            step = min(near, key=lambda x: x.diameter)
            rest.remove(step)
            found.insert(len(found) if at_top else 0, step)
            lo, hi = min(lo, step.lo), max(hi, step.hi)
    return found


def _same(a: Layer, b: Layer) -> bool:
    return (
        a.owner == b.owner
        and abs(a.lo - b.lo) <= TOUCH
        and abs(a.hi - b.hi) <= TOUCH
        and abs(a.diameter - b.diameter) <= 1e-3
    )


def _distinct(layers) -> list[Layer]:
    """Without the second half of a hole NX splits into two faces."""
    out: list[Layer] = []
    for x in layers:
        if not any(_same(x, y) for y in out):
            out.append(x)
    return out


def is_thread(size: str, diameter: float) -> bool:
    """Whether ``diameter`` is the thread's minor diameter or its tap drill."""
    d, p = float(size[1:]), std.PITCH[size]
    return d - 1.0825 * p - 0.05 <= diameter <= d - p + 0.15


def is_clearance(size: str, diameter: float, given: bool = False) -> bool:
    """An ISO 273 hole of ``size``; for a size the caller chose (``given``), any hole the
    shank passes and the head still covers."""
    if given:
        return float(size[1:]) + 0.1 <= diameter <= COARSE[size] + 0.1 * float(size[1:])
    return FINE[size] - 0.01 <= diameter <= COARSE[size] + 0.01


def _fits(size: str, holes: list[Layer], given: bool):
    """``(core, threaded, deviation)`` of the holes head side first, else None. A bigger hole
    of the same part at either end is a counterbore: the head or nut sits on its floor."""
    core = list(holes)
    for end in (0, -1):
        while len(core) > 1:
            outer, inner = core[end], core[1 if end == 0 else -2]
            if outer.owner == inner.owner and outer.diameter > inner.diameter + 0.1 and (
                not is_clearance(size, outer.diameter, given)
            ):  # fmt: skip
                core.pop(end)
            else:
                break
    threaded = len(core) > 1 and is_thread(size, core[-1].diameter)
    clear = core[:-1] if threaded else core
    if not all(is_clearance(size, x.diameter, given) for x in clear):
        return None
    deviation = sum(abs(x.diameter - std.CLEARANCE[size]) for x in clear)
    if threaded:
        deviation += abs(core[-1].diameter - (float(size[1:]) - std.PITCH[size]))
    return tuple(core), threaded, deviation


def _bore(holes: list[Layer], core: tuple[Layer, ...], end: int) -> float | None:
    """The diameter of the counterbore next to the core at the head (0) or nut (-1) end."""
    if holes[end] is core[end]:
        return None
    beside = holes.index(core[0]) - 1 if end == 0 else holes.index(core[-1]) + 1
    return holes[beside].diameter


def head_size(standard: str, size: str) -> float:
    """The room a head needs: its diameter, a hexagon's width across corners."""
    dims = std.dimensions(standard, size, 10.0)
    return float(dims.get("head_diameter") or dims["width_across_corners"])


def _seat(layer: Layer, up: int):
    return layer.seat_hi if up > 0 else layer.seat_lo


def plan(
    layers: list[Layer],
    picked: Layer,
    *,
    standard: str = "ISO 4762",
    size: str | None = None,
    length: float | None = None,
    washers: str = "auto",
    flip: bool = False,
) -> Joint:
    """The fastener set for ``picked`` and the holes in line with it (module doc)."""
    holes = chain(layers, picked)
    text = ", ".join(f"{x.diameter:g}" for x in holes)
    options = []
    for m in [size] if size else SIZES:
        for up in (1, -1):
            ordered = holes[::-1] if up > 0 else holes
            fit = _fits(m, ordered, size is not None)
            if fit is not None:
                options.append((m, up, ordered, *fit))
    if not options:
        raise Refused(
            f"No {size or 'M3-M20'} screw fits the holes in line here (diameters {text} mm)",
            field="/size" if size else "/holes",
            hint="Clearance holes per ISO 273 (M8: 9 mm); the hole farthest from the head may "
            "be the tap drill (M8: 6.8 mm). nx_get_standard_part lists them; pass size for a "
            "hole that is not standard",
        )
    best = min(o[5] for o in options)
    chosen = next(o[0] for o in options if o[5] <= best + 1e-6)
    sides = [o for o in options if o[0] == chosen]
    if any(o[4] for o in sides):  # a threaded hole decides the side
        sides = [o for o in sides if o[4]]
    first = min(sides, key=lambda o: _side_rank(o, picked, holes, standard))
    if flip:
        others = [o for o in sides if o is not first]
        if not others:
            raise Refused("The threaded hole fixes the head's side", field="/flip")
        first = others[0]
    m, up, ordered, core, threaded, _dev = first
    return _joint(m, up, ordered, core, threaded, standard, length, washers)


def _side_rank(option, picked, holes, standard):
    """Smaller is better: a seat, the counterbore (socket heads), the picked part's outer
    side, then upwards."""
    m, up, ordered, core, _threaded, _dev = option
    bore = _bore(ordered, core, 0)
    seated = _seat(core[0], up) is not None
    outer = len(holes) > 1 and ordered[0].owner == picked.owner and (
        ordered[-1].owner != picked.owner
    )  # fmt: skip
    counterbored = bore is not None and standard == "ISO 4762" and bore >= head_size(standard, m)
    return (not seated, not counterbored, not outer, -up)


def _joint(m, up, ordered, core, threaded, standard, length, washers) -> Joint:
    d, pitch = float(m[1:]), std.PITCH[m]
    d2, thick = std.WASHER[m][1], float(std.WASHER[m][2])
    nut_height = 0.0 if threaded else float(std.HEX[m][2])
    head_bore = _bore(ordered, core, 0)
    nut_bore = None if threaded else _bore(ordered, core, -1)
    head_washer = washers in ("head", "both") or (washers == "auto" and head_bore is None)
    nut_washer = washers in ("nut", "both") or (washers == "auto" and nut_bore is None)
    if threaded:
        if washers == "nut":
            raise Refused("The screw goes into a threaded hole: there is no nut",
                          field="/washers", hint="Use washers 'head' or 'none'")  # fmt: skip
        nut_washer = False
    if _seat(core[0], up) is None:
        raise Refused("There is no flat face for the head around the hole",
                      hint="Countersunk, curved and blind ends are not supported; flip puts "
                      "the head on the other side")  # fmt: skip
    if not threaded and _seat(core[-1], -up) is None:
        raise Refused(f"The far hole ({core[-1].diameter:g} mm) has no flat face for a nut",
                      hint=f"A blind hole needs a thread: {m} tap drill {d - pitch:g} mm")  # fmt: skip
    nut_room = float(std.dimensions("ISO 4032", m, None)["width_across_corners"])
    for bore, need, what in (
        (head_bore, max(head_size(standard, m), d2 if head_washer else 0), "head"),
        (nut_bore, max(nut_room, d2 if nut_washer else 0), "nut"),
    ):
        if bore is not None and bore < need:
            raise Refused(f"The {bore:g} mm counterbore is too narrow for the {what} "
                          f"({need:g} mm)", hint="flip, another standard or washers 'none'")  # fmt: skip
    tail = core[-1]
    clamped = core[:-1] if threaded else core
    grip = sum(x.hi - x.lo for x in clamped)
    under = grip + thick * (head_washer + nut_washer)  # head to the nut or threaded hole
    notes = []
    top = None
    if threaded:
        depth = tail.hi - tail.lo
        through = _seat(tail, -up) is not None
        need = under + (min(d, depth + pitch) if through else d)
        top = None if through else under + depth - pitch
        if through and depth < 0.8 * d:
            notes.append(f"Only {depth:g} mm of thread for {m}: aim for at least {d:g} mm")
    else:
        need = under + nut_height + 2 * pitch
    if length is None:
        length = next((float(v) for v in std.LENGTHS if v >= need - 1e-6), None)
        if length is None or (top is not None and length > top + 1e-6):
            what = f"at most {top:.4g}" if top is not None else f"up to {std.LENGTHS[-1]}"
            raise Refused(f"No preferred length fits: {m} needs {need:.4g} mm, {what} mm is "
                          "possible", field="/length", hint="Pass length, or deepen the "
                          "threaded hole")  # fmt: skip
    else:
        least = under + (0.5 * min(d, tail.hi - tail.lo) if threaded else nut_height)
        if length < least - 1e-6 or (top is not None and length > top + pitch + 1e-6):
            limit = f" and at most {top + pitch:.4g} mm" if top is not None else ""
            raise Refused(f"Length {length:g} mm does not hold: it takes at least "
                          f"{least:.4g} mm{limit}", field="/length",
                          hint="Leave length out to have it chosen")  # fmt: skip
        if length not in std.LENGTHS:
            notes.append(f"{length:g} mm is not a preferred length")
    engagement = min(length - under, tail.hi - tail.lo) if threaded else nut_height
    return Joint(m, float(length), up, core, threaded, head_washer, nut_washer,
                 round(grip, 6), round(engagement, 6), tuple(notes))  # fmt: skip


def pieces(joint: Joint, standard: str) -> list[tuple[str, str, float | None, float]]:
    """``(role, standard, length, offset)`` of the set's parts; ``offset``: how far the part's
    seat plane lies outside the seat face it belongs to (the head's or the nut's)."""
    thick = float(std.WASHER[joint.size][2])
    out: list[tuple[str, str, float | None, float]] = []
    if joint.head_washer:
        out.append(("head_washer", "ISO 7089", None, 0.0))
    out.append(("screw", standard, joint.length, thick if joint.head_washer else 0.0))
    if joint.nut_washer:
        out.append(("nut_washer", "ISO 7089", None, 0.0))
    if not joint.threaded:
        out.append(("nut", "ISO 4032", None, thick if joint.nut_washer else 0.0))
    return out
