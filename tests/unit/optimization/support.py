"""Simcenter FEM seams on top of ``topo_nx``: ``fem_nx(tmp)`` for nx_run_fem_analysis.

``Parts.FileNew`` of a ``.fem`` template makes a FEM part (creation options, polygon body,
mesh manager, smart selection of CAE faces mapped to the master's faces), of a ``.sim``
template a SIM part (simulation with solutions, BC builders by descriptor name, a FEM
occurrence that finds CAE faces by journal identifier). ``nx.nx.CAE`` holds the enums,
``SimSolveManager`` and the result access (``nx.cae_peaks``: stress MPa, displacement mm).
``nx.descriptors`` are the descriptor names NX "knows"; ``nx.properties`` the property
names a builder's table takes; ``nx.solve_failed`` makes the solve fail.
"""

from __future__ import annotations

import struct
from pathlib import Path
from types import SimpleNamespace as NS

from tests.kit.kernel import services
from tests.kit.objects import NXException, Object
from tests.kit.parts import FileNew, with_parts
from tests.unit.optimization.fakes import topo_nx


def png(width, height) -> bytes:
    """The start of a PNG: signature and header chunk (all a size reader needs)."""
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + header + b"\0" * 4


class CaeFace(Object):
    def __init__(self, face, index):
        super().__init__(f"CAEFace[{index}]")
        self.face = face
        self.JournalIdentifier = f"CAEFace[{index}]"

    def GetUgfaces(self):
        return [self.face]


class Builder(NS):
    def Destroy(self):
        self.destroyed = True


def _fem(nx, part):
    part.created = None
    part.meshes = []
    part.cae_faces = []

    def options():
        made = NS(calls=[], Dispose=lambda: None)
        for name in ("SetCadData", "SetAutoGenIdeal", "SetGeometryOptions",
                     "SetSolverOptions", "SetDescription"):  # fmt: skip
            setattr(made, name, (lambda n: lambda *a: made.calls.append((n, a)))(name))
        return made

    def finalize(made):
        part.created = made
        _n, (_option, bodies, _sync) = next(c for c in made.calls if c[0] == "SetGeometryOptions")
        part.solid = bodies[0]
        part.cae_body = Object("CAEBody[1]")
        part.cae_faces = [CaeFace(f, i + 1) for i, f in enumerate(part.solid.GetFaces())]

    def mesh_builder(_null):
        table_values = {}
        builder = Builder(
            ElementType=NS(ElementTypeName=None),
            PropertyTable=NS(
                SetBaseScalarWithDataPropertyValue=lambda n, v, u: table_values.__setitem__(
                    n, (v, u)
                )
            ),
            SelectionList=NS(items=[]),
            values=table_values,
        )
        builder.SelectionList.Add = builder.SelectionList.items.append

        def commit():
            part.meshes.append(builder)
            return [Object("Mesh")]

        builder.CommitMesh = commit
        return builder

    def related(seeds, _visible):
        assert seeds == [part.cae_body]
        return NS(GetFaces=lambda: list(part.cae_faces), Dispose=lambda: None)

    part.NewFemCreationOptions = options
    part.NewFemSynchronizeOptions = lambda: NS(Dispose=lambda: None)
    part.FinalizeCreation = finalize
    part.PolygonGeometryMgr = NS(FindPolygonBodyFromSolidBody=lambda body: part.cae_body)
    part.Bodies = []
    part.SmartSelectionMgr = NS(CreateRelatedFaceMethod=related)
    part.BaseFEModel = NS(
        MeshManager=NS(GetAutoElementSize=lambda bodies: 4.0, CreateMesh3dTetBuilder=mesh_builder),
        FenodeLabelMap=NS(NumNodes=1234),
        FeelementLabelMap=NS(NumElements=567),
    )
    part.UnitCollection = NS(FindObject=lambda name: NS(Name=name))


def _listing(nx):
    """GetPropertyCount / GetPropertyNameByIndex when ``nx.listed`` names the properties."""
    if nx.listed is None:
        return {}
    return {"GetPropertyCount": lambda: len(nx.listed),
            "GetPropertyNameByIndex": lambda i: nx.listed[i]}  # fmt: skip


