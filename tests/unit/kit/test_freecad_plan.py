"""kit.freecad_plan and kit.freecad_sketch: FreeCAD features as NX modelling steps.

The plans were also replayed in FreeCAD itself while this was written (no difference in
volume for any object of the fixtures); here their steps and numbers are held."""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from nx_mcp.kit import fcstd, freecad_form, freecad_plan, freecad_sketch

FIXTURES = Path(__file__).parents[3] / "acceptance" / "fixtures"


def plan(name, **options):
    return freecad_plan.make(fcstd.read(FIXTURES / f"freecad_{name}.FCStd"), **options)


def ops(item):
    return [op["op"] for op in item.ops]


def rule(kind, *refs, value=0.0, name="", driving=True):
    refs = [*refs, None, None, None][:3]
    return {"type": kind, "refs": refs, "value": value, "name": name, "driving": driving,
            "active": True}  # fmt: skip


def line(a, b, construction=False):
    return {"kind": "line", "start": list(a), "end": list(b), "construction": construction}


def test_a_part_design_body_keeps_every_feature():
    (item,) = plan("bracket").items
    assert ops(item) == ["sketch", "extrude", "sketch", "extrude", "pattern", "blend", "chamfer"]
    assert not item.notes
    pad, pocket, pattern, blend = item.ops[1], item.ops[3], item.ops[4], item.ops[5]
    assert (pad["start"], pad["end"]) == (0.0, 10.0)
    assert pocket["end"] is None  # through all stays through all
    assert pocket["combine"] == ("subtract", pad["key"])
    assert pattern["parameters"]["count"] == 3 and pattern["parameters"]["spacing"] == 20.0
    assert len(blend["points"]) == 4 and blend["size"] == 5.0


def test_a_feature_without_nx_form_comes_as_a_tool_body_between_native_ones():
    (item,) = plan("mixed").items
    assert ops(item) == ["sketch", "extrude", "body", "boolean", "hole", "mirror", "sketch",
                         "extrude"]  # fmt: skip
    (note,) = item.notes
    assert (note["object"], note["as"]) == ("Loft", "tool_body")
    hole = item.ops[4]
    assert hole["form"] == "counterbore"
    assert hole["counterbore"] == {"diameter": 9.0, "depth": 3.0}
    assert "plane" in item.ops[6]["at"]  # the tilted sketch gets a datum plane


def test_patterns_mirrors_and_a_multi_transform():
    (item,) = plan("patterns").items
    layouts = [op["layout"] for op in item.ops if op["op"] == "pattern"]
    assert layouts == ["circular", "linear"]
    circular = next(op for op in item.ops if op["op"] == "pattern")
    assert circular["parameters"]["angle"] == 30.0  # 90 degrees over 4: ends included
    assert "mirror" in ops(item)
    # the MultiTransform's copy is an exact solid; what comes before and after stays native
    (note,) = item.notes
    assert (note["object"], note["as"]) == ("Multi", "tool_body")
    assert ops(item)[-1] == "blend"


def test_part_workbench_containers_links_and_hidden_objects():
    made = plan("parts")
    by_name = {i.label: i for i in made.items}
    assert ops(by_name["Fil"]) == ["sketch", "extrude", "blend", "blend"]
    assert {op["size"] for op in by_name["Fil"].ops if op["op"] == "blend"} == {1.0, 2.0}
    assert ops(by_name["Com"])[-1] == "boolean"
    assert not by_name["Lnk"].ops and by_name["Lnk"].models  # a link: its geometry, in place
    assert [n["object"] for n in made.skipped] == ["Hid"]
    assert [i.label for i in plan("parts", only=["hid"]).items] == ["Hid"]
    with pytest.raises(LookupError, match="Fil"):
        plan("parts", only=["nothing"])


def test_geometry_mode_plans_no_features():
    assert all(not i.ops and i.models for i in plan("parts", geometry=True).items)


def test_sketch_planes():
    def m(x, y, z, o=(0, 0, 0)):
        return tuple((x[i], y[i], z[i], o[i]) for i in range(3))

    top = freecad_plan.sketch_frame(m((1, 0, 0), (0, 1, 0), (0, 0, 1), (5, 6, 7)))
    assert (top["principal"], top["origin"], top["mirrored"]) == ("xy", [5, 6, 7], False)
    below = freecad_plan.sketch_frame(m((1, 0, 0), (0, -1, 0), (0, 0, -1)))
    assert (below["principal"], below["mirrored"]) == ("xy", True)
    s = math.sqrt(0.5)
    tilted = freecad_plan.sketch_frame(m((1, 0, 0), (0, s, s), (0, -s, s), (3, 0, 10)))
    assert tilted["plane"]["origin"] == [3, 0, 10]
    # NX puts the origin at (0, -5, 5): FreeCAD's lies 3 along x and 5 sqrt(2) along y
    assert tilted["shift"] == pytest.approx([3, 5 * math.sqrt(2)])


