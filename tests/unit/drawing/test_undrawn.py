"""Bores, slot ends and pocket floors no dimension of a sheet gives."""

import contextlib
from types import SimpleNamespace as NS

from nx_mcp.domains.drawing import recipe, undrawn
from nx_mcp.domains.drawing.undrawn import Face
from tests.kit import run
from tests.unit.drawing.fakes import arc_edge, install_eval
from tests.unit.drawing.test_check_drawing import sheet_nx


def plane(z, normal=(0, 0, 1)):
    return Face("plane", [0, 0, z], list(normal))


def test_planes_need_a_distance_and_a_floor_without_one_is_named():
    faces = [plane(0, (0, 0, -1)), plane(20), plane(15), plane(5, (0, 0, -1))]
    steps = undrawn._steps
    assert steps(faces, [20.0, 5.0]) == []  # both floors are 5 deep
    assert steps(faces, [20.0]) == [{"kind": "step", "size": 5, "faces": 2}]
    alone = [plane(8)]  # the floor of a keyway: only the shaft lies beside it
    assert steps(alone, [3.0]) == []
    shaft = Face("cylinder", [0, 0, 0], [1, 0, 0], 12.5)
    assert steps([*alone, shaft], [25.0]) == [{"kind": "step", "size": 4.5, "faces": 1}]
    assert steps([*alone, shaft], [25.0, 20.5]) == []  # given from the far side
    assert steps([*alone, shaft], [4.5]) == []


def test_the_check_names_a_bore_no_view_gives():
    nx, _view, edges, *_ = sheet_nx()
    slot = nx.face(kind="cylinder")
    slot.GetEdges = lambda: []
    bore = nx.face(kind="cylinder")
    rim = arc_edge(nx, (0, 0, 0), 4)
    install_eval(nx, [*edges, rim])
    bore.GetEdges = lambda: [rim]
    radius = {int(slot.Tag): 1.5, int(bore.Tag): 4.0}
    nx.uf.Modeling.AskFaceData = lambda tag: (
        16, [0, 0, 0], [0, 0, 1], [0] * 6, radius[int(tag)], 0.0, -1)  # fmt: skip
    nx.part.Bodies = [NS(Tag=77, IsSolidBody=True, GetFaces=lambda: [slot, bore])]
    data = run(nx, "nx_check_drawing").data
    assert data["undimensioned"] == [
        {"kind": "radius", "size": 1.5, "faces": 1}, {"kind": "diameter", "size": 8.0, "faces": 1}
    ]  # fmt: skip


def test_the_report_names_what_is_left_open(tmp_path):
    report = recipe.Report(part_name="rod", root=tmp_path)
    steps = recipe.check(report, {"id": "sh:1"}, own=True)
    next(steps)
    rows = [{"kind": "radius", "size": 1.5, "faces": 4}, {"kind": "step", "size": 3.0, "faces": 1},
            {"kind": "diameter", "size": 8.0, "faces": 1}]  # fmt: skip
    found = {"missing": [{"kind": "diameter", "size": 8.0, "view": "v:1"}], "undimensioned": rows}
    with contextlib.suppress(StopIteration):
        steps.send(found)
    assert report.lines[-1].endswith("(section or detail view): R1.5 (4 faces), step 3")
