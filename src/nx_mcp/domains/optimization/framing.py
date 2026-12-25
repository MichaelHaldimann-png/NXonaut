"""Where the FEM pictures look from and how the body fills them (NX-free).

The stress picture looks from the corner direction (``±x ±y ±z``) that shows the
maximum and the supports; a point counts as seen when it lies on the side of the body
that faces the camera, and looking from above wins a tie. The setup picture looks from a
corner that sees every support and load, or else across the span between them (NX draws
the symbols outwards from their faces, so both ends' symbols stand out from the side).

NX exports the whole graphics window at its own pixel size, and that window is often
much wider than the body. So the export takes a 16:9 region from the window's left edge,
where NX's legend and result header sit, and the view puts the body in the rest of that
region. The pixels per model unit come from ``Fit``: a fitted view shows the body's
projected box edge to edge in the tighter direction.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass

from nx_mcp.kit import geom

Vec = tuple[float, float, float]

ASPECT = 16 / 9  # of the exported region
LEGEND = 0.20  # of the window height: NX's legend at the left edge
HEADER = 0.17  # of the window height: NX's result header at the top
MARGIN = 0.04  # of the window height, right and bottom
ROOM = 0.85  # of the free area the body may fill: room for the drawn deformation


def _normed(v) -> Vec:
    x, y, z = geom.unit(v)
    return (x, y, z)


def _offsets(box, points):
    """Points relative to the body's centre, in half body sizes (a long bar's end faces
    count as much as its sides)."""
    low, high = box
    centre = [(a + b) / 2 for a, b in zip(low, high, strict=True)]
    half = [max((b - a) / 2, 1e-9) for a, b in zip(low, high, strict=True)]
    return [[(p - c) / h for p, c, h in zip(pt, centre, half, strict=True)] for pt in points]


def _seen(offset, v) -> bool:
    """A point is seen when it lies on the camera side of the body's centre."""
    return geom.dot(offset, v) > 0.05


def direction(box, spots: list[tuple[Vec, float]]) -> Vec:
    """The corner direction (towards the camera) that sees most of the weighted ``spots``."""
    offsets = _offsets(box, [p for p, _w in spots])
    best, chosen = None, None
    for signs in itertools.product((1, -1), repeat=3):
        v = _normed(signs)
        score = sum(w for o, (_p, w) in zip(offsets, spots, strict=True) if _seen(o, v))
        key = (score, signs[2] > 0)  # from above when nothing else decides
        if best is None or key > best:
            best, chosen = key, v
    assert chosen is not None
    return chosen


def broadside(box, supports: list[Vec], loads: list[Vec]) -> Vec:
    """The setup picture's direction: a corner that sees every support and load, or else
    across the span from support to load, from above and a little towards the loads, so
    the symbols at both ends stand out (a bar's end faces look away from each other)."""
    spots = [(p, 1.0) for p in loads] + [(p, 0.8) for p in supports]
    v = direction(box, spots)
    offsets = _offsets(box, [p for p, _w in spots])
    if all(_seen(o, v) for o in offsets) or not supports or not loads:
        return v

    def middle(points):
        return [sum(c) / len(points) for c in zip(*points, strict=True)]

    span = [a - b for a, b in zip(middle(loads), middle(supports), strict=True)]
    side = geom.cross((0.0, 0.0, 1.0), span)
    if geom.dot(side, side) < 1e-12:  # the span is vertical: the corner it is
        return v
    side = _normed(side)
    if geom.dot(side, v) < 0:  # the side the corner looked from
        side = (-side[0], -side[1], -side[2])
    along = _normed(span)
    return _normed([s + 0.5 * u + 0.25 * a for s, u, a in zip(side, (0, 0, 1), along, strict=True)])


def axes(towards: Vec) -> tuple[Vec, Vec, Vec]:
    """The view's x (right), y (up) and z (towards the camera), absolute z kept up."""
    z = _normed(towards)
    up = (0.0, 0.0, 1.0) if abs(z[2]) < 0.99 else (0.0, 1.0, 0.0)
    x = _normed(geom.cross(up, z))
    return x, _normed(geom.cross(z, x)), z


@dataclass(frozen=True)
class Layout:
    scale: float  # the view scale to set
    origin: Vec  # the view origin to set (absolute)
    region: tuple[int, int] | None  # (width, height) from the top left, or the whole window


def layout(box, view_axes, fitted_scale: float, window: tuple[int, int]) -> Layout:
    """Scale and origin that put the body in the free part of a 16:9 region of the window.

    ``fitted_scale`` is the view's scale right after ``Fit`` in this direction.
    """
    low, high = box
    x, y, _ = view_axes
    corners = list(itertools.product(*zip(low, high, strict=True)))
    us = [geom.dot(c, x) for c in corners]
    vs = [geom.dot(c, y) for c in corners]
    w, h = max(max(us) - min(us), 1e-9), max(max(vs) - min(vs), 1e-9)
    width, height = window
    fitted = min(width / w, height / h)  # pixels per model unit after Fit
    region_w = min(width, round(height * ASPECT))
    free_w = region_w - (LEGEND + MARGIN) * height
    free_h = (1 - HEADER - MARGIN) * height
    pixels = ROOM * min(free_w / w, free_h / h)
    # the body's centre in pixels, and how far that is from the window's centre
    px = LEGEND * height + free_w / 2
    py = HEADER * height + free_h / 2
    dx, dy = (px - width / 2) / pixels, -(py - height / 2) / pixels
    centre = [(a + b) / 2 for a, b in zip(low, high, strict=True)]
    origin = tuple(c - dx * a - dy * b for c, a, b in zip(centre, x, y, strict=True))
    region = None if region_w >= width else (region_w, height)
    return Layout(fitted_scale * pixels / fitted, (origin[0], origin[1], origin[2]), region)
