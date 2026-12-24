"""The one-click drawing as a recipe of catalogue calls: sheet, views, picture, frame,
title block, dimensions and tolerances.

A recipe is a generator that yields :class:`Step`, gets each step's ``data`` back and
writes what happened to its :class:`Report`. Two callers run the same recipe: the ribbon
buttons (``host/buttons.py``, one step per host tick) and ``nx_create_part_drawing``
(``part_drawing.py``, all steps under one undo mark). A recipe only adds.
"""

from __future__ import annotations

import datetime
from collections.abc import Generator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from nx_mcp.core.errors import NXError
from nx_mcp.domains.drawing import layout as plan
from nx_mcp.kit import layers

PRINCIPAL = ("front", "back", "top", "bottom", "left", "right")
GENERAL_TOLERANCE = "ISO 2768-mK"


@dataclass
class Step:
    """One catalogue call. ``optional``: a refusal is noted and the recipe gets None;
    else it is raised inside the recipe."""

    tool: str
    arguments: dict = field(default_factory=dict)
    title: str = ""
    optional: bool = False


Recipe = Generator[Step, Any, None]


@dataclass(kw_only=True)
class Report:
    """What a recipe works on and what it did. ``inputs``: ``assembly`` (no dimensions),
    ``units`` (part units), ``tolerances`` (rows of nx_create_part_drawing) and
    ``general_tolerance``."""

    part_name: str  # file name without .prt
    root: Path
    inputs: dict = field(default_factory=dict)
    lines: list[str] = field(default_factory=list)
    problems: int = 0
    dimensions: list[dict] = field(default_factory=list)  # id, kind, value, tolerance

    def say(self, text: str) -> None:
        self.lines.append(text)

    def problem(self, text: str) -> None:
        self.problems += 1
        self.lines.append("! " + text)


def pages(tool: str, arguments: dict, title: str = "") -> Generator[Step, Any, list[dict]]:
    """Every item of a paged read."""
    items: list[dict] = []
    offset: int | None = 0
    while offset is not None:
        data = yield Step(tool, {**arguments, "offset": offset, "limit": 200}, title)
        items += data["items"]
        offset = data["page"]["next_offset"]
    return items


def listed(kind: str) -> Generator[Step, Any, list[dict]]:
    return pages("nx_list_objects", {"kind": kind})


def _values(run: Report, sheet: dict, number: int, total: int) -> Generator[Step, Any, dict]:
    """The title-block texts known without asking: never invented ones."""
    values = {"title": run.part_name, "number": run.part_name, "author": "NXonaut"}
    found = yield Step(
        "nx_get_attributes",
        {"names": ["DB_PART_DESC", "DB_PART_NO", "DB_PART_REV"]},
        optional=True,
    )
    given = {}
    if found is not None:
        for row in found["items"][0]["attributes"]:
            given[row["name"].upper()] = str(row.get("value") or "").strip()
    for key, title in (("title", "DB_PART_DESC"), ("number", "DB_PART_NO"),
                       ("revision", "DB_PART_REV")):  # fmt: skip
        if given.get(title):
            values[key] = given[title]
    material = yield Step("nx_get_material", {}, optional=True)
    names = {i["material"] for i in (material or {}).get("items", []) if i.get("material")}
    if len(names) == 1:
        values["material"] = names.pop()
    rules = _rules(run.root)
    scale = sheet["details"].get("scale")
    if scale and scale[1]:
        values["scale"] = plan.scale_text(scale[0] / scale[1])
    values["date"] = plan.date_text(rules, datetime.date.today())
    values["sheet"] = f"{number}/{total}"
    return values


def _rules(root: Path) -> str:
    """The design-rule profile in force, lower case (``iso`` when none can be read)."""
    try:
        return str(layers.RULES(root)["profile"]).casefold() if layers.RULES else "iso"
    except Exception:
        return "iso"


