"""The task buttons of the NXonaut ribbon tab: whole tasks in NX with one click, no agent.

A button (``nx_app/application/nxonaut_do_<name>.py``) calls :func:`press` on the running
host. A recipe is a generator that yields :class:`Step`: catalogue calls, run one per host
tick through ``InteractiveHost.execute``, the way an agent's calls run (the kernel's gates,
undo mark, change log and activity log), so NX repaints between steps and the panel shows
each one. Between two steps nothing is held.

- The click is the engineer's own order for the part shown: only while one of the button's
  own steps runs, that part counts as granted (gate 6), then the grant goes again. No other
  part is touched, and an agent never gains access through a button.
- A recipe only adds: sheets, views, dimensions beside views that have none, texts in empty
  title-block cells, an explosion of its own, new files. It never edits or deletes what is
  there, and never saves the part ("Save all" does, like NX's own command).
- Evidence gating holds for buttons too: a tool not yet tested on live NX is refused, and
  the report says so.

At the end the report goes to NX's Information window and ``<state>/last-button.txt``.
"""

from __future__ import annotations

import contextlib
import datetime
import os
from collections.abc import Callable, Generator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from nx_mcp.core.errors import NXError
from nx_mcp.host import button_plan as plan

EXPORTS = "exports"  # <workspace>/exports/<part>/
EXPLOSION = "NXONAUT_EXPLOSION"
REPORT_FILE = "last-button.txt"
MAX_SKETCHES = 50  # sketches one check opens
MAX_LISTED = 12  # findings of one kind the report names
PRINCIPAL = ("front", "back", "top", "bottom", "left", "right")


@dataclass
class Step:
    """One catalogue call. ``optional``: a refusal is noted and the recipe gets None;
    else it is raised inside the recipe."""

    tool: str
    arguments: dict = field(default_factory=dict)
    title: str = ""
    optional: bool = False


Recipe = Generator[Step, Any, None]


@dataclass
class Run:
    """A pressed button: its part, its recipe and the report so far."""

    name: str
    label: str
    part: str  # "p:N"
    part_name: str  # file name without .prt
    root: Path
    inputs: dict = field(default_factory=dict)
    lines: list[str] = field(default_factory=list)
    problems: int = 0
    folder: Path | None = None  # opened in Explorer at the end
    recipe: Recipe | None = None
    step: Step | None = None

    def say(self, text: str) -> None:
        self.lines.append(text)

    def problem(self, text: str) -> None:
        self.problems += 1
        self.lines.append("! " + text)


# ---- pieces the recipes share ---------------------------------------------------------------


def _pages(tool: str, arguments: dict, title: str = "") -> Generator[Step, Any, list[dict]]:
    """Every item of a paged read."""
    items: list[dict] = []
    offset: int | None = 0
    while offset is not None:
        data = yield Step(tool, {**arguments, "offset": offset, "limit": 200}, title)
        items += data["items"]
        offset = data["page"]["next_offset"]
    return items


def _list(kind: str) -> Generator[Step, Any, list[dict]]:
    return _pages("nx_list_objects", {"kind": kind})


def _named(rows, count=MAX_LISTED) -> str:
    names = [str(r.get("name") or r.get("id")) for r in rows]
    more = f" and {len(names) - count} more" if len(names) > count else ""
    return ", ".join(names[:count]) + more


def _check(run: Run) -> Recipe:
    data = yield Step("nx_check_model", {"limit": 200}, "Checking the part")
    issues = [i for i in data["issues"] if i.get("severity") in ("error", "warning")]
    for issue in issues[:MAX_LISTED]:
        name = (issue.get("object") or {}).get("name") or issue.get("part") or ""
        run.problem(f"{name}: {issue.get('message') or issue.get('kind')}".lstrip(": "))
    if len(issues) > MAX_LISTED:
        run.problem(f"and {len(issues) - MAX_LISTED} more errors or warnings")
    if not issues:
        run.say("Features and bodies: no errors or warnings")
    if not data.get("complete", True):
        run.say("Some large bodies were not checked for self-overlap")
    sketches = yield from _list("sketch")
    loose = unread = 0
    for sketch in sketches[:MAX_SKETCHES]:
        found = yield Step(
            "nx_check_sketch", {"sketch": sketch["id"]}, "Checking the sketches", optional=True
        )
        if found is None:
            unread += 1
        elif found["state"] not in ("well_constrained", "empty"):
            loose += 1
            run.problem(f"Sketch {sketch.get('name')}: {found['state'].replace('_', ' ')}")
    if len(sketches) > MAX_SKETCHES:
        run.say(f"Only the first {MAX_SKETCHES} of {len(sketches)} sketches were checked")
    if sketches and not loose and not unread:
        run.say("Sketches: all checked ones fully constrained")


