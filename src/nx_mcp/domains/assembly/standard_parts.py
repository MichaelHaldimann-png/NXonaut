"""ISO standard fasteners: sizes, holes and a modelling recipe (no NX needed).

Nominal dimensions (mm, coarse thread) from the ISO product standards, for modelling
the part natively or picking the matching purchased part:

- ISO 4762 socket head cap screw, ISO 4017 hexagon head screw (fully threaded),
- ISO 4032 hexagon nut, ISO 7089 plain washer (normal series),
- holes: ISO 273 clearance (medium), tap drill (d - P), counterbore for ISO 4762.

Runs in the sidecar (``runs="sidecar"``): a table lookup that also works with NX busy.
Values are nominal; the hexagon's width across corners ``e`` is the theoretical
``s / cos 30°``.
"""

from __future__ import annotations

import math
from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc

Size = Literal["M3", "M4", "M5", "M6", "M8", "M10", "M12", "M16", "M20"]
Standard = Literal["ISO 4762", "ISO 4017", "ISO 4032", "ISO 7089"]

PITCH = {"M3": 0.5, "M4": 0.7, "M5": 0.8, "M6": 1.0, "M8": 1.25, "M10": 1.5, "M12": 1.75,
         "M16": 2.0, "M20": 2.5}  # fmt: skip
# ISO 4762: head diameter dk, head height k, hexagon socket s, socket depth t, thread b.
SOCKET = {
    "M3": (5.5, 3, 2.5, 1.3, 18), "M4": (7, 4, 3, 2, 20), "M5": (8.5, 5, 4, 2.5, 22),
    "M6": (10, 6, 5, 3, 24), "M8": (13, 8, 6, 4, 28), "M10": (16, 10, 8, 5, 32),
    "M12": (18, 12, 10, 6, 36), "M16": (24, 16, 14, 8, 44), "M20": (30, 20, 17, 10, 52),
}  # fmt: skip
# ISO 4017 / ISO 4032: width across flats s, head height k, nut height m.
HEX = {
    "M3": (5.5, 2, 2.4), "M4": (7, 2.8, 3.2), "M5": (8, 3.5, 4.7), "M6": (10, 4, 5.2),
    "M8": (13, 5.3, 6.8), "M10": (16, 6.4, 8.4), "M12": (18, 7.5, 10.8),
    "M16": (24, 10, 14.8), "M20": (30, 12.5, 18),
}  # fmt: skip
# ISO 7089: inner d1, outer d2, thickness h.
WASHER = {
    "M3": (3.2, 7, 0.5), "M4": (4.3, 9, 0.8), "M5": (5.3, 10, 1), "M6": (6.4, 12, 1.6),
    "M8": (8.4, 16, 1.6), "M10": (10.5, 20, 2), "M12": (13, 24, 2.5), "M16": (17, 30, 3),
    "M20": (21, 37, 3),
}  # fmt: skip
CLEARANCE = {"M3": 3.4, "M4": 4.5, "M5": 5.5, "M6": 6.6, "M8": 9, "M10": 11, "M12": 13.5,
             "M16": 17.5, "M20": 22}  # fmt: skip  # ISO 273 medium
COUNTERBORE = {  # for ISO 4762 heads: diameter, depth
    "M3": (6.5, 3.4), "M4": (8, 4.4), "M5": (10, 5.4), "M6": (11, 6.4), "M8": (15, 8.6),
    "M10": (18, 10.6), "M12": (20, 12.6), "M16": (26, 16.6), "M20": (33, 20.6),
}  # fmt: skip
LENGTHS = (6, 8, 10, 12, 16, 20, 25, 30, 35, 40, 45, 50, 55, 60, 65, 70, 80, 90, 100, 110,
           120, 130, 140, 150, 160, 180, 200)  # fmt: skip  # preferred nominal lengths
SCREWS = ("ISO 4762", "ISO 4017")
GRADES = {"ISO 4762": "8.8", "ISO 4017": "8.8", "ISO 4032": "8", "ISO 7089": "200 HV"}
RECIPES = {
    "ISO 4762": "One sketch: half profile (head dk/2 x k, shank d/2 x l, 0.1·d chamfers), "
    "revolve 360°. Hexagon socket: polygon s on the head face, extrude cut t. Thread: "
    "symbolic thread on the shank, length thread_length.",
    "ISO 4017": "Hexagon s extruded k (chamfer 30° to e), shank d/2 x l revolved or "
    "extruded from the head face; symbolic thread over the full length.",
    "ISO 4032": "Hexagon s extruded m, hole d (minor diameter d - 1.0825·P with a symbolic "
    "thread), 30° chamfer both sides.",
    "ISO 7089": "One sketch: rectangle d1/2..d2/2 x h, revolve 360° (or circle pair, extrude h).",
}