def fill_title_block(run: Report, sheet: dict, sheets: list[dict], projection=None) -> Recipe:
    number = [s["id"] for s in sheets].index(sheet["id"]) + 1
    values = yield from _values(run, sheet, number, len(sheets))
    rules = _rules(run.root)
    lang = plan.language(rules)
    if projection:  # a sheet this button made: its projection and ISO 2768 are known
        first = projection == "first_angle"
        values["projection"] = {
            "de": "Methode 1" if first else "Methode 3",
            "en": "First angle" if first else "Third angle",
        }[lang]
        if rules != "us":
            values["tolerance"] = run.inputs.get("general_tolerance") or GENERAL_TOLERANCE
    block = yield Step("nx_get_drawing_table", {"sheet": sheet["id"]})
    if block.get("table") is None:
        width = sheet["details"]["size"][0]
        yield Step(
            "nx_create_drawing_table",
            {
                "kind": "title_block",
                "sheet": sheet["id"],
                "position": [width - plan.FRAME, plan.FRAME],
                "rows": plan.title_rows(values, lang),
                "widths": list(plan.TITLE_COLUMNS),
                "row_height": plan.TITLE_ROW,
            },
            "Filling in the title block",
        )
        run.say("Title block added and filled in")
    else:
        edits = plan.title_edits(block.get("cells") or [], values)
        if edits:
            yield Step(
                "nx_edit_drawing_table",
                {"table": block["table"]["id"], "kind": "title_block", "cells": edits},
                "Filling in the title block",
            )
            run.say(f"Title block: {len(edits)} empty cells filled in")
        else:
            run.say("Title block: no empty cell with a caption I know")
    if "material" not in values:
        run.problem("Title block without a material: the part has none, or several")


def dimension_views(run: Report, sheet: dict) -> Recipe:
    """Dimension the principal views of ``sheet`` no dimension stands beside."""
    views = [v for v in (yield from listed("drawing_view"))
             if v["details"]["sheet"] == sheet["name"]]  # fmt: skip
    every = yield from listed("dimension")
    dims = [d for d in every if d["details"].get("sheet") == sheet["name"]]
    free = {v["id"] for v in plan.undimensioned(views, dims)}
    flat = []
    for view in views:
        if view.get("type") not in ("base", "projected"):
            continue
        read = yield Step("nx_get_drawing_view", {"view": view["id"]})
        if read.get("orientation") in PRINCIPAL:
            flat.append(view)
    todo = [v for v in flat if v["id"] in free]
    if not todo:
        run.say("Dimensions: nothing to do, every view has some" if flat else
                "Dimensions: the sheet has no front, top or side view")  # fmt: skip
        return
    if len(flat) > len(todo):
        run.say(f"{len(flat) - len(todo)} views already have dimensions and stay as they are")
    edges = {}
    for view in todo:
        edges[view["id"]] = yield from pages("nx_list_view_edges", {"view": view["id"]})
    # A diameter one view shows face on is given there, not again from the side.
    faced = plan.face_on_diameters([row for rows in edges.values() for row in rows])
    left_out = 0
    refused: list[str] = []
    for view in todo:
        axes = plan.axes_of(flat)[view["id"]]
        for call in plan.dimension_calls(view["id"], edges[view["id"]], axes, faced):
            title = f"Dimensioning {view.get('name')}"
            left_out += call.get("left_out", 0)
            asked = call["arguments"]
            try:
                data = yield Step("nx_create_drawing_dimension", asked, title)
            except NXError as error:
                refused.append(str(error.message))
                continue
            size = "diameter" if asked["kind"] == "diameter" else "length"
            size = "radius" if asked["kind"] == "radius" else size
            rows = data.get("dimensions") or [data.get("dimension") or {}]
            for row in rows:
                made = {"id": row.get("id"), "kind": size, "value": row.get("value")}
                if call.get("feature"):
                    made["feature"] = call["feature"]
                run.dimensions.append(made)
            if call.get("count", 1) > 1 and rows[0].get("id"):
                yield Step(
                    "nx_edit_dimension",
                    {"dimension": rows[0]["id"], "appended": {"before": f"{call['count']}×"}},
                    title,
                    optional=True,
                )
    run.say(f"Dimensions: {len(run.dimensions)} added in {len(todo)} views")
    if refused:
        run.problem(f"NX refused {len(refused)} dimensions; the last: {refused[-1]}")
    if left_out:
        run.problem(f"{left_out} positions or diameters left out: too many for one view")
    yield from _tolerances(run)


def _tolerances(run: Report) -> Recipe:
    """Put the wanted tolerances on the dimensions just made."""
    wanted = run.inputs.get("tolerances") or []
    if not wanted:
        run.say("No fits or tolerances of its own: the general tolerance applies. Functional "
                "surfaces (bearing seats, mating bores) still need theirs")  # fmt: skip
        return
    for want in wanted:
        name = plan.tolerance_name(want)
        rows, why = plan.toleranced(run.dimensions, want)
        if why:
            run.problem(f"{name}: not set, {why}")
        for row in rows:
            try:
                yield Step(
                    "nx_edit_dimension",
                    {"dimension": row["id"], "tolerance": plan.tolerance_of(want)},
                    "Setting the tolerances",
                )
            except NXError as error:
                if not want.get("fit"):
                    run.problem(f"{name}: NX refused it: {error.message}")
                    continue
                # A class NX or the tool does not take (j6, s6): the class as plain text.
                done = yield Step(
                    "nx_edit_dimension",
                    {"dimension": row["id"], "appended": {"after": f" {want['fit']}"}},
                    "Setting the tolerances",
                    optional=True,
                )
                if done is None:
                    run.problem(f"{name}: NX refused it: {error.message}")
                    continue
                run.say(f"{name}: written as text, without the deviations ({error.message})")
            row["tolerance"] = want.get("fit") or name.split(" ", 1)[1]