def _clashes(run: Run) -> Recipe:
    data = yield Step(
        "nx_check_interference",
        {"include_contact": False, "max_pairs": 2000},
        "Checking the assembly for clashes",
    )
    pairs = [p for p in data["pairs"] if float(p.get("overlap_volume") or 0) > 0]
    for pair in pairs[:MAX_LISTED]:
        names = " and ".join(str(o.get("name") or o.get("id")) for o in pair["objects"])
        run.problem(f"Clash: {names}, overlap volume {pair['overlap_volume']:.4g}")
    if len(pairs) > MAX_LISTED:
        run.problem(f"and {len(pairs) - MAX_LISTED} more clashes")
    if data.get("skipped_pairs"):
        run.say(f"{data['skipped_pairs']} pairs were not checked: "
                f"{data.get('skipped_reason') or 'too many pairs'}")  # fmt: skip
    if not pairs:
        run.say(f"Clashes: none in {data['checked_pairs']} checked pairs")


def _values(run: Run, sheet: dict, number: int, total: int) -> Generator[Step, Any, dict]:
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
    from nx_mcp import design_rules

    try:
        return str(design_rules.merged(root)["profile"]).casefold()
    except Exception:
        return "iso"


def _fill_title_block(run: Run, sheet: dict, sheets: list[dict], projection=None) -> Recipe:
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
            values["tolerance"] = "ISO 2768-mK"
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


def _dimension(run: Run, sheet: dict) -> Recipe:
    """Dimension the principal views of ``sheet`` no dimension stands beside."""
    views = [v for v in (yield from _list("drawing_view"))
             if v["details"]["sheet"] == sheet["name"]]  # fmt: skip
    every = yield from _list("dimension")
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
    made = refused = left_out = 0
    reason = ""
    for view in todo:
        edges = yield from _pages("nx_list_view_edges", {"view": view["id"]})
        for call in plan.dimension_calls(view["id"], edges, plan.axes_of(flat)[view["id"]]):
            title = f"Dimensioning {view.get('name')}"
            left_out += call.get("left_out", 0)
            try:
                data = yield Step("nx_create_drawing_dimension", call["arguments"], title)
            except NXError as error:
                refused, reason = refused + 1, str(error.message)
                continue
            made += len(data.get("dimensions") or []) or 1
            row = data.get("dimension") or {}
            if call.get("count", 1) > 1 and row.get("id"):
                yield Step(
                    "nx_edit_dimension",
                    {"dimension": row["id"], "appended": {"before": f"{call['count']}×"}},
                    title,
                    optional=True,
                )
    run.say(f"Dimensions: {made} added in {len(todo)} views")
    if refused:
        run.problem(f"NX refused {refused} dimensions; the last: {reason}")
    if left_out:
        run.problem(f"{left_out} positions left out: too many for one set")
    run.say("Check them before release: fits, tolerances and thread callouts are yours to add")


def _bounds() -> Generator[Step, Any, tuple[list[float], list[float]]]:
    data = yield Step("nx_measure_bounds", {}, "Measuring the part")
    return data["min"], data["max"]


def _draw(run: Run) -> Generator[Step, Any, dict]:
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
    sheets = yield from _list("drawing_sheet")
    row = next(s for s in sheets if s["id"] == sheet)
    views = [v for v in (yield from _list("drawing_view")) if v["details"]["sheet"] == row["name"]]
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
    if layout["shape"] == "turned" and not run.inputs.get("assembly"):
        run.say("A turned part: diameters seen from the side are not dimensioned, "
                "add them by hand or with Claude")  # fmt: skip
    yield from _fill_title_block(run, row, sheets, projection)
    return row


