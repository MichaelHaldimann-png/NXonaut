"""How an assembly comes apart, on boxes, bores and pins (NX-free)."""

import itertools

import pytest

from nx_mcp.domains.assembly import spread
from nx_mcp.domains.assembly.spread import Face, Shape


def block(low, high, skip=()):
    """The six faces of a box (without those of the normals in ``skip``)."""
    out = []
    for i, sign in itertools.product(range(3), (1.0, -1.0)):
        way = tuple(sign if k == i else 0.0 for k in range(3))
        if way in skip:
            continue
        a, b = list(low), list(high)
        a[i] = b[i] = high[i] if sign > 0 else low[i]
        out.append(Face("plane", tuple(a), way, (*a, *b)))
    return out


def cylinder(x, y, low, high, radius, hole=False):
    box = (x - radius, y - radius, low, x + radius, y + radius, high)
    return Face("cylinder", (x, y, low), (0.0, 0.0, 1.0), box, radius, hole)


def cylinder_x(a, b, z, radius, hole=False):
    """A shaft, or a bore, along x between ``a`` and ``b``."""
    low, high = min(a, b), max(a, b)
    box = (low, -radius, z - radius, high, radius, z + radius)
    return Face("cylinder", (low, 0, z), (1.0, 0.0, 0.0), box, radius, hole)


def disc(x, y, z, radius, up):
    box = (x - radius, y - radius, z, x + radius, y + radius, z)
    return Face("plane", (x, y, z), (0.0, 0.0, 1.0 if up else -1.0), box)


def shape(key, *faces, twin=None):
    boxes = [f.box for f in faces]
    box = tuple([min(b[i] for b in boxes) for i in range(3)]
                + [max(b[i] for b in boxes) for i in range(3, 6)])  # fmt: skip
    return Shape(key, box, tuple(faces), twin)


def screw(key, x, y, seat, length=20, r=3):
    """A cap screw whose head sits on z = ``seat`` and whose shank goes down."""
    return shape(key, cylinder(x, y, seat, seat + 2 * r, 1.6 * r), cylinder(x, y, seat - length,
                 seat, r), disc(x, y, seat + 2 * r, 1.6 * r, True), disc(x, y, seat, 1.6 * r, False),
                 disc(x, y, seat - length, r, False), twin="screw")  # fmt: skip


def plate(key, low, high, holes=(), r=3.2):
    return shape(key, *block(low, high),
                 *(cylinder(x, y, low[2], high[2], r, True) for x, y in holes))  # fmt: skip


HOLES = [(-20, 0), (20, 0)]


def apart(shapes, offsets):
    """No two exploded boxes overlap."""
    moved = [[s.box[i] + offsets[s.key][i % 3] for i in range(6)] for s in shapes]
    return all(any(a[i] >= b[i + 3] - 1e-6 or b[i] >= a[i + 3] - 1e-6 for i in range(3))
               for a, b in itertools.combinations(moved, 2))  # fmt: skip


def stack():
    return [plate("base", (-50, -30, 0), (50, 30, 20), HOLES),
            plate("cover", (-30, -10, 20), (30, 10, 30), HOLES),
            screw("s1", -20, 0, 30), screw("s2", 20, 0, 30)]  # fmt: skip


def test_screws_leave_along_their_axis_then_what_they_held():
    shapes = stack()
    plan = spread.plan(shapes)
    assert plan.order[:2] == ["base", "cover"] and not plan.loose
    assert plan.offsets["base"] == [0, 0, 0]
    x, y, up = plan.offsets["cover"]
    assert (x, y) == (0, 0) and up > 0
    assert plan.offsets["s1"] == plan.offsets["s2"]  # side by side
    assert plan.offsets["s1"][:2] == [0, 0] and plan.offsets["s1"][2] > up
    assert apart(shapes, plan.offsets)
    wide = spread.plan(shapes, spread=3.0)
    assert wide.offsets["cover"][2] == pytest.approx(3 * up)


def test_the_held_part_stays_and_the_rest_leaves_it():
    plan = spread.plan(stack(), "cover")
    assert plan.offsets["cover"] == [0, 0, 0] and plan.order[0] == "cover"
    assert plan.offsets["base"][2] < 0 < plan.offsets["s1"][2] and not plan.loose


def test_a_pin_leaves_its_blind_hole_only_the_open_way():
    base = shape("base", *block((-50, -30, 0), (50, 30, 40)), cylinder(0, 0, 10, 40, 5, True),
                 disc(0, 0, 10, 5, True))  # fmt: skip
    pin = shape("pin", cylinder(0, 0, 10, 60, 5), disc(0, 0, 60, 5, True), disc(0, 0, 10, 5, False))
    parting = spread._Parting([base, pin])
    free = [w for w in parting.ways("pin") if not parting.blocks("base", "pin", w)]
    assert free == [(0.0, 0.0, 1.0)]
    plan = spread.plan([base, pin])
    assert plan.offsets["pin"][2] > 0 and not plan.loose


