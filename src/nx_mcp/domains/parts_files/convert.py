"""``nx_convert_files``: convert one CAD file, several, or a whole folder to one format.

Built on the tested single-file tools: a neutral source is read by ``nx_import_model`` into
a temporary part, ``nx_export_model`` writes the new file from it, and the temporary part is
closed unsaved and removed. A ``.prt`` source is opened (or, when it is loaded already, used
as it is in memory and left loaded), exported and closed; ``to`` ``prt`` keeps the imported
part as the result. Every check of those tools applies to each file: the source is checked
before NX sees it, and what was read and written is compared with the file's own facts.

Rules:

- No file is ever overwritten and no source is changed. An output that exists is skipped
  (``already_exists``), so running the same folder again only converts what is missing.
- One bad file never stops the others: it is listed under ``failed`` with its error.
- Two sources of one name in one folder (``a.step``, ``a.igs``) would share an output: the
  later one is written as ``a_igs.<suffix>``.
- STL holds triangles and DXF/DWG are read as curves, not solids: NX can only keep them in
  a ``.prt``. An assembly is written as one file, a STEP assembly read as one part.
- A FreeCAD document becomes a ``.prt`` with its feature tree (``nx_import_freecad``) and
  any other format from its exact geometry. ``to`` ``fcstd`` is ``nx_export_freecad``: a file
  that would hold none of the part's bodies (FreeCAD is needed for bodies without features)
  is a failure, and whatever else is missing in it is in the file's ``note``.
- The display and work parts come back after every file.

A new source format needs a row in :data:`SOURCES` and, when ``nx_import_model`` cannot read
it, its own loader in :data:`LOADERS`.
"""

from __future__ import annotations

import contextlib
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, Literal, NoReturn, TypedDict

from nx_mcp.core import evidence
from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import NXError, classify, fail
from nx_mcp.core.target import _target as _part_target
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Items, PathTo
from nx_mcp.domains.parts_files import _saving
from nx_mcp.domains.parts_files.exchange import nx_export_model
from nx_mcp.domains.parts_files.freecad import nx_import_freecad
from nx_mcp.domains.parts_files.freecad_export import nx_export_freecad
from nx_mcp.domains.parts_files.importing import INFERRED, nx_import_model
from nx_mcp.domains.parts_files.parts import _open_base, new_part
from nx_mcp.kit import args, files, freecad_app, parts

MAX_FILES = 500
Target = Literal["step", "iges", "x_t", "x_b", "stl", "jt", "dxf", "dwg", "prt", "fcstd"]
SUFFIX_OF = {
    "step": ".step", "iges": ".igs", "x_t": ".x_t", "x_b": ".x_b", "stl": ".stl",
    "jt": ".jt", "dxf": ".dxf", "dwg": ".dwg", "prt": ".prt",
    "fcstd": ".FCStd",
}  # fmt: skip
SAME = {".stp": ".step", ".iges": ".igs"}  # spellings of one format
# Source suffix -> loader kind: ``prt``, ``freecad`` or a format of nx_import_model.
SOURCES: dict[str, str] = {
    ".prt": "prt",
    **INFERRED,
    ".catpart": "catia_v5",
    ".catproduct": "catia_v5",
    ".fcstd": "freecad",
}
# Kinds without solids or surfaces: only ``to`` prt can hold them.
ONLY_PRT = {
    "stl": "an STL holds only triangles, no solids: it can only become a .prt",
    "dxf_dwg": "a DXF/DWG is read as curves, not solids: it can only become a .prt",
}
# CAD files a folder may hold that NX cannot read here: counted in ``unreadable``.
OTHER_CAD = (
    ".jt", ".sldprt", ".sldasm", ".ipt", ".iam", ".asm", ".par", ".psm", ".3dm", ".3mf",
    ".obj", ".sat", ".f3d", ".ifc",
)  # fmt: skip


