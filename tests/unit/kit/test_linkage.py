"""Followers of a driven group, computed from the constraints (NX-free)."""

import math

import pytest

from nx_mcp.kit import geom, linkage
from nx_mcp.kit import pose as kpose
from nx_mcp.kit.placing import Geo

Z = (0.0, 0.0, 1.0)
ORIGIN = [0.0, 0.0, 0.0]


def rz(angle, at=(0, 0, 0)):
    return [float(v) for v in at], kpose.axis_rotation([0, 0, 1], angle)


def tie(kind, a, ga, b, gb, poses, **how):
    links = linkage.from_geometry(kind, a, ga, b, gb, poses, **how)
    return linkage.Tie(f"{kind} {a} {b}", links)


def pin(x):
    return Geo("axis", (float(x), 0.0, 0.0), Z)


def face(way):
    return Geo("plane", (0.0, 0.0, 0.0), (0.0, 0.0, float(way)))


def hinge(a, xa, b, xb, poses):
    return [tie("align", a, pin(xa), b, pin(xb), poses),
            tie("touch", a, face(-1), b, face(1), poses)]  # fmt: skip


def chain(ties, poses, followers):
    return linkage.Chain(ties, ["crank"], followers, poses,
                         lambda key, v: kpose.rotate_about(poses[key], ORIGIN, Z, v))  # fmt: skip


def turned(pose):
    return math.degrees(math.atan2(pose[1][1][0], pose[1][0][0]))


def test_a_parallelogram_keeps_its_way_through_both_dead_points():
    poses = {"frame": rz(0), "crank": rz(0), "rod": rz(0, (40, 0, 0)), "arm": rz(0, (100, 0, 0))}
    ties = [*hinge("rod", 0, "crank", 40, poses), *hinge("rod", 100, "arm", 40, poses),
            *hinge("arm", 0, "frame", 100, poses)]  # fmt: skip
    moving = chain(ties, poses, ["rod", "arm"])
    for value in range(30, 361, 30):
        assert moving.go(float(value)) == []
        off = (turned(moving.poses["arm"]) - value) % 360
        assert min(off, 360 - off) < 1e-3
        assert abs(turned(moving.poses["rod"])) < 1e-3


def test_what_is_locked_or_bonded_to_the_crank_turns_with_it():
    poses = {"frame": rz(0), "crank": rz(0), "screw": rz(20, (30, 0, 5)), "tag": rz(-10, (9, 9, 0))}
    ties = [tie("align_lock", "screw", pin(0), "crank", pin(30), poses),
            linkage.Tie("bond", linkage._frozen("tag", "crank", poses))]  # fmt: skip
    moving = chain(ties, poses, ["screw", "tag"])
    assert moving.go(90.0) == []
    assert turned(moving.poses["screw"]) == pytest.approx(110)
    assert moving.poses["screw"][0] == pytest.approx([0, 30, 5])
    assert moving.poses["tag"][0] == pytest.approx([-9, 9, 0])
    assert turned(moving.poses["tag"]) == pytest.approx(80)


def test_a_constraint_that_holds_the_crank_stops_it_and_nothing_moves():
    poses = {"frame": rz(0), "crank": rz(0), "screw": rz(0, (30, 0, 0))}
    side = Geo("plane", (0.0, 0.0, 0.0), (0.0, 1.0, 0.0))
    ties = [*hinge("screw", 0, "crank", 30, poses),
            tie("angle", "crank", side, "frame", side, poses, driven=True)]  # fmt: skip
    moving = chain(ties, poses, ["screw"])
    assert moving.go(30.0) == ["angle crank frame"]
    assert moving.value == 0 and moving.poses == poses


def test_a_distance_takes_its_side_from_the_pose():
    poses = {"frame": rz(0), "crank": rz(0), "slide": rz(0, (0, 0, 7))}
    for way in (1, -1):
        (link,) = linkage.from_geometry(
            "distance", "slide", face(way), "frame", face(1), poses
        )  # fmt: skip
        assert not linkage._missed([link], poses)
        assert linkage._missed([link], {**poses, "slide": rz(0, (0, 0, 6))})


@pytest.mark.parametrize("kind, a, b", [("touch", pin(0), face(1)), ("center_1_2", pin(0), pin(0)),
                                        ("angle", face(1), face(1)),
                                        ("touch", Geo("other", (0, 0, 0), Z), face(1))])  # fmt: skip
def test_a_constraint_without_a_computed_form_is_left_to_nx(kind, a, b):
    poses = {"x": rz(0), "y": rz(0)}
    assert linkage.from_geometry(kind, "x", a, "y", b, poses) is None


def test_the_rounding_of_many_steps_does_not_add_up():
    before, now = rz(0), rz(5, (1, 0, 0))
    for _ in range(400):
        before, now = now, linkage._onward(before, now)
    r = now[1]
    assert geom.matmul(r, geom.transpose(r))[0] == pytest.approx([1, 0, 0], abs=1e-12)
