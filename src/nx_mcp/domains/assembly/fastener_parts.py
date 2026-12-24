"""Native, parametric models of ISO fasteners as ``nx_run_batch`` steps (no NX).

:func:`steps` returns the calls that model one screw, washer or nut in an empty mm part:
named expressions first (``screw_length``, ``head_height``...), then one call per profile for
a fully constrained sketch whose dimensions are formulas of them, then the features. The seat plane
(under the head, the face on the clamped part) is z = 0:

- ISO 4762: half profile revolved once (head up, shank down), hexagon socket cut;
- ISO 4017: shank half profile revolved, hexagon head extruded onto it;
- ISO 4032 and ISO 7089: one sketch, extruded upwards.

Simplified on purpose: the thread is not modelled (shank at nominal diameter, nut bore at
the minor diameter) and hexagons have no 30 degree chamfer.
"""

from __future__ import annotations

import re

from nx_mcp.domains.assembly import standard_parts as std
from nx_mcp.domains.assembly.standard_item import REFERENCE_SET, Item

_NAME = re.compile(r"iso(\d+)_(m\d+)(?:x([\d_]+))?", re.IGNORECASE)
HALF_E = "0.57735026919"  # half the width across corners of a hexagon of width 1
QUARTER_E = "0.28867513459"


class _Steps:
    def __init__(self) -> None:
        self.steps: list[dict] = []

    def add(self, tool: str, **arguments) -> str:
        """Append a step; returns its ``$n`` prefix."""
        self.steps.append({"tool": tool, "arguments": arguments})
        return f"${len(self.steps) - 1}"

    def values(self, rows: dict[str, float]) -> None:
        for name, value in rows.items():
            self.add("nx_set_expression", name=name, formula=f"{value:g}", units="mm")

    def sketch(self, name: str, placement: dict, curves: list, constraints: list,
               dimensions: list, *, finish: bool = True) -> str:  # fmt: skip
        """One call for the whole sketch; its constraints and dimensions name the curves
        ``$n`` in the order drawn (a polyline makes one per side)."""
        return self.add("nx_create_sketch", name=name, placement=placement, curves=curves,
                        constraints=constraints, dimensions=dimensions, finish=finish)  # fmt: skip

    def revolved(self, name: str, points: list, dims: list) -> str:
        """A closed half profile in the xz plane (``points`` [radius, z], the first one on
        the axis and fixed), revolved about z. ``dims``: ``(kind, vertex, formula)`` from the
        fixed vertex."""
        constraints: list[dict] = [{"type": "fixed", "points": [{"curve": "$0", "point": "start"}]}]
        for i, (x, z) in enumerate(points):
            x2, z2 = points[(i + 1) % len(points)]
            if z == z2 or x == x2:
                kind = "horizontal" if z == z2 else "vertical"
                constraints.append({"type": kind, "curves": [f"${i}"]})
        made = self.sketch(name, {"principal": "xz"},
                           [{"type": "polyline", "points": points, "closed": True}], constraints,
                           [_dimension("$0", kind, f"${i}", text) for kind, i, text in dims])  # fmt: skip
        return self.add("nx_create_revolve", sketch=made + ".data.sketch", axis="z")

    def hexagon(self, name: str, z: float, flats: float, formula: str, bore=None) -> str:
        """A finished sketch with a hexagon about the axis, its width across flats driven by
        ``formula``. ``bore``: ``(diameter, formula)`` of a hole; else a construction circle
        keeps the hexagon centred. Returns the sketch."""
        diameter, size = bore or (flats, formula)
        half, quarter, y = flats * float(HALF_E), flats * float(QUARTER_E), flats / 2
        points = [[half, 0], [quarter, y], [-quarter, y], [-half, 0], [-quarter, -y], [quarter, -y]]
        circle, line = "$0", [f"${i}" for i in range(1, 7)]
        dims = [{"kind": "diameter", "first": circle, "value": size}]
        for i in range(6):
            part = HALF_E if i in (0, 3) else QUARTER_E
            dims.append(_dimension(circle, "horizontal", line[i], f"{formula}*{part}", "center"))
        for i in (1, 4):  # the two flats, from the axis
            dims.append(_dimension(circle, "vertical", line[i], f"{formula}/2", "center"))
        for i in (0, 3):  # the corners level with the axis, from the upper flat
            dims.append(_dimension(line[1], "vertical", line[i], f"{formula}/2"))
        made = self.sketch(name, {"principal": "xy", "origin": [0, 0, z]}, [
            {"type": "circle", "center": [0, 0], "diameter": diameter},
            {"type": "polyline", "points": points, "closed": True},
        ], [
            {"type": "fixed", "points": [{"curve": circle, "point": "center"}]},
            {"type": "horizontal", "curves": [line[1]]},
            {"type": "horizontal", "curves": [line[4]]},
        ], dims, finish=bore is not None)  # fmt: skip
        sketch = made + ".data.sketch"
        if bore is None:
            self.add("nx_edit_sketch_curves", sketch=sketch, edits=[
                {"type": "construction", "curves": [made + ".data.curves.0"], "on": True}])  # fmt: skip
            self.add("nx_finish_sketch", sketch=sketch)
        return sketch


