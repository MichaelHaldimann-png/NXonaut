"""Linear static FEM of one solid body with Simcenter (NX Nastran SOL 101) in one call.

The call makes a FEM file and a SIM file beside each other in the workspace, meshes the
body with tetrahedra, puts the supports and loads on the faces given, solves with NX
Nastran and reads peak von Mises stress and displacement back. The engineer's part is
only read: the FEM refers to it (no idealized part), so nothing in it changes.

NXOpen seam (NX 2512 Python stubs and NX's own CAE samples; confirmed on live NX 2512 on
2026-12-24 unless marked "unverified"):

- Files: ``Parts.FileNew`` with NX's CAE templates ``FemNxNastran{Metric,English}.fem``
  (application ``CaeFemTemplate``) and ``SimNxNastran{Metric,English}.sim``
  (``CaeSimTemplate``), loaded without display (``MakeDisplayedPart`` false, like
  every NXonaut load: kit/parts.py), then shown with ``parts.activate`` (undo marks kept).
  The NX 2512 BFH install ships both templates in ``SIMULATION/templates``.
- FEM: ``FemPart.NewFemCreationOptions``: ``SetCadData(master, "")`` with
  ``SetAutoGenIdeal(False)`` (no idealized part: the CAE faces map to the master's faces,
  unverified), ``SetGeometryOptions(SelectedBodies, [body], sync)``,
  ``SetSolverOptions("NX NASTRAN", "Structural", AxisymAbstractionType.NotSet)``,
  ``FinalizeCreation``. The polygon body: ``PolygonGeometryMgr.FindPolygonBodyFromSolidBody``.
- Mesh: ``BaseFEModel.MeshManager.CreateMesh3dTetBuilder(Mesh3d.Null)``, element type
  ``CTETRA(10)`` / ``CTETRA(4)``, size ``"quad mesh overall edge size"`` (the property NX
  records for 3D tet meshes, unverified on 2512), default ``MeshManager.GetAutoElementSize``.
  The material is the body's own (PSOLID inherits it from the CAD body, unverified): a
  body without material is refused before NX is touched (nx_set_material).
- Faces: CAE faces of the polygon body from ``SmartSelectionMgr.CreateRelatedFaceMethod``
  (seeds: the CAE body), each mapped back with ``CAEFace.GetUgfaces()``. In the SIM the
  FEM is an occurrence (``Simulation.Femodel``): a CAE face is found there with
  ``Femodel.GetComponent().FindOccurrence(cae_face)`` (``Find`` by journal name finds
  nothing on 2512; kept as a fallback).
- Conditions: ``CreateBcBuilderFor{Constraint,Load}Descriptor(name, label)``;
  ``TargetSetManager.SetTargetSetMembers(0, CaeSetGroupFilterType.GeomFace, [SetObject])``;
  values through the builder's ``PropertyTable`` (``FieldManager``
  ``CreateScalarFieldWrapperWithExpression``; a direction is ``SetVectorPropertyValue``).
  Descriptor and property names are not in the stubs: each has a short list of candidates
  (``DESCRIPTORS``, ``PROPERTIES``) tried in order; the one NX took is returned
  (``conditions``). NX 2512 takes fixedConstraint, fixedTranslationConstraint,
  magnitudeDirectionForce ("TotalForce", "Local Axis"); it refused every pressure and
  gravity name tried, so those loads are refused before NX until a name is known
  (``READY``).
- Output: a "Structural Output Requests" modelling object on the solution's "Output
  Requests" (without it Nastran solves but writes no results). Never ``CreateStep``: it
  opens a modal dialog about an optional load group.
- Solve: ``SimSolveManager.GetSimSolveManager(session).SolveChainOfSolutions([solution],
  Solve, CompleteCheckAndOutputErrors, Foreground)`` (solved, failed, skipped); NX's own
  session object (``host/cae_session``: ``session.raw``). It blocks NX for the whole run.
- Results: ``Session.ResultManager.CreateSolutionResult(solution)``; the first load case's
  first iteration lists its result types (``GetResultTypes``); ``ResultParameters`` with
  ``SetGenericResultType``, component VonMises / Magnitude and a unit (MPa, mm), then
  ``CreateResultAccess(...).AskMinMaxLocation()`` (location, min, max, min id, max id,
  min sub id, max sub id): a nodal maximum's id is a node index, an element-nodal one's sub
  id; an element maximum is placed at its nodes' centre (``AskElementNodes``,
  ``AskNodeCoordinates``). Stresses are requested at element corners ("Stress -
  Location" 1: ``STRESS(...,CORNER)``) and read from the element-nodal result type: at the
  centres a coarse automatic mesh read 28 instead of 60 MPa at a clamped root. NX's
  automatic element size is capped at half the body's smallest extent.
- Picture ``<sim>_stress.png``: ``Session.Post.CreatePostviewForResult(0, result, False,
  parameters)`` (von Mises), ``CreateDeformationParameters`` (``Scale`` 10, model
  relative), ``PostviewSetLegend(view, True, PostLegend.Detailed)``, isometric fit at
  0.72 of the scale centred on the body, ``ImageExportBuilder`` with
  ``SetCustomBackgroundColor`` (the property does not exist on 2512), then
  ``PostviewDelete``. A failed picture is a note; the numbers stand. NX marks the
  maximum (``PostviewSetMarker(view, True, Post.Marker.MaximumOnly)``).
- Picture ``<sim>_setup.png`` (before the solve): NX's own symbols for the supports and
  loads, each named with its value (``F1 200 N``): ``SimBC.GetDisplay()`` with
  ``GraphicSymbolDisplayFlag``, ``NameDisplayFlag``, ``ShadeGraphicSymbol``, then
  ``UpdateDisplay``. Supports collapsed (``DisplayMode = SimBCDisplay.Mode.Collapse``,
  ``Scale`` 100): NX's default 5 x 5 thin symbols per face read as a mesh (live probe).
- The views (module ``framing``), without the triad: the stress picture faces the maximum
  and the supports, the setup picture the loads and supports (across the span when no
  corner sees both). ``Orient(Matrix3x3)`` then ``Fit`` turns the view (``Rotate`` turns
  relative to the present view). NX exports the whole graphics window at its own size;
  ``DeviceWidth``/``DeviceHeight`` do not set the picture size and read 0 x 0 with a SIM
  in front, so the window size comes from a first whole-window export's PNG header, then
  the export takes a 16:9 ``RegionMode`` region from the left edge with the body beside
  NX's legend (a refused region: the whole window).
"""