def _bounds() -> Generator[Step, Any, tuple[list[float], list[float]]]:
    data = yield Step("nx_measure_bounds", {}, "Measuring the part")
    return data["min"], data["max"]


def draw_sheet(run: Report) -> Generator[Step, Any, dict]:
    """A new sheet with views, picture and frame; the sheet's row."""
    low, high = yield from _bounds()
    factor = 25.4 if run.inputs.get("units") == "in" else 1.0
    layout = plan.drawing_layout([v * factor for v in low], [v * factor for v in high])
    projection = "third_angle" if _rules(run.root) == "us" else "first_angle"
    made = yield Step(
        "nx_create_drawing_sheet",
        {"size": layout["sheet"], "scale": layout["scale"], "projection": projection},
        "Creating the drawing sheet",
    )
    sheet = made["sheet"]["id"]
    yield Step("nx_set_sheet_borders", {"sheet": sheet}, "Drawing the frame", optional=True)
    rows = layout["views"]
    front = yield Step(
        "nx_create_drawing_view",
        {"type": "base", "sheet": sheet, "orientation": rows[0]["orientation"],
         "position": layout["front"], "scale": layout["scale"]},
        "Placing the views",
    )  # fmt: skip
    # position is NX's reference point: move the view so its border stands at the plan.
    off = [w - c for w, c in zip(layout["front"], front["center"], strict=True)]
    if max(map(abs, off)) > 1.0:
        where = [p + d for p, d in zip(front["position"], off, strict=True)]
        yield Step(
            "nx_edit_drawing_view", {"view": front["view"]["id"], "position": where}, optional=True
        )
    # The view below the front (first angle: from above) and the one to its right.
    sides = ("bottom" if projection == "first_angle" else "top", "right")
    for _row, side in zip(rows[1:], sides, strict=False):
        yield Step(
            "nx_create_drawing_view",
            {"type": "projected", "parent": front["view"]["id"], "direction": side,
             "spacing": plan.GAP},
            "Placing the views",
            optional=True,
        )  # fmt: skip
    sheets = yield from listed("drawing_sheet")
    row = next(s for s in sheets if s["id"] == sheet)
    views = [v for v in (yield from listed("drawing_view")) if v["details"]["sheet"] == row["name"]]
    place = plan.pictorial(layout, [v["details"]["bounds"] for v in views])
    if place is not None:
        center, scale = place
        picture = yield Step(
            "nx_create_drawing_view",
            {"type": "base", "sheet": sheet, "orientation": "isometric",
             "position": center, "scale": scale},
            "Placing the picture",
            optional=True,
        )  # fmt: skip
        if picture is not None:
            yield Step(
                "nx_edit_drawing_view",
                {"view": picture["view"]["id"], "style": {"rendering": "fully_shaded"}},
                optional=True,
            )
    run.say(f"Drawing: sheet {row['name']}, {layout['sheet'].upper()}, "
            f"scale {plan.scale_text(layout['scale'])}, {len(views)} views")  # fmt: skip
    yield from fill_title_block(run, row, sheets, projection)
    return row


def drawn(run: Report) -> Generator[Step, Any, dict]:
    """The whole drawing; the new sheet's row."""
    sheet = yield from draw_sheet(run)
    if run.inputs.get("assembly"):
        run.say("An assembly drawing gets no automatic dimensions")
    else:
        yield from dimension_views(run, sheet)
    return sheet


def dimension_sheet(run: Report) -> Recipe:
    sheets = yield from listed("drawing_sheet")
    if not sheets:
        run.problem("The part has no drawing yet: click Create Drawing first")
        return
    sheet = next((s for s in sheets if s["details"].get("active")), None)
    if sheet is None:
        if len(sheets) > 1:
            run.problem("Open the sheet to dimension first: the part has several")
            return
        sheet = sheets[0]
        yield Step("nx_activate_drawing_sheet", {"sheet": sheet["id"]}, "Opening the sheet")
    if run.inputs.get("assembly"):
        run.say("An assembly drawing gets no automatic dimensions")
    else:
        yield from dimension_views(run, sheet)
    yield from fill_title_block(run, sheet, sheets)
