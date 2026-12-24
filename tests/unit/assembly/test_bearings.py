"""nx_create_bearings on a fake assembly with stepped shafts and housing bores."""

import pytest

from tests.kit import run
from tests.unit.assembly.fakes import STATUS
from tests.unit.assembly.round_parts import Shape


def shaft(seat=10.0, collar=14.0, fillet=0.0):
    """Seats of 30 mm on both sides of a 20 mm collar; faces 0 and 1 are the seats."""
    return Shape(
        [(0, 0, 0, 30 - fillet, seat, False), (0, 0, 50 + fillet, 80, seat, False),
         (0, 0, 30, 50, collar, False)],
        [(0, -1, 0, seat), (30, -1, seat, collar), (50, 1, seat, collar), (80, 1, 0, seat)],
    )  # fmt: skip


def bores(world):
    return [c for c in world.nx.assembly.components() if c.Name.startswith("BEARING")]


def test_both_seats_of_a_shaft_get_their_bearing_in_one_call(world):
    nx = world.nx
    s = world.part("shaft", shaft(), (100, 0, 0))
    ok = run(nx, "nx_create_bearings", bearings=[{"face": world.ref(s, 0)},
                                                 {"face": world.ref(s, 1)}])  # fmt: skip
    assert ok.ok and ok.mutation_outcome == "committed", ok
    left, right = ok.data["bearings"]
    assert left["designation"] == "Deep groove ball bearing ISO 15 - 6204"
    assert left["size"] == [20, 47, 14] and left["alternatives"][0] == "6004"
    assert left["fits"]["shaft"] == "k5" and left["shoulders"]["shaft_shoulder_min"] == 25.6
    assert left["shoulders"]["actual"] == 28
    a, b = bores(world)
    assert a.t == pytest.approx([100, 0, 30]) and a.r[2][2] == pytest.approx(-1)  # downwards
    assert b.t == pytest.approx([100, 0, 50]) and b.r[2][2] == pytest.approx(1)
    (part,) = ok.data["parts"]
    assert part["quantity"] == 2 and part["created"] and part["part_path"] == "bearing_6204.prt"
    constraints = list(nx.assembly.positioner.Constraints)
    assert ok.data["constraints"] == len(constraints) == 4
    assert nx.assembly.positioner.applied == 2  # one solve per bearing
    assert not any("shoulder" in w["message"] for w in ok.warnings)


def test_a_sealed_bearing_behind_a_fillet_on_a_low_shoulder(world):
    s = world.part("shaft", shaft(collar=12, fillet=0.6))
    ok = run(world.nx, "nx_create_bearings",
             bearings=[{"face": world.ref(s, 1), "designation": "6304-2rs1"}])  # fmt: skip
    assert ok.ok, ok
    (b,) = bores(world)
    assert b.Name == "BEARING_6304-2RS" and b.t[2] == pytest.approx(50)
    assert any("27 mm is recommended" in w["message"] for w in ok.warnings), ok.warnings


def test_the_housing_bore_narrows_the_choice(world):
    s = world.part("shaft", shaft())
    h = world.part("housing", Shape([(0, 0, 0, 40, 21, True)], [(0, -1, 21, 40), (40, 1, 21, 40)]))
    call = {"face": world.ref(s, 0), "housing": world.ref(h)}
    ok = run(world.nx, "nx_create_bearings", bearings=[call], insert=False)
    assert ok.ok and ok.data["bearings"][0]["designation"].endswith("6004"), ok
    assert not bores(world) and "parts" not in ok.data
    bad = run(world.nx, "nx_create_bearings", bearings=[{**call, "designation": "6204"}])
    assert bad.error["field"] == "/bearings/0/designation" and "6004" in bad.error["hint"], bad


def test_a_bore_with_a_shoulder_holds_a_bearing_by_its_outer_ring(world):
    h = world.part("housing", Shape([(0, 0, 10, 40, 23.5, True), (0, 0, 0, 10, 20, True)],
                                    [(10, 1, 20, 23.5), (40, 1, 23.5, 40), (0, -1, 20, 40)]))  # fmt: skip
    ok = run(world.nx, "nx_create_bearings", bearings=[{"face": world.ref(h, 0)}])
    assert ok.ok, ok
    (b,) = bores(world)
    assert b.Name == "BEARING_6204" and b.t[2] == pytest.approx(10) and b.r[2][2] == 1


def test_a_plain_shaft_needs_a_face_and_a_distance(world):
    nx = world.nx
    s = world.part("shaft", Shape([(0, 0, 0, 80, 10, False)], [(0, -1, 0, 10), (80, 1, 0, 10)]))
    one = {"face": world.ref(s), "type": "drawn_cup"}
    lost = run(nx, "nx_create_bearings", bearings=[one])
    assert lost.error["field"] == "/bearings/0/shoulder", lost
    ok = run(nx, "nx_create_bearings",
             bearings=[{**one, "shoulder": world.ref(s, 2), "distance": 5},
                       {**one, "shoulder": world.ref(s, 1)}])  # fmt: skip
    assert ok.ok, ok
    top, bottom = bores(world)
    assert top.Name == "BEARING_HK2012" and top.t[2] == pytest.approx(75)
    assert top.r[2][2] == -1 and bottom.t[2] == pytest.approx(0) and bottom.r[2][2] == 1
    first, second = list(nx.assembly.positioner.Constraints)[1::2]
    assert first.ConstraintType == 3 and first.Expression.Value == 5  # distance
    assert second.ConstraintType == 2 and second.ConstraintAlignment == 11  # flush


def test_a_distance_nx_measured_to_the_other_side_is_turned(world):
    nx = world.nx
    s = world.part("shaft", shaft())

    def on_solve(added):
        c = added[1]
        moved = c.refs[0].GetMovableObject()
        moved.t[2] = 50 - c.Expression.Value  # this NX counts against the axis

    nx.assembly.on_solve = on_solve
    ok = run(nx, "nx_create_bearings", bearings=[{"face": world.ref(s, 1), "distance": 4}])
    assert ok.ok, ok
    assert bores(world)[0].t[2] == pytest.approx(54)


def test_refusals_change_nothing(world):
    nx = world.nx
    s = world.part("shaft", shaft())
    odd = world.part("odd", shaft(seat=10.3), (200, 0, 0))

    def call(*rows):
        return run(nx, "nx_create_bearings", bearings=list(rows))

    seat = {"face": world.ref(s, 0)}
    results = {
        "/bearings/1": call(seat, seat),
        "/bearings/0/face": call({"face": world.ref(odd, 0)}),
        "/bearings/0/designation": call({**seat, "designation": "6205"}),
        "/bearings/0/shoulder": call({**seat, "shoulder": world.ref(s, 1)}),
    }
    for field, got in results.items():
        assert got.error["field"] == field, got
        assert got.mutation_outcome == "not_started"
    assert not bores(world)
    assert call(seat).ok
    again = call(seat)
    assert again.error["code"] == "NX_ALREADY_EXISTS", again


def test_an_unsolved_constraint_rolls_the_bearing_back(world):
    s = world.part("shaft", shaft())
    world.nx.assembly.solver_status = STATUS.CannotSolve
    bad = run(world.nx, "nx_create_bearings", bearings=[{"face": world.ref(s, 0)}])
    assert bad.error["code"] == "NX_CONSTRAINT_UNSATISFIED"
    assert bad.mutation_outcome == "rolled_back" and not bores(world)
