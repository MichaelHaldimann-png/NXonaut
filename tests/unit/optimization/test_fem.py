"""nx_run_fem_analysis on the CAE fake: files, mesh, conditions, solve, results, refusals."""

from pathlib import Path

import pytest

from nx_mcp.domains.optimization import fem as fem_module
from tests.kit import run
from tests.unit.optimization.fakes import bracket
from tests.unit.optimization.support import cae_parts, fem_nx


def _call(nx, **extra):
    plate, holes, end = bracket(nx)
    args = {
        "supports": [{"kind": "fixed", "faces": [h.ref for h in holes]}],
        "loads": [{"kind": "force", "faces": [end.ref], "magnitude": 500, "direction": "-z"}],
        **extra,
    }
    return plate, holes, end, run(nx, "nx_run_fem_analysis", **args)


def test_fem_makes_files_meshes_solves_and_reports_peaks():
    nx = fem_nx()
    master = nx.part
    _plate, holes, end, ok = _call(nx)
    assert ok.ok, ok
    data = ok.data
    assert data["fem"].endswith("_fem1.fem") and data["sim"].endswith("_sim1.sim")
    assert data["fem"].startswith("fem/")
    assert data["max_stress"] == 123.0 and data["max_displacement"] == 0.25
    assert data["stress_at"] == [7.0, 1.0, 2.0] and data["displacement_at"] == [9.0, 1.0, 2.0]
    assert data["material"] == "Steel" and data["yield_strength"] == 250.0
    assert data["safety_factor"] == pytest.approx(250.0 / 123.0)
    assert data["element"] == "tet10" and data["element_size"] == 4.0  # NX's auto size
    assert (data["nodes"], data["elements"]) == (1234, 567)
    assert [c["descriptor"] for c in data["conditions"]] == [
        "fixedConstraint",
        "magnitudeDirectionForce",
    ]
    fem, sim = cae_parts(nx)
    assert fem.template == "FemNxNastranMetric.fem" and fem.application == "CaeFemTemplate"
    assert sim.template == "SimNxNastranMetric.sim" and sim.application == "CaeSimTemplate"
    solution = sim.solutions[0]
    assert solution.requests[0] == "Output Requests"  # else Nastran writes no results
    assert solution.requests[1].kind == "Structural Output Requests"
    assert solution.requests[1].values == {"Stress - Location": 1}  # CORNER
    assert nx.solve_session is nx.session  # NX's own session, not the wrapper
    calls = dict(fem.created.calls)
    assert calls["SetCadData"] == (master, "") and calls["SetAutoGenIdeal"] == (False,)
    assert calls["SetSolverOptions"][:2] == ("NX NASTRAN", "Structural")
    (mesh,) = fem.meshes
    assert mesh.ElementType.ElementTypeName == "CTETRA(10)"
    assert mesh.values["quad mesh overall edge size"][0] == "4.0"
    assert sim.fem is fem and sim.solutions[0].kind == "SESTATIC 101 - Single Constraint"
    fixed, force = sim.bcs
    assert [m.Obj.occ.face for m in fixed.members] == holes
    assert [m.Obj.occ.face for m in force.members] == [end]
    assert force.values["TotalForce"].expression.text == "500.0"
    assert force.values["TotalForce"].expression.unit.Name == "Newton"
    v = force.values["Local Axis"].vector
    assert (v.X, v.Y, v.Z) == (0.0, 0.0, -1.0)
    assert nx.solves == [[sim.solutions[0]]]
    assert sim.solutions[0].options == {"memory": "2gb"}  # not Nastran's 14 GB default
    assert Path(fem.FullPath).is_file() and Path(sim.FullPath).is_file()  # both saved
    assert nx.session.Parts.Display is not sim  # the tab active before is back
    assert data["picture"] == data["sim"].replace(".sim", "_stress.png")
    assert data["setup_picture"] == data["sim"].replace(".sim", "_setup.png")
    setup, shot = nx.pictures  # the loads before the solve, the stresses after it
    assert setup.FileName.endswith("_setup.png") and shot.FileName.endswith("_stress.png")
    assert shot.background == [1.0] * 3
    for picture in (setup, shot):  # 16:9 from the window's left edge, where the legend is
        assert picture.RegionMode and picture.corner == [0, 0]
        assert (picture.RegionWidth, picture.RegionHeight) == (3152, 1773)
    assert [bc.label for bc in sim.bcs] == ["Fixed 1", "F1 500 N"]  # names NX shows
    for bc in sim.bcs:
        shown = bc.made.display
        assert shown.updated and shown.NameDisplayFlag and shown.GraphicSymbolDisplayFlag
    shown = [(bc.made.display.DisplayMode, bc.made.display.Scale) for bc in sim.bcs]
    assert shown == [("collapse", 100), ("expand", 80)]  # a support's few single symbols
    (view,) = nx.postviews
    assert view.marker == "max"
    assert not getattr(view.params.type, "centre", False) and view.params.component == "VonMises"
    assert view.deformed and view.deformation.Scale == 10.0 and view.legend == "detailed"
    assert view.deleted and sim.view.fitted and len(sim.view.oriented) == 1  # a matrix
    assert sim.ModelingViews.WorkView.TriadVisibility  # shown again after the export


