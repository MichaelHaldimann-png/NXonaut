"""Standard groove sizes: retaining rings DIN 471 / DIN 472 and parallel keys DIN 6885-1.

    ring_groove("shaft", 25)   # {"designation": "DIN 471 - 25 x 1.2", "d2": 23.9, "m": 1.3, ...}
    ring_groove("bore", 47)    # DIN 472; None when the standard has no ring for that size
    key_size(25)               # {"b": 8, "h": 7, "t1": 4.0, "t2": 3.3, ...}
    key_length(37)             # 36: the longest standard key that is not longer

NX-free, millimetres. The one source for these sizes: ``nx_create_grooves`` cuts them, the
bearing tools name them. Nominal sizes of the normal (light) ring series, collected from
published supplier tables; sizes in ``UNCHECKED`` were not found in a second table
(2026-12-24) and are reported with ``checked`` false. A size that is not listed is refused,
never interpolated.
"""

from __future__ import annotations

import math
from typing import Literal, TypedDict

Side = Literal["shaft", "bore"]
SAME = 1e-3  # mm: a measured diameter this close to a nominal one is that size

# nominal diameter: (ring thickness s, groove diameter d2)
SHAFT_RINGS: dict[float, tuple[float, float]] = {
    3: (0.4, 2.8), 4: (0.4, 3.8), 5: (0.6, 4.8), 6: (0.7, 5.7), 8: (0.8, 7.6),
    10: (1, 9.6), 11: (1, 10.5), 12: (1, 11.5), 14: (1, 13.4), 15: (1, 14.3),
    16: (1, 15.2), 17: (1, 16.2), 18: (1.2, 17), 20: (1.2, 19), 22: (1.2, 21),
    24: (1.2, 22.9), 25: (1.2, 23.9), 28: (1.5, 26.6), 30: (1.5, 28.6), 32: (1.5, 30.3),
    34: (1.5, 32.3), 35: (1.5, 33), 40: (1.75, 37.5), 42: (1.75, 39.5), 45: (1.75, 42.5),
    48: (1.75, 45.5), 50: (2, 47), 55: (2, 52), 60: (2, 57), 65: (2.5, 62), 70: (2.5, 67),
    75: (2.5, 72), 80: (2.5, 76.5), 85: (3, 81.5), 90: (3, 86.5), 100: (3, 96.5),
}  # fmt: skip
BORE_RINGS: dict[float, tuple[float, float]] = {
    8: (0.8, 8.4), 10: (1, 10.4), 12: (1, 12.5), 13: (1, 13.6), 14: (1, 14.6), 15: (1, 15.7),
    16: (1, 16.8), 17: (1, 17.8), 18: (1, 19), 19: (1, 20), 20: (1, 21), 22: (1, 23),
    24: (1.2, 25.2), 25: (1.2, 26.2), 26: (1.2, 27.2), 27: (1.2, 28.4), 28: (1.2, 29.4),
    30: (1.2, 31.4), 32: (1.2, 33.7), 35: (1.5, 37), 37: (1.5, 39), 38: (1.5, 40),
    40: (1.75, 42.5), 42: (1.75, 44.5), 45: (1.75, 47.5), 47: (1.75, 49.5), 50: (2, 53),
    52: (2, 55), 55: (2, 58), 60: (2, 63), 62: (2, 65), 65: (2.5, 68), 68: (2.5, 71),
    70: (2.5, 73), 72: (2.5, 75), 75: (2.5, 78), 80: (2.5, 83.5), 85: (3, 88.5),
    90: (3, 93.5), 95: (3, 98.5), 100: (3, 103.5), 110: (4, 114),
}  # fmt: skip
RINGS = {"shaft": SHAFT_RINGS, "bore": BORE_RINGS}
STANDARD = {"shaft": "DIN 471", "bore": "DIN 472"}
UNCHECKED: dict[str, frozenset[float]] = {
    "shaft": frozenset({5, 6, 8, 22, 24, 28, 32, 40, 65, 70, 85}),
    "bore": frozenset({24, 26, 37, 38, 65, 70, 95, 100}),
}
# groove width m (H13) by ring thickness s
WIDTHS = {0.4: 0.5, 0.6: 0.7, 0.7: 0.8, 0.8: 0.9, 1: 1.1, 1.2: 1.3, 1.5: 1.6, 1.75: 1.85,
          2: 2.15, 2.5: 2.65, 3: 3.15, 4: 4.15}  # fmt: skip