class Converted(TypedDict, total=False):
    source: str
    output: str
    size: int
    bodies: int
    note: str


class NotConverted(TypedDict, total=False):
    source: str
    output: str
    reason: Annotated[str, Doc("already_exists, already_in_format or not_possible")]
    note: str
    error: dict


class ConvertData(TypedDict, total=False):
    to: str
    converted: list[Converted]
    failed: Annotated[list[NotConverted], Doc("Files NX could not convert, each with its error")]
    skipped: Annotated[list[NotConverted], Doc("Files left alone, with the reason")]
    counts: Annotated[dict, Doc("converted, failed, skipped, not_run")]
    unreadable: Annotated[dict, Doc("CAD files in the folder NX cannot read, by suffix")]
    stopped: Annotated[str, Doc("cancel or budget: files not run yet; call again to go on")]


def _kind(file: Path) -> str | None:
    return SOURCES.get(file.suffix.lower())


def _folder_files(tx, folder: Path, recursive: bool) -> tuple[list[Path], dict[str, int]]:
    """The readable CAD files of ``folder`` in name order, and the count of unreadable CAD
    files by suffix. Hidden folders and the importer's staging folder are left out, and a
    link that leaves the workspace is not followed."""
    if not folder.is_dir():
        fail("NX_FILE_NOT_FOUND", "/folder: no such folder", field="/folder",
             hint="Check the path with nx_list_files",
             details={"path": files.relative(folder, tx.workspace.root)})  # fmt: skip
    found: list[Path] = []
    other: dict[str, int] = {}
    staging = Path(tx.workspace.root) / "imports"
    for file in sorted(folder.rglob("*") if recursive else folder.iterdir()):
        inner = file.relative_to(folder).parts
        if any(p.startswith(".") for p in inner) or not file.is_file():
            continue
        if folder != staging and file.is_relative_to(staging):
            continue
        try:
            file = tx.workspace.ensure_inside(file)
        except ValueError:
            continue
        if _kind(file) is not None:
            found.append(file)
        elif file.suffix.lower() in OTHER_CAD:
            other[file.suffix.lower()] = other.get(file.suffix.lower(), 0) + 1
    if len(found) > MAX_FILES:
        fail("NX_INVALID_ARGUMENT",
             f"/folder: {len(found)} CAD files; one call converts at most {MAX_FILES}",
             field="/folder", hint="Convert its subfolders one by one, or name files")  # fmt: skip
    return found, other


def _plan(tx, sources: list[Path], base: Path | None, out: Path | None, to: str) -> tuple:
    """``(jobs, skipped)``: ``(source, output)`` pairs to run and the rows left alone. Output
    names depend only on the sources, so a second run finds the first one's files."""
    root, suffix = Path(tx.workspace.root), SUFFIX_OF[to]
    jobs: list[tuple[Path, Path]] = []
    skipped: list[NotConverted] = []
    taken: set[str] = set()
    for source in sources:
        row: NotConverted = {"source": files.relative(source, root)}
        own = source.suffix.lower()
        kind = _kind(source)
        if SAME.get(own, own) == suffix.lower():
            skipped.append({**row, "reason": "already_in_format"})
            continue
        if to != "prt" and kind in ONLY_PRT:
            skipped.append({**row, "reason": "not_possible", "note": ONLY_PRT[str(kind)]})
            continue
        folder = source.parent
        if out is not None:
            folder = out / source.parent.relative_to(base) if base is not None else out
        output = folder / (source.stem + suffix)
        n = 1
        while str(output).casefold() in taken:
            extra = f"_{own[1:]}" + (f"-{n}" if n > 1 else "")
            output, n = folder / (source.stem + extra + suffix), n + 1
        taken.add(str(output).casefold())
        if output.exists():
            row["output"] = files.relative(output, root)
            skipped.append({**row, "reason": "already_exists"})
            continue
        jobs.append((source, output))
    return jobs, skipped