class StandardPartData(TypedDict, total=False):
    designation: str
    standard: str
    size: str
    part_name: Annotated[str, Doc("Suggested part file name")]
    dimensions: Annotated[dict, Doc("mm, nominal")]
    holes: Annotated[dict, Doc("Matching holes, mm")]
    recipe: str
    note: str


def dimensions(standard: str, size: str, length: float | None) -> dict:
    """Nominal dimensions (mm) of ``standard`` ``size`` (``length`` for screws)."""
    d = float(size[1:])
    p = PITCH[size]
    if standard == "ISO 4762":
        dk, kh, socket, t, b = SOCKET[size]
        assert length is not None
        return {"d": d, "pitch": p, "length": length, "head_diameter": dk, "head_height": kh,
                "socket_size": socket, "socket_depth": t,
                "thread_length": float(min(length, b))}  # fmt: skip
    flats, head, m = HEX[size]
    s, k = float(flats), float(head)
    e = round(s / math.cos(math.radians(30)), 3)
    if standard == "ISO 4017":
        assert length is not None
        return {"d": d, "pitch": p, "length": length, "width_across_flats": s,
                "width_across_corners": e, "head_height": k, "thread_length": length}  # fmt: skip
    if standard == "ISO 4032":
        return {"d": d, "pitch": p, "width_across_flats": s, "width_across_corners": e,
                "height": m, "minor_diameter": round(d - 1.0825 * p, 3)}  # fmt: skip
    d1, d2, h = WASHER[size]
    return {"inner_diameter": d1, "outer_diameter": d2, "thickness": h}


def holes(size: str) -> dict:
    out: dict = {"clearance": CLEARANCE[size], "tap_drill": round(float(size[1:]) - PITCH[size], 2)}
    dia, depth = COUNTERBORE[size]
    out["counterbore_iso4762"] = {"diameter": dia, "depth": depth}
    return out


def designation(standard: str, size: str, length: float | None) -> str:
    if standard in SCREWS:
        return f"{standard} - {size} x {length:g} - {GRADES[standard]}"
    if standard == "ISO 7089":
        return f"{standard} - {size[1:]} - {GRADES[standard]}"
    return f"{standard} - {size} - {GRADES[standard]}"


def part_name(standard: str, size: str, length: float | None) -> str:
    """The file name (without .prt) of a standard part: ``iso4762_m8x30``."""
    text = f"{standard.replace('ISO ', 'iso')}_{size.lower()}"
    return text + (f"x{length:g}".replace(".", "_") if length is not None else "")


@tool(
    effect="read",
    label="Get standard part",
    summary="{standard} {size}",
    keywords=(
        "standard part",
        "screw bolt nut washer",
        "socket head cap screw",
        "hex nut",
        "ISO 4762 4017 4032 7089",
        "clearance hole tap drill",
        "counterbore",
        "fastener Normteil",
    ),
    cost="light",
    runs="sidecar",
    example={"standard": "ISO 4762", "size": "M8", "length": 30},
)
def nx_get_standard_part(
    tx: Tx,
    *,
    standard: Annotated[
        Standard, Doc("4762 socket head, 4017 hex head screw, 4032 nut, 7089 washer")
    ],
    size: Size,
    length: Annotated[float, Doc("Screws: nominal length, mm")] | None = None,
) -> StandardPartData:
    """Get the ISO dimensions of a standard screw, nut or washer (M3-M20, coarse thread).
    Socket head or hexagon head screw, hexagon nut, plain washer. Returns designation, a part name, nominal sizes,
    the matching clearance, tap drill and counterbore holes and a short modelling recipe."""
    if standard in SCREWS:
        if length is None:
            fail("NX_INVALID_ARGUMENT", f"A {standard} screw needs its length",
                 field="/length", hint=f"Preferred lengths: {', '.join(map(str, LENGTHS))}")  # fmt: skip
        if not length > 0:
            fail("NX_INVALID_ARGUMENT", "length must be positive", field="/length")
    elif length is not None:
        fail("NX_INVALID_ARGUMENT", f"{standard} has no length: leave length out", field="/length")
    out: StandardPartData = {
        "designation": designation(standard, size, length),
        "standard": standard,
        "size": size,
        "part_name": part_name(standard, size, length),
        "dimensions": dimensions(standard, size, length),
        "holes": holes(size),
        "recipe": RECIPES[standard],
    }
    if length is not None and length not in LENGTHS:
        out["note"] = f"{length:g} mm is not a preferred length; nearest: " + str(
            min(LENGTHS, key=lambda v: abs(v - length))
        )
    return out