# DIN 6885-1: shaft diameter over, up to, key b, h, shaft depth t1, hub depth t2 (the
# design rules' table shaft/keys_din6885; a test keeps the two equal)
KEYS: tuple[tuple[float, float, float, float, float, float], ...] = (
    (6, 8, 2, 2, 1.2, 1.0), (8, 10, 3, 3, 1.8, 1.4), (10, 12, 4, 4, 2.5, 1.8),
    (12, 17, 5, 5, 3.0, 2.3), (17, 22, 6, 6, 3.5, 2.8), (22, 30, 8, 7, 4.0, 3.3),
    (30, 38, 10, 8, 5.0, 3.3), (38, 44, 12, 8, 5.0, 3.3), (44, 50, 14, 9, 5.5, 3.8),
    (50, 58, 16, 10, 6.0, 4.3), (58, 65, 18, 11, 7.0, 4.4), (65, 75, 20, 12, 7.5, 4.9),
    (75, 85, 22, 14, 9.0, 5.4), (85, 95, 25, 14, 9.0, 5.4), (95, 110, 28, 16, 10.0, 6.4),
    (110, 130, 32, 18, 11.0, 7.4), (130, 150, 36, 20, 12.0, 8.4),
)  # fmt: skip
KEY_LENGTHS = (6, 8, 10, 12, 14, 16, 18, 20, 22, 25, 28, 32, 36, 40, 45, 50, 56, 63, 70, 80,
               90, 100, 110, 125, 140, 160, 180, 200)  # fmt: skip


class RingGroove(TypedDict):
    designation: str
    d1: float
    s: float  # ring thickness
    d2: float  # groove diameter
    m: float  # groove width, H13
    n: float  # least distance from the groove to the shaft or bore end
    d2_tolerance: str | None  # h11/h12 or H11/H12; None under 10 mm
    checked: bool  # found in a second published table


class KeySize(TypedDict):
    designation: str
    b: float
    h: float
    t1: float
    t2: float


def ring_groove(side: Side, diameter: float) -> RingGroove | None:
    """The groove of the standard ring for a shaft or bore ``diameter`` (mm), or None."""
    d1 = next((d for d in RINGS[side] if abs(d - diameter) <= SAME), None)
    if d1 is None:
        return None
    s, d2 = RINGS[side][d1]
    grade = "11" if d1 < 24 else "12"
    return {
        "designation": f"{STANDARD[side]} - {d1:g} x {s:g}",
        "d1": float(d1),
        "s": float(s),
        "d2": float(d2),
        "m": WIDTHS[s],
        # the standard's n is three groove depths, rounded up to 0.1
        "n": math.ceil(round(15 * abs(d1 - d2), 6)) / 10,
        "d2_tolerance": None if d1 < 10 else ("h" if side == "shaft" else "H") + grade,
        "checked": d1 not in UNCHECKED[side],
    }


def nearest_rings(side: Side, diameter: float) -> list[float]:
    """The listed sizes next to ``diameter`` (at most two)."""
    below = [d for d in RINGS[side] if d < diameter]
    above = [d for d in RINGS[side] if d > diameter]
    return [float(d) for d in (*below[-1:], *above[:1])]


def key_size(diameter: float) -> KeySize | None:
    """The DIN 6885-1 key and keyway depths for a shaft ``diameter`` (mm), or None."""
    for over, to, b, h, t1, t2 in KEYS:
        if over + SAME < diameter <= to + SAME:
            return {"designation": f"DIN 6885-1 {b:g} x {h:g}", "b": float(b), "h": float(h),
                    "t1": float(t1), "t2": float(t2)}  # fmt: skip
    return None


def key_length(longest: float) -> float | None:
    """The longest standard key length (mm) not over ``longest``, or None."""
    return next((float(v) for v in reversed(KEY_LENGTHS) if v <= longest + SAME), None)
