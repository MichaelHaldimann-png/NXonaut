"""Rolling bearings: boundary dimensions, seats and the choice for a shaft or bore (no NX).

Nominal boundary dimensions (mm), each checked against at least two independent public
tables before it was entered; a size that could not be confirmed is left out:

- deep groove ball bearings, ISO 15 dimension series 10, 02, 03, 18, 19 (designations 60, 62,
  63, 618, 619) and the miniature sizes 623 to 629, 607 to 609;
- needle roller bearings with inner ring, ISO 1206 dimension series 49 (NA49);
- drawn cup needle roller bearings without inner ring, ISO 3245 (HK): the shaft is the raceway.

``r`` is the smallest corner radius the standard allows; the shoulder next to the bearing
needs a fillet no larger and a height of :func:`shoulder`. The fits are the usual ISO 286
classes for machine building with a steel shaft and housing: a recommendation, not a
calculation (load, speed and temperature decide).
"""

from __future__ import annotations

import re
from typing import NamedTuple

BALL, NEEDLE, CUP = "deep_groove", "needle", "drawn_cup"
TITLES = {
    BALL: "Deep groove ball bearing ISO 15",
    NEEDLE: "Needle roller bearing ISO 1206",
    CUP: "Drawn cup needle roller bearing ISO 3245",
}
SEALS = {"2RS": ("2RS", "2RS1", "2RSH", "2RSR", "DDU", "LLU"), "2Z": ("2Z", "ZZ")}
_BORES = {0: 10, 1: 12, 2: 15, 3: 17}  # bore codes below 04; from there 5 mm a step

# series -> (first bore code, "D x B" by bore code upwards)
_SERIES = {
    "62": (0, "30x9 32x10 35x11 40x12 47x14 52x15 62x16 72x17 80x18 85x19 90x20 100x21 110x22 "
              "120x23 125x24 130x25 140x26 150x28 160x30 170x32 180x34"),
    "60": (0, "26x8 28x8 32x9 35x10 42x12 47x12 55x13 62x14 68x15 75x16 80x16 90x18 95x18 "
              "100x18 110x20 115x20 125x22 130x22 140x24 145x24 150x24"),
    "63": (0, "35x11 37x12 42x13 47x14 52x15 62x17 72x19 80x21 90x23 100x25 110x27 120x29 "
              "130x31 140x33 150x35 160x37 170x39 180x41 190x43 200x45 215x47"),
    "619": (0, "22x6 24x6 28x7 30x7 37x9 42x9 47x9 55x10 62x12 68x12 72x12"),
    "618": (0, "19x5 21x5 24x5 26x5 32x7 37x7 42x7 47x7 52x7 58x7 65x7"),
}  # fmt: skip
# series -> ((highest bore code, r), ...)
_CORNERS = {
    "60": ((3, 0.3), (5, 0.6), (10, 1), (17, 1.1), (20, 1.5)),
    "62": ((3, 0.6), (6, 1), (10, 1.1), (15, 1.5), (18, 2), (20, 2.1)),
    "63": ((0, 0.6), (3, 1), (6, 1.1), (9, 1.5), (11, 2), (16, 2.1), (20, 3)),
    "618": ((10, 0.3),),
    "619": ((6, 0.3), (10, 0.6)),
}
_MINIATURE = {  # d, D, B, r
    "623": (3, 10, 4, 0.15), "624": (4, 13, 5, 0.2), "625": (5, 16, 5, 0.3),
    "626": (6, 19, 6, 0.3), "607": (7, 19, 6, 0.3), "627": (7, 22, 7, 0.3),
    "608": (8, 22, 7, 0.3), "609": (9, 24, 7, 0.3), "629": (9, 26, 8, 0.3),
}  # fmt: skip
_NA49 = {  # d, raceway F, D, B, r
    "00": (10, 14, 22, 13, 0.3), "01": (12, 16, 24, 13, 0.3), "02": (15, 20, 28, 13, 0.3),
    "03": (17, 22, 30, 13, 0.3), "04": (20, 25, 37, 17, 0.3), "05": (25, 30, 42, 17, 0.3),
    "06": (30, 35, 47, 17, 0.3), "07": (35, 42, 55, 20, 0.6), "08": (40, 48, 62, 22, 0.6),
    "09": (45, 52, 68, 22, 0.6), "10": (50, 58, 72, 22, 0.6),
}  # fmt: skip
_HK = {  # raceway Fw (shaft) -> D, widths
    4: (8, (8,)), 5: (9, (9,)), 6: (10, (8,)), 7: (11, (9,)), 8: (12, (8, 10)), 9: (13, (10,)),
    10: (14, (10, 12)), 12: (16, (10,)), 13: (19, (12,)), 14: (20, (12,)), 15: (21, (12, 16)),
    16: (22, (12, 16)), 17: (23, (12,)), 18: (24, (12, 16)), 20: (26, (12, 16)),
    22: (28, (10, 12, 16)), 25: (32, (12, 16, 20)), 28: (35, (16,)), 30: (37, (12, 16)),
    32: (39, (20,)), 35: (42, (12,)),
}  # fmt: skip
_HK_EXTRA = {"HK1212": (12, 18, 12)}  # the 12 mm shaft also has the 18 mm cup
# Shoulder height by corner radius: the usual minimum for a firm seat (DIN 5418).
_HEIGHT = ((0.15, 0.6), (0.2, 0.9), (0.3, 1.25), (0.6, 2.25), (1, 2.8), (1.1, 3.5), (1.5, 4.5),
           (2, 5.5), (2.1, 6), (3, 7))  # fmt: skip