from __future__ import annotations

import contextlib
import importlib
import time
from pathlib import Path
from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import AxisName, BodyRef, Doc, FaceRef, Items, Length, PathTo, Range, Vec3
from nx_mcp.domains.optimization import common, framing
from nx_mcp.kit import files, licenses, massprops, measure, parts, readback, select, units

# CAE licenses (NXOpen reference of the constraint classes: nx_masterfem or nx_design_sim).
LICENSES = (  # any one: the live probe names the one a Simcenter seat serves
    "nx_masterfem",
    "nx_design_sim",
    "sc_masterfem",
    "sc_design_sim",
    "sc_pre_post",
    "nx_sc_pre_post",
    "nx_nastran_basic",
    "sc_nastran_basic",
)
LICENSE_HINT = "Ask the engineer for a Simcenter (Pre/Post and NX Nastran) license"
SOLVER = ("NX NASTRAN", "Structural")
SOLUTION = "SESTATIC 101 - Single Constraint"
FEM_APP = "UG_APP_SFEM"  # NX's Pre/Post application (NX's CAE samples)
ELEMENTS = {"tet10": "CTETRA(10)", "tet4": "CTETRA(4)"}
ELEMENT = "tet10"  # quadratic tets: linear ones are too stiff in bending
SIZE_PROPERTY = "quad mesh overall edge size"
G_MM_S2 = 9806.65  # standard gravity, mm/s^2
# Candidate descriptor names per condition kind, tried in order (module notes).
DESCRIPTORS = {
    "fixed": ("fixedConstraint", "FixedConstraint", "Fixed"),
    "pinned": ("fixedTranslationConstraint", "FixedTranslationConstraint", "pinnedConstraint"),
    "force": ("magnitudeDirectionForce", "ComponentForceField", "Force", "force"),
    "pressure": ("2DPressureLoad", "PressureLoad", "Pressure", "pressure"),
    "gravity": ("gravity", "Gravity", "gravityLoad"),
}
STRESS_LOCATION, CORNER = "Stress - Location", 1  # output request: STRESS(...,CORNER)
SUPPORT_SCALE = 100  # support symbol size (NX 2512's default 80); collapsed, as probed live
DEFORMATION = 10.0  # % of the model size the picture's deformation is drawn at
FRAME = 0.72  # of the fitted view scale: room for NX's result header and legend
SHIFT = (-0.09, 0.04)  # view origin from the body's centre, in body sizes (view x, y)
SYMBOL = {"force": "F", "pressure": "p", "gravity": "G"}  # name prefixes in the pictures
READY = frozenset({"fixed", "pinned", "force"})  # names NX 2512 takes (module notes)
# Property names: the candidates first, then any listed property whose name holds a key
# word (``BasePropertyTable.GetPropertyCount`` / ``GetPropertyNameByIndex``).
PROPERTIES = {
    "magnitude": (("TotalForce", "Magnitude", "magnitude"), ("magnitude", "force", "acceleration")),
    "pressure": (("Pressure", "pressure", "Magnitude"), ("pressure", "magnitude")),
    "direction": (("Local Axis", "Direction", "direction"), ("axis", "direction", "vector")),
    "size": ((SIZE_PROPERTY,), ("overall edge size", "element size", "edge size")),
}
UNIT_NAMES = {  # NX unit names (kit/units, optimization/common)
    "mm": {"force": "Newton", "pressure": "PressureNewtonPerSquareMilliMeter",
           "length": "MilliMeter", "acceleration": "MilliMeterPerSecondSquared"},
    "in": {"force": "Newton", "pressure": "PressureNewtonPerSquareMilliMeter",
           "length": "MilliMeter", "acceleration": "MilliMeterPerSecondSquared"},
}  # fmt: skip
TEMPLATES = {"mm": "Metric", "in": "English"}
STEPS = 5  # progress: FEM made, meshed, SIM set up, solved, results read

SupportKind = Literal["fixed", "pinned"]
LoadKind = Literal["force", "pressure", "gravity"]


class Support(TypedDict):
    kind: Annotated[SupportKind, Doc("pinned: translations held")]
    faces: Annotated[list[FaceRef], Items(1, 50)]


class _LoadRequired(TypedDict):
    kind: Annotated[LoadKind, Doc("magnitude: force N, pressure MPa, gravity in g")]
    magnitude: Annotated[float, Range(gt=0)]


class Load(_LoadRequired, total=False):
    faces: Annotated[list[FaceRef], Items(1, 50)]
    direction: Annotated[AxisName | Vec3, Doc("force, gravity; default -z")]


class Condition(TypedDict):
    kind: str
    faces: int
    descriptor: str


class FemData(TypedDict):
    fem: str
    sim: str
    seconds: float
    element: str
    element_size: float
    nodes: int | None
    elements: int | None
    material: str
    yield_strength: float | None
    max_stress: float
    stress_at: list[float] | None
    max_displacement: float
    displacement_at: list[float] | None
    safety_factor: float | None
    conditions: list[Condition]
    picture: str | None
    setup_picture: str | None


# ---------------------------------------------------------------------------
# Checks before NX is touched


def _body(tx, ref):
    if ref is not None:
        return select.one(tx, ref, "body", field="/body")
    solids = [b for b in tx.part.Bodies if getattr(b, "IsSolidBody", True)]
    if len(solids) != 1:
        fail(
            "NX_INVALID_ARGUMENT",
            f"The work part has {len(solids)} solid bodies: name the one to analyse",
            field="/body",
            hint="Pass body (nx_list_objects kind body lists them)",
        )
    return solids[0]