def _dimension(first: str, kind: str, second: str, value: str, point: str = "start") -> dict:
    return {
        "kind": kind,
        "first": {"curve": first, "point": point},
        "second": {"curve": second, "point": "start"},
        "value": value,
    }


def item(standard: str, size: str, length: float | None) -> Item:
    return Item(
        std.designation(standard, size, length), std.part_name(standard, size, length),
        lambda: steps(standard, size, length), lambda: values(standard, size, length),
    )  # fmt: skip


def identify(stem: str) -> Item | None:
    """The fastener a part file name stands for."""
    found = _NAME.fullmatch(stem)
    if found is None:
        return None
    number, size, length = found.groups()
    return item(f"ISO {number}", size.upper(), float(length.replace("_", ".")) if length else None)


def steps(standard: str, size: str, length: float | None) -> list[dict]:
    """The batch steps that model one part (module doc); the last one makes the reference
    set ``SOLID`` with its body."""
    dims = std.dimensions(standard, size, length)
    out = _Steps()
    if standard in std.SCREWS:
        body = _screw(out, standard, dims)
    elif standard == "ISO 7089":
        body = _washer(out, dims)
    else:
        body = _nut(out, dims)
    out.add("nx_create_reference_set", name=REFERENCE_SET, objects=[body])
    return out.steps


def values(standard: str, size: str, length: float | None) -> dict[str, float]:
    """The named expressions of the part and their nominal values (mm)."""
    return {
        str(s["arguments"]["name"]): float(s["arguments"]["formula"])
        for s in steps(standard, size, length)
        if s["tool"] == "nx_set_expression"
    }


def _screw(out: _Steps, standard: str, dims: dict) -> str:
    d, l, k = dims["d"], dims["length"], float(dims["head_height"])  # noqa: E741
    c = round(0.1 * d, 3)
    r = d / 2
    out.values({"shank_diameter": d, "screw_length": l, "head_height": k, "chamfer": c})
    if standard == "ISO 4762":
        dk = float(dims["head_diameter"])
        out.values({"head_diameter": dk, "socket_size": dims["socket_size"],
                    "socket_depth": dims["socket_depth"]})  # fmt: skip
        made = out.revolved("SCREW", [
            [0, k], [dk / 2, k], [dk / 2, 0], [r, 0], [r, c - l], [r - c, -l], [0, -l],
        ], [
            ("horizontal", 1, "head_diameter/2"),
            ("horizontal", 3, "shank_diameter/2"),
            ("horizontal", 5, "shank_diameter/2-chamfer"),
            ("vertical", 2, "head_height"),
            ("vertical", 4, "head_height+screw_length-chamfer"),
            ("vertical", 5, "head_height+screw_length"),
        ])  # fmt: skip
        body = made + ".data.bodies.0"
        socket = out.hexagon("SOCKET", k, float(dims["socket_size"]), "socket_size")
        made = out.add("nx_create_extrude", sketch=socket, end="socket_depth",
                       direction=[0, 0, -1], combine={"operation": "subtract", "targets": [body]})  # fmt: skip
        return made + ".data.bodies.0"
    out.values({"width_across_flats": dims["width_across_flats"]})
    made = out.revolved("SHANK", [
        [0, 0], [r, 0], [r, c - l], [r - c, -l], [0, -l],
    ], [
        ("horizontal", 1, "shank_diameter/2"),
        ("horizontal", 3, "shank_diameter/2-chamfer"),
        ("vertical", 2, "screw_length-chamfer"),
        ("vertical", 3, "screw_length"),
    ])  # fmt: skip
    body = made + ".data.bodies.0"
    head = out.hexagon("HEAD", 0, dims["width_across_flats"], "width_across_flats")
    made = out.add("nx_create_extrude", sketch=head, end="head_height", direction=[0, 0, 1],
                   combine={"operation": "unite", "targets": [body]})  # fmt: skip
    return made + ".data.bodies.0"


def _washer(out: _Steps, dims: dict) -> str:
    inner, outer = float(dims["inner_diameter"]), float(dims["outer_diameter"])
    out.values({"inner_diameter": inner, "outer_diameter": outer, "thickness": dims["thickness"]})
    made = out.sketch("WASHER", {"principal": "xy"}, [
        {"type": "circle", "center": [0, 0], "diameter": outer},
        {"type": "circle", "center": [0, 0], "diameter": inner},
    ], [
        {"type": "fixed", "points": [{"curve": "$0", "point": "center"}]},
        {"type": "concentric", "curves": ["$0", "$1"]},
    ], [
        {"kind": "diameter", "first": "$0", "value": "outer_diameter"},
        {"kind": "diameter", "first": "$1", "value": "inner_diameter"},
    ])  # fmt: skip
    sketch = made + ".data.sketch"
    return out.add("nx_create_extrude", sketch=sketch, end="thickness") + ".data.bodies.0"


def _nut(out: _Steps, dims: dict) -> str:
    flats, bore = float(dims["width_across_flats"]), float(dims["minor_diameter"])
    out.values({"width_across_flats": flats, "bore_diameter": bore, "nut_height": dims["height"]})
    sketch = out.hexagon("NUT", 0, flats, "width_across_flats", bore=(bore, "bore_diameter"))
    return out.add("nx_create_extrude", sketch=sketch, end="nut_height") + ".data.bodies.0"
