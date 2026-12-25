"""Where the FEM pictures look from and how the body fills them (NX-free)."""

from __future__ import annotations

import math

from nx_mcp.domains.optimization import framing
from nx_mcp.kit import geom

BAR = ((0.0, 0.0, 0.0), (100.0, 20.0, 10.0))
ROOT, TIP = (0.0, 10.0, 5.0), (100.0, 10.0, 5.0)  # the end faces' centres


def dot(a, b):
    return sum(x * y for x, y in zip(a, b, strict=True))


def test_the_view_shows_the_support_and_then_the_maximum():
    v = framing.direction(BAR, [(ROOT, 1.0), (TIP, 0.8)])
    assert v[0] < 0 and v[2] > 0  # the end faces face away from each other: the support wins
    v = framing.direction(BAR, [((0.0, 20.0, 0.0), 2.0), (ROOT, 1.0)])
    assert v[0] < 0 and v[1] > 0  # the clamped end and the side the maximum sits on
    v = framing.direction(BAR, [])
    assert v[2] > 0  # nothing to show: from above


def test_the_view_axes_are_a_right_handed_frame_with_z_up():
    x, y, z = framing.axes(framing._normed((-1, 1, 1)))
    for a in (x, y, z):
        assert math.isclose(dot(a, a), 1.0)
    assert abs(dot(x, y)) < 1e-12 and abs(dot(y, z)) < 1e-12 and abs(dot(x, z)) < 1e-12
    assert math.isclose(dot(geom.cross(x, y), z), 1.0)
    assert x[2] == 0 and y[2] > 0  # horizontal x, up is up
    x, y, z = framing.axes((0.0, 0.0, 1.0))  # straight down: no degenerate frame
    assert math.isclose(dot(geom.cross(x, y), z), 1.0)


def test_the_body_fills_the_free_part_of_a_16_9_region_beside_the_legend():
    window = (4638, 1773)
    view = framing.axes(framing._normed((-1, 1, 1)))
    plan = framing.layout(BAR, view, 2.0, window)
    assert plan.region == (3152, 1773)
    x, y, _ = view
    corners = [(a, b, c) for a in (0, 100) for b in (0, 20) for c in (0, 10)]
    w = max(dot(p, x) for p in corners) - min(dot(p, x) for p in corners)
    h = max(dot(p, y) for p in corners) - min(dot(p, y) for p in corners)
    fitted = min(window[0] / w, window[1] / h)
    pixels = fitted * plan.scale / 2.0  # the view scale is proportional to pixels per mm

    def to_pixel(point):  # the view origin sits at the window's centre
        d = [p - o for p, o in zip(point, plan.origin, strict=True)]
        return window[0] / 2 + dot(d, x) * pixels, window[1] / 2 - dot(d, y) * pixels

    us, vs = zip(*(to_pixel(p) for p in corners), strict=True)
    legend, header = 0.20 * 1773, 0.17 * 1773
    assert min(us) > legend and max(us) < 3152  # right of the legend, inside the region
    assert min(vs) > header and max(vs) < 1773  # under the header
    assert max(us) - min(us) > 0.6 * (3152 - legend) or max(vs) - min(vs) > 0.6 * 1773


def test_a_narrow_window_is_exported_whole():
    plan = framing.layout(BAR, framing.axes(framing._normed((1, -1, 1))), 1.0, (1600, 1200))
    assert plan.region is None


def test_the_setup_picture_looks_across_the_span_when_no_corner_sees_both_ends():
    v = framing.broadside(BAR, [ROOT], [TIP])
    assert abs(v[1]) > abs(v[0]) and v[2] > 0  # from the side, from above
    assert v[0] > 0  # a little towards the loaded end
    down = framing.broadside(BAR, [(50.0, 10.0, 0.0)], [(50.0, 10.0, 10.0)])
    assert down == framing.direction(BAR, [((50.0, 10.0, 10.0), 1.0), ((50.0, 10.0, 0.0), 0.8)])
    side = framing.broadside(BAR, [(50.0, 0.0, 5.0)], [(100.0, 10.0, 5.0)])
    assert side == framing.direction(BAR, [((100.0, 10.0, 5.0), 1.0), ((50.0, 0.0, 5.0), 0.8)])
