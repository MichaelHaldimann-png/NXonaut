"""nx_import_freecad: the plan's steps as child calls, and the way back when NX refuses.

The child tools are a stand-in that checks every call against the real tool's schema and
returns rows like the real one; the kit tests hold the plans themselves."""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from nx_mcp.core import catalogue, kernel
from nx_mcp.core.errors import NXError
from nx_mcp.core.tx import Tx
from nx_mcp.domains.parts_files import freecad
from tests.kit.kernel import KitServices
from tests.kit.objects import Body, Edge, Feature, Object
from tests.unit.parts_files.support import call

FIXTURES = Path(__file__).parents[3] / "acceptance" / "fixtures"


MAKERS = ("nx_create_extrude", "nx_create_revolve", "nx_create_loft",
          "nx_create_sweep_along_guide")  # fmt: skip


class Tools:
    """Stands in for ``Tx.run``."""

    def __init__(self, nx):
        self.nx, self.calls, self.refuse = nx, [], lambda tool, args: False
        self.wrong_volume = False
        self.imports = []

    def run(self, tx, tool, args, *, prior=None, mode=None):
        assert mode == "script"
        spec = catalogue.get(tool)
        assert spec.batchable
        kernel._gate_schema(spec, args, services=tx.services)
        self.calls.append((tool, args))
        if self.refuse(tool, args):
            raise NXError("NX_BUILD_FAILED", "NX said no")
        part = tx.part
        if tool == "nx_create_datum_plane":
            return {"data": {"datum_plane": tx.ref(Object("DATUM"), "datum_plane")}}
        if tool == "nx_create_sketch":
            sketch = Object(args.get("name"))
            sketch.OwningPart = part
            part.Sketches.append(sketch)
            at = args["placement"]
            frame = {"origin": [0, 0, 0], "x_axis": [1, 0, 0], "normal": [0, 0, 1]}
            if "on" in at:
                n = self.args_of("nx_create_datum_plane")[-1]
                k = sum(a * b for a, b in zip(n["origin"], n["normal"], strict=True))
                frame = {"origin": [k * v for v in n["normal"]], "normal": n["normal"],
                         "x_axis": at["x_direction"]}  # fmt: skip
            return {"data": {"sketch": tx.ref(sketch, "sketch"), "frame": frame}}
        if tool == "nx_create_sketch_curves":
            rows = [{"curve": tx.ref(Object("curve"), "curve")} for _ in args["curves"]]
            return {"data": {"curves": rows}}
        if "sketch" in tool:
            return {"data": {}}
        bodies = [b for b in part.Bodies if getattr(b, "mine", False)]
        if tool in MAKERS and "combine" not in args:
            body = Body("NEW")
            body.mine, body.edges = True, [Edge("edge")]
            part.Bodies.append(body)
            bodies = [body]
        feature = Feature(tool, bodies[-1:])
        part.Features.append(feature)
        return {"data": {"feature": tx.ref(feature, "feature"),
                         "bodies": [tx.ref(b, "body") for b in bodies[-1:]]}}  # fmt: skip

    def args_of(self, tool):
        return [a for t, a in self.calls if t == tool]

    def geometry(self, tx, models):
        self.imports.append([name for name, _ in models])
        made = []
        for name, _ in models:
            body = Body(name)
            body.mine = True
            tx.part.Bodies.append(body)
            made.append(body)
        return made


@pytest.fixture
def tools(nx, monkeypatch):
    fake = Tools(nx)
    monkeypatch.setattr(Tx, "run", lambda tx, tool, args, **k: fake.run(tx, tool, args, **k))
    monkeypatch.setattr(freecad, "_geometry", fake.geometry)
    monkeypatch.setattr(freecad.curve, "point_distance", lambda tx, obj, p: (0.0, p))
    expected = {}

    def go(run):
        expected["v"] = sum(m.volume() for _, m in run.item.models)
        original_go(run)

    original_go = freecad._Run.go
    monkeypatch.setattr(freecad._Run, "go", go)
    monkeypatch.setattr(freecad, "measure", NS(
        volume=lambda tx, bodies: expected["v"] * (1.01 if fake.wrong_volume else 1)))  # fmt: skip
    return fake


def put(root, name):
    shutil.copyfile(FIXTURES / f"freecad_{name}.FCStd", root / f"{name}.FCStd")
    return f"{name}.FCStd"