def _folder(run: Run) -> str:
    """A new folder ``exports/<part>`` (dated when that one exists), workspace-relative."""
    name = run.part_name
    if (run.root / EXPORTS / name).exists():
        name += datetime.datetime.now().strftime("_%Y%m%d-%H%M%S")
    run.folder = run.root / EXPORTS / name
    run.folder.mkdir(parents=True)
    return f"{EXPORTS}/{name}/{run.part_name}"


def _export(run: Run) -> Recipe:
    base = _folder(run)
    done = yield Step("nx_export_model", {"path": base + ".step"}, "Exporting STEP", optional=True)
    if done is not None:
        run.say(f"STEP: {base}.step")
    if (yield from _list("drawing_sheet")):
        done = yield Step(
            "nx_export_drawing", {"path": base + ".pdf"}, "Exporting the PDF", optional=True
        )
        if done is not None:
            run.say(f"PDF: {base}.pdf")
    else:
        run.say("No PDF: the part has no drawing")


# ---- the buttons ------------------------------------------------------------------------------


def finish(run: Run) -> Recipe:
    """Check, drawing (made when there is none), STEP and PDF in one folder."""
    for piece in (_check, *((_clashes,) if run.inputs.get("assembly") else ()), _finish_drawing,
                  _export):  # fmt: skip
        try:
            yield from piece(run)
        except NXError as error:  # the other pieces still run
            run.problem(_told(error))
    run.say("The part is not saved: save it when you like the result")


def _finish_drawing(run: Run) -> Recipe:
    if (yield from _list("drawing_sheet")):
        run.say("The part already has a drawing: it stays as it is, only out-of-date views "
                "are updated")  # fmt: skip
        yield Step("nx_update_annotations", {}, "Updating the drawing", optional=True)
        return
    yield from _drawn(run)


def _drawn(run: Run) -> Recipe:
    sheet = yield from _draw(run)
    if run.inputs.get("assembly"):
        run.say("An assembly drawing gets no automatic dimensions")
    else:
        yield from _dimension(run, sheet)


def check(run: Run) -> Recipe:
    yield from _check(run)


def clashes(run: Run) -> Recipe:
    if not run.inputs.get("assembly"):
        run.say("This part has no components: open an assembly to check for clashes")
        return
    yield from _clashes(run)


def draw(run: Run) -> Recipe:
    if (yield from _list("drawing_sheet")):
        run.say("The part already has a drawing; this adds a new sheet")
    yield from _drawn(run)


def dimension(run: Run) -> Recipe:
    sheets = yield from _list("drawing_sheet")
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
        yield from _dimension(run, sheet)
    yield from _fill_title_block(run, sheet, sheets)


def explode(run: Run) -> Recipe:
    """Explode the assembly, or show it assembled again when it is exploded now."""
    if not run.inputs.get("assembly"):
        run.say("This part has no components: open an assembly to explode it")
        return
    mine = None
    explosions = yield from _list("explosion")
    # A drawing sheet hides the model view the explosion is shown in.
    if any(s["details"].get("active") for s in (yield from _list("drawing_sheet"))):
        yield Step("nx_activate_drawing_sheet", {}, "Back to the model")
    for row in explosions:
        data = yield Step("nx_get_explosion", {"explosion": row["id"], "limit": 1})
        if data["shown"]:
            yield Step("nx_set_explosion_display", {}, "Putting the assembly back together")
            run.say("The assembly is shown assembled again")
            return
        if str(row.get("name")).upper() == EXPLOSION:
            mine = row["id"]
    rows = [c for c in (yield from _pages("nx_list_components", {})) if not c.get("suppressed")]
    top = min((c["depth"] for c in rows), default=0)
    boxes, unread = {}, []
    for component in (c for c in rows if c["depth"] == top):
        data = yield Step("nx_measure_bounds", {"bodies": [component["id"]]},
                          "Measuring the components", optional=True)  # fmt: skip
        if data is None:
            unread.append(component)
        else:
            boxes[component["id"]] = (data["min"], data["max"])
    offsets = plan.explosion_offsets(boxes)
    if not offsets:
        run.say("Nothing to explode: fewer than two components with bodies")
        return
    placements = [{"component": k, "offset": v} for k, v in offsets.items()]
    if mine is None:
        yield Step("nx_create_explosion", {"name": EXPLOSION, "placements": placements},
                   "Exploding the assembly")  # fmt: skip
    else:
        yield Step("nx_edit_explosion", {"explosion": mine, "placements": placements},
                   "Exploding the assembly")  # fmt: skip
    run.say(f"Exploded: {len(offsets)} components moved in the picture only. Constraints and "
            "positions are unchanged; click again to put it back together")  # fmt: skip
    if unread:
        run.say(f"Without a body, not moved: {_named(unread)}")


