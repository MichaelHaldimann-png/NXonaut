"""Poses computed from constraints before NX solves (NX-free)."""

from __future__ import annotations

import random

import pytest

from nx_mcp.domains.assembly.placing import Geo, Link, gap, place
from nx_mcp.kit import geom
from nx_mcp.kit import pose as kpose

ORIGIN = ([0.0, 0.0, 0.0], kpose.identity())
RX180 = kpose.axis_rotation([1, 0, 0], 180)


def plane(point, normal):
    return Geo("plane", tuple(map(float, point)), tuple(geom.unit(normal)))


def axis(point, direction=(0, 0, 1)):
    return Geo("axis", tuple(map(float, point)), tuple(geom.unit(direction)))


def circle(point, direction=(0, 0, 1)):
    return Geo("circle", tuple(map(float, point)), tuple(geom.unit(direction)))


def placed(links, start=ORIGIN, base=ORIGIN):
    poses, order = place({"base": base, "part": start}, ["base"], links)
    assert order == ["part"] and poses["base"] == base
    for link in links:
        assert gap(link, poses[link.a], poses[link.b]) == pytest.approx((0, 0), abs=1e-7), link
    return poses["part"]


def test_a_plate_with_two_bolt_holes_lands_on_the_other_plate():
    base = ([5.0, -3.0, 2.0], kpose.axis_rotation([1, 2, 3], 40))
    links = [
        Link("part", "base", "touch", (plane((0, 0, 0), (0, 0, -1)),),
             (plane((0, 0, 10), (0, 0, 1)),)),
        Link("part", "base", "align_lock", (axis((20, 0, 0)),), (axis((0, 20, 0)),)),
        Link("part", "base", "align_lock", (axis((-20, 0, 0)),), (axis((0, -20, 0)),)),
    ]  # fmt: skip
    pose = placed(links, base=base)
    # On top, turned by 90 degrees about the normal: local x lies along the base's y.
    local = kpose.compose(kpose.inverse(base), pose)
    assert local[0] == pytest.approx([0, 0, 10], abs=1e-9)
    assert geom.matvec(local[1], [1, 0, 0]) == pytest.approx([0, 1, 0], abs=1e-9)


@pytest.mark.parametrize("alignment, value", [("infer", 7.0), ("same", 7.0), ("opposite", -4.0)])
def test_a_distance_is_the_same_from_either_side(alignment, value):
    links = [Link("part", "base", "distance", (plane((0, 0, 3), (0, 0, 1)),),
                  (plane((0, 0, 10), (0, 0, 1)),), alignment, value)]  # fmt: skip
    t, r = placed(links)
    face = geom.add(geom.matvec(r, [0, 0, 3]), t)
    assert face[2] == pytest.approx(10 + value)
    back = links[0].swapped()
    assert back.swapped() == links[0]
    poses, _ = place({"part": ORIGIN, "base": ORIGIN}, ["part"], links)
    assert gap(links[0], poses["part"], poses["base"]) == pytest.approx((0, 0), abs=1e-9)
    assert gap(back, poses["base"], poses["part"]) == pytest.approx((0, 0), abs=1e-9)


def test_freedom_that_is_left_keeps_the_start_pose():
    start = ([1.0, 2.0, 30.0], kpose.axis_rotation([0, 0, 1], 25))
    t, r = placed([Link("part", "base", "touch", (plane((0, 0, 0), (0, 0, -1)),),
                        (plane((0, 0, 10), (0, 0, 1)),))], start)  # fmt: skip
    assert t == pytest.approx([1, 2, 10]) and r == start[1]
    assert placed([Link("part", "base", "concentric", (circle((0, 0, 5)),),
                        (circle((9, 9, 9)),))])[0] == pytest.approx([9, 9, 4])  # fmt: skip


def test_a_part_centred_between_two_faces():
    pair = (plane((-10, 0, 0), (1, 0, 0)), plane((30, 0, 0), (-1, 0, 0)))
    own = (plane((0, 0, 0), (-1, 0, 0)), plane((8, 0, 0), (1, 0, 0)))
    assert placed([Link("part", "base", "center_2_2", own, pair)])[0] == pytest.approx([6, 0, 0])


def test_a_chain_is_placed_from_the_grounded_end_and_contradictions_show():
    up, down = plane((0, 0, 10), (0, 0, 1)), plane((0, 0, 0), (0, 0, -1))
    links = [Link("c", "b", "touch", (down,), (up,)), Link("b", "a", "touch", (down,), (up,))]
    poses, order = place(dict.fromkeys("cba", ORIGIN), ["a"], links)
    assert order == ["b", "c"] and poses["c"][0] == [0, 0, 20]
    against = Link("c", "a", "distance", (down,), (up,), "infer", 3.0)
    poses, _ = place(dict.fromkeys("cba", ORIGIN), ["a"], [*links, against])
    left = [gap(k, poses[k.a], poses[k.b])[0] for k in (*links, against)]
    assert sorted(left) == pytest.approx([0, 0, 7])


def test_random_assemblies_are_put_back_together():
    rng = random.Random(7)

    def turned():
        return ([rng.uniform(-50, 50) for _ in range(3)],
                kpose.axis_rotation([rng.uniform(-1, 1) for _ in range(3)], rng.uniform(5, 175)))  # fmt: skip

    for _ in range(200):
        base, true = turned(), turned()

        def seen(g, base=base, true=true):
            """The base's geometry where the true pose puts the part's."""
            t, r = kpose.compose(kpose.inverse(base), true)
            return geom.add(geom.matvec(r, g.point), t), geom.matvec(r, g.direction)

        face = plane((3, 4, 5), [rng.uniform(-1, 1) for _ in range(3)])
        bore = axis([rng.uniform(-9, 9) for _ in range(3)], [rng.uniform(-1, 1) for _ in range(3)])
        p, n = seen(face)
        q, d = seen(bore)
        links = [
            Link("part", "base", "touch", (face,), (plane(p, geom.scale(n, -1)),)),
            Link("part", "base", "align", (bore,), (axis(q, d),), "same"),
        ]
        placed(links, base=base)


def test_half_a_turn_when_two_faces_look_the_same_way():
    t, r = placed([Link("part", "base", "touch", (plane((0, 0, 10), (0, 0, 1)),),
                        (plane((0, 0, 10), (0, 0, 1)),))])  # fmt: skip
    assert t == pytest.approx([0, 0, 20]) and abs(r[0][0]) == pytest.approx(1)
    assert r[2][2] == pytest.approx(RX180[2][2])
