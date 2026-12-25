"""``nx_create_basic_part``: a common machine part as a native, fully parametric model.

The plan (``basic_part_plans``) has the named expressions and the steps; this tool creates the
expressions in one go, runs the steps as child calls under its one undo mark and compares the
finished solid with the volume the plan works out. It is for the few parts everybody needs
whose geometry is tedious (tooth flanks, belt grooves). Any other part is a script of its own
(design rule ``workflow/whole_part_script``).
"""

from __future__ import annotations

from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import ByVariant, Doc, Json, Length, Range, Text, forbid_extra
from nx_mcp.domains.modeling import basic_part_plans as plans
from nx_mcp.domains.modeling import common, native_gears
from nx_mcp.kit import expr, readback, result


class _Hub(TypedDict, total=False):
    hub_diameter: Annotated[Length, Doc("Hub on the upper face; with hub_length")]
    hub_length: Annotated[Length, Doc("Beyond the rim")]
    chamfer: Annotated[Length, Doc("Bore and hub edges; default by size")]


class _Gear(TypedDict):
    module: Length
    teeth: Annotated[int, Range(ge=12, le=200)]
    width: Length
    bore: Length


class GearForm(_Gear, _Hub, total=False):
    pressure_angle: Annotated[float, Doc("Degrees, default 20")]
    backlash: Annotated[Length, Doc("Taken off each tooth at the pitch circle; 0.04 x module")]


class _Slanted(TypedDict, total=False):
    pressure_angle: Annotated[float, Doc("Degrees, default 20")]
    hand: Annotated[Literal["right", "left"], Doc("Of the helix, default right")]
    chamfer: Annotated[Length, Doc("Default by size")]


class _HelicalGear(_Gear):
    helix_angle: Annotated[float, Doc("Degrees, 1 to 45; module is the normal module")]


class HelicalGearForm(_HelicalGear, _Slanted, total=False):
    hub_diameter: Annotated[Length, Doc("Hub on the upper face; with hub_length")]
    hub_length: Length


class _InternalGear(TypedDict):
    module: Length
    teeth: Annotated[int, Range(ge=30, le=300)]
    width: Length
    outer_diameter: Length


class InternalGearForm(_InternalGear, _Slanted, total=False):
    helix_angle: Annotated[float, Doc("Degrees; omitted: straight teeth")]


class _BevelGear(TypedDict):
    module: Annotated[Length, Doc("At the large end")]
    teeth: Annotated[int, Range(ge=12, le=120)]
    mate_teeth: Annotated[int, Range(ge=12, le=120), Doc("Of the other gear")]
    width: Annotated[Length, Doc("Tooth length along the cone")]
    bore: Length


class BevelGearForm(_BevelGear, _Slanted, total=False):
    shaft_angle: Annotated[float, Doc("Between the two shafts, default 90")]
    helix_angle: Annotated[float, Doc("Degrees; omitted: straight teeth")]


class _Rack(TypedDict):
    module: Length
    length: Length
    width: Length
    height: Annotated[Length, Doc("Foot to tooth tip")]


class RackForm(_Rack, _Slanted, total=False):
    helix_angle: Annotated[float, Doc("Degrees; omitted: straight teeth")]


class _Sprocket(TypedDict):
    chain: Annotated[Literal["05B", "06B", "08B", "10B", "12B", "16B"], Doc("ISO 606, simplex")]
    teeth: Annotated[int, Range(ge=9, le=120)]
    bore: Length


class SprocketForm(_Sprocket, _Hub, total=False):
    pass


class _Pulley(TypedDict):
    profile: Annotated[Literal["SPZ", "SPA", "SPB", "SPC"], Doc("Narrow V-belt, ISO 4183")]
    datum_diameter: Length
    bore: Length


class PulleyForm(_Pulley, _Hub, total=False):
    grooves: Annotated[int, Range(ge=1, le=12)]


class _Block(TypedDict):
    bearing_outer: Annotated[Length, Doc("Outer diameter of the bearing")]
    bearing_width: Length


class BearingBlockForm(_Block, total=False):
    center_height: Annotated[Length, Doc("Shaft axis above the foot")]
    bolt_hole: Annotated[Length, Doc("Diameter of the two foot holes")]
    bolt_spacing: Length


FORMS = {
    "spur_gear": GearForm,
    "helical_gear": HelicalGearForm,
    "internal_gear": InternalGearForm,
    "bevel_gear": BevelGearForm,
    "rack": RackForm,
    "sprocket": SprocketForm,
    "pulley": PulleyForm,
    "bearing_block": BearingBlockForm,
}
forbid_extra(*FORMS.values())

Kind = Literal[
    "spur_gear", "helical_gear", "internal_gear", "bevel_gear", "rack",
    "sprocket", "pulley", "bearing_block",
]  # fmt: skip
Parameters = Annotated[
    dict,
    Json(max_keys=12),
    ByVariant("kind", FORMS),
    Doc("Sizes in mm: nx_get_tool_schemas(nx_create_basic_part#<kind>)"),
]


class Fit(TypedDict, total=False):
    size: Annotated[str, Doc("The expression it belongs to")]
    diameter: float
    length: float
    tolerance: Annotated[str, Doc("ISO 286 class for the drawing")]


class BasicPartData(TypedDict):
    kind: str
    body: result.Row
    volume: float
    expressions: Annotated[dict[str, float], Doc("The sizes to edit with nx_set_expression")]
    facts: Annotated[dict, Doc("Derived sizes, e.g. pitch and tip diameter")]
    fits: list[Fit]
    sketches: Annotated[int, Doc("All fully constrained")]