def _faces_of(tx, body, refs, field):
    faces = select.faces(tx, refs, field)
    own = {int(f.Tag) for f in body.GetFaces()}
    for i, face in enumerate(faces):
        if int(face.Tag) not in own:
            fail("NX_INVALID_ARGUMENT", "The face is not on the analysed body",
                 field=f"{field}/{i}")  # fmt: skip
    return faces


def _check_loads(tx, loads):
    """Cross-field rules of the loads, and their directions as unit vectors."""
    out = []
    for i, load in enumerate(loads):
        field = f"/loads/{i}"
        kind = load["kind"]
        if kind not in READY:
            fail("NX_UNSUPPORTED_OPTION",
                 f"{kind} loads are not available yet (NX's name for them is not known); "
                 "use a force on the faces", field=field + "/kind",
                 hint='e.g. {"kind": "force", "magnitude": 100, "faces": [...]}')  # fmt: skip
        if kind == "gravity" and load.get("faces"):
            fail("NX_INVALID_ARGUMENT", "gravity acts on the whole body: no faces",
                 field=field + "/faces")  # fmt: skip
        if kind != "gravity" and not load.get("faces"):
            fail("NX_INVALID_ARGUMENT", f"{kind} needs faces", field=field + "/faces")
        if kind == "pressure" and load.get("direction") is not None:
            fail("NX_INVALID_ARGUMENT", "pressure acts along the face normal: no direction",
                 field=field + "/direction")  # fmt: skip
        vector = None
        if kind != "pressure":
            given = load.get("direction")
            vector = (
                (0.0, 0.0, -1.0)
                if given is None
                else select.direction(tx, given, field + "/direction")
            )
        out.append(vector)
    return out


def _fem_name(sim: Path) -> Path:
    """The FEM beside a SIM: ``x_sim1.sim`` -> ``x_fem1.fem``, else ``x_fem.fem``."""
    stem = sim.stem
    head, sep, tail = stem.rpartition("_sim")
    name = f"{head}_fem{tail}" if sep else f"{stem}_fem"
    return sim.with_name(name + ".fem")


def _target(tx, path, master) -> tuple[Path, Path]:
    """The SIM file and its FEM beside it; default ``fem/<part>/<part>_sim<n>.sim`` in the
    workspace, numbered past existing files."""
    if path is not None:
        sim = Path(path)
        return sim, _fem_name(sim)
    stem = Path(str(master.FullPath or master.Leaf)).stem
    folder = Path(tx.workspace.root) / "fem" / stem
    n = 1
    while (folder / f"{stem}_sim{n}.sim").exists() or (folder / f"{stem}_fem{n}.fem").exists():
        n += 1
    return folder / f"{stem}_sim{n}.sim", folder / f"{stem}_fem{n}.fem"


# ---------------------------------------------------------------------------
# NX steps


def _cae(tx):
    """``NXOpen.CAE``, imported on first use (like ``common.ds``: the host's start imports
    only the namespaces most tools use)."""
    module = getattr(tx.nx, "CAE", None)
    if module is None:
        with native():
            module = importlib.import_module(tx.nx.__name__ + ".CAE")
    return module


def _new_file(tx, target: Path, template: str, application: str, unit: str):
    """Load a new FEM or SIM part from NX's CAE template without displaying it."""
    target.parent.mkdir(parents=True, exist_ok=True)
    before = {int(p.Tag) for p in tx.session.Parts}
    builder = None
    created = None
    try:
        with native(default="NX_SAVE_FAILED"):
            builder = tx.session.Parts.FileNew()
            builder.TemplateFileName = template
            builder.ApplicationName = application
            builder.Units = (
                tx.nx.Part.Units.Millimeters if unit == "mm" else tx.nx.Part.Units.Inches
            )
            builder.NewFileName = str(target)
            builder.MasterFileName = ""
            builder.UseBlankTemplate = False
            builder.MakeDisplayedPart = False
            builder.DisplayPartOption = tx.nx.DisplayPartOption.AllowAdditional
            created = builder.Commit()
    finally:
        if builder is not None:
            with contextlib.suppress(Exception):
                builder.Destroy()
    if created is None or not hasattr(created, "FullPath"):
        created = next((p for p in tx.session.Parts if int(p.Tag) not in before), None)
    readback.expect(created is not None, "file", f"NX made no {target.suffix} file")
    files.note_written(tx, target)
    parts.explicit(tx, created)
    return created


def _finalize_fem(tx, fem, master, body):
    cae = _cae(tx)
    options = fem.NewFemCreationOptions()
    sync = fem.NewFemSynchronizeOptions()
    try:
        options.SetCadData(master, "")
        with contextlib.suppress(Exception):
            options.SetAutoGenIdeal(False)
        options.SetGeometryOptions(
            cae.FemCreationOptions.UseBodiesOption.SelectedBodies, [body], sync
        )
        options.SetSolverOptions(*SOLVER, cae.BaseFemPart.AxisymAbstractionType.NotSet)
        options.SetDescription([])
        fem.FinalizeCreation(options)
    finally:
        for transient in (sync, options):
            with contextlib.suppress(Exception):
                transient.Dispose()


def _polygon_body(fem, body):
    with contextlib.suppress(Exception):
        found = fem.PolygonGeometryMgr.FindPolygonBodyFromSolidBody(body)
        if found is not None:
            return found
    bodies = list(fem.Bodies)
    readback.expect(len(bodies) >= 1, "cae_body", "The FEM holds no polygon body")
    return bodies[0]


def _unit_named(part, name):
    return part.UnitCollection.FindObject(name)