def fem(run: Run) -> Recipe:
    """Linear static analysis of the picked faces (``button_input.ask_fem``)."""
    given = run.inputs
    data = yield Step(
        "nx_run_fem_analysis",
        {
            "supports": [{"kind": "fixed", "faces": given["fixed"]}],
            "loads": [{"kind": "force", "faces": given["loaded"], "magnitude": given["force"],
                       "direction": given["direction"]}],
        },
        "Running the FEM analysis (NX is busy while Nastran solves)",
    )  # fmt: skip
    unit = given.get("units") or "mm"
    run.say(f"Force {given['force']:g} N along {given['direction']}, material {data['material']}")
    run.say(f"Highest stress (von Mises): {data['max_stress']:.4g} MPa")
    run.say(f"Largest deformation: {data['max_displacement']:.4g} {unit}")
    factor = data.get("safety_factor")
    if factor is None:
        run.say("No safety factor: the material has no yield strength")
    elif factor < 1:
        run.problem(f"Safety against yielding: {factor:.3g}, the part yields")
    else:
        run.say(f"Safety against yielding: {factor:.3g}")
    run.say(f"For the coloured picture open {data['sim']} in NX")
    run.say("A first estimate: check the mesh, supports and loads before you rely on it")


def export(run: Run) -> Recipe:
    yield from _export(run)


@dataclass(frozen=True)
class Button:
    label: str
    recipe: Callable[[Run], Recipe] | None = None  # None: done at once (:func:`_at_once`)


BUTTONS: dict[str, Button] = {
    "finish": Button("Finish Part", finish),
    "draw": Button("Create Drawing", draw),
    "dimension": Button("Dimension and Fill In", dimension),
    "check": Button("Check Part", check),
    "clashes": Button("Check Clashes", clashes),
    "explode": Button("Explode", explode),
    "fem": Button("FEM Analysis", fem),
    "export": Button("Export STEP and PDF", export),
    "save": Button("Save All"),
    "log": Button("Change Log"),
    "panel": Button("Show or Hide Panel"),
}


# ---- pressing and running ---------------------------------------------------------------------


def _told(error: NXError) -> str:
    """An error for the engineer: what, then what to do (never a hint meant for an agent)."""
    return str(error.message)


def press(host, name: str) -> str:
    """The engineer clicked a button (NX's UI thread, inside the button's journal).

    Starts its recipe, which the host's ticks then run; a line for the engineer."""
    button = BUTTONS.get(name)
    if button is None:
        return f"NXonaut has no button {name!r}"
    if button.recipe is None:
        return _at_once(host, name)
    running = host.button_run
    if running is not None:
        return _noted(host, f"{running.label} is still running; wait until it has finished.")
    from nx_mcp.core import target
    from nx_mcp.kit import units

    services = host.services
    part = host.session.Parts.Display  # what the engineer sees
    key = target.part_id(services, part) if part is not None else None
    if part is None or key is None:
        return _noted(host, f"{button.label}: open a part first.")
    inputs: dict[str, Any] = {"assembly": _is_assembly(part)}
    with contextlib.suppress(Exception):
        inputs["units"] = units.part_units(services, part)
    if name == "fem":
        from nx_mcp.host import button_input

        try:
            given = button_input.ask_fem(host, part, inputs["assembly"])
        except NXError as error:
            return _noted(host, f"{button.label}: {_told(error)}")
        if given is None:
            return _noted(host, f"{button.label} cancelled.")
        inputs.update(given)
    run = Run(
        name=name,
        label=button.label,
        part=key,
        part_name=Path(target.file_name(part)).stem,
        root=Path(services.workspace.root),
        inputs=inputs,
    )
    run.recipe = button.recipe(run)
    host.button_run = run
    return _noted(host, f"{button.label}: started for {target.file_name(part)}.")


