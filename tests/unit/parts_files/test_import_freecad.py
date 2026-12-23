"""nx_import_freecad: the plan's steps as child calls, and the way back when NX refuses.

The child tools are a stand-in that checks every call against the real tool's schema and
returns rows like the real one; the kit tests hold the plans themselves."""

from __future__ import annotations

import shutil
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from nx_mcp.core import catalogue, kernel
from nx_mcp.core.errors import NXError
from nx_mcp.core.tx import Tx
from nx_mcp.domains.parts_files import freecad
from tests.kit.objects import Body, Edge, Feature, Object
from tests.unit.parts_files.support import call

FIXTURES = Path(__file__).parents[3] / "acceptance" / "fixtures"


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
        if tool in ("nx_create_extrude", "nx_create_revolve") and "combine" not in args:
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