def _mesh(tx, fem, cae_body, element, size, thinnest=None):
    """Mesh the CAE body; NX's automatic size, at most half the body's smallest extent
    (``thinnest``, mm), so a thin part has two elements through its thickness."""
    cae = _cae(tx)
    manager = fem.BaseFEModel.MeshManager
    if size is None:
        size = float(manager.GetAutoElementSize([cae_body]))
        if thinnest:
            size = min(size, thinnest / 2)
    builder = manager.CreateMesh3dTetBuilder(cae.Mesh3d.Null)
    try:
        builder.ElementType.ElementTypeName = ELEMENTS[element]
        table = builder.PropertyTable
        _set_first(
            table,
            lambda name, value: table.SetBaseScalarWithDataPropertyValue(
                name, value, _unit_named(fem, "MilliMeter")
            ),
            "size",
            repr(float(size)),
        )
        builder.SelectionList.Add(cae_body)
        meshes = list(builder.CommitMesh() or [])
    finally:
        with contextlib.suppress(Exception):
            builder.Destroy()
    readback.expect(bool(meshes), "mesh", "NX made no mesh")
    return float(size)


def _counts(fem) -> tuple[int | None, int | None]:
    model = fem.BaseFEModel
    nodes = elements = None
    with contextlib.suppress(Exception):
        nodes = int(model.FenodeLabelMap.NumNodes)
    with contextlib.suppress(Exception):
        elements = int(model.FeelementLabelMap.NumElements)
    return nodes, elements


def _cae_faces(fem, cae_body) -> dict[int, object]:
    """``{master face tag: CAE face}`` of the polygon body."""
    method = fem.SmartSelectionMgr.CreateRelatedFaceMethod([cae_body], False)
    try:
        found = list(method.GetFaces() or [])
    finally:
        with contextlib.suppress(Exception):
            method.Dispose()
    out = {}
    for cae_face in found:
        for face in list(cae_face.GetUgfaces() or []):
            out[int(face.Tag)] = cae_face
    return out


def _in_sim(occurrence, cae_face):
    """The SIM's occurrence of a FEM's CAE face (module notes)."""
    with contextlib.suppress(Exception):
        found = occurrence.GetComponent().FindOccurrence(cae_face)
        if found is not None:
            return found
    name = str(cae_face.JournalIdentifier)
    tried = [name, f"CAEFace {occurrence.JournalIdentifier}|{name}"]
    for key in tried:
        with contextlib.suppress(Exception):
            found = occurrence.Find(key)
            if found is not None:
                return found
    fail("NX_NOT_FOUND", f"The SIM does not show the FEM face {name}",
         details={"tried": tried})  # fmt: skip


def _members(tx, faces):
    cae = _cae(tx)
    out = []
    for face in faces:
        member = cae.SetObject()
        member.Obj = face
        member.SubType = cae.CaeSetObjectSubType.NotSet
        member.SubId = 0
        out.append(member)
    return out


def _builder(simulation, kind, label):
    """A BC builder from the first descriptor NX knows for ``kind`` and its name."""
    make = (
        simulation.CreateBcBuilderForConstraintDescriptor
        if kind in ("fixed", "pinned")
        else simulation.CreateBcBuilderForLoadDescriptor
    )
    errors = []
    for name in DESCRIPTORS[kind]:
        try:
            builder = make(name, label)
        except Exception as error:  # NX: unknown descriptor
            errors.append(f"{name}: {error}")
            continue
        if builder is not None:
            return builder, name
    fail("NX_UNSUPPORTED_OPTION", f"NX knows none of the {kind} descriptors tried",
         details={"tried": errors})  # fmt: skip


def listed(table) -> list[str]:
    """The property names of a CAE property table, [] when NX does not list them."""
    names: list[str] = []
    with contextlib.suppress(Exception):
        for i in range(int(table.GetPropertyCount())):
            names.append(str(table.GetPropertyNameByIndex(i)))
    return names


def _order(role: str, names: list[str]) -> list[str]:
    """Names to try for ``role``: its candidates NX lists (case as NX spells them), then
    listed names holding a key word, then the candidates NX did not list."""
    candidates, words = PROPERTIES[role]
    folded = {n.casefold(): n for n in names}
    order = [folded[c.casefold()] for c in candidates if c.casefold() in folded]
    order += [n for n in names if any(w in n.casefold() for w in words)]
    order += list(candidates)
    return list(dict.fromkeys(order))


def _set_first(table, setter, role, value) -> str:
    names = listed(table)
    errors = []
    for name in _order(role, names):
        try:
            setter(name, value)
            return name
        except Exception as error:
            errors.append(f"{name}: {error}")
    fail("NX_UNSUPPORTED_OPTION", f"NX took no {role} property",
         details={"tried": errors, "listed": names[:60]})  # fmt: skip


def _scalar(sim, value: float, unit_name: str):
    expression = sim.Expressions.CreateSystemExpressionWithUnits(
        repr(float(value)), _unit_named(sim, unit_name)
    )
    return sim.FieldManager.CreateScalarFieldWrapperWithExpression(expression)


def _direction(tx, sim, vector):
    return sim.Directions.CreateDirection(
        tx.nx.Point3d(0.0, 0.0, 0.0),
        tx.nx.Vector3d(*(float(v) for v in vector)),
        tx.nx.SmartObject.UpdateOption.AfterModeling,
    )


def _condition(tx, sim, simulation, occurrence, kind, label, cae_faces, magnitude, vector):
    builder, descriptor = _builder(simulation, kind, label)
    try:
        if cae_faces:
            shown = [_in_sim(occurrence, f) for f in cae_faces]
            builder.TargetSetManager.SetTargetSetMembers(
                0, _cae(tx).CaeSetGroupFilterType.GeomFace, _members(tx, shown)
            )
        table = builder.PropertyTable
        names = UNIT_NAMES["mm"]
        if kind == "force":
            _set_first(table, table.SetScalarFieldWrapperPropertyValue, "magnitude",
                       _scalar(sim, magnitude, names["force"]))  # fmt: skip
        elif kind == "pressure":
            _set_first(table, table.SetScalarFieldWrapperPropertyValue, "pressure",
                       _scalar(sim, magnitude, names["pressure"]))  # fmt: skip
        elif kind == "gravity":
            _set_first(table, table.SetScalarFieldWrapperPropertyValue, "magnitude",
                       _scalar(sim, magnitude * G_MM_S2, names["acceleration"]))  # fmt: skip
        if vector is not None:
            _set_first(table, table.SetVectorPropertyValue, "direction",
                       _direction(tx, sim, vector))  # fmt: skip
        made = builder.CommitAddBc()
    finally:
        with contextlib.suppress(Exception):
            builder.Destroy()
    readback.expect(made is not None, "condition", f"NX made no {kind}")
    return descriptor, made


