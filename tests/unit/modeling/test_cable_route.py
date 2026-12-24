"""The cable centreline (pure geometry): tangent, never tighter than asked, exact length."""

import math
import random

import pytest

from nx_mcp.domains.modeling import cable_route as cr
from nx_mcp.kit import geom


def tangents(piece):
    if isinstance(piece, cr.Line):
        d = geom.unit(geom.sub(piece.end, piece.start))
        return d, d
    c, s = math.cos(piece.turn), math.sin(piece.turn)
    return piece.y, geom.add(geom.scale(piece.x, -s), geom.scale(piece.y, c))


def check(pieces, stops, radius, straight):
    """Joined, tangent, one radius; the directions are met with their straight runs."""
    assert geom.dist(pieces[0].start, stops[0][0]) < 1e-5
    assert geom.dist(pieces[-1].end, stops[-1][0]) < 1e-5
    for a, b in zip(pieces, pieces[1:], strict=False):
        assert geom.dist(a.end, b.start) < 1e-5
        assert geom.dist(tangents(a)[1], tangents(b)[0]) < 1e-5
    assert all(p.radius == radius for p in pieces if isinstance(p, cr.Bend))
    for i, (p, d) in enumerate(stops):
        if d is None:
            continue
        run = [
            q
            for q in pieces
            if isinstance(q, cr.Line)
            and geom.norm(geom.cross(geom.sub(q.start, p), d)) < 1e-5
            and geom.norm(geom.cross(geom.sub(q.end, p), d)) < 1e-5
        ]
        sides = (i > 0) + (i < len(stops) - 1)
        assert sum(q.length for q in run) >= sides * straight - 1e-4


def test_a_straight_cable_is_one_line():
    pieces = cr.plan([([0, 0, 0], None), ([100, 0, 0], None)], 10)
    assert len(pieces) == 1 and cr.length(pieces) == 100
    # Directions along the line add nothing.
    x = [1.0, 0.0, 0.0]
    pieces = cr.plan([([0, 0, 0], x), ([100, 0, 0], x)], 10, 5)
    assert len(pieces) == 1 and cr.length(pieces) == pytest.approx(100)


def test_a_corner_is_rounded_with_the_closed_form_length():
    pieces = cr.plan([([0, 0, 0], None), ([100, 0, 0], None), ([100, 50, 0], None)], 10)
    assert [type(p).__name__ for p in pieces] == ["Line", "Bend", "Line"]
    assert cr.length(pieces) == pytest.approx(150 - 20 + math.pi / 2 * 10)
    assert pieces[1].center == pytest.approx([90, 10, 0]) and pieces[1].stop == 1


def test_two_sockets_facing_up_make_a_symmetric_arch():
    stops = [([0, 0, 0], [0, 0, 1.0]), ([200, 0, 0], [0, 0, -1.0])]
    pieces = cr.plan(stops, 27, 6)
    check(pieces, stops, 27, 6)
    # Up 6, quarter bend, across, quarter bend, down 6.
    assert cr.length(pieces) == pytest.approx(12 + 27 * math.pi + (200 - 54))


def test_a_clip_is_passed_straight_through_whatever_the_sign_of_its_axis():
    ends = ([0, 0, 0], None), ([200, 0, 0], None)
    for sign in (1.0, -1.0):
        clip = ([100, 60, 0], [sign, 0, 0])
        pieces = cr.plan([ends[0], clip, ends[1]], 20, 5)
        check(pieces, [ends[0], clip, ends[1]], 20, 5)
        assert min(geom.dist(p.start, [100, 60, 0]) for p in pieces) < 60


def test_too_tight_says_where_and_what_would_fit():
    with pytest.raises(cr.RouteError) as error:
        cr.plan([([0, 0, 0], None), ([20, 0, 0], None), ([20, 100, 0], None)], 30)
    assert error.value.stop == 1 and error.value.radius == pytest.approx(20)
    # A U-turn between sockets nearer than two radii.
    with pytest.raises(cr.RouteError):
        cr.plan([([0, 0, 0], [0, 0, 1.0]), ([20, 0, 0], [0, 0, -1.0])], 30)
    with pytest.raises(cr.RouteError, match="back on itself"):
        cr.plan([([0, 0, 0], None), ([50, 0, 0], None), ([10, 0, 0], None)], 5)


def test_random_routes_are_tangent_and_never_tighter():
    rng = random.Random(4)
    solved = 0
    for _ in range(400):
        count = rng.randint(2, 5)
        stops = []
        for i in range(count):
            p = [i * 150 + rng.uniform(-40, 40), rng.uniform(-80, 80), rng.uniform(-80, 80)]
            d = geom.unit([rng.uniform(-0.2, 1), rng.uniform(-1, 1), rng.uniform(-1, 1)])
            stops.append((p, d if rng.random() < 0.6 else None))
        try:
            pieces = cr.plan(stops, 15, 6)
        except cr.RouteError:
            continue
        solved += 1
        check(pieces, stops, 15, 6)
        assert cr.length(pieces) >= geom.dist(stops[0][0], stops[-1][0]) - 1e-6
    assert solved > 250


def test_near_box_never_misses_a_box_at_the_arc():
    pieces = cr.plan([([0, 0, 0], None), ([100, 0, 0], None), ([100, 100, 0], None)], 50)
    bend = next(p for p in pieces if isinstance(p, cr.Bend))
    for i in range(33):
        p = bend.at(bend.turn * i / 32)
        assert cr.near_box([bend], p, p, 0.0)
    assert not cr.near_box(pieces, [0, 60, 0], [20, 80, 0], 3)
