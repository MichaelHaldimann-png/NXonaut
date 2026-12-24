"""kit.freecad_write and kit.freecad_constraints: steps to a FreeCAD document and back.

The written file is read again with ``kit.fcstd`` (checked against real FreeCAD files), so
what these tests hold is what FreeCAD finds in it. That FreeCAD 0.21, 1.0 and later compute
the original bodies from such files was checked by hand; CI has no FreeCAD."""

from __future__ import annotations

from pathlib import Path

import pytest

from nx_mcp.kit import brep, fcstd, freecad_constraints, freecad_plan, freecad_write, geom

FIXTURES = Path(__file__).parents[3] / "acceptance" / "fixtures"


def frame(at):
    x = at["x_axis"]
    if "principal" in at:
        n, origin = freecad_plan.PRINCIPAL[at["principal"]], at["origin"]
    else:
        n = at["plane"]["normal"]
        origin = geom.scale(n, geom.dot(at["plane"]["origin"], n))
    return {"origin": origin, "x": x, "y": geom.cross(n, x), "normal": n}


def steps(name):
    """The import plan of a sample as export steps."""
    out = []
    for i, item in enumerate(freecad_plan.make(fcstd.read(FIXTURES / name)).items):

        def named(v, i=i):
            return f"{i}:{v}"

        for op in item.ops:
            step = {**op, "key": named(op["key"])}
            if op["op"] == "sketch":
                step["frame"] = frame(op["at"])
                step["made"] = freecad_constraints.back(
                    op["curves"], op["constraints"], op["dimensions"], op["construction"])  # fmt: skip
            elif "sketch" in op:
                step["sketch"] = named(op["sketch"])
            for k in ("body", "target"):
                if k in op:
                    step[k] = named(op[k])
            for k in ("features", "tools"):
                if k in op:
                    step[k] = [named(v) for v in op[k]]
            if op.get("combine"):
                step["combine"] = (op["combine"][0], named(op["combine"][1]))
            if op["op"] == "body":
                step.update(op="fixed", file="x.step")
            out.append(step)
    return out


def written(tmp_path, made):
    made.save(tmp_path / "t.FCStd")
    return fcstd.read(tmp_path / "t.FCStd")


def group(body):
    return [name for name, _ in body.links("Group")]


def of_type(doc, kind):
    return [o for o in doc.objects.values() if o.type == "PartDesign::" + kind]


def test_a_tree_goes_there_and_back(tmp_path):
    made = freecad_write.document("bracket", steps("freecad_bracket.FCStd"), finish=True)
    assert made.notes == []
    doc = written(tmp_path, made)
    body = of_type(doc, "Body")[0]
    original = fcstd.read(FIXTURES / "freecad_bracket.FCStd")
    first = of_type(original, "Body")[0]

    def features(d, owner):
        kinds = [d.objects[n].type.split("::")[1] for n in group(owner)]
        return [k for k in kinds if k != "SketchObject"]

    assert features(doc, body) == features(original, first)
    assert [t["do"] for t in made.job] == ["edges"] * 2
    # every sketch lies where it lay and keeps its constraints but the helper line's
    old = [o for o in original.objects.values() if o.type == "Sketcher::SketchObject"]
    new = [o for o in doc.objects.values() if o.type == "Sketcher::SketchObject"]
    for a, b in zip(old, new, strict=False):
        sizes = [
            sorted(round(c["value"], 6) for c in o.get("Constraints") if c["value"]) for o in (a, b)
        ]
        assert sizes[0] == sizes[1]
        place = brep.compose(first.get("Placement"), a.get("Placement"))
        for point in ([0, 0, 0], [3, 5, 0]):
            assert geom.dist(brep.apply(place, point),
                             brep.apply(b.get("Placement"), point)) < 1e-9  # fmt: skip


def test_without_freecad_blends_are_listed_and_the_rest_goes_on(tmp_path):
    made = freecad_write.document("bracket", steps("freecad_bracket.FCStd"))
    assert made.notes and all("FreeCAD installed" in n["reason"] for n in made.notes)
    doc = written(tmp_path, made)
    assert not of_type(doc, "Fillet") and not of_type(doc, "Chamfer")
    body = of_type(doc, "Body")[0]
    assert body.link("Tip") == group(body)[-1]


def test_a_sketch_carries_an_empty_shape_with_its_place(tmp_path):
    """Without it FreeCAD solves the sketch while opening and puts it at the origin."""
    made = freecad_write.document("b", steps("freecad_bracket.FCStd"))
    sketches = [n for n in made.files if n.startswith("Sketch")]
    assert len(sketches) == made.xml.count('"Sketcher::SketchObject" name')
    assert all("Locations 1" in made.files[n] for n in sketches)


@pytest.mark.parametrize("sample", ["mixed", "parts", "patterns"])
def test_every_step_of_the_samples_is_written(sample):
    assert freecad_write.document(sample, steps(f"freecad_{sample}.FCStd"), finish=True).notes == []


def sketch(key="s"):
    curves = [{"type": "circle", "center": [5.0, 0.0], "radius": 2.0}]
    made = freecad_constraints.back(curves, [], [{"kind": "radius", "first": 0}])
    at = {"origin": [0.0] * 3, "x": [1.0, 0, 0], "y": [0, 1.0, 0], "normal": [0, 0, 1.0]}
    return {"op": "sketch", "key": key, "label": "S", "made": made, "frame": at}


