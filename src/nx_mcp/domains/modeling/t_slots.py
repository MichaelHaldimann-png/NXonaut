"""``nx_create_t_slots``: T-slots DIN 650 (ISO 299) across a planar face in one call.

One T-shaped section in the plane square to the slots, just outside the body, cut through the
whole body; more slots are a linear pattern of it. The sizes come from the bolt or the nominal
width (``kit.groove_sizes``: the standard's least head and depth, which its tolerances add to)
and are named expressions (``TSLOT1_a``, ``_b``, ``_c``, ``_h``, ``_pitch``).

Not yet run on live NX (2026-12-24).
"""

from __future__ import annotations

from typing import Annotated, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, FaceRef, Length, Point3, Range, Text, Vec3
from nx_mcp.domains.modeling import common, groove_plan, grooves
from nx_mcp.kit import expr, geom, groove_sizes, measure, result, select, units


class TSlotsData(TypedDict):
    name: str
    standard: str
    bolt: str
    width: float
    head_width: float
    head_height: float
    depth: float
    count: int
    pitch: Annotated[float | None, Doc("Between neighbours")]
    sketch: result.Row
    feature: result.Row
    pattern: result.Row | None
    bodies: list[result.Row]
    volume_removed: float


def _name(tx, given: str | None) -> str:
    taken = {str(e.Name).upper() for e in tx.part.Expressions}
    taken |= {str(getattr(s, "Name", "")).upper() for s in tx.part.Sketches}

    def free(name: str) -> bool:
        n = name.upper()
        return not any(t == n or t.startswith(n + "_") for t in taken)

    if given is None:
        return next(f"TSLOT{i}" for i in range(1, 10_000) if free(f"TSLOT{i}"))
    if not free(given):
        fail("NX_NAME_CONFLICT", f"The part already uses the name {given}", field="/name",
             hint="Choose another, or omit name")  # fmt: skip
    return given


def _size(size: float) -> groove_sizes.TSlot:
    found = groove_sizes.t_slot(size)
    if found is None:
        listed = ", ".join(f"{v:g}" for v in groove_sizes.T_SLOTS)
        fail("NX_INVALID_ARGUMENT", f"DIN 650 has no T-slot of width {size:g} mm",
             field="/size", hint=f"Sizes: {listed}")  # fmt: skip
    return found


def _span(low, high, direction) -> tuple[float, float]:
    """The box's extent along ``direction``."""
    along = [
        geom.dot([(low, high)[i][0], (low, high)[j][1], (low, high)[k][2]], direction)
        for i in (0, 1) for j in (0, 1) for k in (0, 1)
    ]  # fmt: skip
    return min(along), max(along)


def _direction(given, normal, low, high) -> list[float]:
    """Along the slots, in the face: as given, else the face's longest principal extent."""
    if given is None:
        flat = [i for i in range(3) if abs(normal[i]) < 0.5]
        axis = max(flat, key=lambda i: (round(high[i] - low[i], 6), -i))
        given = grooves.UNIT_AXES[axis]
    v = geom.unit(given, "/direction")
    v = geom.sub(v, geom.scale(normal, geom.dot(v, normal)))
    if geom.norm(v) < 0.05:
        fail("NX_INVALID_ARGUMENT", "direction must run along the face", field="/direction")
    return geom.unit(v)


def _check_room(tx, body, middle, normal, across, size, depth, count, pitch, tol) -> None:
    """Refuse slots whose head leaves the body at the middle of the cut."""
    half = size["b"] / 2 + 10 * tol
    for i in range(count):
        centre = geom.add(middle, geom.scale(across, (i - (count - 1) / 2) * pitch))
        for side, down in ((half, depth - size["c"] / 2), (-half, depth - size["c"] / 2),
                           (0.0, depth + 10 * tol)):  # fmt: skip
            p = geom.add(geom.add(centre, geom.scale(across, side)), geom.scale(normal, -down))
            if int(tx.uf.Modeling.AskPointContainment(p, body.Tag)) == common.OUTSIDE:
                fail("NX_WRONG_GEOMETRY",
                     f"T-slot {i + 1} would break out of the body's "
                     f"{'side' if side else 'underside'}",
                     field="/count" if count > 1 and side else "/size",
                     hint="Choose a smaller size, fewer slots or another point")  # fmt: skip


