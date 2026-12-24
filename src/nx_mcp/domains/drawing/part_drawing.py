"""``nx_create_part_drawing``: a whole dimensioned drawing of the work part in one call.

It runs the recipe of the Create Drawing button (``recipe.py``) under one undo mark, each
step as a child call with the kernel's checks. Agents took 36 calls and 3.8 minutes for a
sheet (median of 15, 2026-12), 70 % of it between the calls. What only the engineer or the
agent can know, the fits and tolerances of functional surfaces, comes in with the call and
is put on the dimensions the recipe makes. An optional step NX refuses is reported and the
drawing goes on; any other failure rolls the whole drawing back.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, TypedDict

from nx_mcp.core import target
from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import NXError, fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Items, Text, forbid_extra
from nx_mcp.domains.drawing import recipe
from nx_mcp.kit import result, units

STOPS = ("NX_CANCELLED", "NX_CALL_EXPIRED", "NX_OUTCOME_UNKNOWN", "NX_ROLLBACK_FAILED")


class WantedTolerance(TypedDict, total=False):
    diameter: Annotated[float, Doc("Size it belongs to (part units): this or length")]
    length: float
    fit: Annotated[str, Text(4, r"^[A-Za-z]{1,2}[0-9]{1,2}$"), Doc("H7 (hole), k6 (shaft)")]
    upper: Annotated[float, Doc("Deviation, part units; alone: +/- upper")]
    lower: float


forbid_extra(WantedTolerance)


class DrawnDimension(TypedDict, total=False):
    id: str
    kind: str
    value: float
    feature: Annotated[str, Doc("shaft: an outside cylinder")]
    thread: Annotated[bool, Doc("A threaded hole's callout")]
    tolerance: str


class PartDrawingData(TypedDict, total=False):
    sheet: result.Row
    views: list[result.Row]
    dimensions: list[DrawnDimension]
    report: list[str]
    problems: Annotated[int, Doc("Report lines starting with !")]


def _checked(wanted) -> list[dict]:
    """The wanted tolerances, refused before NX is touched when one is not clear."""
    for i, want in enumerate(wanted or []):
        field = f"/tolerances/{i}"
        if ("diameter" in want) == ("length" in want):
            fail("NX_INVALID_ARGUMENT", "Name one size: diameter or length", field=field)
        if ("fit" in want) == ("upper" in want):
            fail("NX_INVALID_ARGUMENT", "Give fit, or upper with an optional lower", field=field)
        if "lower" in want and ("fit" in want or not want["upper"] > want["lower"]):
            fail("NX_INVALID_ARGUMENT", "lower goes with upper and lies below it", field=field)
        if "upper" in want and "lower" not in want and not want["upper"] > 0:
            fail("NX_INVALID_ARGUMENT", "upper alone is +/-: give a positive value", field=field)
    return [dict(want) for want in wanted or []]


def _assembly(part) -> bool:
    root = getattr(getattr(part, "ComponentAssembly", None), "RootComponent", None)
    return bool(root is not None and root.GetChildren())


def play(tx: Tx, steps) -> dict | None:
    """Run a recipe's steps as child calls of ``tx``; what the recipe returns."""
    try:
        step = next(steps)
        while True:
            try:
                data = tx.run(step.tool, step.arguments, mode="recipe").get("data") or {}
            except NXError as error:  # refused: the recipe notes it, or ends the call
                if error.code in STOPS:
                    raise
                step = steps.send(None) if step.optional else steps.throw(error)
                continue
            step = steps.send(data)
    except StopIteration as end:
        return end.value


@tool(
    effect="model",
    label="Create part drawing",
    summary="Dimensioned drawing in one step",
    keywords=(
        "drawing",
        "dimensioned drawing",
        "drawing in one call",
        "automatic drawing",
        "zeichnung",
        "bemassen",
    ),
    requires=("work_part", "no_active_sketch"),
    cost="long",
    invalidates="deleted",
    example={"tolerances": [{"diameter": 25, "fit": "k6"}, {"length": 40, "upper": 0.1}]},
)
def nx_create_part_drawing(
    tx: Tx,
    *,
    tolerances: Annotated[list[WantedTolerance], Items(1, 30)] | None = None,
    general_tolerance: Annotated[str, Text(40), Doc("Title block; default ISO 2768-mK")]
    | None = None,
) -> PartDrawingData:
    """Create the whole dimensioned drawing of the work part in one call. New sheet, views,
    shaded picture, frame, title block, positions, hole, arc and shaft diameters. Pass the
    fits and tolerances of functional surfaces (bearing seats, mating bores) in tolerances;
    ask the engineer when a surface's function is unclear; the rest follows the general
    tolerance. Then one nx_capture_view; refine with nx_edit_dimension, nx_create_gdt."""
    wanted = _checked(tolerances)
    with tx.checks():
        part = tx.part
        run = recipe.Report(
            part_name=Path(target.file_name(part)).stem,
            root=Path(tx.workspace.root),
            inputs={
                "assembly": _assembly(part),
                "units": units.part_units(tx),
                "tolerances": wanted,
                "general_tolerance": general_tolerance,
            },
        )
    if run.inputs["assembly"] and wanted:
        fail("NX_UNSUPPORTED_OPTION", "An assembly drawing gets no dimensions, so no tolerances",
             field="/tolerances", hint="Draw the component's own part")  # fmt: skip
    sheet = play(tx, recipe.drawn(run))
    assert sheet is not None
    if run.checked:  # a step's overlap warning is out of date once later steps moved things:
        # the check of the finished sheet reports what is really left
        tx.warnings[:] = [w for w in tx.warnings if w["code"] != "NX_VIEW_OVERLAP"]
    rows = play(tx, recipe.listed("drawing_view"))
    keep = ("id", "kind", "name", "type")
    return {
        "sheet": {k: sheet[k] for k in keep if k in sheet},  # type: ignore[typeddict-item]
        "views": [
            {k: v[k] for k in keep if k in v}  # type: ignore[misc]
            for v in rows or []
            if v["details"]["sheet"] == sheet["name"]
        ],
        "dimensions": [
            {k: v for k, v in d.items() if v is not None}  # type: ignore[misc]
            for d in run.dimensions
        ],
        "report": run.lines,
        "problems": run.problems,
    }
