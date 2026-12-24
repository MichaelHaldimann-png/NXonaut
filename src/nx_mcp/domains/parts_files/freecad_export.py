"""``nx_export_freecad``: the work part as a native FreeCAD document with its feature tree.

``kit.freecad_read`` reads the timeline (sketches with constraints and dimensions, features
from their edit builders), ``kit.freecad_write`` writes the .FCStd directly; no neutral
format carries the tree. Two things only FreeCAD can add: the numbers of the edges
(fillets, chamfers) and faces (shells, drafts) a feature works on, and the shape of a body NX built with a feature FreeCAD has no form of here. When
FreeCAD is installed, ``kit.freecad_app`` runs it without a window to complete the file,
compute every feature and compare each body with NX's; a body that differs gets NX's exact
geometry beside it. For that comparison, and for those fixed bodies, single solids travel as
STEP files inside the scratch folder.

The states a fixed body, a blend, a shell or a draft needs are read by moving the current feature back inside
``tx.scratch()``, which is always undone. The part is never saved.

Formulas come over too (``kit.freecad_expressions``): the expressions features and sketch
dimensions use stand in a spreadsheet, and changing a value there changes the part.

Not carried over: threads, colours, components.
"""

from __future__ import annotations

import contextlib
import shutil
from pathlib import Path
from typing import Annotated, Any, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import NXError, fail, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, PathTo
from nx_mcp.domains.parts_files import exchange
from nx_mcp.kit import features as kfeatures
from nx_mcp.kit import files, freecad_app, freecad_read, freecad_write, model, parts, result
from nx_mcp.kit import units as kit_units

MAX_ROWS = 200
FEATURES = ("extrude", "revolve", "hole", "boolean", "pattern", "mirror", "blend", "chamfer",
            "loft", "sweep", "shell", "draft")  # fmt: skip


class NotCarried(TypedDict, total=False):
    feature: str
    type: str
    reason: str
    came_as: Annotated[
        Literal["geometry", "without_thread", "partly", "left_out"],
        Doc("geometry: the exact body as it is after this feature, not editable"),
    ]


class BodyRow(TypedDict, total=False):
    body: str
    volume_nx: float
    volume_freecad: float
    matches: bool
    geometry_added: Annotated[bool, Doc("It differed: NX's exact body stands beside it")]


class FreecadExport(files.FileMeta, total=False):
    sketches: int
    features: Annotated[int, Doc("Features that are editable FreeCAD features")]
    formulas: Annotated[int, Doc("Values that follow a formula or a named value, as in NX")]
    bodies: list[BodyRow]
    not_carried: Annotated[list[NotCarried], Doc("What is not an editable feature, and why")]
    dropped_constraints: Annotated[list[str], Doc("Sketch rules FreeCAD has no form of")]
    checked: Annotated[bool, Doc("FreeCAD computed the file and compared each body with NX")]
    freecad_version: str
    part: result.Row


@tool(
    target="assembly",
    switch="display",
    effect="file",
    label="Export FreeCAD file",
    summary="Export FreeCAD {path}",
    keywords=(
        "export freecad",
        "fcstd",
        "nx to freecad",
        "convert to freecad",
        "feature tree",
        "parametric export",
    ),  # fmt: skip
    requires=("work_part", "no_active_sketch"),
    cost="long",
    example={"path": "exports/bracket.FCStd"},
)
def nx_export_freecad(
    tx: Tx,
    *,
    path: Annotated[str, PathTo("new", ".fcstd")],
    freecad: Annotated[
        Literal["auto", "off"],
        Doc("auto: an installed FreeCAD completes and checks the file; off: never start it"),
    ] = "auto",
) -> FreecadExport:
    """Export the work part to a new FreeCAD .FCStd file (mm) with its feature tree.
    Sketches keep constraints and dimensions; pads, pockets, holes, fillets, chamfers,
    shells, drafts, lofts, sweeps, patterns, mirrors and booleans stay editable. What has no
    form there comes as the exact body, listed in not_carried. Without FreeCAD on this computer
    fillets, shells and such bodies are left out. Formulas stay formulas; threads and
    components are not carried over."""
    target = Path(path)
    with tx.checks():
        part = tx.part
        if kit_units.part_units(tx) != "mm":
            fail("NX_UNSUPPORTED_OPTION", "FreeCAD files are in mm; the work part is not")
        if not parts.same_part(tx.session.Parts.Display, part):
            fail("NX_WRONG_PART_CONTEXT", "The work part is not displayed",
                 hint="Display the part with nx_activate_part(display=true) and retry")  # fmt: skip
        solids = [b for b in part.Bodies if getattr(b, "IsSolidBody", True)]
        if not solids and not list(part.Sketches):
            fail("NX_NOT_FOUND", "The work part has no solid body and no sketch of its own",
                 hint="In an assembly, activate the component's part first")  # fmt: skip
    exe = freecad_app.find() if freecad == "auto" else None
    found = freecad_read.Reader(tx).run()
    label = target.stem
    temp = tx.files.stage(target)
    work = temp.parent / "freecad"
    work.mkdir(parents=True, exist_ok=True)
    checked: dict | None = None
    try:
        if exe is not None:
            _settle(label, found)
            checked = _complete(tx, exe, label, found, solids, work, temp)
        if checked is None:
            made = freecad_write.document(label, found.steps, False, found.expressions)
            made.save(temp)
        else:
            made = checked["made"]
        tx.files.publish()
        files.note_written(tx, target)
    finally:
        with contextlib.suppress(OSError):
            shutil.rmtree(work)
    return _report(tx, target, found, made, checked, exe)