def label(kind: str, i: int, magnitude: float | None = None) -> str:
    """The name NX shows beside a condition's symbol: ``F1 200 N``, ``Fixed 1``."""
    if kind in ("fixed", "pinned"):
        return f"{kind.capitalize()} {i}"
    unit = {"force": "N", "pressure": "MPa", "gravity": "g"}[kind]
    return f"{SYMBOL[kind]}{i} {magnitude:g} {unit}"


def _show(tx, condition, support: bool) -> None:
    """NX's symbol for a condition, shaded and named; a support's symbols collapsed to a
    few single ones, a little bigger. Each setting is best effort."""
    with contextlib.suppress(Exception):
        display = condition.GetDisplay()
        for flag in ("GraphicSymbolDisplayFlag", "NameDisplayFlag", "ShadeGraphicSymbol"):
            with contextlib.suppress(Exception):
                setattr(display, flag, True)
        if support:  # NX's 5 x 5 thin symbols per face read as a mesh: a few single ones
            with contextlib.suppress(Exception):
                display.DisplayMode = _cae(tx).SimBCDisplay.Mode.Collapse
            with contextlib.suppress(Exception):
                display.Scale = SUPPORT_SCALE
        display.UpdateDisplay()


MEMORY = ((200_000, "2gb"), (1_000_000, "4gb"))  # nodes up to -> Nastran's memory
MEMORY_MAX = "8gb"


def solver_memory(nodes: int | None) -> str:
    """Nastran's memory for a mesh: without a value it asked 14 GB on a 32 GB PC and stopped
    with 5 GB free (live); a small static mesh needs far less."""
    if nodes is None:  # NX gave no count: the middle size
        return MEMORY[-1][1]
    for most, memory in MEMORY:
        if nodes <= most:
            return memory
    return MEMORY_MAX


def _limit_memory(tx, solution, nodes) -> None:
    """The solution's solver option ``memory`` (string, empty by default on NX 2512; the
    value goes to Nastran's ``memory=`` keyword, which takes sizes like ``2gb``)."""
    memory = solver_memory(nodes)
    try:
        solution.SolverOptionsPropertyTable.SetStringPropertyValue("memory", memory)
    except Exception as error:  # noqa: BLE001 - Nastran's own choice then
        tx.warn("NX_NOTE", f"Nastran's memory left to Nastran ({error})")


def _check_output(folder: Path, since: float) -> None:
    """Nastran wrote a result file, or the call fails with what its log says: NX reports a
    solve that Nastran stopped (memory) as solved, then cannot find the results."""

    def new(pattern):
        found = []
        with contextlib.suppress(OSError):
            found = [f for f in folder.glob(pattern) if f.stat().st_mtime >= since - 2]
        return sorted(found, key=lambda f: f.stat().st_mtime)

    if new("*.op2"):
        return
    said = solver_trouble([*new("*.log"), *new("*.f06")])
    memory = "memory" in said.casefold() or "open core" in said.casefold()
    fail(
        "NX_BUILD_FAILED",
        "Nastran wrote no results" + (f": {said}" if said else ""),
        hint=("Close other programs or NX windows to free memory, or use a coarser mesh "
              "(element_size)") if memory else
        "Open the .f06 beside the SIM file for Nastran's messages",
        details={"solver_log": said} if said else None,
    )  # fmt: skip


TROUBLE = ("unable to allocate", "requested size", "open core", "fatal", "insufficient",
           "error code =")  # fmt: skip


def solver_trouble(logs: list[Path], lines: int = 80) -> str:
    """Nastran's own words for why it stopped, from the ends of its .log and .f06: the
    lines naming memory or a fatal message, folded into one short sentence."""
    said: list[str] = []
    for log in logs:
        with contextlib.suppress(OSError):
            tail = log.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:]
            for line in tail:
                text = " ".join(line.split())
                if text and any(w in text.casefold() for w in TROUBLE) and text not in said:
                    said.append(text)
    return "; ".join(said)[:300]


def _solve(tx, solution) -> None:
    cae = _cae(tx)
    options = cae.SimSolution
    manager = cae.SimSolveManager.GetSimSolveManager(getattr(tx.session, "raw", tx.session))
    solved, failed, _skipped = manager.SolveChainOfSolutions(
        [solution],
        options.SolveOption.Solve,
        options.SetupCheckOption.CompleteCheckAndOutputErrors,
        options.SolveMode.Foreground,
    )
    if failed or not solved:
        fail(
            "NX_BUILD_FAILED",
            "NX Nastran did not solve the model",
            hint="Open the .f06 beside the SIM file for Nastran's messages; check that "
            "supports hold the body in every direction",
            details={"solved": int(solved), "failed": int(failed)},
        )


def _result_type(tx, result, quantity):
    """The first load case's result type of ``quantity``: element-nodal (corner) values
    before element centres when NX has both; None when Nastran wrote none."""
    cae = _cae(tx)
    types = []
    with contextlib.suppress(Exception):
        case = list(result.GetLoadcases() or [])[0]
        iteration = list(case.GetIterations() or [])[0]
        types = [t for t in list(iteration.GetResultTypes() or [])
                 if getattr(t, "Quantity", None) == quantity]  # fmt: skip
    corners = [t for t in types if getattr(t, "Location", None) == cae.Result.Location.ElementNodal]
    return (corners or types or [None])[0]