def test_a_body_becomes_sketches_and_features(nx, root, tools):
    data = call(nx, freecad.nx_import_freecad, path=put(root, "bracket")).data
    (row,) = data["objects"]
    assert (row["result"], row["sketches"]) == ("features", "constrained")
    assert row["volume"] == pytest.approx(row["volume_freecad"])
    assert (data["features"], data["sketches"]) == (5, 2)
    assert not data["not_rebuilt"] and not tools.imports
    pad, pocket = tools.args_of("nx_create_extrude")
    assert pad["end"] == 10.0 and "combine" not in pad
    assert pocket["end"] == {"type": "through_all"}
    assert pocket["combine"]["operation"] == "subtract"
    dims = [d for a in tools.args_of("nx_create_sketch_dimensions") for d in a["dimensions"]]
    names = [d["name"].casefold() for d in dims if "name" in d]
    assert len(names) == len(set(names))
    assert [a["name"] for a in tools.args_of("nx_create_sketch")] == ["Base", "HoleSk"]


def test_one_feature_as_a_tool_body_the_rest_native(nx, root, tools):
    data = call(nx, freecad.nx_import_freecad, path=put(root, "mixed")).data
    assert data["objects"][0]["result"] == "mixed"
    assert tools.imports == [["Loft"]]
    (note,) = data["not_rebuilt"]
    assert (note["object"], note["came_as"]) == ("Loft", "tool_body")
    assert len(tools.args_of("nx_create_datum_plane")) == 1


@pytest.fixture
def flat_faces(monkeypatch):
    """Every body has one flat face per direction the plans ask for."""
    directions = {}

    def faces(body):
        plan = freecad.freecad_plan.make(freecad.fcstd.read(FIXTURES / "freecad_shapes.FCStd"))
        wanted = [f["normal"] for i in plan.items for op in i.ops if op["op"] in ("shell", "draft")
                  for f in [*op["faces"], *([op["neutral"]] if "neutral" in op else [])]]  # fmt: skip
        made = [Object(f"face{n}") for n in range(len(wanted))]
        directions.update({int(f.Tag): d for f, d in zip(made, wanted, strict=True)})
        for f in made:
            f.GetBody = lambda: body
        return made

    monkeypatch.setattr(Body, "GetFaces", faces)
    monkeypatch.setattr(freecad.readback, "face_frame", lambda tx, f: {
        "type": freecad.readback.PLANE, "dir": directions[int(f.Tag)]})  # fmt: skip


def test_shell_draft_loft_pipe_and_taper_are_nx_features(nx, root, tools, flat_faces):
    data = call(nx, freecad.nx_import_freecad, path=put(root, "shapes")).data
    assert [o["result"] for o in data["objects"]] == ["features"] * 4
    assert not data["not_rebuilt"] and not tools.imports
    (shell,), (draft,) = tools.args_of("nx_create_shell"), tools.args_of("nx_create_draft")
    assert (shell["thickness"], shell["outward"], len(shell["remove_faces"])) == (2.0, False, 1)
    assert draft["angle"] == 5.0 and len(draft["faces"]) == 2
    assert draft["stationary_face"] not in draft["faces"]
    loft, bore = tools.args_of("nx_create_loft")
    assert len(loft["sections"]) == 2 and bore["combine"]["operation"] == "subtract"
    (pipe,) = tools.args_of("nx_create_sweep_along_guide")
    assert pipe["section"] != pipe["guide"]
    assert 4.0 in [round(a.get("draft", 0), 6) for a in tools.args_of("nx_create_extrude")]


def test_a_refused_loft_comes_as_exact_solids_and_says_so(nx, root, tools, flat_faces):
    tools.refuse = lambda tool, args: tool == "nx_create_loft"
    done = call(nx, freecad.nx_import_freecad, path=put(root, "shapes"), objects=["Funnel"])
    (row,) = done.data["objects"]
    assert row["result"] == "mixed" and row["sketches"] == "constrained"
    assert {n["object"] for n in done.data["not_rebuilt"]} == {"Loft", "Bore"}
    assert not done.data["dropped_constraints"]


def test_refused_sketch_rules_give_features_on_plain_sketches(nx, root, tools):
    tools.refuse = lambda tool, args: tool == "nx_create_sketch_constraints"
    data = call(nx, freecad.nx_import_freecad, path=put(root, "bracket")).data
    assert data["objects"][0]["result"] == "features"
    assert data["objects"][0]["sketches"] == "curves_only"
    assert "NX said no" in data["dropped_constraints"][0]


@pytest.mark.parametrize("how", ["refused", "wrong_volume"])
def test_a_failed_object_comes_in_as_its_exact_geometry(nx, root, tools, how):
    if how == "refused":
        tools.refuse = lambda tool, args: tool == "nx_create_blend"
    else:
        tools.wrong_volume = True
    before = len(nx.session.Parts.Work.Features)
    data = call(nx, freecad.nx_import_freecad, path=put(root, "bracket")).data
    assert data["objects"][0]["result"] == "geometry"
    assert tools.imports == [["Body"]] and len(data["geometry_bodies"]) == 1
    (note,) = data["not_rebuilt"]
    assert note["came_as"] == "geometry"
    assert ("NX said no" if how == "refused" else "FreeCAD's") in note["reason"]
    assert data["features"] == 0
    if hasattr(nx.session, "undone"):
        assert len(nx.session.Parts.Work.Features) == before


