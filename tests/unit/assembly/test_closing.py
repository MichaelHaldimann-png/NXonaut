"""Linkages that tie back to the frame (NX-free)."""

import math

import pytest

from nx_mcp.domains.assembly.closing import close_loops
from nx_mcp.domains.assembly.placing import Geo, Link, gap, place
from nx_mcp.kit import geom
from nx_mcp.kit import pose as kpose


def bar(x, z=0.0, up=1):
    """The end of a bar: its bore's axis and its face, in the bar's coordinates."""
    return (Geo("axis", (float(x), 0.0, 0.0), (0.0, 0.0, 1.0)),
            Geo("plane", (float(x), 0.0, float(z)), (0.0, 0.0, float(up))))  # fmt: skip


def hinge(a, xa, b, xb):
    """Two bars on one pin, the underside of ``a`` on the top (z 5) of ``b``."""
    (axis_a, face_a), (axis_b, face_b) = bar(xa, 0, -1), bar(xb, 5, 1)
    return [Link(a, b, "align_lock", (axis_a,), (axis_b,)),
            Link(a, b, "touch", (face_a,), (face_b,))]  # fmt: skip


def solved(links, names, movable):
    start = {n: ([0.0, 0.0, 0.0], kpose.identity()) for n in names}
    poses, _order = place(start, ["frame"], links)
    assert any(max(gap(k, poses[k.a], poses[k.b])) > 1e-3 for k in links)  # one by one: open
    out = close_loops(poses, movable, links)
    return out, max(max(gap(k, out[k.a], out[k.b])) for k in links)


def test_a_four_bar_linkage_closes_and_stays_in_its_planes():
    # crank and rocker on the frame, the coupler on both; all bars start in one line.
    links = [*hinge("crank", 0, "frame", 0), *hinge("rocker", 0, "frame", 100),
             *hinge("coupler", 0, "crank", 40), *hinge("coupler", 90, "rocker", 70)]  # fmt: skip
    names = ["frame", "crank", "rocker", "coupler"]
    out, worst = solved(links, names, names[1:])
    assert worst < 1e-6 and out["frame"][0] == [0, 0, 0]
    assert out["crank"][0][2] == pytest.approx(5) and out["coupler"][0][2] == pytest.approx(10)
    ends = [geom.add(geom.matvec(out[n][1], [x, 0, 0]), out[n][0])
            for n, x in (("crank", 40), ("rocker", 70))]  # fmt: skip
    assert math.dist(ends[0], ends[1]) == pytest.approx(90)


def test_a_slider_crank_and_two_loops_close():
    slide = Geo("axis", (0.0, 0.0, 0.0), (1.0, 0.0, 0.0))
    links = [*hinge("crank", 0, "frame", 0), *hinge("rod", 0, "crank", 30),
             *hinge("rod", 80, "slide", 0),
             Link("slide", "frame", "align_lock", (slide,), (Geo("axis", (0.0, 0.0, 5.0),
                                                                 (1.0, 0.0, 0.0)),)),
             # a second loop on the same crank
             *hinge("link", 0, "crank", -30), *hinge("arm", 0, "frame", -70),
             *hinge("link", 60, "arm", 45)]  # fmt: skip
    names = ["frame", "crank", "rod", "slide", "link", "arm"]
    _out, worst = solved(links, names, names[1:])
    assert worst < 1e-6


def test_a_loop_that_cannot_close_keeps_its_poses():
    links = [*hinge("crank", 0, "frame", 0), *hinge("rocker", 0, "frame", 500),
             *hinge("coupler", 0, "crank", 40), *hinge("coupler", 90, "rocker", 70)]  # fmt: skip
    names = ["frame", "crank", "rocker", "coupler"]
    start = {n: ([0.0, 0.0, 0.0], kpose.identity()) for n in names}
    poses, _order = place(start, ["frame"], links)
    assert close_loops(poses, names[1:], links) == poses