def test_fem_size_pinned_element_peak_and_find_fallback():
    nx = fem_nx()
    nx.find_needs_prefix = True  # FindOccurrence fails: the journal's full name finds faces
    nx.peak_locations["Stress"] = "Element"
    plate, holes, end = bracket(nx)
    ok = run(
        nx,
        "nx_run_fem_analysis",
        supports=[{"kind": "pinned", "faces": [holes[0].ref]}],
        loads=[{"kind": "force", "faces": [end.ref], "magnitude": 2, "direction": [0, -1, 0]}],
        element_size=2.5,
    )
    assert ok.ok, ok
    assert [c["descriptor"] for c in ok.data["conditions"]] == [
        "fixedTranslationConstraint",
        "magnitudeDirectionForce",
    ]
    assert ok.data["element_size"] == 2.5
    assert ok.data["stress_at"] == [8.0, 1.0, 2.0]  # the centre of element 7's nodes 7 and 9
    _fem, sim = cae_parts(nx)
    pinned, force = sim.bcs
    assert [m.Obj.occ.face for m in pinned.members] == [holes[0]]


@pytest.mark.parametrize("load", [
    {"kind": "pressure", "magnitude": 2},
    {"kind": "gravity", "magnitude": 1},
])  # fmt: skip
def test_fem_pressure_and_gravity_wait_for_their_nx_names(load):
    nx = fem_nx()
    plate, holes, end = bracket(nx)
    if load["kind"] == "pressure":
        load = {**load, "faces": [end.ref]}
    bad = run(nx, "nx_run_fem_analysis",
              supports=[{"kind": "fixed", "faces": [holes[0].ref]}], loads=[load])  # fmt: skip
    assert bad.error["code"] == "NX_UNSUPPORTED_OPTION" and bad.error["field"] == "/loads/0/kind"
    assert bad.mutation_outcome == "not_started" and not nx.file_news


def test_fem_refusals_before_nx():
    nx = fem_nx()
    plate, holes, end = bracket(nx)
    no_faces = run(nx, "nx_run_fem_analysis",
                   supports=[{"kind": "fixed", "faces": [holes[0].ref]}],
                   loads=[{"kind": "force", "magnitude": 5}])  # fmt: skip
    assert no_faces.error["field"] == "/loads/0/faces"
    nx.body_material = None
    bare = run(nx, "nx_run_fem_analysis",
               supports=[{"kind": "fixed", "faces": [holes[0].ref]}],
               loads=[{"kind": "force", "faces": [end.ref], "magnitude": 5}])  # fmt: skip
    assert bare.error["code"] == "NX_INVALID_ARGUMENT" and "nx_set_material" in bare.error["hint"]
    assert bare.mutation_outcome == "not_started"
    assert not nx.file_news


def test_fem_solve_failure_closes_the_new_files():
    nx = fem_nx()
    nx.solve_failed = True
    *_rest, bad = _call(nx)
    assert bad.error["code"] == "NX_BUILD_FAILED" and ".f06" in bad.error["hint"]
    assert not [p for p in nx.session.Parts if str(p.FullPath).endswith((".fem", ".sim"))]