def _peak(tx, sim, result, quantity, component, unit_name):
    """(max, location) of ``quantity``'s ``component`` in the first load case."""
    cae = _cae(tx)
    manager = tx.session.ResultManager
    kind = _result_type(tx, result, quantity)
    if kind is None:
        return None, None
    parameters = manager.CreateResultParameters()
    parameters.SetGenericResultType(kind)
    parameters.SetResultComponent(component)
    with contextlib.suppress(Exception):
        parameters.SetUnit(_unit_named(sim, unit_name))
    access = manager.CreateResultAccess(result, parameters)
    location, _low, high, _min_id, max_id, _min_sub, max_sub = access.AskMinMaxLocation()
    where = None
    with contextlib.suppress(Exception):
        kinds = cae.Result.Location
        if location == kinds.Nodal:
            nodes = [int(max_id)]
        elif location == kinds.ElementNodal:
            nodes = [int(max_sub)]
        else:  # an element value: its nodes' centre
            nodes = [int(n) for n in result.AskElementNodes(int(max_id))]
        points = list(result.AskNodeCoordinates(nodes))
        where = [sum(float(getattr(p, a)) for p in points) / len(points) for a in "XYZ"]
    return float(high), where


def _picture(tx, sim, result, png: Path, box, towards) -> None:
    """A PNG of the von Mises colours on the deformed body (10 % of the model size), with
    NX's legend, isometric, white background (module notes)."""
    cae = _cae(tx)
    post = tx.session.Post
    manager = tx.session.ResultManager
    parameters = manager.CreateResultParameters()
    parameters.SetGenericResultType(_result_type(tx, result, cae.Result.Quantity.Stress))
    parameters.SetResultComponent(cae.Result.Component.VonMises)
    view = post.CreatePostviewForResult(0, result, False, parameters)
    try:
        moved = _result_type(tx, result, cae.Result.Quantity.Displacement)
        with contextlib.suppress(Exception):  # no deformation: the colours alone
            deform = manager.CreateDeformationParameters()
            deform.GenericType = moved
            deform.Component = cae.Result.Component.Magnitude
            deform.DeformationType = cae.Result.DeformationScale.Model
            deform.Scale = DEFORMATION
            post.PostviewSetDeformation(view, deform)
            post.PostviewSetDeformed(view, True)
        with contextlib.suppress(Exception):
            post.PostviewSetLegend(view, True, cae.PostLegend.Detailed)
        with contextlib.suppress(Exception):
            post.PostviewSetMarker(view, True, cae.Post.Marker.MaximumOnly)
        post.PostviewUpdate(view)
        _shoot(tx, sim, png, box, towards)
    finally:
        with contextlib.suppress(Exception):
            post.PostviewDelete(view)


def _setup_picture(tx, sim, conditions, png: Path, box, spots) -> None:
    """A PNG of the body with NX's support and load symbols, each named with its value."""
    for condition, support in conditions:
        _show(tx, condition, support)
    towards = None
    if box is not None:
        towards = framing.broadside(box, [p for p, _w in spots["held"]],
                                    [p for p, _w in spots["pushed"]])  # fmt: skip
    _shoot(tx, sim, png, box, towards)


def _towards(box, spots):
    return None if box is None else framing.direction(box, spots)


def _shoot(tx, sim, png: Path, box, towards) -> None:
    """Frame the body (module ``framing``) and export a 16:9 PNG, white, no triad."""
    view = sim.ModelingViews.WorkView
    triad = None
    with contextlib.suppress(Exception):
        triad = bool(view.TriadVisibility)
        view.TriadVisibility = False
    try:
        if box is None:
            _frame(tx, sim, box)
            _export(sim, png)
            return
        region = _aim(tx, view, box, towards, _window(sim, png))
        try:
            _export(sim, png, region)
        except Exception:
            if region is None:
                raise
            _export(sim, png)  # the whole window rather than no picture
    finally:
        if triad is not None:
            with contextlib.suppress(Exception):
                view.TriadVisibility = triad


def _window(sim, png: Path) -> tuple[int, int] | None:
    """The graphics window's size in pixels: the export builder's device size, which is 0
    with a SIM in front on NX 2512, else the size of a first whole-window export."""
    with contextlib.suppress(Exception):
        builder = sim.Views.CreateImageExportBuilder()
        try:
            size = (int(builder.DeviceWidth), int(builder.DeviceHeight))
        finally:
            builder.Destroy()
        if min(size) > 0:
            return size
    with contextlib.suppress(Exception):
        _export(sim, png)
        return files.png_size(png)
    return None


def _export(sim, png: Path, region: tuple[int, int] | None = None) -> None:
    builder = sim.Views.CreateImageExportBuilder()
    try:
        builder.FileName = str(png)
        builder.FileFormat = builder.FileFormats.Png
        builder.BackgroundOption = builder.BackgroundOptions.CustomColor
        builder.SetCustomBackgroundColor([1.0, 1.0, 1.0])
        if region is not None:
            builder.RegionMode = True
            builder.SetRegionTopLeftPoint([0, 0])
            builder.RegionWidth, builder.RegionHeight = region
        builder.Commit()
    finally:
        with contextlib.suppress(Exception):
            builder.Destroy()


def _aim(tx, view, box, towards, window):
    """Look from ``towards`` and fit; with the window's size, scale and
    pan the body into the free part of a 16:9 region and return that region (else None:
    the whole window, the body a little smaller than fitted)."""
    nx = tx.nx
    axes = framing.axes(towards)
    matrix = nx.Matrix3x3()
    for row, axis in zip("XYZ", axes, strict=True):
        for column, value in zip("xyz", axis, strict=True):
            setattr(matrix, row + column, value)
    view.Orient(matrix)
    view.Fit()
    if window is None:
        with contextlib.suppress(Exception):
            view.SetScale(float(view.Scale) * FRAME)
        return None
    plan = framing.layout(box, axes, float(view.Scale), window)
    view.SetScale(plan.scale)
    view.SetOrigin(nx.Point3d(*plan.origin))
    return plan.region


