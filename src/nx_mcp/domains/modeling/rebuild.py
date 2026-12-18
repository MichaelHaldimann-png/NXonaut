"""``nx_create_features_from_body``: reverse engineering of an imported solid into native features.

A STEP or Parasolid import is a dumb body: no sketches, no features, nothing to edit. This
tool reads its faces (``kit.recognize``), recognises a turned part (one half-profile about
one axis) or a prismatic part (one profile along one direction) and rebuilds it beside the
original under the call's undo mark: a fully constrained sketch, then one revolve or
extrude. The rebuilt body's volume is compared with the original's; fillets come back as
sharp corners and are listed with their radius and corner for ``nx_create_blend``.

The original body is left as it is (the agent hides or deletes it once the rebuild is
right). ``build`` false returns the plan only: the ``nx_run_batch`` steps.
"""

from __future__ import annotations

from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import BodyRef, Doc, Name
from nx_mcp.domains.modeling import common
from nx_mcp.kit import measure, recognize, result

# Relative volume difference above which the rebuild is reported as not matching.
MATCH_REL = 1e-3


class Blend(TypedDict):
    radius: float
    corner: Annotated[list[float], Doc("The sharp corner the fillet rounds (part coordinates)")]


class RebuildData(TypedDict, total=False):
    kind: Literal["turned", "prismatic"]
    steps: Annotated[list[dict], Doc("The nx_run_batch steps (build false)")]
    sketch: result.Row
    feature: result.Row
    bodies: list[result.Row]
    volume_original: float
    volume_rebuilt: float
    deviation: Annotated[float, Doc("Relative volume difference; fillets left out add to it")]
    matches: Annotated[bool, Doc("Volumes agree within 0.1 % (no fillets left out)")]
    blends: Annotated[list[Blend], Doc("Fillets rebuilt sharp: add with nx_create_blend")]


@tool(
    effect="model",
    label="Rebuild body as features",
    summary=lambda a, say: f"Rebuild {say('body')} as native features",
    keywords=(
        "reverse engineering",
        "rebuild",
        "imported body",
        "step import",
        "dumb solid",
        "native features",
        "parametric",
        "recognise features",
    ),  # fmt: skip
    requires=("work_part", "no_active_sketch"),
    cost="heavy",
    example={"body": "b:3"},
)
def nx_create_features_from_body(
    tx: Tx,
    *,
    body: BodyRef,
    build: Annotated[bool, Doc("false: return the plan (nx_run_batch steps) only")] = True,
    name: Name | None = None,
) -> RebuildData:
    """Rebuild an imported solid (STEP, no history) as native features beside it. A turned
    part becomes one fully constrained half-profile revolved, a prismatic part one profile
    extruded; volumes are compared. Fillets come back sharp, listed for nx_create_blend.
    Other shapes (cross holes, pockets, freeform) are refused with their faces."""
    with tx.checks():
        solid = common.solid(tx, body)
        faces = recognize.read_faces(tx, solid)
        try:
            shape = recognize.recognise(faces)
        except recognize.Unsupported as error:
            all_faces = list(solid.GetFaces())
            refs = [tx.ref(all_faces[i]) for i in error.faces[:20] if 0 <= i < len(all_faces)]
            fail(
                "NX_UNSUPPORTED_GEOMETRY",
                f"Not rebuilt: {error}",
                field="/body",
                hint="Rebuild such parts step by step (nx_find_geometry, nx_create_sketch, "
                "nx_create_extrude, nx_create_hole); faces lists the ones that do not fit",
                details={"faces": refs},
            )
        steps = recognize.plan(shape, name)
    blends = [Blend(radius=b["radius"], corner=b["corner"]) for b in shape["blends"]]
    if not build:
        return {"kind": shape["kind"], "steps": steps, "blends": blends}
    before = measure.volume(tx, solid)
    total = len(steps)
    tx.checkpoint(done=0, total=total)
    for index, step in enumerate(steps):
        tx.run(step["tool"], step["arguments"], mode="batch")
        tx.checkpoint(done=index + 1, total=total)
    first, last = tx.children[0], tx.children[-1]
    made = last["data"]
    after = float(made.get("volume") or 0.0)
    deviation = abs(after - before) / before if before else 0.0
    if blends:
        tx.warn(
            "NX_NOTE",
            f"{len(blends)} fillet(s) were rebuilt as sharp corners: add them with "
            "nx_create_blend (blends lists radius and corner)",
        )
    elif deviation > MATCH_REL:
        tx.warn(
            "NX_NOTE",
            f"The rebuilt volume differs by {deviation:.2%} from the original: check the "
            "rebuild before deleting the original",
        )
    return {
        "kind": shape["kind"],
        "sketch": first["data"]["sketch"],
        "feature": made["feature"],
        "bodies": made.get("bodies", []),
        "volume_original": result.denoise(before),
        "volume_rebuilt": result.denoise(after),
        "deviation": result.denoise(deviation),
        "matches": not blends and deviation <= MATCH_REL,
        "blends": blends,
    }
