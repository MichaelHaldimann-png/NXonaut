"""Bores, slot ends and pocket floors no dimension of a sheet gives."""

import contextlib
from types import SimpleNamespace as NS

from nx_mcp.domains.drawing import recipe, undrawn
from nx_mcp.domains.drawing.undrawn import Face
from tests.kit import run
from tests.unit.drawing.fakes import arc_edge, install_eval, line_edge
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
        {"kind": "diameter", "size": 8.0, "faces": 1}, {"kind": "radius", "size": 1.5, "faces": 1}
    ]  # fmt: skip


def test_slots_and_chamfers_are_named_as_what_they_are():
    nx, _view, edges, *_ = sheet_nx()
    end, wall, other = nx.face(kind="cylinder"), nx.face(), nx.face()
    sides = [line_edge(nx, (0, y, 0), (0, y, 5)) for y in (1.5, -1.5)]
    small, large = arc_edge(nx, (50, 0, 1), 8), arc_edge(nx, (50, 0, 0), 9)
    cone, bore, top = nx.face(kind="cone"), nx.face(kind="cylinder"), nx.face()
    install_eval(nx, [*edges, *sides, small, large])
    for edge, face in zip(sides, (wall, other), strict=True):
        edge.GetFaces = lambda face=face: [end, face]
    small.GetFaces, large.GetFaces = (lambda: [cone, bore]), (lambda: [cone, top])
    end.GetEdges, cone.GetEdges, bore.GetEdges = (
        lambda: sides), (lambda: [small, large]), (lambda: [small])  # fmt: skip
    kinds = {
        int(end.Tag): (16, 1.5, -1),
        int(cone.Tag): (17, 9.0, -1),
        int(bore.Tag): (16, 8.0, -1),
    }

    def data(tag):
        kind, radius, sense = kinds.get(int(tag), (22, 0.0, 1))
        way = [0, 1, 0] if int(tag) in (int(wall.Tag), int(other.Tag)) else [0, 0, 1]
        return (kind, [0, 0, 0], way, [0] * 6, radius, 0.0, sense)

    nx.uf.Modeling.AskFaceData = data
    tx = NS(uf=nx.uf, nx=nx.nx, part=nx.part, checkpoint=lambda: None)
    nx.part.Bodies = [NS(Tag=77, IsSolidBody=True, GetFaces=lambda: [end, cone, bore])]
    rows = undrawn.open_sizes(tx, undrawn.read(tx), [16.0])
    assert rows == [{"kind": "slot", "size": 3.0, "faces": 1},
                    {"kind": "chamfer", "size": 1.0, "faces": 1}]  # fmt: skip
    circle = {"type": "circle"}
    assert undrawn.breaks(tx, large, circle)  # only the chamfer ends there
    assert not undrawn.breaks(tx, small, circle)  # the bore's own edge


def test_a_slanted_wall_is_no_step():
    wall = Face("plane", [0, 0, 0], [0.6, 0.8, 0.0])
    assert undrawn._steps([wall, Face("plane", [3, 4, 0], [0.6, 0.8, 0.0])], [9.0]) == []


def test_the_report_names_what_is_left_open(tmp_path):
    report = recipe.Report(part_name="rod", root=tmp_path)
    steps = recipe.check(report, {"id": "sh:1"}, own=True)
    next(steps)
    rows = [{"kind": "radius", "size": 1.5, "faces": 4}, {"kind": "step", "size": 3.0, "faces": 1},
            {"kind": "diameter", "size": 8.0, "faces": 1}, {"kind": "slot", "size": 3, "faces": 2},
            {"kind": "chamfer", "size": 0.5, "faces": 1}]  # fmt: skip
    found = {"missing": [{"kind": "diameter", "size": 8.0, "view": "v:1"}], "undimensioned": rows}
    with contextlib.suppress(StopIteration):
        steps.send(found)
    assert report.lines[-1].endswith(
        "(section or detail view): R1.5 (4 faces), step 3, slot 3 wide (2 faces), chamfer 0.5 x 45°"
    )


def test_a_groove_with_rounded_long_sides_is_a_slot():
    """Walls 4 apart, each rounded into the floor with R1.3."""
    nx, _view, edges, *_ = sheet_nx()
    floor, *walls = nx.face(), nx.face(), nx.face()
    rounds = [nx.face(kind="cylinder") for _ in walls]
    lines = []
    for i, (corner, wall) in enumerate(zip(rounds, walls, strict=True)):
        s = 1 - 2 * i
        low = line_edge(nx, (0, s * 0.7, 0), (9, s * 0.7, 0))
        high = line_edge(nx, (0, s * 2, 1.3), (9, s * 2, 1.3))
        low.GetFaces, high.GetFaces = (
            lambda c=corner: [c, floor]), (lambda c=corner, w=wall: [c, w])  # fmt: skip
        corner.GetEdges = lambda pair=(low, high): list(pair)
        lines += [low, high]
    install_eval(nx, [*edges, *lines])
    planes = {int(floor.Tag): ([0, 0, 0], [0, 0, 1]), int(walls[0].Tag): ([0, 2, 5], [0, -1, 0]),
              int(walls[1].Tag): ([0, -2, 5], [0, 1, 0])}  # fmt: skip

    def data(tag):
        if int(tag) in planes:
            point, way = planes[int(tag)]
            return 22, point, way, [0] * 6, 0.0, 0.0, 1
        return 16, [0, 0, 0], [1, 0, 0], [0] * 6, 1.3, 0.0, -1

    nx.uf.Modeling.AskFaceData = data
    tx = NS(uf=nx.uf, nx=nx.nx, part=nx.part, checkpoint=lambda: None)
    nx.part.Bodies = [NS(Tag=77, IsSolidBody=True, GetFaces=lambda: rounds)]
    faces = undrawn.read(tx)
    assert undrawn.open_sizes(tx, faces, []) == [
        {"kind": "slot", "size": 4.0, "faces": 1}, {"kind": "radius", "size": 1.3, "faces": 2}
    ]  # fmt: skip
    assert undrawn.open_sizes(tx, faces, [4.0, 1.3]) == []


def test_a_slot_rounded_all_round_is_named_once_by_its_width(monkeypatch):
    """4 wide and 11 high: each of its four planes is the floor between two others."""
    planes = {1: ([0, 0, 5.5], [0, 0, -1]), 2: ([0, 0, -5.5], [0, 0, 1]),
              3: ([2, 0, 0], [-1, 0, 0]), 4: ([-2, 0, 0], [1, 0, 0])}  # fmt: skip
    corners = {k: {a: planes[a], b: planes[b]}
               for k, (a, b) in enumerate(((1, 3), (1, 4), (2, 3), (2, 4)))}  # fmt: skip
    monkeypatch.setattr(undrawn, "_corner", lambda tx, obj: corners[obj])
    faces = [Face("cylinder", [0, 0, 0], [0, 1, 0], 1.8, k, True) for k in corners]
    assert undrawn._grooves(None, faces) == [4.0]
