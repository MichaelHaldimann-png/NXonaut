"""The one-click drawing as a recipe of catalogue calls: sheet, views, picture, frame,
title block, dimensions and tolerances, and a last check of the finished sheet.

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
from nx_mcp.domains.drawing import marks as symbols
from nx_mcp.domains.drawing import placing
from nx_mcp.domains.drawing import sections as cuts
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
    ``units`` (part units), ``tolerances`` and ``surfaces`` (rows of
    nx_create_part_drawing), ``general_tolerance`` and ``general_roughness``."""

    part_name: str  # file name without .prt
    root: Path
    inputs: dict = field(default_factory=dict)
    lines: list[str] = field(default_factory=list)
    problems: int = 0
    dimensions: list[dict] = field(default_factory=list)  # id, kind, value, tolerance
    notes: list[str] = field(default_factory=list)  # ids of the notes and symbols it made
    marks: list[dict] = field(default_factory=list)  # id, kind, surface
    skipped: set[tuple[str, float]] = field(default_factory=set)  # sizes left out on purpose
    taken: list[list[float]] = field(default_factory=list)  # sheet rectangles in use
    picture: str = ""  # the shaded view
    checked: bool = False  # the finished sheet was looked at

    def say(self, text: str) -> None:
        self.lines.append(text)

    def problem(self, text: str) -> None:
        self.problems += 1
        self.lines.append("! " + text)


