"""Native models of rolling bearings as ``nx_run_batch`` steps (no NX).

The side face that goes against the shoulder is z = 0, the bearing extends to z = width. Bore,
outside diameter, width and corner radius are the standard's; the inside (ball and needle
size and number, ring thickness, seals) is not standardised and only looks right: typical
proportions, no cage, no clearance. Few features on purpose, because one assembly may hold
many bearings: primitives, one sketch for the ball groove, one pattern. Balls and needles sit
at fixed positions, so another size is another part, not an edited one.
"""

from __future__ import annotations

import math
import re

from nx_mcp.domains.assembly import bearing_sizes as sizes
from nx_mcp.domains.assembly.standard_item import REFERENCE_SET, Item

_NAME = re.compile(r"bearing_([a-z0-9]+(?:-[a-z0-9]+)?)", re.IGNORECASE)


def item(row: sizes.Bearing, seals: str | None) -> Item:
    return Item(
        sizes.title(row, seals), sizes.part_name(row, seals),
        lambda: steps(row, seals), lambda: values(row, seals),
    )  # fmt: skip


def identify(stem: str) -> Item | None:
    """The bearing a part file name stands for."""
    found = _NAME.fullmatch(stem)
    if found is None:
        return None
    try:
        return item(*sizes.parse(found.group(1)))
    except sizes.Refused:
        return None


def inside(row: sizes.Bearing) -> dict[str, float]:
    """The illustrative inner geometry: rolling element ``diameter``, ``pitch`` diameter,
    ``count``, and what the type needs."""
    space = row.outer - row.bore
    if row.type == sizes.BALL:
        ball, pitch = round(0.3 * space, 3), (row.outer + row.bore) / 2
        return {
            "diameter": ball,
            "pitch": pitch,
            "count": max(6, round(0.6 * math.pi * pitch / ball)),
            "inner_ring": round(pitch - 0.6 * ball, 3),  # its outside diameter
            "outer_ring": round(pitch + 0.6 * ball, 3),  # its inside diameter
        }
    if row.type == sizes.NEEDLE:
        assert row.raceway is not None
        inner, share = row.raceway, 0.42
    else:
        inner, share = row.bore, 2 / 3
    needle = round(share * (row.outer - inner) / 2, 3)
    lip = round((row.outer - inner) / 2 - needle, 3) if row.type == sizes.CUP else row.width / 8
    return {
        "diameter": needle,
        "pitch": inner + needle,
        "count": math.floor(math.pi / math.asin(needle / (inner + needle)) / 1.15),
        "lip": lip,
        "outer_ring": round(inner + 2 * needle, 3),  # raceway in the outer ring or cup
        "lip_bore": round(inner + 0.5 * needle, 3),
    }


class _Steps:
    def __init__(self) -> None:
        self.steps: list[dict] = []

    def add(self, tool: str, circles=None, **arguments) -> int:
        step = {"tool": tool, "arguments": arguments}
        if circles is not None:
            step["circles"] = circles
        self.steps.append(step)
        return len(self.steps) - 1

    def body(self, index: int, n: int = 0) -> str:
        return f"${index}.data.bodies.{n}"

    def value(self, name: str, value: float) -> str:
        self.add("nx_set_expression", name=name, formula=f"{value:g}", units="mm")
        return name

    def cylinder(self, diameter, height, z: float = 0.0, at: float = 0.0, cut: int | None = None):
        """A cylinder about z (or at x = ``at``); ``cut``: taken out of that step's body."""
        more = {} if cut is None else {
            "combine": {"operation": "subtract", "targets": [self.body(cut)]}}  # fmt: skip
        return self.add("nx_create_primitive", shape="cylinder", origin=[at, 0, z],
                        diameter=diameter, height=height, **more)  # fmt: skip

    def tube(self, outer, inner, height, z: float = 0.0) -> int:
        return self.cylinder(inner, height, z, cut=self.cylinder(outer, height, z))

    def round(self, index: int, radius, at: list) -> int:
        """Round the circular edges ``[radius, z]`` of a ring."""
        return self.add("nx_create_blend", {"body": index, "at": at}, radius=radius)

    def ring_of(self, index: int, count: int) -> list[str]:
        """``count`` copies of a body evenly about z; all of them."""
        made = self.add("nx_create_pattern", layout="circular", bodies=[self.body(index)],
                        parameters={"axis": "z", "count": count, "angle": 360 / count})  # fmt: skip
        return [self.body(made, n) for n in range(count)]


def steps(row: sizes.Bearing, seals: str | None) -> list[dict]:
    """The batch steps that model one bearing; the last one makes the reference set."""
    out = _Steps()
    bodies = {sizes.BALL: _ball, sizes.NEEDLE: _needle, sizes.CUP: _cup}[row.type](out, row, seals)
    out.add("nx_create_reference_set", name=REFERENCE_SET, objects=bodies)
    return out.steps