def _settle(label: str, found: freecad_read.Found) -> None:
    """Turn every step the writer refuses into a fixed body."""
    for _ in range(len(found.steps)):
        refused = freecad_write.document(label, found.steps, finish=True).notes
        steps = {s["key"]: s for s in found.steps}
        todo = [
            (n, steps[n["key"]])
            for n in refused
            if steps[n["key"]]["op"] not in ("sketch", "fixed")
        ]
        if not todo:
            return
        note, step = todo[0]  # the first one: later ones may only have missed its body
        f = found.native[step["key"]]
        body = step.get("body") or step.get("target") or (step.get("combine") or (None, None))[1]
        fixed = {"op": "fixed", "key": step["key"], "label": step["label"], "index": 0,
                 "body": body, "body_label": step.get("body_label")}  # fmt: skip
        found.steps[found.steps.index(step)] = fixed
        found.notes.append({"feature": step["label"], "type": str(getattr(f, "FeatureType", "")),
                            "reason": note["reason"], "as": "geometry"})  # fmt: skip


def _complete(tx: Tx, exe: str, label: str, found, solids: list, work: Path, temp: Path):
    """The file completed by FreeCAD, or None (with a warning) when that did not work."""
    try:
        want = [{"label": str(getattr(b, "Name", "") or f"Body {i}"), "tag": int(b.Tag),
                 **freecad_read.facts(tx, b)} for i, b in enumerate(solids, 1)]  # fmt: skip
        everything = work / "solids.step"
        if solids:
            _step(tx, solids, everything)
        _states(tx, found, work)
        made = freecad_write.document(label, found.steps, True, found.expressions)
        source = work / "source.FCStd"
        made.save(source)
        rows: list[dict] = []
        spare: list[dict] = []
        for w in want:
            tag = w.pop("tag")
            chain = next((c for c in found.chains if tag in c.tags), None)
            name = made.bodies.get(chain.key) if chain else None
            w["label"] = chain.label if chain else w["label"]
            (rows if name else spare).append({**w, "object": name})
        done = work / "done.FCStd"
        job = {"source": str(source), "target": str(done), "fill": made.job,
               "bodies": rows, "missing": spare,
               "solids": str(everything) if solids else None}  # fmt: skip
        answer = freecad_app.finish(exe, job, work / "run")
        shutil.move(str(done), temp)
    except (freecad_app.FreecadFailed, NXError, OSError) as error:
        if isinstance(error, NXError) and error.code in STOP:
            raise
        tx.warn("NX_NOTE", f"FreeCAD could not complete the file, so it is written without its "
                f"help: {getattr(error, 'message', error)}")  # fmt: skip
        return None
    return {"made": made, "answer": answer, "want": [*rows, *spare]}


# Never swallowed: the call has to stop.
STOP = ("NX_CANCELLED", "NX_CALL_EXPIRED", "NX_OUTCOME_UNKNOWN", "NX_ROLLBACK_FAILED")


def _step(tx: Tx, bodies: list, target: Path) -> None:
    """Exactly these bodies, as they are now, as STEP in the scratch folder."""
    settings = exchange._export_settings("step")
    create, configure = exchange.WRITERS["step"]
    builder = None
    try:
        with native(default="NX_EXPORT_FAILED"):
            builder = create(tx)
            configure(tx, builder, "step", tx.part, bodies, bodies, settings, target, {})
            builder.Commit()
    finally:
        if builder is not None:
            with contextlib.suppress(Exception):
                builder.Destroy()
    if not target.is_file() or not target.stat().st_size:
        fail("NX_EXPORT_FAILED", "The STEP translator wrote no file")