def counted(number: int, one: str, many: str = "") -> str:
    """``1 text``, ``2 texts``."""
    return f"{number} {one if number == 1 else many or one + 's'}"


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
    block = {}  # a sheet this recipe just made has none
    if not projection:
        block = yield Step("nx_get_drawing_table", {"sheet": sheet["id"]})
    if block.get("table") is None:
        rows = plan.title_rows(values, lang)
        position, widths = plan.title_place(sheet["details"]["size"], rows)
        yield Step(
            "nx_create_drawing_table",
            {
                "kind": "title_block",
                "sheet": sheet["id"],
                "position": position,
                "rows": rows,
                "widths": widths,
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
            run.say(f"Title block: {counted(len(edits), 'empty cell')} filled in")
        else:
            run.say("Title block: no empty cell with a caption I know")
    if "material" not in values:
        run.problem("Title block without a material: the part has none, or several")


def _on(sheet: dict, kind: str) -> Generator[Step, Any, list[dict]]:
    rows = yield from listed(kind)
    return [r for r in rows if r["details"].get("sheet") == sheet["name"]]


def dimension_views(run: Report, sheet: dict, own: bool = False) -> Recipe:
    """Dimension the principal views of ``sheet`` no dimension stands beside, with centre
    lines. ``own``: the recipe made the sheet, so it may move the views to make room."""
    views = yield from _on(sheet, "drawing_view")
    dims = yield from _on(sheet, "dimension")
    free = {v["id"] for v in plan.undimensioned(views, dims)}
    flat, scales, shown = [], {}, {}
    for view in views:
        if view.get("type") not in ("base", "projected"):
            continue
        read = yield Step("nx_get_drawing_view", {"view": view["id"]})
        if read.get("orientation") in PRINCIPAL:
            flat.append(view)
            scales[view["id"]] = float(read.get("scale") or 1.0)
            shown[view["id"]] = read.get("sheet_axes")
    todo = [v for v in flat if v["id"] in free]
    if not todo:
        run.say("Dimensions: nothing to do, every view has some" if flat else
                "Dimensions: the sheet has no front, top or side view")  # fmt: skip
        return
    if len(flat) > len(todo):
        run.say(f"{counted(len(flat) - len(todo), 'view')} with dimensions already: left as is")
    edges = {}
    for view in todo:
        edges[view["id"]] = yield from pages("nx_list_view_edges", {"view": view["id"]})
    # A keyway has its own dimensions, with those of its section.
    own_edges = {e for row in run.inputs.get("sections") or [] if own
                 for e in row.get("outline") or []}  # fmt: skip
    # A diameter one view shows face on is given there, not again from the side.
    faced = plan.face_on_diameters([row for rows in edges.values() for row in rows])
    beside, axes = plan.neighbours(flat), plan.axes_of(flat)
    part_mm = 25.4 if run.inputs.get("units") == "in" else 1.0
    plans = [
        placing.plan_view(
            v["id"], v["details"]["bounds"],
            [e for e in edges[v["id"]] if e["id"] not in own_edges], scales[v["id"]] * part_mm,
            axes[v["id"]], faced=faced, tolerances=run.inputs.get("tolerances") or [],
            blocked=beside[v["id"]], near=scales[v["id"]],
        )
        for v in todo
    ]  # fmt: skip
    run.skipped = {s for p in plans for s in p.skipped}
    wanted = yield from _wanted_marks(run, plans, edges)
    todo_cuts = _cuts(run, plans, shown, edges, scales, part_mm) if own else []
    if own:
        views = yield from _arrange(run, sheet, views, plans, wanted)
    size = sheet["details"]["size"]
    planned = {p.view for p in plans}
    run.taken = [plan.title_box(size), *(p.box for p in plans)]
    if run.inputs.get("general_roughness"):
        run.taken.append(plan.finish_box(size))
    run.taken += [v["details"]["bounds"] for v in views if v["id"] not in planned]
    run.taken += [d["details"]["bounds"] for d in dims if d["details"].get("bounds")]
    refused: list[str] = []
    in_sections = yield from _sections(run, todo_cuts, plans, scales, part_mm)
    for view_plan in plans:
        yield from _centre_lines(view_plan, edges[view_plan.view])
        yield from _dimension(run, view_plan, size, refused)
    for view_plan in in_sections:
        yield Step("nx_create_centerline", {"view": view_plan.view, "kind": "automatic"},
                   "Drawing the centre lines", optional=True)  # fmt: skip
        yield from _dimension(run, view_plan, size, refused)
    run.say(
        f"Dimensions: {len(run.dimensions)} added in "
        f"{counted(len(todo) + len(in_sections), 'view')}"
    )
    if refused:
        run.problem(f"NX refused {counted(len(refused), 'dimension')}; the last: {refused[-1]}")
    left_out = sum(p.left_out for p in plans)
    if left_out:
        run.problem(f"Left out: {counted(left_out, 'position or diameter', 'positions or diameters')}"
                    ", too many for one view")  # fmt: skip
    if any(p.simplified for p in plans):
        _simplified(run)
    yield from _tolerances(run)
    yield from _place_marks(run, wanted, plans, edges, size)


def _cuts(run: Report, plans, shown, edges, scales, part_mm: float) -> list[tuple[dict, str, list]]:
    """``(section row, parent view, arrow)`` of the sections to draw, with the room they and
    their cutting lines need added to the ``plans``. ``shown``: the sheet axes of each view."""
    out = []
    first_angle = run.inputs.get("projection") != "third_angle"
    for row in run.inputs.get("sections") or []:
        done = sum(
            cuts.lengthwise(row, shown[p.view], edges[p.view], p, scales[p.view] * part_mm,
                            run.inputs.get("tolerances") or [])
            for p in plans
        )  # fmt: skip
        if row["kind"] == "keyway" and done < row["count"]:
            size = f" {row['length']:g}" if "length" in row and row["count"] == 1 else ""
            run.problem(f"{_cut_name(row)}: add its length{size} and its place along the shaft"
                        + (f", {row['count'] - done} of {row['count']}" if row["count"] > 1 else ""))  # fmt: skip
        cut = cuts.cut_of(row, list(shown.items()), first_angle)
        if cut is None:
            run.problem(f"{_cut_name(row)}: no section view, add one "
                        + ("across" if row["kind"] == "keyway" else "along") + " the shaft")  # fmt: skip
            continue
        parent = next((p for p in plans if p.view == cut[0]), None)
        if parent is not None:
            axes, scale = shown[cut[0]], scales[cut[0]] * part_mm
            row = cuts.clearest(row, axes, edges[cut[0]], parent, scale)
            cut = cuts.cut_of(row, [(cut[0], axes)], first_angle) or cut
        out.append((row, *cut))
        for p in plans:
            if p.view == cut[0]:
                p.gap.update(cuts.gaps(cut[1]))
    if len(plans) == 1:  # they stand under the only view
        rooms = [cuts.room(row, scales[parent] * part_mm) for row, parent, _arrow in out]
        plans[0].below = max((h for _w, h in rooms), default=0.0)
    return out


def _cut_name(row: dict) -> str:
    if row["kind"] == "keyway":
        return f"Keyway {row['width']:g} wide on \u2300{row['diameter']:g}"
    return "Bore " + ", ".join(f"\u2300{s['diameter']:g}" for s in row["steps"])


def _sections(run: Report, todo, plans, scales, part_mm: float) -> Generator[Step, Any, list]:
    """The section views with their names; the plans of their dimensions."""
    title = "Cutting the part"
    out: list[placing.ViewPlan] = []
    if not todo:
        return out
    before = yield from listed("drawing_view")
    number = sum("section" in str(v.get("type")) for v in before)
    known = {a["id"] for a in (yield from listed("annotation"))}
    around = [placing.extent([p]) for p in plans]
    if len(plans) == 1:
        around[0][1] += plans[0].below
    for row, parent, arrow in todo:
        name, scale = _cut_name(row), scales[parent] * part_mm
        area = _section_area(run, row, cuts.room(row, scale), parent, plans, around)
        if area is None:
            run.problem(f"{name}: no room for its section view, take a larger sheet")
            continue
        asked = {"type": "section", "parent": parent, "center": row["center"],
                 "arrow_direction": arrow, "position": cuts.spot(row, area, scale)}  # fmt: skip
        made = yield Step("nx_create_drawing_view", asked, title, optional=True)
        if made is None:
            run.problem(f"{name}: NX refused its section view")
            continue
        run.taken.append(area)
        label = cuts.name_of(number)
        number += 1
        middle = [(area[0] + area[2]) / 2, area[3] - cuts.LABEL / 2]
        width = len(label) * placing.CHAR
        note = yield Step("nx_create_note",
                          {"text": [label], "origin": placing.corner(middle, width)},
                          title, optional=True)  # fmt: skip
        if (note or {}).get("annotation"):
            run.notes.append(note["annotation"]["id"])
        rows = yield from listed("annotation")
        run.taken += cuts.letters([a for a in rows if a["id"] not in known], arrow)
        known |= {a["id"] for a in rows}
        found = cuts.plan(row, made["view"]["id"], made.get("sheet_axes"), made["center"], scale,
                          run.inputs.get("tolerances") or [])  # fmt: skip
        if found is None:
            run.problem(f"{name}: add its dimensions in the section view {label}")
            continue
        out.append(found)
        run.say(f"Section {label}: {name[0].lower()}{name[1:]}")
    return out


def _section_area(run, row, room, parent, plans, around) -> list[float] | None:
    """The box of a section view: under the only view (a cut along the axis in line with
    it), else wherever the sheet has room."""
    w, h = room
    if len(plans) == 1:
        box, top = plans[0].box, around[0][1]
        x = (box[0] + box[2]) / 2
        area = [x - w / 2, top - h, x + w / 2, top]
        size = run.inputs["size"]
        frame = [plan.BINDING, plan.FRAME, size[0] - plan.FRAME, size[1] - plan.FRAME]
        inside = (area[0] >= frame[0] and area[1] >= frame[1]
                  and area[2] <= frame[2] and area[3] <= frame[3])  # fmt: skip
        if inside and not any(placing.overlap(area, t) for t in run.taken):
            return area
    place = plan.free_place(run.inputs["size"], [*run.taken, *around], w, h)
    return None if place is None else placing.around(place, w, h)


def _simplified(run: Report) -> None:
    """Say that a view shows only its main sizes, and which overall sizes have no edge."""
    given = [d["value"] for d in run.dimensions if d.get("value") is not None]
    part_mm = 25.4 if run.inputs.get("units") == "in" else 1.0
    open_ = [e / part_mm for e in run.inputs.get("extents") or []
             if not any(abs(v * part_mm - e) <= 1.0 for v in given)]  # fmt: skip
    text = ("A shape with many fillets or drafts: only its bores, their distances and outer "
            "sizes are dimensioned. Add what its function needs")  # fmt: skip
    if open_:
        text += "; overall sizes without a straight edge: " + ", ".join(f"{v:.4g}" for v in open_)
    run.problem(text)


def _comma(run: Report) -> bool:
    """Whether the sheet writes decimals with a comma."""
    return run.inputs.get("units") != "in" and _rules(run.root) != "us"


def _wanted_marks(run: Report, plans, edges) -> Generator[Step, Any, list[symbols.Mark]]:
    """The symbols of the wanted surfaces, with the room they need added to the plans."""
    surfaces = run.inputs.get("surfaces") or []
    if not surfaces:
        return []
    refs = list(dict.fromkeys(s["face"] for s in surfaces if "face" in s))
    faces: dict[str, dict[str, dict]] = {}
    for p in plans if refs else []:
        asked = {"view": p.view, "faces": refs, "limit": 1}
        data = yield Step("nx_list_view_edges", asked, "Finding the surfaces")
        faces[p.view] = dict(zip(refs, data.get("faces") or [], strict=False))
    marks, problems = symbols.plan(surfaces, plans, edges, faces, _comma(run))
    for text in problems:
        run.problem(text)
    for p in plans:
        p.mark_room = symbols.room(marks, p)
    return marks


def _place_marks(run: Report, wanted, plans, edges, size) -> Recipe:
    """Datum letters, surface symbols and tolerance frames, each at a free place."""
    if not wanted:
        return
    title = "Adding surface symbols and tolerance frames"
    inside = [plan.BINDING + 2, plan.FRAME + 2, size[0] - plan.FRAME - 2, size[1] - plan.FRAME - 2]
    used: dict[str, list[symbols.Placed]] = {}
    datums: set[str] = set()
    before = len(run.marks)
    spots: dict[int, symbols.Placed | None] = {}
    for p in plans:
        own = [m for m in wanted if m.view == p.view]
        if own:
            drawn = [(e["start"], e["end"]) for e in edges[p.view] if e["type"] == "line"]
            found = symbols.place_all(own, p.box, [_moved(s, p) for s in drawn], run.taken, inside)
            spots.update((id(m), spot) for m, spot in zip(own, found, strict=True))
            run.taken += [spot.box for spot in found if spot]
    for mark in wanted:
        what = f"{symbols.name(run.inputs['surfaces'][mark.surface])}: {mark.kind}"
        call = dict(mark.call)
        if any(x not in datums for x in mark.letters):
            run.problem(f"{what} left out, its datum is missing")
            continue
        placed = spots[id(mark)]
        if placed is None:
            run.problem(f"{what} left out, there is no room for it: take a larger sheet")
            continue
        square = mark.kind == "datum"  # NX places its box itself, straight off the point
        high = placed.box[3] if square else (placed.box[1] + placed.box[3]) / 2
        origin = [round(placed.box[0], 3), round(high, 3)]
        call.update(object=placed.target.ref, origin=origin,
                    leader_at=[round(v, 3) for v in placed.arrow])  # fmt: skip
        try:
            made = yield Step(mark.tool, call, title)
        except NXError as error:
            run.problem(f"{what}: NX refused it: {error.message}")
            continue
        used.setdefault(mark.view, []).append(placed)
        ref = (made.get("annotation") or {}).get("id")
        if ref is None:
            continue
        if mark.kind == "datum":
            datums.add(mark.call["letter"])
        run.notes.append(ref)
        run.marks.append({"id": ref, "kind": mark.kind,
                          "surface": symbols.name(run.inputs["surfaces"][mark.surface])})  # fmt: skip
        if not square:
            yield from _settle(ref, origin, made.get("box"), placed.box, title)
        elif made.get("box"):
            placed.box = [float(v) for v in made["box"]]
        symbols.grown(placed, made.get("box"))
    run.taken += [p.box for rows in used.values() for p in rows]
    run.say("Functional surfaces: "
            + counted(len(run.marks) - before, "symbol or frame", "symbols and frames"))  # fmt: skip


def _moved(segment, view_plan) -> tuple[list[float], list[float]]:
    """A drawn edge read before the view was moved, where it stands now."""
    dx, dy = view_plan.moved
    a, b = segment
    return [a[0] + dx, a[1] + dy], [b[0] + dx, b[1] + dy]


def _settle(ref: str, origin, got, wanted, title: str) -> Recipe:
    """Move a symbol so its box as NX drew it stands in the middle of the planned one:
    what a symbol's origin means differs from kind to kind."""
    if not got:
        return
    off = [(wanted[i] + wanted[i + 2] - got[i] - got[i + 2]) / 2 for i in (0, 1)]
    if max(map(abs, off)) > 0.5:
        spot = [round(o + d, 3) for o, d in zip(origin, off, strict=True)]
        asked = {"annotation": ref, "position": spot}
        yield Step("nx_edit_annotation", asked, title, optional=True)


def _general_finish(run: Report, sheet: dict) -> Recipe:
    """The surface of everything without a symbol of its own, above the title block, with
    the other values in brackets (ISO 21920-1)."""
    ra = run.inputs.get("general_roughness")
    if not ra:
        return
    views = yield from _on(sheet, "drawing_view")
    comma = _comma(run)
    others = sorted({s["ra"] for s in run.inputs.get("surfaces") or [] if s.get("ra")} - {ra})
    x0, y0, _x1, _y1 = plan.finish_box(sheet["details"]["size"])
    asked = {"view": views[0]["id"], "symbol": "surface_finish",
             "roughness_ra": symbols.finish_text(ra, comma), **symbols.SYMBOL[comma]}  # fmt: skip
    place = [round(x0 + 6, 3), round(y0 + 6, 3)]
    made = yield Step("nx_create_drawing_symbol", {**asked, "origin": place},
                      "Adding the general surface", optional=True)  # fmt: skip
    if made is None:
        run.problem("NX refused the general surface symbol")
        return
    ids = [(made.get("annotation") or {}).get("id")]
    if others:
        text = "(" + "  ".join(f"Ra {symbols.finish_text(v, comma)}" for v in others) + ")"
        # Level with the value of the symbol, whose foot stands at ``place``.
        beside = [round(place[0] + 24, 3), round(place[1] + symbols.VALUE_HIGH, 3)]
        note = yield Step("nx_create_note", {"text": [text], "origin": beside},
                          "Adding the general surface", optional=True)  # fmt: skip
        ids.append(((note or {}).get("annotation") or {}).get("id"))
    run.notes += [i for i in ids if i]
    run.say(f"General surface Ra {symbols.finish_text(ra, comma)} above the title block")


def _arrange(run: Report, sheet, views, plans, wanted=()) -> Generator[Step, Any, list[dict]]:
    """Move the views so they and their dimensions stand in the middle of the free sheet;
    the views as they are then."""
    general = bool(run.inputs.get("general_roughness"))
    areas = plan.free_areas(sheet["details"]["size"], general)
    (dx, dy), fits = placing.arrange(plans, areas)
    if not fits:
        run.problem("The sheet is tight for the views and their dimensions: check for overlaps, "
                    "or use a smaller scale")  # fmt: skip
    front = next((v for v in views if v.get("type") == "base"), None)
    if front is None or max(abs(dx), abs(dy)) < 1.0:
        return views
    at = front["details"].get("position") or front["details"]["center"]
    yield Step(
        "nx_edit_drawing_view",
        {"view": front["id"], "position": [round(at[0] + dx, 3), round(at[1] + dy, 3)]},
        "Making room for the dimensions",
        optional=True,
    )  # fmt: skip
    now = yield from _on(sheet, "drawing_view")
    old = {v["id"]: v["details"]["bounds"] for v in views}
    moved = {v["id"]: v["details"]["bounds"] for v in now}
    for p in plans:
        a, b = old[p.view], moved[p.view]
        placing.shift(p, b[0] - a[0], b[1] - a[1])
        symbols.shift(wanted, p.view, b[0] - a[0], b[1] - a[1])
    return now


def _centre_lines(view_plan: placing.ViewPlan, edges: list[dict]) -> Recipe:
    """Pitch circles, centre marks and shaft axes; one NX refuses is left out."""

    def line(kind, objects=None):
        asked = {"view": view_plan.view, "kind": kind}
        if objects:
            asked["objects"] = objects
        return Step("nx_create_centerline", asked, "Drawing the centre lines", optional=True)

    for holes in view_plan.pitches:
        yield line("bolt_circle", holes)
    if any(placing.closed(e) for e in edges):
        yield line("automatic")
    for first, last, *faces in view_plan.axes:
        made = (yield line("between_edges", [first, last])) if first != last else None
        if made is None:  # one line per step instead of one over the whole shaft
            for face in faces:
                yield line("axis", [face])


def _dimension(run: Report, view_plan: placing.ViewPlan, size, refused: list[str]) -> Recipe:
    """Make a view's planned dimensions at their places."""
    title = "Dimensioning"
    frame = [plan.BINDING, plan.FRAME, size[0] - plan.FRAME, size[1] - plan.FRAME]
    astray = 0
    shallow: list[str] = []  # threads whose callout says neither through nor how deep

    def make(asked: dict, count: int = 1, prefix: str = "", **known):
        nonlocal astray
        try:
            data = yield Step("nx_create_drawing_dimension", asked, title)
        except NXError as error:
            return str(error.message)
        kind = asked["kind"]
        kind = "diameter" if prefix == "<O>" or kind == "hole_callout" else kind
        kind = kind if kind in ("diameter", "radius") else "length"
        rows = data.get("dimensions") or [data.get("dimension") or {}]
        for row in rows:
            made = {"id": row.get("id"), "kind": kind, "value": row.get("value")}
            run.dimensions.append({**made, **{k: v for k, v in known.items() if v}})
        text = f"{count}\u00d7 " if count > 1 else ""
        appended = {"before": text.strip() + prefix} if text or prefix else {}
        callout = data.get("callout") or {}
        if known.get("thread"):
            if callout.get("through"):
                appended["after"] = plan.through_word(_rules(run.root))
            elif not {"depth", "thread_depth"} & set(callout.get("parameters") or {}):
                shallow.append(" ".join(callout.get("text") or ["a thread"]))
        if appended and rows[0].get("id"):
            yield Step(
                "nx_edit_dimension",
                {"dimension": rows[0]["id"], "appended": appended},
                title,
                optional=True,
            )
        box = data.get("bounds")
        if box:
            run.taken.append(box)
            outside = box[0] < frame[0] or box[1] < frame[1]
            astray += outside or box[2] > frame[2] or box[3] > frame[3]
        return None

    def note(refusal):
        if refusal:
            refused.append(refusal)

    for line, point in placing.stacked(view_plan, run.taken):
        upright = line.side in ("left", "right")
        origin = placing.corner(point, line.text, 90 if upright else 0)
        asked = {**line.arguments, "origin": origin}
        note((yield from make(asked, prefix=line.prefix, feature=line.feature,
                              display=line.display)))  # fmt: skip
    for asked in view_plan.ordinates:
        note((yield from make(asked)))
    inside = [frame[0] + 2, frame[1] + 2, frame[2] - 2, frame[3] - 2]
    for radial, ref, point in placing.radial_points(view_plan, run.taken, inside):
        spot = {}
        if point:
            along = placing.reads_along(radial, ref, point)
            spot = {"origin": placing.corner(point, radial.text, along)}
        if radial.threaded:  # M6, not its core hole
            asked = {
                "view": view_plan.view,
                "kind": "hole_callout",
                "first": ref,
                "short": True,
                **spot,
            }
            if (yield from make(asked, radial.count, thread=True)) is None:
                continue
        asked = {"first": ref, **radial.arguments, **spot}
        note((yield from make(asked, radial.count, radial.prefix)))
    if shallow:
        run.problem("Add the depth of the thread, the callout does not give it: "
                    + "; ".join(shallow))  # fmt: skip
    if astray:
        run.problem(f"Over the drawing frame: {counted(astray, 'dimension')}. Move them or take "
                    "a larger sheet")  # fmt: skip


def _tolerances(run: Report) -> Recipe:
    """Put the wanted tolerances on the dimensions just made."""
    wanted = run.inputs.get("tolerances") or []
    if not wanted:
        run.say("No fits or tolerances of its own: the general tolerance applies. Functional "
                "surfaces (bearing seats, mating bores) still need theirs")  # fmt: skip
        return
    aside = []  # deviations with no room at the dimension: listed on the sheet
    comma = _comma(run)
    for want in wanted:
        name = plan.tolerance_name(want)
        rows, why = plan.toleranced(run.dimensions, want)
        if why:
            run.problem(f"{name}: not set, {why}")
        for row in rows:
            display = row.pop("display", "")
            try:
                data = yield Step(
                    "nx_edit_dimension",
                    {"dimension": row["id"], "tolerance": plan.tolerance_of(want, display)},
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
            else:
                if display == "symbol":
                    aside.append(plan.deviation_text(want, data.get("tolerance") or {}))
                    # As the dimensions of this sheet show their decimals.
                    shown = (data.get("format") or {}).get("decimal_separator")
                    comma = shown == "comma" if shown else comma
            row["tolerance"] = want.get("fit") or name.split(" ", 1)[1]
    texts = list(dict.fromkeys(t for t in aside if t))
    if texts:
        yield from _deviations(run, [t.replace(".", ",") for t in texts] if comma else texts)


def _deviations(run: Report, texts: list[str]) -> Recipe:
    """A note with the deviations of the fits that show only their class."""
    w, h = max(map(len, texts)) * placing.CHAR, len(texts) * 6.0
    place = plan.free_place(run.inputs["size"], run.taken, w, h, low=True)
    if place is None:
        run.problem("No room for the deviations of the fits: " + "; ".join(texts))
        return
    asked = {"text": texts, "origin": [round(place[0] - w / 2, 3), place[1]]}
    made = yield Step("nx_create_note", asked, "Setting the tolerances", optional=True)
    if made is None:
        run.problem("NX refused the note with the deviations: " + "; ".join(texts))
    else:
        run.taken.append(made.get("bounds") or placing.around(place, w, h))
        if made.get("annotation"):
            run.notes.append(made["annotation"]["id"])


OPEN_ROWS = 8  # sizes not on the sheet that the report names
FAULTS = {
    "covered": "covered by {by}",
    "off_middle": "not in the middle of its dimension line",
    "outside_frame": "outside the frame",
    "in_table": "over a table",
    "views_overlap": "lies over another view",
}


def _fault(row: dict) -> str:
    names = {"the frame": "a mark of the frame"}
    by = ["another text or line" if ":" in b else names.get(b, b) for b in row.get("by", [])]
    text = FAULTS.get(row["kind"], row["kind"]).format(by=" and ".join(dict.fromkeys(by)))
    return f"{row.get('text') or row['id']}: {text}"


def _open_size(row: dict) -> str:
    size = f"{row['size']:g}"
    text = {"diameter": f"⌀{size}", "radius": f"R{size}", "slot": f"slot {size} wide",
            "chamfer": f"chamfer {size} x 45°"}.get(row["kind"], f"step {size}")  # fmt: skip
    return text + (f" ({row['faces']} faces)" if row["faces"] > 1 else "")


def check(run: Report, sheet: dict, own: bool = False) -> Recipe:
    """The last look at the sheet as NX drew it: moves the texts of this run that cannot be
    read well, adds sizes still missing (``own``: on a sheet the recipe made), looks once
    more and reports what is left."""
    title = "Checking the drawing"
    look = Step("nx_check_drawing", {"sheet": sheet["id"]}, title, optional=True)
    found = yield look
    if found is None:
        run.problem("The finished sheet could not be checked: look at it once yourself")
        return
    drawing_own = own and not run.inputs.get("assembly")
    changed = added = 0

    def missing() -> list[dict]:
        rows = found.get("missing", []) if drawing_own else []
        return [m for m in rows if (m["kind"], round(m["size"], 3)) not in run.skipped]

    for want in missing():
        if "edge" not in want:
            continue
        asked = {"view": want["view"], "kind": want["kind"], "first": want["edge"]}
        made = yield Step("nx_create_drawing_dimension", asked, title, optional=True)
        if made is not None and made.get("dimension"):
            row = made["dimension"]
            run.dimensions.append(
                {"id": row.get("id"), "kind": want["kind"], "value": row.get("value")}
            )
            added += 1
    if added:  # the new texts need a place as well
        found = (yield look) or found
    mine = {d["id"] for d in run.dimensions} | set(run.notes)
    for move in found.get("fixes", []):
        if move["annotation"] in mine:
            done = yield Step("nx_edit_annotation", move, title, optional=True)
            changed += done is not None
    if changed:
        found = (yield look) or found
    run.checked = True
    left = [f for f in found.get("faults", []) if own or f["id"] in mine]
    others = len(found.get("faults", [])) - len(left)
    fixed = [f"{counted(changed, 'text')} moved"] * bool(changed)
    fixed += [f"{counted(added, 'size')} added"] * bool(added)
    run.say(f"Checked the finished sheet: {counted(found.get('texts', 0), 'text')}"
            + "".join(f", {t}" for t in fixed)
            + ("" if left else ", all clear"))  # fmt: skip
    for row in left:
        run.problem(_fault(row))
    if others:
        run.problem(f"{counted(others, 'fault')} on what was there before: nx_check_drawing "
                    "lists them")  # fmt: skip
    for want in missing():
        sign = {"diameter": "⌀", "radius": "R"}.get(want["kind"], "")
        run.problem(f"Missing size: {sign}{want['size']:g}")
    if drawing_own:
        said = {(w["kind"], round(w["size"], 3)) for w in missing()}
        rows = [r for r in found.get("undimensioned", [])
                if (r["kind"], round(r["size"], 3)) not in said]  # fmt: skip
        if rows:
            run.problem("Not dimensioned, add what the part needs (section or detail view): "
                        + ", ".join(map(_open_size, rows[:OPEN_ROWS]))
                        + (f" and {len(rows) - OPEN_ROWS} more" if len(rows) > OPEN_ROWS else ""))  # fmt: skip
    if found.get("unread"):
        run.problem(f"{counted(found['unread'], 'dimension')} without a position from NX: look "
                    "at the sheet once")  # fmt: skip


def _bounds() -> Generator[Step, Any, tuple[list[float], list[float]]]:
    data = yield Step("nx_measure_bounds", {}, "Measuring the part")
    return data["min"], data["max"]


def draw_sheet(run: Report) -> Generator[Step, Any, tuple[dict, dict]]:
    """A new sheet with frame and views: the sheet's row and its layout."""
    low, high = yield from _bounds()
    factor = 25.4 if run.inputs.get("units") == "in" else 1.0
    if not run.inputs.get("assembly"):
        found = yield Step("nx_get_drawing_plan", {}, "Looking for bores and keyways",
                           optional=True)  # fmt: skip
        run.inputs["sections"] = (found or {}).get("sections") or []
    layout = plan.drawing_layout(
        [v * factor for v in low], [v * factor for v in high],
        cuts.rooms(run.inputs.get("sections") or [], factor),
        cuts.opening(run.inputs.get("sections") or []),
    )  # fmt: skip
    run.inputs["extents"] = layout["extents"]
    projection = "third_angle" if _rules(run.root) == "us" else "first_angle"
    run.inputs["projection"] = projection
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
         "position": layout["front"], "scale": layout["scale"],
         **({"turn": rows[0]["turn"]} if rows[0].get("turn") else {})},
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
    run.say(f"Drawing: sheet {row['name']}, {layout['sheet'].upper()}, "
            f"scale {plan.scale_text(layout['scale'])}, {counted(len(rows), 'view')}")  # fmt: skip
    return row, {**layout, "projection": projection}


def _picture(run: Report, sheet: dict, layout: dict) -> Recipe:
    """The small shaded isometric view in the room views and dimensions leave."""
    place = plan.pictorial(layout, run.taken)
    if place is None:
        return
    center, scale = place
    made = yield Step(
        "nx_create_drawing_view",
        {"type": "base", "sheet": sheet["id"], "orientation": "isometric",
         "position": center, "scale": scale},
        "Placing the picture",
        optional=True,
    )  # fmt: skip
    if made is None:
        return
    run.picture = made["view"]["id"]
    asked: dict = {"view": made["view"]["id"],
                   "style": {"rendering": "fully_shaded", "hidden_font": "invisible"}}  # fmt: skip
    off = [w - c for w, c in zip(center, made["center"], strict=True)]
    if max(map(abs, off)) > 1.0:
        asked["position"] = [round(p + d, 3) for p, d in zip(made["position"], off, strict=True)]
    yield Step("nx_edit_drawing_view", asked, "Placing the picture", optional=True)


def drawn(run: Report) -> Generator[Step, Any, dict]:
    """The whole drawing; the new sheet's row."""
    sheet, layout = yield from draw_sheet(run)
    run.inputs["size"] = sheet["details"]["size"]
    if run.inputs.get("assembly"):
        views = yield from _on(sheet, "drawing_view")
        plans = [placing.ViewPlan(v["id"], list(v["details"]["bounds"])) for v in views]
        yield from _arrange(run, sheet, views, plans)
        run.taken = [p.box for p in plans]
        run.say("An assembly drawing gets no automatic dimensions")
    else:
        yield from dimension_views(run, sheet, own=True)
    yield from _picture(run, sheet, layout)
    sheets = yield from listed("drawing_sheet")
    yield from fill_title_block(run, sheet, sheets, layout["projection"])
    yield from _general_finish(run, sheet)
    yield from check(run, sheet, own=True)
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
        run.inputs["size"] = sheet["details"]["size"]
        yield from dimension_views(run, sheet)
    yield from fill_title_block(run, sheet, sheets)
    yield from check(run, sheet)