def _summary(a, say) -> str:
    p = a.get("parameters") or {}
    size = {
        "rack": f"module {p.get('module')}, {p.get('length')} long",
        "sprocket": f"{p.get('chain')}, {p.get('teeth')} teeth",
        "pulley": f"{p.get('profile')} {p.get('datum_diameter')}",
        "bearing_block": f"for a {p.get('bearing_outer')} x {p.get('bearing_width')} bearing",
    }.get(str(a.get("kind")), f"module {p.get('module')}, {p.get('teeth')} teeth")
    return f"Create {str(a.get('kind')).replace('_', ' ')} {size}".strip()


def _new_names(tx, plan, prefix) -> None:
    """Refuse a second part of the same names before anything is built."""
    have = {str(e.Name).casefold() for e in tx.part.Expressions}
    taken = [name for name, _, _ in plan.expressions if name.casefold() in have]
    if taken:
        fail("NX_NAME_CONFLICT", f"The part already has the expression {taken[0]}",
             field="/prefix", hint=f"Give another prefix, e.g. {prefix.rstrip('_')}2_",
             details={"existing": taken[:10]})  # fmt: skip


def _teeth_there(tx, plan, done: list[dict]) -> None:
    """Nudge the helix angle when NX left the teeth out (``native_gears.toothless``)."""
    asked, teeth = plan["helix_angle"], plan.number.get("teeth")
    for angle in (asked + native_gears.NUDGE, asked - native_gears.NUDGE):
        if not native_gears.toothless(tx, done[-1], teeth):
            return
        name = plan.prefix + "helix_angle"
        tx.run("nx_set_expression", {"name": name, "formula": f"{angle:.6g}"}, mode="recipe")
        plan.number["helix_angle"] = angle
        note = f"NX makes no teeth at a helix angle of {asked:g} degrees here; {name} is "
        plan.notes[:] = [n for n in plan.notes if not n.startswith("NX makes no teeth")]
        plan.notes.append(f"{note}{angle:g}. Give the mating gear the same angle")


@tool(
    effect="model",
    label="Create basic part",
    summary=_summary,
    keywords=(
        "spur gear, helical gear, involute teeth",
        "internal gear, ring gear, bevel gear, gear rack",
        "chain sprocket",
        "V-belt pulley",
        "bearing block, pillow block",
        "Zahnrad, Kegelrad, Zahnstange",
        "Kettenrad, Riemenscheibe",
        "Lagerbock",
    ),
    requires=("work_part", "no_active_sketch"),
    variants="kind",
    cost="long",
    example={
        "kind": "spur_gear",
        "parameters": {"module": 2, "teeth": 30, "width": 20, "bore": 20},
    },
)
def nx_create_basic_part(
    tx: Tx,
    *,
    kind: Kind,
    parameters: Parameters,
    prefix: Annotated[
        str,
        Text(24, r"^[A-Za-z][A-Za-z0-9_]*$"),
        Doc("Of the expression names, default gear_ etc."),
    ]
    | None = None,
) -> BasicPartData:
    """Build a gear, rack, chain sprocket, V-belt pulley or bearing block in one call, in the
    work part (mm). Native features, sketches fully constrained; every size is a named
    expression to edit later, tooth count included. Wheels stand on XY about Z; a bevel gear
    has its cone apex at the origin and lies below, a rack runs along X with teeth to +Y, a
    bearing block has its shaft axis on Y. No keyway."""
    if tx.units.get("length") not in (None, "mm"):
        fail("NX_UNSUPPORTED_OPTION", "Basic parts need a part in mm")
    sizes = {k: v if isinstance(v, (str, int)) else float(v) for k, v in parameters.items()}
    try:
        plan = plans.plan(kind, sizes, prefix)
    except plans.Refused as error:
        fail("NX_INVALID_ARGUMENT", str(error), field=f"/parameters/{error.field}",
             hint=error.hint)  # fmt: skip
    with tx.checks():
        _new_names(tx, plan, plan.prefix)
    for name, formula, units in plan.expressions:
        expr.create(tx, name, formula, units)
    done: list[dict] = []
    total = len(plan.steps)
    for step in plan.steps:
        tx.checkpoint(done=len(done), total=total)
        if step["tool"] == plans.NATIVE:
            done.append(native_gears.make(tx, **step["arguments"]))
            if "helix_angle" in plan.number:
                _teeth_there(tx, plan, done)
            continue
        done.append(tx.run(step["tool"], step["arguments"], prior=done, mode="recipe"))
        row = done[-1]["data"]
        if "fully_constrained" in row:
            readback.expect(row["fully_constrained"], "fully_constrained",
                            f"NX left {step['arguments'].get('name', 'a sketch')} loose")  # fmt: skip
    data = done[-1]["data"]
    body = tx.resolve(data["bodies"][0]["id"], "body")
    volume = common.size_of(tx, body)
    readback.expect(abs(volume - plan.volume) <= plan.volume_rel * plan.volume, "volume",
                    f"The solid has {volume:.6g} mm3, not {plan.volume:.6g}",
                    volume=volume, expected=plan.volume)  # fmt: skip
    for note in plan.notes:
        tx.warn("NX_NOTE", note)
    return {
        "kind": kind,
        "body": tx.ref(body, kind="body"),
        "volume": volume,
        "expressions": {n: plan[n.removeprefix(plan.prefix)] for n in plan.driving},
        "facts": plan.facts,
        "fits": [
            {"tolerance": f["class"], **{k: v for k, v in f.items() if k != "class"}}
            for f in plan.fits
        ],
        "sketches": sum(s["tool"] == "nx_create_sketch" for s in plan.steps),
    }