def test_dimensions_from_the_origin_use_fixed_axes():
    got = freecad_sketch.convert(
        [line((2, 3), (12, 3))],
        [rule("horizontal", (0, 0)), rule("distance_x", (0, 1), (0, 2), value=10, name="Länge 1"),
         rule("distance_y", (-1, 1), (0, 1), value=3)],
    )  # fmt: skip
    assert [c["type"] for c in got["constraints"]] == ["horizontal", "fixed"]
    assert [(d["kind"], d["value"]) for d in got["dimensions"]] == [
        ("horizontal", 10), ("vertical", 3)]  # fmt: skip
    assert got["dimensions"][0]["name"] == "L_nge_1"
    assert got["construction"] == [1]


def test_mirrored_arcs_change_ends():
    arc = {"kind": "arc", "center": [0, 0], "radius": 5, "start_angle": 0.0,
           "end_angle": math.pi / 2, "construction": False}  # fmt: skip
    (curve,) = freecad_sketch.convert([arc], [], mirrored=True)["curves"]
    assert (curve["start_angle"], curve["end_angle"]) == pytest.approx((270, 360))


def test_a_rule_the_file_does_not_meet_is_dropped_and_named():
    got = freecad_sketch.convert([line((0, 0), (10, 1))], [rule("horizontal", (0, 0))])
    assert got["constraints"] == [] and "horizontal" in got["dropped"][0]


def test_a_spline_profile_is_unmapped():
    with pytest.raises(freecad_sketch.Unmapped):
        freecad_sketch.convert([{"kind": "spline", "construction": False}], [])


@pytest.mark.parametrize("size", [(20.0, 10.0), (5.0, 5.0)])
def test_a_primitive_rectangle_is_fully_constrained(size):
    made = freecad_plan._rectangle(*size, ("Length", "Width"))
    got = freecad_sketch.convert([{**g, "construction": False} for g in made["geometry"]],
                                 made["constraints"])  # fmt: skip
    kinds = [c["type"] for c in got["constraints"]]
    # 4 lines = 16 freedoms: 5 coincident (10), 4 level or upright, 2 sizes
    assert kinds.count("coincident") == 5
    assert kinds.count("horizontal") + kinds.count("vertical") == 4
    assert len(got["dimensions"]) == 2 and not got["dropped"]


def test_shells_drafts_lofts_pipes_tapers_and_part_turns_are_native():
    made = plan("shapes")
    assert not [n for i in made.items for n in i.notes]
    housing, funnel, tube, wedge = made.items
    assert ops(housing) == ["sketch", "extrude", "draft", "shell"]
    draft, shell = housing.ops[2:]
    assert (draft["angle"], len(draft["faces"])) == (5.0, 2)
    # it narrows away from the neutral face, whose material lies on the pull side
    assert freecad_plan.geom.dot(draft["direction"], draft["neutral"]["normal"]) < -0.99
    assert (shell["size"], shell["outward"], len(shell["faces"])) == (2.0, False, 1)
    assert ops(funnel) == ["sketch", "sketch", "loft"] * 2
    assert funnel.ops[5]["combine"] == ("subtract", funnel.ops[2]["key"])
    assert ops(tube) == ["sketch", "sketch", "sweep"]
    pad, turn = wedge.ops[1], wedge.ops[3]
    assert pad["draft"] == pytest.approx(4.0)  # FreeCAD's -4 narrows; NX's +4 does
    assert (turn["start"], turn["end"]) == (0.0, 90.0)


def test_a_shaped_item_has_a_careful_twin_with_exact_solids():
    housing, funnel, *_ = plan("shapes").items
    assert ops(funnel.careful) == ["body", "body", "boolean"]
    assert ops(housing.careful) == ["body"]
    assert all(i.careful is None for i in plan("bracket").items)


def _line(a, b):
    return {"type": "line", "start": list(a), "end": list(b)}


def test_outlines_and_paths():
    square = [(0, 0), (4, 0), (4, 4), (0, 4)]
    loop = [_line(square[i], square[(i + 1) % 4]) for i in range(4)]
    circle = {"type": "circle", "center": [0, 0], "radius": 2}
    assert freecad_form.one_loop(loop) and freecad_form.one_loop([circle])
    assert not freecad_form.one_loop(loop[:3])
    assert not freecad_form.one_loop([*loop, circle])
    assert freecad_form.path(loop[:2]) is False  # a corner
    bend = {"type": "arc", "center": [4, 2], "radius": 2, "start_angle": -90, "end_angle": 0}
    assert freecad_form.path([loop[0], bend]) is True
    assert freecad_form.path([loop[0], loop[2]]) is None  # two pieces