def values(row: sizes.Bearing, seals: str | None) -> dict[str, float]:
    """The named expressions of the part and their nominal values (mm)."""
    return {
        str(s["arguments"]["name"]): float(s["arguments"]["formula"])
        for s in steps(row, seals)
        if s["tool"] == "nx_set_expression"
    }


def _envelope(out: _Steps, row: sizes.Bearing) -> tuple[str, str, str]:
    return (
        out.value("bore_diameter", row.bore),
        out.value("outside_diameter", row.outer),
        out.value("bearing_width", row.width),
    )


def _rounded(out: _Steps, row: sizes.Bearing, inner: int, outer: int) -> tuple[int, int]:
    """The four standard corners: bore edges and outside edges."""
    assert row.corner is not None
    corner = out.value("corner_radius", row.corner)
    return (
        out.round(inner, corner, [[row.bore / 2, z] for z in (0, row.width)]),
        out.round(outer, corner, [[row.outer / 2, z] for z in (0, row.width)]),
    )


def _ball(out: _Steps, row: sizes.Bearing, seals: str | None) -> list[str]:
    bore, outside, width = _envelope(out, row)
    dims = inside(row)
    middle = row.width / 2
    ball = out.value("ball_diameter", dims["diameter"])
    land_in = out.value("inner_ring_diameter", dims["inner_ring"])
    land_out = out.value("outer_ring_bore", dims["outer_ring"])
    inner = out.tube(land_in, bore, width)
    outer = out.tube(outside, land_out, width)
    sketch = out.add(
        "nx_create_sketch", name="BALL_GROOVE", placement={"principal": "xz"}, finish=True,
        curves=[{"type": "circle", "center": [dims["pitch"] / 2, middle],
                 "diameter": dims["diameter"]}],
        constraints=[{"type": "fixed", "points": [{"curve": "$0", "point": "center"}]}],
        dimensions=[{"kind": "diameter", "first": "$0", "value": ball}],
    )  # fmt: skip
    grooved = [
        out.add("nx_create_revolve", sketch=f"${sketch}.data.sketch", axis="z",
                combine={"operation": "subtract", "targets": [out.body(ring)]})
        for ring in (inner, outer)
    ]  # fmt: skip
    rings = _rounded(out, row, *grooved)
    first = out.add("nx_create_primitive", shape="sphere", diameter=ball,
                    origin=[dims["pitch"] / 2, 0, middle])  # fmt: skip
    bodies = [out.body(r) for r in rings] + out.ring_of(first, int(dims["count"]))
    if seals:
        # a thin ring in each gap, just inside the side faces and clear of the balls
        room = (row.width - dims["diameter"]) / 2
        thick = out.value("seal_thickness", round(0.5 * room, 3))
        inset = round(0.2 * room, 3)
        for z in (inset, row.width - inset - round(0.5 * room, 3)):
            bodies.append(out.body(out.tube(land_out, land_in, thick, z)))
    return bodies


def _needles(out: _Steps, row: sizes.Bearing, dims: dict) -> list[str]:
    needle = out.value("needle_diameter", dims["diameter"])
    first = out.cylinder(needle, row.width - 2 * dims["lip"], dims["lip"], at=dims["pitch"] / 2)
    return out.ring_of(first, int(dims["count"]))


def _outer(out: _Steps, row: sizes.Bearing, dims: dict, outside: str, width: str) -> int:
    """Outer ring or cup: open at the lips, wider between them where the needles run."""
    lip_bore = out.value("lip_bore", dims["lip_bore"])
    raceway = out.value("outer_raceway", dims["outer_ring"])
    ring = out.tube(outside, lip_bore, width)
    return out.cylinder(raceway, row.width - 2 * dims["lip"], dims["lip"], cut=ring)


def _needle(out: _Steps, row: sizes.Bearing, _seals) -> list[str]:
    bore, outside, width = _envelope(out, row)
    dims = inside(row)
    assert row.raceway is not None
    inner = out.tube(out.value("inner_raceway", row.raceway), bore, width)
    rings = _rounded(out, row, inner, _outer(out, row, dims, outside, width))
    return [out.body(r) for r in rings] + _needles(out, row, dims)


def _cup(out: _Steps, row: sizes.Bearing, _seals) -> list[str]:
    _bore, outside, width = _envelope(out, row)
    dims = inside(row)
    cup = _outer(out, row, dims, outside, width)
    rounding = out.value("cup_rounding", round(0.8 * dims["lip"], 3))
    cup = out.round(cup, rounding, [[row.outer / 2, z] for z in (0, row.width)])
    return [out.body(cup), *_needles(out, row, dims)]