def _frame(tx, sim, box) -> None:
    """Isometric, fitted, then smaller and the body moved right and down: ``Fit`` alone
    puts it under NX's result header and beside the legend (as proven on NX 2512)."""
    nx = tx.nx
    view = sim.ModelingViews.WorkView
    view.Orient(nx.View.Canned.Isometric, nx.View.ScaleAdjustment.Fit)
    with contextlib.suppress(Exception):
        view.SetScale(float(view.Scale) * FRAME)
    if box is None:
        return
    with contextlib.suppress(Exception):
        low, high = box
        centre = [(a + b) / 2 for a, b in zip(low, high, strict=True)]
        size = max(b - a for a, b in zip(low, high, strict=True))
        dx, dy = SHIFT[0] * size, SHIFT[1] * size  # in the view plane
        m = view.Matrix
        x, y = (m.Xx, m.Xy, m.Xz), (m.Yx, m.Yy, m.Yz)
        view.SetOrigin(
            nx.Point3d(*(c + a * dx + b * dy for c, a, b in zip(centre, x, y, strict=True)))
        )


def _spots(tx, held, pushed) -> dict:
    """Face centres the pictures should show (weight 1): supports and loaded faces."""

    def centres(groups, weight):
        out = []
        for faces in groups:
            with contextlib.suppress(Exception):
                low, high = measure.bounds(tx, faces)
                out.append((tuple((a + b) / 2 for a, b in zip(low, high, strict=True)), weight))
        return out

    return {"held": centres(held, 1.0), "pushed": centres([f for f in pushed if f], 1.0)}


def _snapshot(tx, what: str, draw, png: Path) -> Path | None:
    """``draw(png)``; a failure is a note, the numbers stand without the picture."""
    try:
        with native(default="NX_CAPTURE_FAILED"):
            draw(png)
        return png if png.is_file() else None
    except Exception as error:  # noqa: BLE001
        tx.warn("NX_NOTE", f"No {what} picture: {error}")
        return None


def _unload(tx, part) -> None:
    with contextlib.suppress(Exception):
        part.CloseRetainUndoMarks(
            tx.nx.BasePart.CloseWholeTree.FalseValue,
            tx.nx.BasePart.CloseModified.CloseModified,
            None,
        )


def _save(tx, part) -> None:
    with native(default="NX_SAVE_FAILED"):
        status = part.Save(tx.nx.BasePart.SaveComponents.FalseValue,
                           tx.nx.BasePart.CloseAfterSave.FalseValue)  # fmt: skip
    with contextlib.suppress(Exception):
        status.Dispose()


def _factor(strength, stress):
    return None if strength is None or not stress else strength / stress