def _sim(nx, part):
    part.bcs = []
    part.solutions = []

    def finalize(fem, description):
        part.fem = fem

    class Occurrence(Object):
        def __init__(self):
            super().__init__("FEModelOccurrence[3]")
            self.JournalIdentifier = "FEModelOccurrence[3]"

        def GetComponent(self):  # NX 2512: FindOccurrence(cae_face) finds it
            if nx.find_needs_prefix:
                raise NXException(3520016, "No object found")
            return NS(FindOccurrence=lambda face: NS(occ=face))

        def Find(self, name):
            if nx.find_needs_prefix and not name.startswith("CAEFace FEModelOccurrence"):
                raise NXException(3520016, "No object found with this name")
            key = name.rsplit("|", 1)[-1]
            return next(NS(occ=f) for f in part.fem.cae_faces if f.JournalIdentifier == key)

    def bc_builder(role):
        def make(descriptor, label):
            if descriptor not in nx.descriptors:
                raise NXException(3500006, "Invalid descriptor name")
            values = {}

            def setter(name, value):
                if name not in nx.properties:
                    raise NXException(3500007, "Invalid property name")
                values[name] = value

            members = []
            builder = Builder(
                descriptor=descriptor, label=label, role=role, values=values, members=members,
                TargetSetManager=NS(SetTargetSetMembers=lambda i, f, objs: members.extend(objs)),
                PropertyTable=NS(SetScalarFieldWrapperPropertyValue=setter,
                                 SetVectorPropertyValue=setter, **_listing(nx)),
            )  # fmt: skip

            def commit():
                part.bcs.append(builder)
                made = Object(label)
                made.display = NS(updated=False, Scale=80, DisplayMode="expand")
                made.display.UpdateDisplay = lambda: setattr(made.display, "updated", True)
                made.GetDisplay = lambda: made.display
                builder.made = made
                return made

            builder.CommitAddBc = commit
            return builder

        return make

    def solution(solver, analysis, kind, name, _axisym):
        made = NS(solver=solver, analysis=analysis, kind=kind, Name=name, solved=False,
                  requests=None, part=part)  # fmt: skip
        made.options = {}
        made.SolverOptionsPropertyTable = NS(
            SetStringPropertyValue=lambda n, v: made.options.__setitem__(n, v)
        )
        made.PropertyTable = NS(
            SetNamedPropertyTablePropertyValue=lambda n, v: setattr(made, "requests", (n, v))
        )
        part.solutions.append(made)
        return made

    def request_table(kind, solver, language, name, label):
        values = {}
        table = NS(SetIntegerPropertyValue=lambda n, v: values.__setitem__(n, v))
        return NS(kind=kind, solver=solver, Name=name, values=values, PropertyTable=table)

    part.FinalizeCreation = finalize
    part.ModelingObjectPropertyTables = NS(CreateModelingObjectPropertyTable=request_table)
    part.view = NS(scale=2.0, origin=None, oriented=None, fitted=False)
    part.ModelingViews = NS(WorkView=NS(
        Orient=lambda *how: setattr(part.view, "oriented", how),
        Fit=lambda: setattr(part.view, "fitted", True),
        Scale=2.0,
        TriadVisibility=True,
        SetScale=lambda value: setattr(part.view, "scale", value),
        SetOrigin=lambda point: setattr(part.view, "origin", point),
    ))  # fmt: skip

    def image_builder():
        made = NS(FileFormats=NS(Png="png"), BackgroundOptions=NS(CustomColor="custom"),
                  background=None, Destroy=lambda: None, RegionMode=False,
                  DeviceWidth=nx.window[0], DeviceHeight=nx.window[1])  # fmt: skip
        made.SetCustomBackgroundColor = lambda rgb: setattr(made, "background", rgb)
        made.SetRegionTopLeftPoint = lambda corner: setattr(made, "corner", corner)

        def commit():
            if nx.picture_fails:
                raise NXException(3520099, "Image export failed")
            Path(made.FileName).write_bytes(png(*nx.png_size))
            nx.pictures.append(made)

        made.Commit = commit
        return made

    part.Views = NS(CreateImageExportBuilder=image_builder)
    part.Simulation = NS(
        CreateSolution=solution,
        Femodel=Occurrence(),
        CreateBcBuilderForConstraintDescriptor=bc_builder("constraint"),
        CreateBcBuilderForLoadDescriptor=bc_builder("load"),
    )
    part.Expressions = NS(
        CreateSystemExpressionWithUnits=lambda text, unit: NS(text=text, unit=unit)
    )
    part.FieldManager = NS(CreateScalarFieldWrapperWithExpression=lambda e: NS(expression=e))
    part.Directions = NS(CreateDirection=lambda o, v, u: NS(vector=v))
    part.UnitCollection = NS(FindObject=lambda name: NS(Name=name))