def _states(tx: Tx, found, work: Path) -> None:
    """Fill in what needs the part as it was: the edges each blend takes away, the faces a
    shell opens or a draft tilts, and the body each fixed step leaves."""
    todo = [s for s in found.steps if s["op"] in ("blend", "chamfer", "shell", "draft", "fixed")]
    if not todo:
        return
    order = kfeatures.timeline(tx.part)
    place = {int(f.Tag): i for i, f in enumerate(order)}
    modified = bool(tx.part.IsModified)
    with tx.scratch():
        for n, step in enumerate(todo):
            tx.checkpoint(done=n, total=len(todo))
            f = found.native[step["key"]]
            if step["op"] == "fixed":
                _current(tx, f)
                _fixed(tx, step, f, work / f"{n}.step")
                continue
            if step["op"] in ("shell", "draft"):
                _current(tx, order[place[int(f.Tag)] - 1])
                faces = freecad_read.flat_faces(tx)
                _current(tx, f)
                if step["op"] == "shell":
                    step["faces"] = freecad_read.opened(tx, faces)
                    unclear = not step["faces"]
                else:
                    walls, neutral = freecad_read.tilted(tx, faces, step["direction"])
                    step.update(faces=walls, neutral=neutral)
                    unclear = not walls or neutral is None
                if unclear:
                    found.notes.append({"feature": step["label"],
                                        "type": str(getattr(f, "FeatureType", "")),
                                        "reason": "the faces it works on are not clear",
                                        "as": "geometry"})  # fmt: skip
                    step.update(op="fixed", index=0)
                    _fixed(tx, step, f, work / f"{n}.step")
                continue
            _current(tx, order[place[int(f.Tag)] - 1])
            middles = freecad_read.edge_middles(tx)
            _current(tx, f)
            step["points"] = freecad_read.off_the_bodies(tx, middles)
    if bool(tx.part.IsModified) != modified:
        tx.warn("NX_NOTE", "The part is as before, but NX marks it modified: its timeline was "
                "rolled back and forward to read earlier states")  # fmt: skip


def _fixed(tx: Tx, step: dict, f, path: Path) -> None:
    body = freecad_read.solids_of(f)[step["index"]]
    _step(tx, [body], path)
    step.update(file=str(path), **freecad_read.facts(tx, body))


def _current(tx: Tx, f) -> None:
    with native(default="NX_BUILD_FAILED"):
        f.MakeCurrentFeature()
    model.update(tx)


def _report(tx: Tx, target: Path, found, made, checked, exe) -> FreecadExport:
    lost = {n["key"]: n for n in made.notes}
    notes: list[NotCarried] = [
        {"feature": n["feature"], "type": n["type"], "reason": n["reason"],
         "came_as": n["as"]} for n in found.notes]  # fmt: skip
    for step in found.steps:
        note = lost.get(step["key"])
        if note is None:
            continue
        if step["op"] == "fixed":  # noted by the reader; without FreeCAD it is not there
            for noted in notes:
                if noted["feature"] == step["label"] and noted.get("came_as") == "geometry":
                    noted["came_as"] = "left_out"
            continue
        native_type = str(getattr(found.native[step["key"]], "FeatureType", ""))
        notes.append({"feature": step["label"], "type": native_type, "reason": note["reason"],
                      "came_as": "left_out"})  # fmt: skip
    written = [s for s in found.steps if s["key"] in made.objects]
    data: FreecadExport = {
        **files.metadata(target, Path(tx.workspace.root)),
        "sketches": sum(s["op"] == "sketch" for s in written),
        "features": sum(s["op"] in FEATURES for s in written),
        "formulas": made.formulas,
        "bodies": [],
        "not_carried": notes[:MAX_ROWS],
        "dropped_constraints": found.dropped[:MAX_ROWS],
        "checked": checked is not None,
        "part": tx.ref(tx.part, "part"),
    }
    if checked is not None:
        answer = checked["answer"]
        data["freecad_version"] = answer["version"]
        for want, got in zip(checked["want"], answer["bodies"], strict=True):
            row: BodyRow = {"body": want["label"], "volume_nx": want["volume"],
                            "matches": got["matches"]}  # fmt: skip
            if "volume" in got:
                row["volume_freecad"] = result.denoise(got["volume"])
            if "geometry" in got:
                row["geometry_added"] = got["geometry"]
            data["bodies"].append(row)
        wrong = [r["body"] for r in data["bodies"] if not r["matches"]]
        if wrong:
            tx.warn("NX_NOTE", f"FreeCAD computes {len(wrong)} of {len(data['bodies'])} bodies "
                    f"differently ({', '.join(wrong[:5])}); NX's exact body stands beside each "
                    "where geometry_added is true")  # fmt: skip
        for problem in answer["problems"][:10]:
            tx.warn("NX_NOTE", f"FreeCAD: {problem['object']}: {problem['reason']}")
    else:
        why = "" if exe else " (none found; set NXONAUT_FREECAD to freecadcmd if there is one)"
        tx.warn("NX_NOTE", f"Written without FreeCAD{why}: not checked against NX, and its bodies "
                "appear after one recompute in FreeCAD (F5)")  # fmt: skip
    if made.numbers:
        tx.warn("NX_NOTE", f"{made.numbers} NX formulas came over as their present values")
    if any(getattr(c, "Name", None) for c in _components(tx)):
        tx.warn("NX_NOTE", "Components are not in the file, only the work part's own bodies")
    return data


def _components(tx: Tx) -> list[Any]:
    root = getattr(getattr(tx.part, "ComponentAssembly", None), "RootComponent", None)
    return list(root.GetChildren()) if root is not None else []