def _allowed(tx, spec, **arguments) -> None:
    """Gate 3 of a single-file tool this call uses: its format is tested on this NX build
    and NX did not just refuse its licence (then every further file fails at once)."""
    services = tx.services
    build = evidence.build_key(services.build)
    refusal = evidence.check(spec, build, arguments, dev=bool(services.dev))
    refusal = refusal or evidence.license_refusal(spec, arguments)
    if refusal is not None:
        raise refusal


def _using(tx, function, **arguments) -> dict:
    """Run a single-file tool's handler inside this call; a licence NX refuses is remembered
    for that tool as the kernel does for a call of its own."""
    spec = function.spec
    _allowed(tx, spec, **arguments)
    try:
        return function(tx, **arguments)
    except Exception as error:
        with contextlib.suppress(Exception):
            evidence.remember_license(spec, tx.services.build, arguments, classify(error))
        raise


def _load_prt(tx, source: Path, kind: str, temp: Path, to: str) -> tuple[Any, dict]:
    """The part of a .prt file with every component loaded (an incomplete assembly is
    refused, never exported with parts missing)."""
    part = parts.loaded(tx, source)
    facts: dict = {}
    if part is None:
        parts.check_new_name(tx, source, field=None)
        with parts.update_failures(tx, "accept"):
            part, status = _open_base(tx, source, [])
        if status is not None and hasattr(status, "Dispose"):
            with contextlib.suppress(Exception):
                status.Dispose()
    elif bool(part.IsModified):
        facts["note"] = "loaded in NX with unsaved changes: they are in the new file"
    if parts.components(part):
        _count, missing = parts.load_all(tx, part)
        if missing:
            fail("NX_NOT_LOADED",
                 f"NX did not find {len(missing)} component part(s) of the assembly",
                 hint="Put the component files beside the assembly, or open it with "
                 "nx_open_part search_folders first",
                 details={"unloaded_components": missing[:20]})  # fmt: skip
    return part, facts


def _load_import(tx, source: Path, kind: str, temp: Path, to: str) -> tuple[Any, dict]:
    """A new part at ``temp`` holding what ``nx_import_model`` read from ``source``."""
    data = _using(
        tx, nx_import_model, path=str(source), format=kind, target="new_part",
        new_part_path=str(temp),
    )  # fmt: skip
    facts: dict = {"bodies": data["body_count"] + data["facet_bodies"]}
    if data["sheets"]:
        facts["note"] = f"{data['sheets']} open surface bodies, not closed solids"
    elif data["facet_bodies"]:
        facts["note"] = "a triangle mesh, not a solid"
    elif not data["body_count"]:
        facts["note"] = f"{data['curve_count']} curves, no solids"
    return parts.loaded(tx, temp), facts


def _load_freecad(tx, source: Path, kind: str, temp: Path, to: str) -> tuple[Any, dict]:
    """A new mm part at ``temp`` holding the FreeCAD document: its features for ``to`` prt,
    else its exact geometry (all the other formats can hold)."""
    importer: Any = nx_import_freecad
    _allowed(tx, importer.spec)  # before a part is made for it
    part = new_part(tx, temp, "mm", display=False)
    tx.services.own(part)  # the import's own steps change it (gate 6)
    # The import runs its steps as child calls, which need a mark: a call of its own under
    # this one keeps their rows and the mark out of this file tool's result. Their part is
    # the top-level call's target: without it gate 3t asks which of the agent's parts is meant.
    call = Tx(tx.services, importer.spec, operation_id=tx.operation_id, parent=tx)
    with _displayed(tx, part, source.name):
        call.snapshot_part = part
        tx.target = _part_target(tx.services, part, "work", len(list(tx.session.Parts)))
        call.mark = tx.services.set_mark("NX MCP: convert FreeCAD file", visible=False)
        try:
            data = _using(
                call, importer, path=str(source),
                mode="features" if to == "prt" else "geometry",
            )  # fmt: skip
        finally:
            tx.target = None
            tx.warnings.extend(call.warnings)
            with contextlib.suppress(Exception):  # closing the part drops it too
                tx.services.delete_mark(call.mark)
    notes = []
    plain = [o["object"] for o in data["objects"] if o["result"] != "features"]
    if to == "prt" and plain:
        notes.append(f"not (all) native features: {_some(plain)}")
    if data["left_out"]:
        notes.append(f"left out: {_some([n['object'] for n in data['left_out']])}")
    facts: dict = {"bodies": len(list(part.Bodies))}
    if notes:
        facts["note"] = "; ".join(notes)
    return part, facts


