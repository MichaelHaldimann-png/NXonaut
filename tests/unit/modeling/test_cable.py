"""nx_create_cable on the shared fake, through the real kernel."""

import math
from types import SimpleNamespace as NS

import pytest

from tests.kit import run
from tests.kit.objects import Object, point
from tests.unit.freeform.fakes import Polyline, box_gap, freeform_nx
from tests.unit.modeling.fakes import feature, new_body

UP = [0, 0, 1]
ARCH = {
    "start": {"point": [0, 0, 0], "direction": UP},
    "end": {"point": [200, 0, 0], "direction": UP},
    "outer_diameter": 6,
}
ARCH_LENGTH = 12 + 27 * math.pi + (200 - 54)  # straight 6, inside radius 24, centreline 27


class Curves(list):
    """The part's curve collection (iterable, with the creators set per test)."""


def cable_nx(units="mm", volume=1.0):
    nx = freeform_nx(units)
    nx.made = []

    def keep(points):
        c = Object("CURVE")
        c.shape = Polyline(points)
        c.OwningPart, c.IsOccurrence = nx.part, False
        nx.made.append(c)
        return nx.keep(c)

    def xyz(p):
        return [p.X, p.Y, p.Z]

    def arc(c, x, y, r, a0, a1):
        c, x, y = xyz(c), xyz(x), xyz(y)
        steps = [a0 + (a1 - a0) * i / 200 for i in range(201)]
        return keep([
            [c[k] + r * (math.cos(a) * x[k] + math.sin(a) * y[k]) for k in range(3)] for a in steps
        ])  # fmt: skip

    nx.part.Curves = Curves()
    nx.part.Curves.CreateLine = lambda a, b: keep([xyz(a), xyz(b)])
    nx.part.Curves.CreateArc = arc
    nx.length = lambda: sum(
        math.dist(a, b)
        for c in nx.made
        for a, b in zip(c.shape.points, c.shape.points[1:], strict=False)
    )

    def commit(b):
        pts = [p for c in nx.made for p in c.shape.points]
        r = float(b.OuterDiameter.RightHandSide) / 2
        box = [min(p[k] for p in pts) - r for k in range(3)]
        box += [max(p[k] for p in pts) + r for k in range(3)]
        mm = 25.4**3 if units == "in" else 1.0
        body = new_body(nx, box, math.pi * r * r * nx.length() * volume * mm)
        return feature(nx, "TUBE", [body])

    nx.on_commit("TubeBuilder", commit)

    def minimum_distance(a, b):
        return box_gap(a.box, b.box), point(), point(), 0.0

    nx.session.Measurement = NS(GetMinimumDistance=minimum_distance)
    return nx


def test_an_arch_between_two_sockets_keeps_the_radius_and_gives_the_length():
    nx = cable_nx()
    ok = run(nx, "nx_create_cable", **ARCH)
    assert ok.ok and ok.mutation_outcome == "committed", ok
    d = ok.data
    assert d["length"] == pytest.approx(ARCH_LENGTH)
    assert d["bend_radius"] == 24 and [b["at"] for b in d["bends"]] == ["start", "end"]
    assert [b["angle"] for b in d["bends"]] == pytest.approx([90, 90])
    assert len(d["curves"]) == 5 and all(c["kind"] == "curve" for c in d["curves"])
    assert d["contacts"] == [] and d["collisions"] == 0
    b = nx.last("TubeBuilder")
    assert b.OuterDiameter.RightHandSide == "6.0" and nx.live_builders == 0


def test_solids_in_the_way_are_reported_and_expected_ones_do_not_warn():
    nx = cable_nx()
    socket = nx.block(10, 10, 5, origin=(-5, -5, -5))  # holds the start
    wall = nx.block(10, 10, 60, origin=(95, -5, 0))  # the cable runs through it
    far = nx.block(10, 10, 10, origin=(95, 300, 0))
    for b in (socket, wall, far):
        nx.keep(b)
    ok = run(nx, "nx_create_cable", **ARCH)
    assert ok.ok, ok
    rows = {r["body"]["id"]: r for r in ok.data["contacts"]}
    assert rows[socket.ref]["expected"] is True and rows[wall.ref]["expected"] is False
    assert far.ref not in rows and ok.data["checked_bodies"] == 2
    assert ok.data["collisions"] == 1
    assert any("not meant to" in w["message"] for w in ok.warnings)
    nx.made.clear()
    ok = run(nx, "nx_create_cable", **ARCH, connects=[wall.ref])
    assert ok.ok and ok.data["collisions"] == 0
    # The first cable was left in the same place.
    assert ok.warnings and not any("not meant to" in w["message"] for w in ok.warnings)


def test_clearance_reports_near_solids():
    nx = cable_nx()
    nx.block(10, 10, 10, origin=(95, 5, 28))  # 2 beside the cable (its side is at y 3)
    ok = run(nx, "nx_create_cable", **ARCH)
    assert ok.ok and ok.data["collisions"] == 0
    nx = cable_nx()
    nx.block(10, 10, 10, origin=(95, 5, 28))
    ok = run(nx, "nx_create_cable", **ARCH, clearance=5)
    assert ok.data["collisions"] == 1
    assert ok.data["contacts"][0]["distance"] == pytest.approx(2)


def test_no_room_for_the_bend_is_refused_before_nx_and_says_what_fits():
    nx = cable_nx()
    bad = run(
        nx,
        "nx_create_cable",
        start={"point": [0, 0, 0]},
        via=[{"point": [20, 0, 0]}],
        end={"point": [20, 100, 0]},
        outer_diameter=6,
        bend_radius=40,
    )
    assert bad.error["code"] == "NX_WRONG_GEOMETRY" and bad.error["field"] == "/via/0"
    assert bad.error["details"]["fits"] == pytest.approx(17) and "17" in bad.error["hint"]
    assert bad.mutation_outcome == "not_started" and not nx.made and not nx.builders


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"outer_diameter": 0}, "/outer_diameter"),
        ({"bend_radius": 0}, "/bend_radius"),
        ({"straight": -1}, "/straight"),
        ({"clearance": -1}, "/clearance"),
        ({"end": {"point": [0, 0, 0]}}, "/end/point"),
        ({"start": {"point": [0, 0, 0], "direction": [0, 0, 0]}}, "/start/direction"),
    ],
)
def test_bad_arguments_are_refused_before_nx(change, field):
    nx = cable_nx()
    bad = run(nx, "nx_create_cable", **{**ARCH, **change})
    assert bad.error["field"] == field and bad.mutation_outcome == "not_started" and not nx.made


def test_a_wrong_volume_rolls_back():
    nx = cable_nx(volume=0.9)
    bad = run(nx, "nx_create_cable", **ARCH)
    assert bad.error["details"]["check"] == "volume" and bad.mutation_outcome == "rolled_back"


def test_inch_part():
    nx = cable_nx("in")
    ok = run(nx, "nx_create_cable", start={"point": [0, 0, 0]}, end={"point": [10, 0, 0]},
             outer_diameter="6.35 mm")  # fmt: skip
    assert ok.ok, ok
    assert ok.data["length"] == pytest.approx(10) and ok.data["bend_radius"] == pytest.approx(1)