class Bearing(NamedTuple):
    """One size. ``bore`` is the shaft diameter; for ``drawn_cup`` that is the raceway."""

    code: str
    type: str
    bore: float
    outer: float
    width: float
    corner: float | None  # r min; None: the drawn cup's own rounding, not standardised here
    raceway: float | None = None  # needle: outside diameter F of the inner ring


def _table() -> dict[str, Bearing]:
    rows = [Bearing(code, BALL, *size) for code, size in _MINIATURE.items()]
    for series, (first, text) in _SERIES.items():
        for code, item in enumerate(text.split(), first):
            outer, width = (float(v) for v in item.split("x"))
            corner = next(r for top, r in _CORNERS[series] if code <= top)
            rows.append(Bearing(f"{series}{code:02d}", BALL, _BORES.get(code, 5 * code), outer,
                                width, corner))  # fmt: skip
    rows += [Bearing("NA49" + code, NEEDLE, d, outer, b, r, raceway)
             for code, (d, raceway, outer, b, r) in _NA49.items()]  # fmt: skip
    cups = {f"HK{d:02d}{b:02d}": (d, outer, b) for d, (outer, widths) in _HK.items()
            for b in widths}  # fmt: skip
    rows += [Bearing(code, CUP, d, outer, b, None) for code, (d, outer, b) in
             sorted({**cups, **_HK_EXTRA}.items())]  # fmt: skip
    return {row.code: row for row in rows}


TABLE = _table()


class Refused(Exception):
    """No bearing for the request; ``hint`` says what to change."""

    def __init__(self, message: str, hint: str | None = None):
        super().__init__(message)
        self.hint = hint


def parse(designation: str) -> tuple[Bearing, str | None]:
    """``(bearing, seals)`` of a designation such as ``6204``, ``6204-2RS1``, ``NA 4904``,
    ``HK 2016``. Suffixes other than seals (clearance, cage) are refused: they are not
    modelled, and a part must not claim them."""
    text = re.sub(r"[\s.]+", "", designation.upper())
    code, _dash, suffix = text.partition("-")
    if not suffix:
        for one in sorted((s for names in SEALS.values() for s in names), key=len, reverse=True):
            if code.endswith(one) and code[: -len(one)] in TABLE:
                code, suffix = code[: -len(one)], one
                break
    row = TABLE.get(code)
    if row is None:
        near = [c for c in TABLE if c[:-2] == code[:-2]]
        raise Refused(f"{designation} is not in the bearing table",
                      f"Known in this series: {', '.join(near)}" if near else
                      "Series: 60, 62, 63, 618, 619, 623-629, 607-609, NA49, HK")  # fmt: skip
    if not suffix:
        return row, None
    seals = next((kind for kind, names in SEALS.items() if suffix in names), None)
    if seals is None:
        raise Refused(f"The suffix -{suffix} is not modelled", "Use none, -2RS or -2Z")
    if row.type != BALL:
        raise Refused(f"{row.code} is made here without seals", f"Use {row.code}")
    return row, seals