def _some(names: list[str]) -> str:
    return ", ".join(names[:5]) + (f" and {len(names) - 5} more" if len(names) > 5 else "")


Loader = Callable[[Any, Path, str, Path, str], tuple[Any, dict]]
# Loader per kind of :data:`SOURCES`; the rest go through nx_import_model.
LOADERS: dict[str, Loader] = {"prt": _load_prt, "freecad": _load_freecad}


@contextlib.contextmanager
def _displayed(tx, part, name: str):
    """``part`` as the displayed and work part for the block."""
    switch = tx.services.switch(part, "display")
    if switch is None:
        parts.activate(tx, part)
    try:
        yield
    finally:
        problem = switch.restore() if switch is not None else None
        if problem:
            tx.warn("NX_UPDATE_WARNING", f"After {name}: {problem}")


def _export(tx, part, output: Path, to: str) -> dict:
    """Write ``part`` to ``output`` with ``nx_export_model`` or ``nx_export_freecad``,
    displayed meanwhile; ``bodies`` and perhaps a ``note``."""
    formats = {"x_t": "parasolid", "x_b": "parasolid"}
    with _displayed(tx, part, output.name):
        if to == "fcstd":
            return _export_freecad(tx, part, output)
        data = _using(tx, nx_export_model, path=str(output), format=formats.get(to, to))
        return {"bodies": data["bodies"]}


def _needs_freecad() -> NoReturn:
    fail("NX_UNSUPPORTED_OPTION",
         "A body without features can only be put into a FreeCAD file by FreeCAD itself, "
         "and it did not run on this computer",
         hint="Install FreeCAD (or set NXONAUT_FREECAD to its freecadcmd), or convert to step: "
         "FreeCAD opens it")  # fmt: skip


def _export_freecad(tx, part, output: Path) -> dict:
    if parts.components(part):
        fail("NX_UNSUPPORTED_OPTION", "An assembly cannot become one FreeCAD file",
             hint="Convert its component parts, or the assembly to step")  # fmt: skip
    published = tx.files.published
    data = _using(tx, nx_export_freecad, path=str(output))
    bodies = sum(1 for b in part.Bodies if getattr(b, "IsSolidBody", True))
    if bodies and not data["checked"] and not data["features"]:
        output.unlink(missing_ok=True)  # just written by this call, without any body
        files.forget_created(tx.workspace.root, output)
        tx.files.published = published
        _needs_freecad()
    notes = []
    lost = [n["feature"] for n in data["not_carried"] if n["came_as"] == "left_out"]
    if lost:
        notes.append(f"left out: {_some(lost)}")
    wrong = [b["body"] for b in data["bodies"] if not b["matches"]]
    if wrong:
        notes.append(f"FreeCAD computes these bodies differently: {_some(wrong)}")
    if not data["checked"]:
        notes.append("not checked by FreeCAD; recompute it there once (F5) to see its bodies")
    return {"bodies": bodies, **({"note": "; ".join(notes)} if notes else {})}


