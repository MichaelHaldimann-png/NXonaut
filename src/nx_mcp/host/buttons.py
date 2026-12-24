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
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nx_mcp.core.errors import NXError
from nx_mcp.domains.drawing.recipe import (
    Recipe,
    Report,
    Step,
    dimension_sheet,
    drawn,
    listed,
    pages,
)
from nx_mcp.host import button_plan as plan

EXPORTS = "exports"  # <workspace>/exports/<part>/
EXPLOSION = "NXONAUT_EXPLOSION"
REPORT_FILE = "last-button.txt"
MAX_SKETCHES = 50  # sketches one check opens
MAX_LISTED = 12  # findings of one kind the report names


@dataclass(kw_only=True)
class Run(Report):
    """A pressed button: its part, its recipe and the report so far."""

    name: str
    label: str
    part: str  # "p:N"
    folder: Path | None = None  # opened in Explorer at the end
    recipe: Recipe | None = None
    step: Step | None = None


# ---- pieces the recipes share ---------------------------------------------------------------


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
    sketches = yield from listed("sketch")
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
    if (yield from listed("drawing_sheet")):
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
    if (yield from listed("drawing_sheet")):
        run.say("The part already has a drawing: it stays as it is, only out-of-date views "
                "are updated")  # fmt: skip
        yield Step("nx_update_annotations", {}, "Updating the drawing", optional=True)
        return
    yield from drawn(run)


def check(run: Run) -> Recipe:
    yield from _check(run)


def clashes(run: Run) -> Recipe:
    if not run.inputs.get("assembly"):
        run.say("This part has no components: open an assembly to check for clashes")
        return
    yield from _clashes(run)


def draw(run: Run) -> Recipe:
    if (yield from listed("drawing_sheet")):
        run.say("The part already has a drawing; this adds a new sheet")
    yield from drawn(run)


def explode(run: Run) -> Recipe:
    """Explode the assembly, or show it assembled again when it is exploded now."""
    if not run.inputs.get("assembly"):
        run.say("This part has no components: open an assembly to explode it")
        return
    mine = None
    explosions = yield from listed("explosion")
    # A drawing sheet hides the model view the explosion is shown in.
    if any(s["details"].get("active") for s in (yield from listed("drawing_sheet"))):
        yield Step("nx_activate_drawing_sheet", {}, "Back to the model")
    for row in explosions:
        data = yield Step("nx_get_explosion", {"explosion": row["id"], "limit": 1})
        if data["shown"]:
            yield Step("nx_set_explosion_display", {}, "Putting the assembly back together")
            run.say("The assembly is shown assembled again")
            return
        if str(row.get("name")).upper() == EXPLOSION:
            mine = row["id"]
    rows = [c for c in (yield from pages("nx_list_components", {})) if not c.get("suppressed")]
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
    "dimension": Button("Dimension and Fill In", dimension_sheet),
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