def full_code(row: Bearing, seals: str | None) -> str:
    return f"{row.code}-{seals}" if seals else row.code


def title(row: Bearing, seals: str | None) -> str:
    """The parts-list text."""
    return f"{TITLES[row.type]} - {full_code(row, seals)}"


def part_name(row: Bearing, seals: str | None) -> str:
    """The file name (without .prt): ``bearing_6204-2rs``."""
    return "bearing_" + full_code(row, seals).lower()


def choose(
    kind: str,
    *,
    shaft: float | None = None,
    bore: float | None = None,
    width: float | None = None,
    tol: float = 0.02,
) -> list[Bearing]:
    """The bearings of ``kind`` for a shaft and/or housing bore diameter, best first: those no
    wider than ``width``, then by series (62 is the common one)."""
    order = list(_SERIES)
    fits = [row for row in TABLE.values() if row.type == kind
            and (shaft is None or abs(row.bore - shaft) <= tol)
            and (bore is None or abs(row.outer - bore) <= tol)]  # fmt: skip

    def rank(row: Bearing):
        series = row.code[:-2]
        return (
            width is not None and row.width > width + tol,
            order.index(series) if series in order else -1,
            row.width,
        )

    if not fits:
        have = sorted({row.bore for row in TABLE.values() if row.type == kind})
        near = sorted(have, key=lambda d: abs(d - (shaft or 0)))[:3] if shaft else []
        asked = [f"a {shaft:g} mm shaft"] if shaft is not None else []
        asked += [f"a {bore:g} mm housing bore"] if bore is not None else []
        raise Refused(
            f"No {kind} bearing in the table fits {' and '.join(asked)}",
            "Nearest shaft diameters: " + ", ".join(f"{d:g}" for d in sorted(near)) if near else
            "Name a designation, or change the diameter to a bearing size",
        )  # fmt: skip
    return sorted(fits, key=rank)


def shoulder(row: Bearing) -> dict[str, float]:
    """Recommended smallest shaft shoulder, largest housing shoulder diameter and the largest
    fillet between seat and shoulder (mm); empty for a drawn cup, which is pressed in."""
    if row.corner is None:
        return {}
    height = next(h for r, h in _HEIGHT if row.corner <= r)
    # a thin ring carries no more than about half its own height
    height = min(height, round(0.15 * (row.outer - row.bore), 2))
    return {
        "shaft_shoulder_min": round(row.bore + 2 * height, 2),
        "housing_shoulder_max": round(row.outer - 2 * height, 2),
        "fillet_max": 1.0 if row.corner == 1.1 else row.corner,
    }


def fits(row: Bearing, load: str, rotating: str) -> dict[str, str]:
    """ISO 286 classes for shaft and housing. ``rotating``: the ring that turns relative to
    the load direction, ``shaft`` (usual) or ``housing``."""
    if row.type == CUP:
        return {
            "shaft": "h6",
            "housing": "N6",
            "note": "The shaft is the raceway: hardened to at least 58 HRC and ground. "
            "Housing N6 for steel, R6 for light alloy.",
        }
    if rotating == "housing":
        return {"shaft": "g6", "housing": "M7" if load == "light" else "N7",
                "note": "The outer ring turns: it gets the tight fit, the shaft a loose one."}  # fmt: skip
    if row.type == NEEDLE:
        shaft = "j5" if load == "light" else "k5"
    elif row.bore <= 17:
        shaft = "js5"
    else:
        shaft = "j6" if load == "light" else "k5"
    return {"shaft": shaft, "housing": "H7",
            "note": "The shaft turns: the inner ring gets the tight fit, the outer ring can "
            "slide. Use G7 if the shaft runs much hotter than the housing."}  # fmt: skip