def extrude(start, end, combine=None, direction=(0, 0, 1.0), key="e"):
    return {"op": "extrude", "key": key, "label": "E", "sketch": "s", "start": start, "end": end,
            "direction": list(direction), "combine": combine}  # fmt: skip


@pytest.mark.parametrize(
    ("start", "end", "want"),
    [
        (0.0, 8.0, {"Length": 8.0, "Type": 0, "Reversed": False, "at": 0.0}),
        (3.0, 8.0, {"Length": 5.0, "Type": 0, "Reversed": False, "at": 3.0}),
        (-8.0, 0.0, {"Length": 8.0, "Type": 0, "Reversed": True, "at": 0.0}),
        (-8.0, -3.0, {"Length": 5.0, "Type": 0, "Reversed": True, "at": -3.0}),
        (-4.0, 4.0, {"Length": 8.0, "Type": 0, "Midplane": True, "at": 0.0}),
        (-2.0, 6.0, {"Length": 6.0, "Length2": 2.0, "Type": 4, "Reversed": False, "at": 0.0}),
    ],
)
def test_extents(tmp_path, start, end, want):
    doc = written(tmp_path, freecad_write.document("x", [sketch(), extrude(start, end)]))
    pad = of_type(doc, "Pad")[0]
    at = doc.objects[pad.link("Profile")].get("Placement")[2][3]
    assert at == want.pop("at")
    assert {k: pad.get(k) for k in want} == want


def test_a_through_cut_runs_the_way_of_the_step(tmp_path):
    up = extrude(0.0, None, ("subtract", "e"), key="c")
    doc = written(tmp_path, freecad_write.document("x", [sketch(), extrude(0.0, 8.0), up]))
    pocket = of_type(doc, "Pocket")[0]
    assert pocket.get("Type") == 1 and pocket.get("Reversed") is True


def test_refusals_name_the_reason():
    tilted = extrude(0.0, 5.0, direction=geom.unit([1.0, 0, 1.0]))
    after = {"op": "hole", "key": "h", "label": "H", "body": "e"}
    notes = freecad_write.document("x", [sketch(), tilted, after]).notes
    assert "angle to its sketch" in notes[0]["reason"]
    assert "angle to its sketch" in notes[1]["reason"]


def test_names_from_nx_stay_text(tmp_path):
    step = {**sketch(), "label": 'Kopf & <Fuss> "A"\n'}
    doc = written(tmp_path, freecad_write.document("x & y", [step]))
    assert next(iter(doc.objects.values())).label == 'Kopf & <Fuss> "A"'


BOX = [
    {"type": "line", "start": [0.0, 0.0], "end": [20.0, 0.0]},
    {"type": "line", "start": [20.0, 0.0], "end": [20.0, 10.0]},
    {"type": "line", "start": [20.0, 10.0], "end": [0.0, 10.0]},
    {"type": "line", "start": [0.0, 10.0], "end": [0.0, 0.0]},
]


def test_one_rule_too_many_is_left_out():
    level = [{"type": "horizontal", "curves": [0]}, {"type": "horizontal", "curves": [2]},
             {"type": "parallel", "curves": [0, 2]}]  # fmt: skip
    got = freecad_constraints.back(BOX, level, [])
    assert [c["type"] for c in got["constraints"]] == ["horizontal", "horizontal"]
    assert got["redundant"] == 1


def test_ends_that_meet_are_joined_when_no_rule_says_so():
    sizes = [{"kind": "length", "first": 0, "name": "width"}, {"kind": "length", "first": 1}]
    fixed = [{"type": "fixed", "points": [{"curve": 0, "point": "start"}]}]
    got = freecad_constraints.back(BOX, fixed, sizes, infer=True)
    kinds = [c["type"] for c in got["constraints"]]
    # 16 freedoms: the corner at the origin 2, four corners 8, two sizes, four directions
    assert kinds.count("coincident") == 5 and kinds.count("distance") == 2
    assert kinds.count("horizontal") + kinds.count("vertical") == 4
    assert next(c for c in got["constraints"] if c["name"] == "width")["value"] == 20.0


def test_a_rule_the_curves_do_not_obey_is_dropped():
    got = freecad_constraints.back(BOX, [{"type": "vertical", "curves": [0]}], [])
    assert got["constraints"] == [] and "not solved" in got["dropped"][0]


@pytest.mark.parametrize("n", [[0, 0, 1.0], [0, 0, -1.0], [0, -1.0, 0], [1.0, 0, 0],
                               geom.unit([1.0, 2.0, -3.0])])  # fmt: skip
def test_quaternions_turn_like_the_axes(n):
    x, y, z = geom.frame_from_normal(n)
    qx, qy, qz, w = freecad_write.quaternion(x, y, z)
    for k, axis in enumerate((x, y, z)):
        v = [float(i == k) for i in range(3)]
        t = geom.scale(geom.cross([qx, qy, qz], v), 2.0)
        turned = geom.add(geom.add(v, geom.scale(t, w)), geom.cross([qx, qy, qz], t))
        assert geom.dist(turned, axis) < 1e-12