def _noted(host, text: str) -> str:
    host._set_notice(text)
    return text


def _is_assembly(part) -> bool:
    try:
        return bool(part.ComponentAssembly.RootComponent.GetChildren())
    except Exception:
        return False


def _at_once(host, name: str) -> str:
    if name == "log":
        host.change_log_requested = ""  # the work part's log, as the panel's button does
        return "Opening the change log."
    if name == "panel":
        return host.toggle_panel()
    return _noted(host, _save_all(host))


def _save_all(host) -> str:
    """NX's own Save All, as the engineer's command: every modified part, theirs included."""
    parts = host.session.Parts
    before = [p for p in parts if bool(getattr(p, "IsModified", False))]
    if not before:
        return "Save All: nothing to save."
    try:
        parts.SaveAll()
    except Exception as error:
        return f"Save All: NX refused: {error}"
    from nx_mcp.core import target

    left = [target.file_name(p) for p in parts if bool(getattr(p, "IsModified", False))]
    if left:
        return f"Save All: not saved: {', '.join(left[:5])}" + (" ..." if len(left) > 5 else "")
    return f"Save All: {len(before)} parts saved."


def advance(host) -> bool:
    """Run the next step of the pressed button; True when a call ran. Never raises."""
    run = host.button_run
    if run is None:
        return False
    try:
        if run.step is None:
            run.step = next(run.recipe)
        if not host.button_may_run(run.step.tool):
            return False  # the engineer is in an NX command: next tick
        _advance(host, run)
        return True
    except StopIteration:
        _end(host, run)
        return True
    except NXError as error:
        run.problem(_told(error))
        _end(host, run)
    except Exception as error:
        run.problem(f"Stopped: {type(error).__name__}: {error}")
        _end(host, run)
    return True


def _advance(host, run: Run) -> None:
    step, recipe = run.step, run.recipe
    assert step is not None and recipe is not None
    run.step = None
    try:
        envelope = _call(host, run, step)
    except NXError as error:
        if step.optional:
            run.problem(f"{step.title or step.tool}: {_told(error)}")
            run.step = recipe.send(None)
        else:
            run.step = recipe.throw(error)
        return
    run.step = recipe.send(envelope.get("data") or {})


def _call(host, run: Run, step: Step) -> dict:
    """One step as the engineer's own call on their part: granted for this call only."""
    from nx_mcp.core import target

    services = host.services
    part = next(
        (p for p in services.parts() or [] if target.part_id(services, p) == run.part), None
    )
    if part is None:
        raise NXError("NX_NO_WORK_PART", f"{run.part_name} was closed")
    lent = not services.owns(part)
    if lent:
        services.grant(part)
    try:
        params = {**step.arguments, "part": run.part, "intent": f"{run.label}: {step.title}"
                  if step.title else run.label}  # fmt: skip
        return host.run_button_call(step.tool, params)
    finally:
        if lent:
            services.revoke(part)


def _end(host, run: Run) -> None:
    """Report, and open the folder a button exported to."""
    host.button_run = None
    state = f"finished, {run.problems} points to look at" if run.problems else "finished"
    text = "\n".join([f"NXonaut: {run.label} for {run.part_name}, {state}", "", *run.lines, ""])
    host._set_notice(f"{run.label}: {state}.")
    with contextlib.suppress(OSError):
        (Path(host.state_dir) / REPORT_FILE).write_text(text, encoding="utf-8")
    try:
        window = host.session.ListingWindow
        window.Open()
        for line in text.split("\n"):
            window.WriteFullline(line)
    except Exception as error:
        host.last_error = f"Button report: {error}"
    if run.folder is not None and any(run.folder.iterdir()):
        try:
            os.startfile(run.folder)  # Explorer
        except (OSError, AttributeError) as error:
            host.last_error = f"Export folder: {error}"