def test_a_half_bore_lets_the_shaft_out_of_its_open_side():
    half = Face("cylinder", (0, 0, 0), (0.0, 1.0, 0.0), (-10, -30, -10, 10, 30, 0), 10, True)
    lower = shape("lower", *block((-40, -30, -30), (40, 30, 0)), half)
    shaft = shape("shaft", Face("cylinder", (0, 0, 0), (0.0, 1.0, 0.0),
                                (-10, -60, -10, 10, 60, 10), 10),
                  *block((-10, -60, -10), (10, 60, 10))[2:4])  # fmt: skip
    parting = spread._Parting([lower, shaft])
    blocked = {w for w in parting.ways("shaft") if parting.blocks("lower", "shaft", w)}
    assert (0.0, 0.0, -1.0) in blocked and (1.0, 0.0, 0.0) in blocked
    assert (0.0, 0.0, 1.0) not in blocked and (0.0, 1.0, 0.0) not in blocked


def test_a_group_leaves_together_and_is_then_taken_apart():
    """A sleeve between two collars of a two-part shaft in a tight slot: nothing leaves alone."""
    slot = shape("slot", *block((-60, -60, -10), (60, 60, 0)))
    # Two hooked blocks, each over the other: they only lift together.
    a = shape("a", *block((-20, -10, 0), (0, 10, 10)), *block((0, -10, 0), (10, 10, 4)))
    b = shape("b", *block((0, -10, 6), (10, 10, 10)), *block((10, -10, 0), (30, 10, 10)))
    plan = spread.plan([slot, a, b], "slot")
    assert set(plan.order) == {"slot", "a", "b"}
    assert plan.offsets["a"] != plan.offsets["b"]


def test_both_ends_of_a_shaft_leave_to_their_own_side():
    """A stepped shaft goes out to +x with one collar; the other collar and its cap stay off
    its way and leave to -x."""
    way = (1.0, 0.0, 0.0)

    def tube(x0, x1, r, hole=False):
        return Face("cylinder", (x0, 0, 0), way, (x0, -r, -r, x1, r, r), r, hole)

    def end(x, r, sign):
        return Face("plane", (x, 0, 0), (sign, 0.0, 0.0), (x, -r, -r, x, r, r))

    body = shape("body", *block((-30, -40, -40), (30, 40, 40)), tube(-30, 30, 20, True))
    shaft = shape("shaft", tube(-29, 40, 8), end(-29, 8, -1.0), end(40, 8, 1.0),
                  tube(-15, 15, 14), end(-15, 14, -1.0), end(15, 14, 1.0))  # fmt: skip
    left = shape("left", tube(-25, -15, 20), tube(-25, -15, 8, True),
                 end(-25, 20, -1.0), end(-15, 20, 1.0))  # fmt: skip
    cap = shape("cap", tube(-35, -30, 30), end(-35, 30, -1.0), end(-30, 30, 1.0),
                tube(-30, -25, 20), end(-25, 20, 1.0))  # fmt: skip
    shapes = [body, shaft, left, cap]
    plan = spread.plan(shapes, "body")
    x = {k: plan.offsets[k][0] for k in plan.offsets}
    assert x["shaft"] > 0 > x["left"] > x["cap"] and not plan.loose, x
    assert apart(shapes, plan.offsets)


def test_a_plate_under_several_parts_only_goes_down():
    """The drive leaves the case sideways; the plate that carries both does not go with it."""
    plate_ = plate("plate", (-40, -30, -5), (100, 30, 0))
    case = shape("case", *block((-30, -20, 0), (30, 20, 40)), cylinder_x(20, 30, 20, 6, True))
    drive = shape("drive", *block((30, -20, 0), (90, 20, 40)), cylinder_x(20, 30, 20, 6))
    shapes = [plate_, case, drive]
    plan = spread.plan(shapes, "case")
    assert plan.offsets["drive"][0] > 0
    x, y, z = plan.offsets["plate"]
    assert (x, y) == (0, 0) and z < 0, plan
    assert apart(shapes, plan.offsets)


def test_locked_parts_are_named_and_still_moved():
    """A ball in a closed box has no way out."""
    walls = [Face(f.kind, f.point, tuple(-v for v in f.way), f.box)
             for f in block((-20, -20, -20), (20, 20, 20))]  # fmt: skip
    case = shape("case", *block((-30, -30, -30), (30, 30, 30)), *walls)
    core = shape("core", *block((-18, -18, -18), (18, 18, 18)))
    plan = spread.plan([case, core], "case")
    assert plan.loose == ["core"] and any(plan.offsets["core"])
    assert apart([case, core], plan.offsets)


def test_parts_without_flat_or_round_faces_go_by_their_boxes():
    low = Shape("low", (-10, -10, 0, 10, 10, 5))
    top = Shape("top", (-8, -8, 5, 8, 8, 9))
    plan = spread.plan([low, top])
    assert plan.offsets["low"] == [0, 0, 0] and any(plan.offsets["top"]) and not plan.loose
    assert spread.plan([]).order == []