def _file_new(nx):
    class CaeFileNew(FileNew):
        def Commit(self):
            part = super().Commit()
            name = str(self.TemplateFileName)
            if name.endswith(".fem"):
                _fem(nx, part)
            elif name.endswith(".sim"):
                _sim(nx, part)
            part.application = getattr(self, "ApplicationName", None)
            part.cae = name.endswith((".fem", ".sim"))  # Parts.Display/Work refuse it, as NX
            return part

    return lambda: CaeFileNew(nx)


def _result_types(nx):
    """As NX 2512 after a CORNER request: stress at element centres listed first."""
    quantity = nx.nx.CAE.Result.Quantity
    where = nx.nx.CAE.Result.Location
    return [NS(Quantity=quantity.Stress, Location=where.Element, centre=True),
            NS(Quantity=quantity.Stress, Location=where.ElementNodal),
            NS(Quantity=quantity.Displacement, Location=where.Nodal)]  # fmt: skip


def fem_nx():
    nx = topo_nx()
    with_parts(nx, services(nx).root)
    nx.session.Parts.FileNew = _file_new(nx)
    nx.licenses.add("nx_masterfem")
    nx.descriptors = {"fixedConstraint", "fixedTranslationConstraint", "magnitudeDirectionForce",
                      "2DPressureLoad", "gravity"}  # fmt: skip
    nx.properties = {"TotalForce", "Local Axis"}  # magnitudeDirectionForce on NX 2512
    nx.find_needs_prefix = False
    nx.listed = None  # property names a BC table lists (None: it lists none)
    nx.solve_failed = False
    nx.solver_log = None  # what Nastran's .log says when it stops without results
    nx.cae_peaks = {"Stress": (123.0, 7), "Displacement": (0.25, 9)}  # (peak, node index)
    nx.peak_locations = {"Stress": "ElementNodal", "Displacement": "Nodal"}
    nx.solves = []
    nx.pictures = []
    nx.picture_fails = False
    nx.window = (4638, 1773)  # NX 2512's graphics window on the test PC, in pixels
    nx.png_size = (1324, 745)  # what a whole-window export writes
    nx.postviews = []
    nx.nx.View = NS(Canned=NS(Isometric="iso"), ScaleAdjustment=NS(Fit="fit"))
    nx.result_types = None

    def manager(session):
        nx.solve_session = session  # NX's own session object, never NXonaut's wrapper
        return NS(SolveChainOfSolutions=chain)

    def chain(solutions, *_options):
        nx.solves.append(solutions)
        if nx.solve_failed:
            return (0, 1, 0)
        sim = Path(solutions[0].part.FullPath)
        base = sim.with_name(sim.stem + "-solution_1")
        if nx.solver_log:  # Nastran stopped: NX still reports the solution as solved
            base.with_suffix(".log").write_text(nx.solver_log, encoding="utf-8")
        else:
            base.with_suffix(".op2").write_bytes(b"results")
        return (1, 0, 0)

    location = NS(Nodal=0, ElementNodal=1, Element=2)
    nx.nx.CAE = NS(
        FemCreationOptions=NS(UseBodiesOption=NS(SelectedBodies=0, VisibleBodies=1)),
        BaseFemPart=NS(AxisymAbstractionType=NS(NotSet=0)),
        SimSimulation=NS(AxisymAbstractionType=NS(NotSet=0)),
        Mesh3d=NS(Null=None),
        SetObject=lambda: NS(Obj=None, SubType=None, SubId=None),
        CaeSetObjectSubType=NS(NotSet=0),
        CaeSetGroupFilterType=NS(GeomFace=2),
        SimSolution=NS(
            SolveOption=NS(Solve=0),
            SetupCheckOption=NS(CompleteCheckAndOutputErrors=2),
            SolveMode=NS(Foreground=1),
        ),
        SimSolveManager=NS(GetSimSolveManager=manager),
        Result=NS(
            Quantity=NS(Stress="Stress", Displacement="Displacement"),
            Component=NS(VonMises="VonMises", Magnitude="Magnitude"),
            Location=location,
            DeformationScale=NS(Model=0, Absolute=1),
        ),
        PostLegend=NS(Detailed="detailed"),
        Post=NS(Marker=NS(MaximumOnly="max")),
        SimBCDisplay=NS(Mode=NS(Collapse="collapse", Expand="expand")),
    )
    nx.nx.SmartObject.UpdateOption.AfterModeling = 2

    def access(result, parameters):
        quantity = parameters.type.Quantity
        peak, node = nx.cae_peaks[quantity]
        if getattr(parameters.type, "centre", False):
            peak = peak / 2  # what a coarse mesh reads at the element centres
        where = nx.peak_locations[quantity]
        if where == "Nodal":  # (location, min, max, min id, max id, min sub id, max sub id)
            found = (location.Nodal, 0.0, peak, 1, node, -1, -1)
        elif where == "ElementNodal":
            found = (location.ElementNodal, 0.0, peak, 1, 40, 2, node)
        else:  # an element: its nodes' centre
            found = (location.Element, 0.0, peak, 1, node, -1, -1)
        return NS(AskMinMaxLocation=lambda: found)

    def solution_result(solution):
        types = nx.result_types if nx.result_types is not None else _result_types(nx)
        iteration = NS(GetResultTypes=lambda: types)
        return NS(
            solution=solution,
            GetLoadcases=lambda: [NS(GetIterations=lambda: [iteration])],
            AskNodeCoordinates=lambda nodes: [NS(X=float(n), Y=1.0, Z=2.0) for n in nodes],
            AskElementNodes=lambda element: [element, element + 2],
        )

    def parameters():
        made = NS(type=None, component=None, unit=None)
        made.SetGenericResultType = lambda t: setattr(made, "type", t)
        made.SetResultComponent = lambda c: setattr(made, "component", c)
        made.SetUnit = lambda u: setattr(made, "unit", u)
        return made

    nx.session.ResultManager = NS(
        CreateSolutionResult=solution_result,
        CreateResultParameters=parameters,
        CreateResultAccess=access,
        CreateDeformationParameters=lambda: NS(),
    )

    def postview(index, result, overlay, params):
        made = NS(params=params, deformation=None, deformed=False, legend=None, deleted=False)
        nx.postviews.append(made)
        return len(nx.postviews)

    def view_of(i):
        return nx.postviews[i - 1]

    nx.session.Post = NS(
        CreatePostviewForResult=postview,
        PostviewSetDeformation=lambda i, d: setattr(view_of(i), "deformation", d),
        PostviewSetDeformed=lambda i, on: setattr(view_of(i), "deformed", on),
        PostviewSetLegend=lambda i, show, kind: setattr(view_of(i), "legend", kind),
        PostviewSetMarker=lambda i, show, kind: setattr(view_of(i), "marker", kind),
        PostviewUpdate=lambda i: None,
        PostviewDelete=lambda i: setattr(view_of(i), "deleted", True),
    )
    return nx


def cae_parts(nx):
    """(fem, sim) parts the call made, by suffix."""
    loaded = list(nx.session.Parts)
    fem = next(p for p in loaded if str(p.FullPath).endswith(".fem"))
    sim = next(p for p in loaded if str(p.FullPath).endswith(".sim"))
    return fem, sim