def _unload(tx, before: set[int]) -> None:
    """Close, unsaved, every part this file's conversion loaded (assemblies first)."""
    loaded = [(int(p.Tag), p) for p in tx.session.Parts if int(p.Tag) not in before]
    for tag, part in loaded:
        if tag not in {int(p.Tag) for p in tx.session.Parts}:
            continue  # NX unloaded it with its assembly
        name = Path(parts.file_of(part)).name
        try:
            _saving.close_part(tx, part, save=False)
        except Exception as error:  # noqa: BLE001 - reported, the other files go on
            tx.warn("NX_NOTE", f"{name} is still loaded in NX: {error}")


def _convert(tx, source: Path, output: Path, to: str, scratch: Path) -> Converted:
    """Convert one file; whatever it loaded is closed again, also after a failure."""
    root = tx.workspace.root
    kind = str(_kind(source))
    if output.exists():  # written by someone since the plan
        fail("NX_ALREADY_EXISTS", f"{output.name} already exists; files are never overwritten")
    if to == "fcstd" and kind != "prt" and freecad_app.find() is None:
        _needs_freecad()  # an imported body has no features
    session_parts = tx.session.Parts
    before = {int(p.Tag) for p in session_parts}
    display, work = session_parts.Display, session_parts.Work
    temp = output
    if to != "prt":
        temp = scratch / (source.stem + ".prt")
        if temp.stem.casefold() in {Path(parts.file_of(p)).stem.casefold() for p in session_parts}:
            temp = parts.unique_name(tx, temp)
    warned = len(tx.warnings)
    saving = done = False
    try:
        part, facts = LOADERS.get(kind, _load_import)(tx, source, kind, temp, to)
        if to == "fcstd" and int(part.Tag) in before:
            tx.require_owned(part)  # reading its timeline marks a loaded part modified
        if to == "prt":
            saving = True
            _saving.verified_save(tx, part)
            files.note_written(tx, output)
        else:
            if to == "jt" and kind != "prt":
                _saving.verified_save(tx, part)  # NX writes JT only from a saved part
            made = _export(tx, part, output, to)
            notes = [n for n in (facts.get("note"), made.get("note")) if n]
            facts = {"bodies": made["bodies"], **facts}
            if notes:
                facts["note"] = "; ".join(notes)
        done = True
    finally:
        tx.files.discard()  # a failed export's staged file must not block the next one
        _unload(tx, before)
        if display is not None:
            with contextlib.suppress(Exception):
                parts.give_back(tx, display, work)
        if saving and not done:
            with contextlib.suppress(OSError):  # this call's own part, never a file before it
                output.unlink(missing_ok=True)
        if temp != output:
            files.forget_created(root, temp)
            shutil.rmtree(scratch, ignore_errors=True)
        # The single-file tools' notes (where the temporary part is shown, ...) say nothing
        # about the result; real warnings stay.
        tx.warnings[warned:] = [w for w in tx.warnings[warned:] if w.get("code") != "NX_NOTE"
                                or "still loaded" in str(w.get("message"))]  # fmt: skip
    row: Converted = {
        "source": files.relative(source, root),
        "output": files.relative(output, root),
        "size": output.stat().st_size,
        **facts,  # bodies and note
    }
    return row


def _summary(a, say) -> str:
    what = f"folder {say('folder')}" if a.get("folder") else f"{len(a.get('files') or [])} file(s)"
    return f"Convert {what} to {str(a.get('to') or '').upper()}"