@tool(
    effect="file",
    label="Run FEM analysis (Nastran)",
    summary=lambda a, say: (
        f"FEM (Nastran) with {len(a.get('supports') or [])} supports, "
        f"{len(a.get('loads') or [])} loads"
    ),
    keywords=(
        "fem",
        "finite element",
        "simcenter",
        "nastran",
        "mesh",
        "von mises",
        "stress analysis",
        "safety factor",
    ),
    requires=("work_part", "no_active_sketch"),
    cost="long",
    example={
        "supports": [{"kind": "fixed", "faces": ["fc:3"]}],
        "loads": [{"kind": "force", "faces": ["fc:9"], "magnitude": 500, "direction": "-z"}],
    },
)
def nx_run_fem_analysis(
    tx: Tx,
    *,
    supports: Annotated[list[Support], Items(1, 20)],
    loads: Annotated[list[Load], Items(1, 20)],
    body: BodyRef | None = None,
    element_size: Annotated[Length, Doc("Default: auto")] | None = None,
    path: Annotated[str, PathTo("new", ".sim"), Doc("Default fem/<part>/")] | None = None,
) -> FemData:
    """Linear static FEM of one solid body with Simcenter NX Nastran (SOL 101), meshed and solved.
    Makes FEM+SIM files, applies supports and loads, solves; returns max von Mises
    (MPa), max displacement, safety factor vs yield, PNGs of loads and stress. The body needs a material
    (nx_set_material); its part is not changed. NX is blocked while Nastran runs."""
    with tx.checks():
        master = tx.part
        solid = _body(tx, body)
        held = [_faces_of(tx, solid, s["faces"], f"/supports/{i}/faces")
                for i, s in enumerate(supports)]  # fmt: skip
        pushed = [_faces_of(tx, solid, ld["faces"], f"/loads/{i}/faces") if ld.get("faces") else []
                  for i, ld in enumerate(loads)]  # fmt: skip
        vectors = _check_loads(tx, loads)
        if element_size is not None and not float(element_size) > 0:
            fail("NX_INVALID_ARGUMENT", "element_size must be > 0", field="/element_size")
        material = massprops.material_name(solid)
        if material is None:
            fail(
                "NX_INVALID_ARGUMENT",
                "The body has no material: the FEM needs its stiffness",
                field="/body",
                hint="Assign one first with nx_set_material",
            )
        unit = units.part_units(tx)
        sim_path, fem_path = _target(tx, path, master)
        for target in (sim_path, fem_path):
            if target.exists():
                fail("NX_ALREADY_EXISTS", f"{target.name} exists already", field="/path")
            parts.check_new_name(tx, target, field="/path")
        licenses.require(tx, LICENSES, "Simcenter FEM is not licensed on this NX seat",
                         hint=LICENSE_HINT)  # fmt: skip
        size_mm = None if element_size is None else float(element_size) * units.MM_PER[unit]
        thinnest = box = None
        with contextlib.suppress(Exception):  # no box: NX's automatic size as it is
            box = measure.bounds(tx, solid)
            thinnest = min(b - a for a, b in zip(*box, strict=True)) * units.MM_PER[unit]
        spots = _spots(tx, held, pushed)  # what the pictures should show
    started = time.monotonic()
    session_parts = tx.session.Parts
    display, work = session_parts.Display, session_parts.Work
    made = []
    descriptors: list[Condition] = []
    cae = _cae(tx)
    try:
        suffix = TEMPLATES[unit]
        fem = _new_file(tx, fem_path, f"FemNxNastran{suffix}.fem", "CaeFemTemplate", unit)
        made.append(fem)
        parts.activate(tx, fem)
        with native():
            with contextlib.suppress(Exception):
                tx.session.ApplicationSwitchImmediate(FEM_APP)
            _finalize_fem(tx, fem, master, solid)
            cae_body = _polygon_body(fem, solid)
            tx.checkpoint(1, STEPS)
            size = _mesh(tx, fem, cae_body, ELEMENT, size_mm, thinnest)
            nodes, elements = _counts(fem)
            by_face = _cae_faces(fem, cae_body)
        tx.checkpoint(2, STEPS)

        def mapped(faces, field):
            out = []
            for j, face in enumerate(faces):
                cae_face = by_face.get(int(face.Tag))
                if cae_face is None:
                    fail("NX_NOT_FOUND", "The FEM has no CAE face for this face",
                         field=f"{field}/{j}")  # fmt: skip
                out.append(cae_face)
            return out

        _save(tx, fem)
        sim = _new_file(tx, sim_path, f"SimNxNastran{suffix}.sim", "CaeSimTemplate", unit)
        made.append(sim)
        parts.activate(tx, sim)
        with native():
            sim.FinalizeCreation(fem, [])
            simulation = sim.Simulation
            solution = simulation.CreateSolution(
                *SOLVER, SOLUTION, "Solution 1", cae.SimSimulation.AxisymAbstractionType.NotSet
            )
            requests = sim.ModelingObjectPropertyTables.CreateModelingObjectPropertyTable(
                "Structural Output Requests", " - ".join(SOLVER), SOLVER[0],
                "Structural Output Requests1", 1)  # fmt: skip
            # Stresses at the element corners: at the centres a coarse mesh reads a root
            # stress at half its value (28 instead of 60 MPa on the test bar), unsafe.
            requests.PropertyTable.SetIntegerPropertyValue(STRESS_LOCATION, CORNER)
            solution.PropertyTable.SetNamedPropertyTablePropertyValue("Output Requests", requests)
            occurrence = simulation.Femodel
        _limit_memory(tx, solution, nodes)
        shown = []  # the SimBCs, for the setup picture
        for i, (support, faces) in enumerate(zip(supports, held, strict=True)):
            with native():
                name, bc = _condition(tx, sim, simulation, occurrence, support["kind"],
                                      label(support["kind"], i + 1),
                                      mapped(faces, f"/supports/{i}/faces"), 0.0, None)  # fmt: skip
            shown.append((bc, True))
            descriptors.append({"kind": support["kind"], "faces": len(faces), "descriptor": name})
        for i, (load, faces, vector) in enumerate(zip(loads, pushed, vectors, strict=True)):
            cae_faces = mapped(faces, f"/loads/{i}/faces") if faces else []
            magnitude = float(load["magnitude"])
            with native():
                name, bc = _condition(tx, sim, simulation, occurrence, load["kind"],
                                      label(load["kind"], i + 1, magnitude),
                                      cae_faces, magnitude, vector)  # fmt: skip
            shown.append((bc, False))
            descriptors.append({"kind": load["kind"], "faces": len(faces), "descriptor": name})
        tx.checkpoint(3, STEPS)
        setup = _snapshot(tx, "setup",
                          lambda png: _setup_picture(tx, sim, shown, png, box, spots),
                          sim_path.with_name(sim_path.stem + "_setup.png"))  # fmt: skip
        solving = time.time()
        with native():
            _solve(tx, solution)
        _check_output(sim_path.parent, solving)  # before a rollback deletes Nastran's log
        tx.checkpoint(4, STEPS)
        with native():
            result = tx.session.ResultManager.CreateSolutionResult(solution)
            stress, stress_at = _peak(tx, sim, result, cae.Result.Quantity.Stress,
                                      cae.Result.Component.VonMises, UNIT_NAMES["mm"]["pressure"])  # fmt: skip
            moved, moved_at = _peak(tx, sim, result, cae.Result.Quantity.Displacement,
                                    cae.Result.Component.Magnitude, UNIT_NAMES["mm"]["length"])  # fmt: skip
        if stress is None or moved is None:
            fail("NX_INCOMPLETE_RESULT", "Nastran wrote no stress or displacement result",
                 hint="Open the SIM in NX and check the solution's output requests")  # fmt: skip
        _save(tx, sim)
        peak = [] if stress_at is None else [(tuple(stress_at), 2.0)]
        picture = _snapshot(tx, "stress",
                            lambda png: _picture(tx, sim, result, png, box,
                                                 _towards(box, peak + spots["held"])),
                            sim_path.with_name(sim_path.stem + "_stress.png"))  # fmt: skip
    except BaseException:
        if display is not None:
            with contextlib.suppress(Exception):
                parts.give_back(tx, display, work)
        for part in reversed(made):
            _unload(tx, part)
        raise
    if display is not None:
        parts.give_back(tx, display, work)
    seconds = time.monotonic() - started
    scale = 1.0 / units.MM_PER[unit]  # mm -> part units
    readback.expect(stress >= 0 and moved >= 0, "results", max_stress=stress)
    yielding = None
    with contextlib.suppress(Exception):
        physical = master.MaterialManager.PhysicalMaterials.AskMaterialOfObject(solid)
        yielding = common.yield_strength(tx, physical)
    if yielding is None:
        tx.warn("NX_NOTE", "The material has no yield strength: no safety factor")
    root = Path(tx.workspace.root)
    return {
        "fem": _relative(fem_path, root),
        "sim": _relative(sim_path, root),
        "seconds": round(seconds, 1),
        "element": ELEMENT,
        "element_size": size * scale,
        "nodes": nodes,
        "elements": elements,
        "material": material,
        "yield_strength": yielding,
        "max_stress": stress,
        "stress_at": None if stress_at is None else [v * scale for v in stress_at],
        "max_displacement": moved * scale,
        "displacement_at": None if moved_at is None else [v * scale for v in moved_at],
        "safety_factor": _factor(yielding, stress),
        "conditions": descriptors,
        "picture": None if picture is None else _relative(picture, root),
        "setup_picture": None if setup is None else _relative(setup, root),
    }


def _relative(path: Path, root: Path) -> str:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return str(path)