def test_fem_unknown_descriptor_is_reported():
    nx = fem_nx()
    nx.descriptors.discard("magnitudeDirectionForce")
    *_rest, bad = _call(nx)
    assert bad.error["code"] == "NX_UNSUPPORTED_OPTION"
    assert len(bad.error["details"]["tried"]) == len(fem_module.DESCRIPTORS["force"])


def test_fem_name_beside_a_given_sim():
    assert fem_module._fem_name(Path("a/b/x_sim2.sim")) == Path("a/b/x_fem2.fem")
    assert fem_module._fem_name(Path("a/plate.sim")) == Path("a/plate_fem.fem")


def test_fem_takes_listed_property_names_with_a_key_word():
    nx = fem_nx()
    nx.properties = {"Force Magnitude", "Load Direction"}
    nx.listed = ["Coordinate System", "Force Magnitude", "Load Direction"]
    *_rest, ok = _call(nx)
    assert ok.ok, ok
    _fem, sim = cae_parts(nx)
    force = sim.bcs[1]
    assert set(force.values) == {"Force Magnitude", "Load Direction"}


def test_fem_names_the_listed_properties_when_none_fits():
    nx = fem_nx()
    nx.properties = {"Something"}
    nx.listed = ["Something"]
    *_rest, bad = _call(nx)
    assert bad.error["code"] == "NX_UNSUPPORTED_OPTION"
    assert bad.error["details"]["listed"] == ["Something"]


def test_fem_auto_size_gives_two_elements_through_the_thickness(monkeypatch):
    nx = fem_nx()
    monkeypatch.setattr(fem_module.measure, "bounds", lambda tx, body: ([0, 0, 0], [100, 20, 6]))
    *_rest, ok = _call(nx)
    assert ok.ok, ok
    assert ok.data["element_size"] == 3.0  # NX's 4.0, capped at half of 6 mm


def test_fem_without_a_picture_still_reports_the_numbers():
    nx = fem_nx()
    nx.picture_fails = True
    *_rest, ok = _call(nx)
    assert ok.ok, ok
    assert ok.data["picture"] is None and ok.data["setup_picture"] is None
    assert ok.data["max_stress"] == 123.0
    assert any("picture" in w["message"] for w in ok.warnings), ok.warnings


def test_without_the_window_size_a_first_export_measures_it():
    nx = fem_nx()
    nx.window = (0, 0)  # NX 2512 with a SIM in front: the builder reads 0 x 0
    nx.png_size = (2000, 745)
    *_rest, ok = _call(nx)
    assert ok.ok, ok
    first, setup, again, shot = nx.pictures  # each picture: a whole-window export, then 16:9
    assert not first.RegionMode and not again.RegionMode
    assert (setup.RegionWidth, setup.RegionHeight) == (1324, 745) and shot.RegionMode
    sim = next(p for p in cae_parts(nx) if str(p.FullPath).endswith(".sim"))
    assert sim.view.fitted and len(sim.view.oriented) == 1  # turned by a matrix all the same


MEMORY_LOG = """Simcenter Nastran started  Fri Dec 25 15:33:48 WEST 2026
--------------------------------------------------
Unable to allocate requested memory.
Requested size = 14 Gbytes.
Operating system error code = 12.
--------------------------------------------------
OPEN CORE Allocation Failed
Simcenter Nastran finished Fri Dec 25 15:33:48 WEST 2026
"""


def test_a_solve_nastran_stopped_says_why():
    nx = fem_nx()
    nx.solver_log = MEMORY_LOG
    *_rest, failed = _call(nx)
    assert not failed.ok and failed.error["code"] == "NX_BUILD_FAILED"
    message = failed.error["message"]
    assert "Requested size = 14 Gbytes" in message and "OPEN CORE" in message
    assert "free memory" in failed.error["hint"]


def test_nastran_memory_grows_with_the_mesh():
    assert fem_module.solver_memory(11_678) == "2gb"
    assert fem_module.solver_memory(500_000) == "4gb"
    assert fem_module.solver_memory(3_000_000) == "8gb"
    assert fem_module.solver_memory(None) == "4gb"  # no count from NX: the middle size
