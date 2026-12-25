"""Sketches and cut limits of ``nx_create_grooves`` (pure: no NX).

Sketch frame of every plan: the origin on the axis, x along the axis (towards its higher
coordinate), y in the sketch plane. Positions are ``h`` (along x), radii are ``y`` of a
turned groove's half profile. A construction line per reference carries the dimensions, so
each size is one named expression (``<name>_a`` distance, ``_l`` length, ``_b`` width, ``_m``
groove width, ``_d2`` groove diameter).
"""

from __future__ import annotations

from typing import TypedDict


class Turned(TypedDict):
    name: str
    ref: float  # the reference end
    low: float
    high: float  # the groove along the axis
    floor: float  # radius of the groove floor
    air: float  # radius the cut starts at, outside the material


class Keyway(TypedDict):
    name: str
    ref: float
    low: float
    high: float
    width: float
    round: bool
    distance: bool  # the near end is dimensioned by <name>_a (else by its value)


def _v(value: float) -> float:
    return round(float(value), 6) + 0.0


def _line(start, end) -> dict:
    return {"type": "line", "start": [_v(c) for c in start], "end": [_v(c) for c in end],
            "construction": True}  # fmt: skip


def _box(x0, y0, x1, y1) -> dict:
    points = [[x0, y0], [x1, y0], [x1, y1], [x0, y1]]
    return {"type": "polyline", "points": [[_v(x), _v(y)] for x, y in points], "closed": True}


def _at(curve: int, point: str) -> dict:
    return {"curve": f"${curve}", "point": point}


def turned_sketch(grooves: list[Turned]) -> dict:
    """``{"curves", "constraints", "dimensions"}``: one rectangle per groove, each held by its
    distance, width and floor diameter."""
    refs = sorted({_v(g["ref"]) for g in grooves})
    curves, cons, dims = [], [], []
    for i, h in enumerate(refs):  # a radial construction line at each reference end
        curves.append(_line((h, 0), (h, max(max(g["floor"], g["air"]) for g in grooves))))
        cons.append({"type": "fixed", "curves": [f"${i}"]})
    row = len(refs)
    for g in grooves:
        name, k = g["name"], refs.index(_v(g["ref"]))
        curves.append(_box(g["low"], g["floor"], g["high"], g["air"]))
        for j, kind in enumerate(("horizontal", "vertical", "horizontal", "vertical")):
            cons.append({"type": kind, "curves": [f"${row + j}"]})
        near = row if abs(g["low"] - g["ref"]) < abs(g["high"] - g["ref"]) else row + 1
        dims += [
            {"kind": "horizontal", "first": _at(near, "start"), "second": _at(k, "start"),
             "value": f"{name}_a"},
            {"kind": "horizontal", "first": _at(row, "start"), "second": _at(row + 1, "start"),
             "value": f"{name}_m"},
            {"kind": "vertical", "first": _at(row, "start"), "second": _at(k, "start"),
             "value": f"{name}_d2/2"},
            {"kind": "vertical", "first": _at(row + 3, "start"), "second": _at(k, "start"),
             "value": _v(g["air"])},
        ]  # fmt: skip
        row += 4
    return {"curves": curves, "constraints": cons, "dimensions": dims}


def keyway_sketch(key: Keyway) -> dict:
    """The keyway seen from outside, symmetric about the axis: a slot (round ends, held
    without tangents: they open a modal dialog in NX 2512) or a rectangle."""
    name, half = key["name"], key["width"] / 2
    low, high = key["low"], key["high"]
    forward = abs(low - key["ref"]) < abs(high - key["ref"])
    far = high if forward else low
    curves = [_line((key["ref"], 0), (far, 0))]  # the axis, from the reference end
    cons: list[dict] = [{"type": "fixed", "curves": ["$0"]}]
    if key["round"]:
        curves.append({"type": "slot", "center": [_v((low + high) / 2), 0.0],
                       "width": _v(high - low), "height": _v(key["width"])})  # fmt: skip
        bottom, right, top, left = 1, 2, 3, 4
        near = left if forward else right
        cons += [
            {"type": "parallel", "curves": [f"${bottom}", f"${top}"]},
            {"type": "equal_radius", "curves": [f"${right}", f"${left}"]},
            {"type": "point_on_curve", "points": [_at(near, "center")], "curves": ["$0"]},
            {"type": "horizontal", "curves": [f"${bottom}"]},
        ]
        dims = [
            {"kind": "diameter", "first": f"${right}", "value": f"{name}_b"},
            {"kind": "distance", "first": _at(left, "center"), "second": _at(right, "center"),
             "value": f"{name}_l-{name}_b"},
            {"kind": "horizontal", "first": _at(near, "center"), "second": _at(0, "start"),
             "value": f"{name}_a+{name}_b/2"},
        ]  # fmt: skip
        return {"curves": curves, "constraints": cons, "dimensions": dims}
    curves.append(_box(low, -half, high, half))  # $1 bottom, $2 high end, $3 top, $4 low end
    cons += [
        {"type": "horizontal", "curves": ["$1"]},
        {"type": "vertical", "curves": ["$2"]},
        {"type": "vertical", "curves": ["$4"]},
        {"type": "symmetric", "curves": ["$1", "$3"], "centerline": "$0"},
    ]
    near = 1 if forward else 2  # the line starting at the near end
    gap = abs((low if forward else high) - key["ref"])
    dims = [
        {"kind": "vertical", "first": _at(2, "start"), "second": _at(2, "end"),
         "value": f"{name}_b"},
        {"kind": "horizontal", "first": _at(1, "start"), "second": _at(1, "end"),
         "value": f"{name}_l"},
        {"kind": "horizontal", "first": _at(near, "start"), "second": _at(0, "start"),
         "value": f"{name}_a" if key["distance"] else _v(gap)},
    ]  # fmt: skip
    return {"curves": curves, "constraints": cons, "dimensions": dims}