@tool(
    effect="model",
    label="Cut T-slots",
    summary=lambda a, say: f"Cut {a.get('count') or 1} T-slot(s) {a.get('size')} mm DIN 650",
    keywords=("T-slot", "T-Nut", "DIN 650", "ISO 299", "machine table", "clamping slot"),
    requires=("work_part", "no_active_sketch"),
    cost="heavy",
    batchable=True,
    previewable=True,
    example={"face": "fc:7", "size": 14, "count": 3, "pitch": 63},
)
def nx_create_t_slots(
    tx: Tx,
    *,
    face: Annotated[FaceRef, Doc("Planar face the slots open to")],
    size: Annotated[float, Range(gt=0), Doc("Nominal, mm, e.g. 14 for M12")],
    direction: Annotated[Vec3, Doc("Along the slots; default: the face's long side")] | None = None,
    at: Annotated[Point3, Doc("Centre of slot or row; default: face centre")] | None = None,
    count: Annotated[int, Range(ge=1, le=50)] = 1,
    pitch: Annotated[Length, Doc("Centre to centre, with count")] | None = None,
    depth: Annotated[Length, Doc("Overall; default: least of the standard")] | None = None,
    name: Annotated[str, Text(15, r"^[A-Za-z][A-Za-z0-9_]{0,14}$"), Doc("Expression prefix")]
    | None = None,
) -> TSlotsData:
    """Cut T-slots DIN 650 (ISO 299) through a body along a planar face: one slot or an evenly
    spaced row. Every size is a named expression."""
    with tx.checks():
        std = _size(size)
        k = units.factor("mm", units.part_units(tx))
        obj, origin, normal = select.planar(tx, face, "/face")
        if not hasattr(obj, "GetBody"):
            fail("NX_WRONG_GEOMETRY", "Give a planar face of a solid body", field="/face")
        body = common.body_of(obj)
        tol = units.part_tolerance(tx) * 10
        low, high = measure.bounds(tx, [obj])
        along = grooves.plane_normal(_direction(direction, normal, low, high))
        across = geom.cross(normal, along)
        sizes = {key: std[key] * k for key in ("a", "b", "c", "h")}  # type: ignore[literal-required]
        if depth is not None:
            sizes["h"] = expr.number(depth)
            if sizes["h"] <= sizes["c"] + tol:
                fail("NX_INVALID_ARGUMENT", f"depth must exceed the head, {std['c']:g} mm",
                     field="/depth")  # fmt: skip
            if not std["h"] - 1e-6 <= sizes["h"] / k <= std["h_max"] + 1e-6:
                tx.warn("NX_NOTE", f"{std['designation']} is {std['h']:g} to {std['h_max']:g} mm "
                        "deep")  # fmt: skip
        if count > 1 and pitch is None:
            fail("NX_INVALID_ARGUMENT", "Several slots need pitch", field="/pitch")
        if count > 1 and float(pitch or 0) <= sizes["b"] + tol:
            fail("NX_INVALID_ARGUMENT", f"pitch must exceed the head width, {std['b']:g} mm",
                 field="/pitch")  # fmt: skip
        step = float(pitch or 0) if count > 1 else 0.0
        middle = (
            list(at) if at is not None else [(a + b) / 2 for a, b in zip(low, high, strict=True)]
        )
        middle = geom.sub(middle, geom.scale(normal, geom.dot(geom.sub(middle, origin), normal)))
        _check_room(tx, body, middle, normal, across, sizes, float(sizes["h"]), count, step, tol)
        name = _name(tx, name)
    whole = measure.bounds(tx, [body])
    start, end = _span(whole[0], whole[1], along)
    margin = sizes["a"]
    first = geom.add(middle, geom.scale(across, -step * (count - 1) / 2))
    first = geom.add(first, geom.scale(along, start - margin - geom.dot(first, along)))
    unit = units.part_units(tx)
    for key, value in sizes.items():
        expr.create(tx, f"{name}_{key}", expr.rhs(value), unit)
    before = measure.volume(tx, [body])
    plan = groove_plan.t_slot_sketch({"name": name, "a": sizes["a"], "b": sizes["b"],
                                      "c": sizes["c"], "h": float(sizes["h"])})  # fmt: skip
    sketch = grooves.sketch_on(tx, name, first, along, across, plan)
    cut = tx.run("nx_create_extrude", {
        "sketch": sketch["sketch"]["id"], "direction": along, "end": end - start + 2 * margin,
        "combine": {"operation": "subtract", "targets": [tx.ref(body, kind="body")["id"]]},
    }, mode="recipe")["data"]  # fmt: skip
    pattern = None
    if count > 1:
        expr.create(tx, f"{name}_pitch", expr.rhs(expr.number(pitch)), unit)
        pattern = tx.run("nx_create_pattern", {
            "features": [cut["feature"]["id"]], "layout": "linear",
            "parameters": {"direction": across, "count": count, "spacing": f"{name}_pitch"},
        }, mode="recipe")["data"]["feature"]  # fmt: skip
    return {
        "name": name,
        "standard": std["designation"],
        "bolt": std["bolt"],
        "width": result.denoise(sizes["a"]),
        "head_width": result.denoise(sizes["b"]),
        "head_height": result.denoise(sizes["c"]),
        "depth": result.denoise(float(sizes["h"])),
        "count": count,
        "pitch": result.denoise(step) if count > 1 else None,
        "sketch": sketch["sketch"],
        "feature": cut["feature"],
        "pattern": pattern,
        "bodies": common.body_rows(tx, [body]),
        "volume_removed": result.denoise(before - measure.volume(tx, [body])),
    }
