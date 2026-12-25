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
from typing import Annotated, Literal, TypedDict

from nx_mcp.core import catalogue, target
from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import NXError, fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, FaceRef, Items, Range, Text, forbid_extra
from nx_mcp.domains.drawing import marks, recipe
from nx_mcp.domains.drawing.gdt import FORM, Characteristic, check_frame
from nx_mcp.kit import result, select, units

STOPS = ("NX_CANCELLED", "NX_CALL_EXPIRED", "NX_OUTCOME_UNKNOWN", "NX_ROLLBACK_FAILED")


class WantedTolerance(TypedDict, total=False):
    diameter: Annotated[float, Doc("Size it belongs to (part units): this or length")]
    length: float
    fit: Annotated[str, Text(4, r"^[A-Za-z]{1,2}[0-9]{1,2}$"), Doc("H7 (hole), k6 (shaft)")]
    upper: Annotated[float, Doc("Deviation, part units; alone: +/- upper")]
    lower: float


forbid_extra(WantedTolerance)


class _SurfaceFrame(TypedDict):
    characteristic: Characteristic
    tolerance: Annotated[float, Range(gt=0)]


class SurfaceFrame(_SurfaceFrame, total=False):
    datums: Annotated[
        list[Annotated[str, Text(3, r"^[A-Z](-[A-Z])?$")]],
        Items(1, 3),
        Doc("Letters given as datum here; first may be common: A-B"),
    ]
    zone: Literal["diameter"]


class WantedSurface(TypedDict, total=False):
    diameter: Annotated[float, Doc("The surface: every one of this diameter, or face")]
    face: FaceRef
    ra: Annotated[float, Range(gt=0, le=1000), Doc("Roughness Ra in um")]
    process: Annotated[str, Text(24), Doc("Beside ra: ground, honed")]
    datum: Annotated[str, Text(1, r"^[A-Z]$")]
    geometry: Annotated[list[SurfaceFrame], Items(1, 4)]


forbid_extra(SurfaceFrame)
forbid_extra(WantedSurface)


class DrawnMark(TypedDict):
    id: str
    kind: str
    surface: str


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
    marks: list[DrawnMark]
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


def _surfaces(wanted) -> list[dict]:
    """The wanted surfaces, refused before NX when one is not clear."""
    rows = [dict(want) for want in wanted or []]
    letters = [w["datum"] for w in rows if "datum" in w]
    for i, want in enumerate(rows):
        field = f"/surfaces/{i}"
        if ("diameter" in want) == ("face" in want):
            fail("NX_INVALID_ARGUMENT", "Name the surface: diameter or face", field=field)
        if not {"ra", "datum", "geometry"} & set(want):
            fail("NX_INVALID_ARGUMENT", "Give ra, datum or geometry", field=field)
        if "process" in want and "ra" not in want:
            fail("NX_INVALID_ARGUMENT", "process goes with ra", field=f"{field}/process")
        if letters.count(want.get("datum")) > 1:
            fail("NX_INVALID_ARGUMENT", f"Datum {want['datum']} is given twice",
                 field=f"{field}/datum")  # fmt: skip
        for k, frame in enumerate(want.get("geometry") or []):
            _frame(frame, letters, f"{field}/geometry/{k}")
    return rows


def _frame(frame, letters, field) -> None:
    used = marks.used_letters(frame)
    check_frame({**frame, "datums": used} if used else frame, field)
    unknown = [x for x in used if x not in letters]
    if unknown:
        fail("NX_INVALID_ARGUMENT", f"No surface here carries datum {unknown[0]}",
             field=f"{field}/datums", hint=f"Give one of the surfaces datum: {unknown[0]!r}")  # fmt: skip
    if any("-" in d for d in (frame.get("datums") or [])[1:]):
        fail("NX_INVALID_ARGUMENT", "Only the first datum may be a common one",
             field=f"{field}/datums")  # fmt: skip
    if frame["characteristic"] not in FORM and not used and not frame[
        "characteristic"].startswith("profile"):  # fmt: skip
        fail("NX_INVALID_ARGUMENT", f"{frame['characteristic']} needs a datum",
             field=f"{field}/datums")  # fmt: skip