def test_plain_shapes_share_one_file_and_hidden_ones_stay_out(nx, root, tools):
    data = call(nx, freecad.nx_import_freecad, path=put(root, "parts"), mode="geometry").data
    assert len(tools.imports) == 1 and len(tools.imports[0]) == len(data["objects"])
    assert [r["object"] for r in data["left_out"]] == ["Hid"]
    assert not tools.calls


def test_the_plan_alone_changes_nothing(nx, root, tools):
    data = call(nx, freecad.nx_import_freecad, path=put(root, "bracket"), build=False).data
    assert data["objects"][0]["steps"][:2] == ["sketch Base", "extrude Pad"]
    assert not tools.calls and not tools.imports


def test_refusals_before_nx(nx, root, tools):
    (root / "bad.FCStd").write_bytes(b"PK not a zip")
    result = call(nx, freecad.nx_import_freecad, path="bad.FCStd")
    assert result.error["code"] == "NX_INVALID_ARGUMENT"
    result = call(nx, freecad.nx_import_freecad, path=put(root, "bracket"), objects=["Nope"])
    assert result.error["code"] == "NX_NOT_FOUND" and "Body" in result.error["message"]
    assert not tools.calls


@pytest.fixture
def arithmetic(nx, tools, monkeypatch):
    """NX's evaluation of a formula: from the expressions and the named dimensions made."""

    def value(text):
        named = {e.Name: e.RightHandSide for e in nx.session.Parts.Work.Expressions}
        for args in tools.args_of("nx_create_sketch_dimensions"):
            named.update({d["name"]: str(d["value"]) for d in args["dimensions"] if "name" in d})
        words = {w: value(named[w]) for w in re.findall(r"[A-Za-z_]\w*", text) if w in named}
        return float(eval(text, {"__builtins__": {}}, words))  # noqa: S307 - the test's own text

    monkeypatch.setattr(KitServices, "evaluate_formula",
                        lambda self, formula, dim, unit, **k: value(formula))  # fmt: skip


def formulas(nx, root, **options):
    return call(nx, freecad.nx_import_freecad, path=put(root, "formulas"), **options)


def test_formulas_and_spreadsheet_values_stay_nx_expressions(nx, root, tools, arithmetic):
    done = formulas(nx, root)
    made = {e.Name: e.RightHandSide for e in nx.session.Parts.Work.Expressions}
    assert (made["breite"], made["hoehe"], made["anzahl"]) == ("60", "20", "3")
    assert made["tiefe"] == "breite*2/3"
    first, second = tools.args_of("nx_create_sketch_dimensions")
    assert [d["value"] for d in first["dimensions"]] == ["breite", "tiefe"]
    # the second sketch's hole follows the first sketch's own dimension
    assert first["dimensions"][0]["name"] == "Breite_2"
    assert [d["value"] for d in second["dimensions"]] == [10.0, 10.0, "Breite_2/10"]
    pad, pocket = tools.args_of("nx_create_extrude")
    assert pad["end"] == "hoehe" and not isinstance(pocket["end"], str)
    (pattern,) = tools.args_of("nx_create_pattern")
    assert pattern["parameters"]["count"] == "anzahl"
    assert pattern["parameters"]["spacing"] == "(Breite_2/2)/((anzahl)-1+0.0)"
    assert tools.args_of("nx_create_blend")[0]["radius"] == "breite/12"
    assert done.data["formulas"] == 7
    assert any("1 FreeCAD formulas" in w["message"] for w in done.warnings)


def test_features_nx_refuses_with_formulas_are_built_with_numbers(nx, root, tools, arithmetic):
    tools.refuse = lambda tool, args: tool == "nx_create_blend" and args["radius"] != 5.0
    (row,) = (data := formulas(nx, root).data)["objects"]
    assert (row["result"], row["sketches"]) == ("features", "constrained")
    assert data["formulas"] == 0


@pytest.mark.parametrize("nx_says", ["another_value", "no"])
def test_a_formula_nx_works_out_differently_stays_a_number(nx, root, tools, monkeypatch, nx_says):
    def evaluate(*args, **options):
        if nx_says == "no":
            raise NXError("NX_INVALID_FORMULA", "not a formula")
        return 1.0

    monkeypatch.setattr(KitServices, "evaluate_formula", evaluate)
    assert formulas(nx, root).data["formulas"] == 0
    assert tools.args_of("nx_create_extrude")[0]["end"] == 20.0
