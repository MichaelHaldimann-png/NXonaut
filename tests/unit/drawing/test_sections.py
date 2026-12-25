"""Keyways found on the model and the section views the drawing makes of them."""

from types import SimpleNamespace as NS

import pytest

from nx_mcp.domains.drawing import sections
from tests.kit import run
from tests.unit.drawing.fakes import arc_edge, drawing_nx, install_eval, line_edge
from tests.unit.drawing.test_part_drawing import Tools
from tests.unit.drawing.test_view_plan import plan_nx


def shaft_with_keyway(nx, *, width=8.0, floor_z=11.0, ends=True, off=0.0):
    """A shaft d 30 along x with a keyway from x 42 to 62, open to +z."""
    half = width / 2
    floor, shaft = nx.face(kind="plane"), nx.face(kind="cylinder")
    walls = [nx.face(kind="plane"), nx.face(kind="plane")]
    low = [line_edge(nx, (42, off + s * half, floor_z), (62, off + s * half, floor_z))
           for s in (1, -1)]  # fmt: skip
    high = [line_edge(nx, (42, off + s * half, 14.4), (62, off + s * half, 14.4)) for s in (1, -1)]
    rounds = [arc_edge(nx, (x, off, floor_z), half, full=False) for x in (42, 62)]
    end = nx.face(kind="cylinder")
    for wall, a, b in zip(walls, low, high, strict=True):
        a.GetFaces = lambda wall=wall: [floor, wall]
        b.GetFaces = lambda wall=wall: [wall, shaft]
        wall.GetEdges = lambda a=a, b=b: [a, b]
    for e in rounds:
        e.GetFaces = lambda: [floor, end]
    edges = [*low, *(rounds if ends else [])]
    floor.GetEdges = lambda: edges
    shaft.GetEdges = lambda: high
    install_eval(nx, [*low, *high, *rounds])
    data = {
        int(floor.Tag): (22, [50, 0, floor_z], [0, 0, 1], 0.0, 1),
        int(shaft.Tag): (16, [0, 0, 0], [1, 0, 0], 15.0, 1),
        int(end.Tag): (16, [42, 0, 0], [0, 0, 1], half, -1),
        **{int(w.Tag): (22, [50, off, 12], [0, 1, 0], 0.0, 1) for w in walls},
    }

    def ask(tag):
        kind, point, way, radius, sense = data[int(tag)]
        return kind, point, way, [0] * 6, radius, 0.0, sense

    nx.uf.Modeling.AskFaceData = ask
    body = NS(Tag=77, IsSolidBody=True, GetFaces=lambda: [floor, shaft, *walls, end])
    nx.part.Bodies = [body]
    return low, NS(uf=nx.uf, nx=nx.nx, part=nx.part, checkpoint=lambda: None,
                   ref=lambda o, kind: {"id": o.ref})  # fmt: skip


def test_a_keyway_is_read_with_its_sizes_and_where_to_cut_it():
    low, tx = shaft_with_keyway(drawing_nx())
    (row,) = sections.keyways(tx)
    assert (row["width"], row["depth"], row["diameter"], row["count"]) == (8.0, 4.0, 30.0, 1)
    assert row["edges"] == [e.ref for e in low] and row["opens"] == [0, 0, 1]
    assert row["center"] == [42, 0, 11] and row["toward"] == [-1, 0, 0]  # out of the keyway


def test_square_ends_give_no_cut_and_a_pocket_off_the_axis_is_no_keyway():
    _, tx = shaft_with_keyway(drawing_nx(), ends=False)
    (row,) = sections.keyways(tx)
    assert "center" not in row and sections.cut_of(row, [("v:1", "front")]) is None
    _, tx = shaft_with_keyway(drawing_nx(), off=3.0)
    assert sections.keyways(tx) == []


KEYWAY = {"kind": "keyway", "width": 8.0, "depth": 4.0, "diameter": 30.0, "axis": [1, 0, 0],
          "opens": [0, 0, 1], "edges": ["e:71", "e:72"], "count": 1,
          "center": [42, 0, 11], "toward": [-1, 0, 0]}  # fmt: skip


def test_the_section_looks_along_the_shaft_in_the_view_that_shows_it():
    assert sections.cut_of(KEYWAY, [("v:1", "right"), ("v:2", "front")]) == ("v:2", [-1, 0])
    upright = {**KEYWAY, "toward": [0, 0, 1]}
    assert sections.cut_of(upright, [("v:2", "front")]) == ("v:2", [0, 1])
    aslant = {**KEYWAY, "toward": [0.6, 0, 0.8]}
    assert sections.cut_of(aslant, [("v:2", "front")]) is None


def test_the_width_stands_outside_the_shaft_where_the_keyway_opens():
    assert sections.width_place(KEYWAY, "right", [100, 100], 1.0) == ("horizontal", [100, 126])
    side = {**KEYWAY, "opens": [0, -1, 0]}
    assert sections.width_place(side, "right", [100, 100], 2.0) == ("vertical", [59, 100])
    assert sections.width_place({**KEYWAY, "opens": [0, 0.6, 0.8]}, "right", [0, 0], 1) is None


def test_the_plan_names_the_keyways():
    nx = plan_nx()
    nx.block(80, 50, 20)
    assert run(nx, "nx_get_drawing_plan").data["sections"] == []


class Cutting(Tools):
    """The scripted drawing of a shaft with one keyway."""

    keyways = (KEYWAY,)

    def nx_get_drawing_plan(self, args):
        return {"sections": list(self.keyways)}

    def nx_create_drawing_view(self, args):
        if args["type"] != "section":
            return super().nx_create_drawing_view(args)
        made = super().nx_create_drawing_view({**args, "orientation": "right"})
        return {**made, "orientation": "right"}

    def nx_create_drawing_dimension(self, args):
        if args["first"] != "e:71":
            return super().nx_create_drawing_dimension(args)
        self.dims += 1
        return {"dimension": {"id": f"dm:{self.dims}", "value": 8.0}}


def test_the_drawing_cuts_the_keyway_and_sets_the_fit_of_its_width(monkeypatch):
    tools = Cutting(monkeypatch)
    ok = run(drawing_nx(), "nx_create_part_drawing", tolerances=[{"length": 8, "fit": "P9"}])
    assert ok.ok, ok
    (cut,) = [a for a in tools.made("nx_create_drawing_view") if a["type"] == "section"]
    assert cut["parent"] == "v:1" and cut["center"] == [42, 0, 11]
    assert cut["arrow_direction"] == [-1, 0]
    (width,) = [a for a in tools.made("nx_create_drawing_dimension") if a["first"] == "e:71"]
    assert width["orientation"] == "horizontal" and width["second"] == "e:72"
    assert any(d.get("tolerance") == "P9" and d["value"] == 8 for d in ok.data["dimensions"])
    assert ok.data["problems"] == 0, ok.data["report"]


@pytest.mark.parametrize("change", [{"center": None}, {"diameter": 400.0}])
def test_a_keyway_without_a_section_is_named(monkeypatch, change):
    row = {k: v for k, v in {**KEYWAY, **change}.items() if v is not None}
    tools = Cutting(monkeypatch)
    tools.keyways = (row,)
    ok = run(drawing_nx(), "nx_create_part_drawing")
    assert not [a for a in tools.made("nx_create_drawing_view") if a["type"] == "section"]
    assert ok.data["problems"] == 1 and any("! Keyway 8 wide" in t for t in ok.data["report"])