def _assembly(part) -> bool:
    root = getattr(getattr(part, "ComponentAssembly", None), "RootComponent", None)
    return bool(root is not None and root.GetChildren())


def _step(tx: Tx, step) -> dict:
    """One child call; NX's half-made object of a refused one is taken back."""
    spec = catalogue.get(step.tool)
    if spec is None or spec.effect != "model":
        return tx.run(step.tool, step.arguments, mode="recipe").get("data") or {}
    session = tx.session
    mark = session.SetUndoMark(tx.nx.Session.MarkVisibility.Invisible, "NXonaut drawing step")
    try:
        return tx.run(step.tool, step.arguments, mode="recipe").get("data") or {}
    except NXError as error:
        if not getattr(error, "unchanged", False):
            session.UndoToMark(mark, None)
        raise
    finally:
        session.DeleteUndoMark(mark, None)


def play(tx: Tx, steps) -> dict | None:
    """Run a recipe's steps as child calls of ``tx``; what the recipe returns."""
    try:
        step = next(steps)
        while True:
            try:
                data = _step(tx, step)
            except NXError as error:  # refused: the recipe notes it, or ends the call
                if error.code in STOPS:
                    raise
                step = steps.send(None) if step.optional else steps.throw(error)
                continue
            step = steps.send(data)
    except StopIteration as end:
        return end.value


def _rank(run: recipe.Report, view: dict) -> int:
    """NX lists a sheet's views in no useful order: front, projected, sections, picture."""
    if view["id"] == run.picture:
        return 3
    return {"base": 0, "projected": 1}.get(str(view.get("type")), 2)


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
    surfaces: Annotated[list[WantedSurface], Items(1, 30)] | None = None,
    general_tolerance: Annotated[str, Text(40), Doc("Title block; default ISO 2768-mK")]
    | None = None,
    general_roughness: Annotated[float, Range(gt=0, le=1000), Doc("Ra of all other surfaces")]
    | None = None,
) -> PartDrawingData:
    """Create the whole dimensioned drawing of the work part in one call. New sheet, views,
    shaded picture, frame, title block, positions, hole, arc and shaft diameters. Pass what
    functional surfaces (bearing seats, mating bores) need: fits in tolerances; roughness,
    grinding, datums, run-out in surfaces; ask the engineer when a function is unclear, never
    guess. Then one nx_capture_view."""
    wanted, functional = _checked(tolerances), _surfaces(surfaces)
    with tx.checks():
        part = tx.part
        select.faces(tx, [s["face"] for s in functional if "face" in s], "/surfaces")
        run = recipe.Report(
            part_name=Path(target.file_name(part)).stem,
            root=Path(tx.workspace.root),
            inputs={
                "assembly": _assembly(part),
                "units": units.part_units(tx),
                "tolerances": wanted,
                "surfaces": functional,
                "general_tolerance": general_tolerance,
                "general_roughness": general_roughness,
            },
        )
    if run.inputs["assembly"] and (wanted or functional or general_roughness):
        fail("NX_UNSUPPORTED_OPTION", "An assembly drawing gets no dimensions, so no tolerances "
             "or surfaces", field="/tolerances" if wanted else "/surfaces", hint="Draw the component's own part")  # fmt: skip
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
            for v in sorted(rows or [], key=lambda v: _rank(run, v))
            if v["details"]["sheet"] == sheet["name"]
        ],
        "dimensions": [
            {k: v for k, v in d.items() if v is not None}  # type: ignore[misc]
            for d in run.dimensions
        ],
        "marks": run.marks,  # type: ignore[typeddict-item]
        "report": run.lines,
        "problems": run.problems,
    }
