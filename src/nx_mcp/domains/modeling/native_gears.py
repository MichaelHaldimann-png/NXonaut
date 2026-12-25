"""NX's own gear and rack features for ``nx_create_basic_part`` (plans: ``native_gear_plans``).

The builders belong to the gear tools of ``Features`` (``GCToolsFeatureCollection``, seen on
NX 2512); every size is the name of an expression, so the teeth follow an edited one.
"""

from __future__ import annotations

from nx_mcp.core.errors import fail
from nx_mcp.domains.modeling import common
from nx_mcp.kit import builders, readback

# builder property: (enum of the builder class, value: member). Bevel gears spell the hands
# their own way.
CHOICES: dict[str, tuple[str, dict[str, tuple[str, ...]]]] = {
    "HandednessOfHelix": ("EnumHandednessOfHelixType", {
        "right": ("RightHand", "Righthand"), "left": ("LeftHand", "Lefthand")}),
    "MachiningType": ("EnumMachiningType", {"shaping": ("Shaping",)}),
    "ParameterType": ("EnumParameterType", {
        "matching": ("MatchingGearParameters",), "module": ("Module",)}),
}  # fmt: skip


NUDGE = 0.01  # degrees


def toothless(tx, step: dict, teeth: float | None) -> bool:
    """NX 2512 gives some helical bevel gears no teeth and reports no error (seen at exactly
    20 degrees, 24 teeth; 19 and 20.01 are fine): only the blank's few faces are there."""
    body = tx.resolve(step["data"]["bodies"][0]["id"], "body")
    return teeth is not None and len(list(body.GetFaces())) < teeth


def make(tx, feature: str, type: str, sizes: dict, choices: dict) -> dict:
    """Build one toothed body at the origin, about Z (a rack along X); a step's answer."""
    tools = getattr(tx.part.Features, "GCToolsFeatureCollection", None)
    if tools is None:
        fail("NX_VERSION_UNSUPPORTED", "This NX build has no gear features",
             hint="A straight spur gear works everywhere: kind spur_gear",
             details={"member": "NXOpen.Features.FeatureCollection.GCToolsFeatureCollection"})  # fmt: skip
    way = (1.0, 0.0, 0.0) if feature == "Rack" else (0.0, 0.0, 1.0)
    update = tx.nx.SmartObject.UpdateOption.WithinModeling
    with builders.build(tx, builders.first(tools, f"Create{feature}Builder"), None) as b:
        kind = getattr(tx.nx.Features, feature + "Builder")
        b.Type = getattr(kind.Types, type)
        for name, value in choices.items():
            enum, members = CHOICES[name]
            setattr(b, name, builders.first(getattr(kind, enum), *members[value]))
        for name, expression in sizes.items():
            getattr(b, name).RightHandSide = expression
        b.Axis = tx.part.Axes.CreateAxis(
            builders.point(tx, (0.0, 0.0, 0.0)), builders.direction(tx, way), update
        )
        builders.boolean(tx, b.BooleanOperation, None)
        made = b.commit()
    bodies = common.feature_bodies(made)
    readback.expect(len(bodies) == 1, "bodies", f"NX made {len(bodies)} bodies, not one gear")
    return {"data": {"feature": tx.ref(made, kind="feature"),
                     "bodies": common.body_rows(tx, bodies)}}  # fmt: skip