@tool(
    target="none",
    effect="file",
    label="Convert CAD files",
    summary=_summary,
    keywords=(
        "convert files",
        "batch convert",
        "convert folder",
        "step to parasolid",
        "prt to step",
        "translate cad files",
        "file converter",
        "freecad to step",
    ),
    variants="to",
    requires=("no_active_sketch",),
    cost="long",
    example={"folder": "inbox", "to": "step"},
)
def nx_convert_files(
    tx: Tx,
    *,
    to: Annotated[Target, Doc("Format to write; x_t/x_b: Parasolid text/binary")],
    files: Annotated[
        list[Annotated[str, PathTo("read", *SOURCES)]], Items(1, MAX_FILES), Doc("Files to convert")
    ]
    | None = None,
    folder: Annotated[str, PathTo("dir"), Doc("Or every CAD file in this folder")] | None = None,
    recursive: Annotated[bool, Doc("folder: also its subfolders")] = False,
    out_folder: Annotated[str, PathTo("dir"), Doc("Default: beside each source file")]
    | None = None,
) -> ConvertData:
    """Convert CAD files, or a whole folder, to another format in one call. Reads .prt, STEP,
    IGES, Parasolid, CATIA V5, FreeCAD; STL and DXF/DWG only become prt. Never overwrites or changes
    a file: an existing output is skipped, so a repeat converts only what is missing. A file
    that fails is listed under failed with its error and the others go on. Assemblies become
    one file (not fcstd)."""
    args.exactly_one(files=files, folder=folder)
    if recursive and folder is None:
        fail("NX_INVALID_ARGUMENT", "recursive applies to folder", field="/recursive")
    base = Path(folder) if folder is not None else None
    other: dict[str, int] = {}
    with tx.checks():
        if base is not None:
            sources, other = _folder_files(tx, base, recursive)
        else:
            sources = list(dict.fromkeys(Path(f) for f in files or []))
        out = Path(out_folder) if out_folder is not None else None
        jobs, skipped = _plan(tx, sources, base, out, to)
        impossible = [s for s in skipped if s["reason"] == "not_possible"]
        if impossible and len(impossible) == len(sources):
            fail("NX_UNSUPPORTED_OPTION", f"Nothing converted: {impossible[0]['note']}",
                 field="/to", hint="Use to prt",
                 details={"skipped": impossible[:20]})  # fmt: skip
    return _run(tx, jobs, skipped, other, to)


def _run(tx, jobs, skipped: list[NotConverted], other: dict[str, int], to: str) -> ConvertData:
    root = Path(tx.workspace.root)
    converted: list[Converted] = []
    failed: list[NotConverted] = []
    stopped: NXError | None = None
    for i, (source, output) in enumerate(jobs):
        scratch = root / "imports" / f"convert-{tx.operation_id or 'files'}-{i}"
        try:
            tx.checkpoint(done=i, total=len(jobs))
            converted.append(_convert(tx, source, output, to, scratch))
        except Exception as raised:  # noqa: BLE001 - one bad file never stops the others
            error = classify(raised)
            if error.code == "NX_CANCELLED":
                stopped = error
                break
            row: dict = {"code": error.code, "message": error.message[:300]}
            if error.hint:
                row["hint"] = error.hint
            failed.append({"source": files.relative(source, root), "error": row})
    not_run = len(jobs) - len(converted) - len(failed)
    if stopped is not None and not converted:
        raise stopped
    if failed and not converted:
        first = failed[0].get("error", {})
        fail("NX_EXPORT_FAILED",
             f"None of {len(failed)} file(s) could be converted; first: {first.get('message')}",
             hint=first.get("hint"),
             details={"failed": failed[:20], "skipped": skipped[:20]})  # fmt: skip
    if not converted:
        tx.outcome = "not_applicable"
        tx.warn("NX_NO_EFFECT", "No file to convert" + (
            f" ({len(skipped)} left alone, see skipped)" if skipped else ""))  # fmt: skip
    data: ConvertData = {
        "to": to,
        "converted": converted,
        "failed": failed,
        "skipped": skipped,
        "counts": {"converted": len(converted), "failed": len(failed),
                   "skipped": len(skipped), "not_run": not_run},
    }  # fmt: skip
    if other:
        data["unreadable"] = other
    if stopped is not None:
        data["stopped"] = str(stopped.details.get("reason") or "cancel")
        tx.warn("NX_NOTE", f"Stopped with {not_run} file(s) left; the same call goes on with them")
    return data
