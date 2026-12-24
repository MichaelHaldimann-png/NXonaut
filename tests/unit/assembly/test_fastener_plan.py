"""Which fastener fits (pure planning) and the modelling steps of the standard parts."""

import math

import pytest

from nx_mcp.core import catalogue
from nx_mcp.domains.assembly import fastener_parts, fastener_plan
from nx_mcp.domains.assembly import standard_parts as std
from nx_mcp.domains.assembly.fastener_plan import Layer, Refused, pieces, plan


def hole(owner, lo, hi, diameter, *, blind=False):
    """A hole from lo to hi; ``blind``: closed at the low end."""
    return Layer(owner, lo, hi, diameter, None if blind else f"{owner}-lo", f"{owner}-hi")


def test_two_clearance_plates_get_screw_two_washers_and_nut():
    top, bottom = hole(1, 10, 20, 9), hole(2, 0, 10, 9)
    joint = plan([top, bottom], top)
    # 20 clamped + 2 x 1.6 washers + 6.8 nut + 2 x 1.25 pitch = 32.5 -> 35
    assert (joint.size, joint.length, joint.up, joint.grip) == ("M8", 35, 1, 20)
    assert (joint.head_seat, joint.nut_seat) == (20, 0)
    assert pieces(joint, "ISO 4762") == [
        ("head_washer", "ISO 7089", None, 0.0), ("screw", "ISO 4762", 35.0, 1.6),
        ("nut_washer", "ISO 7089", None, 0.0), ("nut", "ISO 4032", None, 1.6),
    ]  # fmt: skip
    assert plan([top, bottom], bottom).up == -1  # the head is on the picked part
    assert plan([top, bottom], top, flip=True).up == -1
    bare = plan([top, bottom], top, washers="none")
    assert bare.length == 30 and [p[0] for p in pieces(bare, "ISO 4762")] == ["screw", "nut"]


def test_a_tapped_blind_hole_takes_the_screw_without_a_nut():
    plate, block = hole(1, 0, 10, 9), hole(2, -20, 0, 6.8, blind=True)
    for picked in (plate, block):
        joint = plan([plate, block], picked)
        assert joint.threaded and joint.up == 1 and joint.size == "M8"
        assert joint.length == 20 and joint.engagement == pytest.approx(8.4)
        assert [p[0] for p in pieces(joint, "ISO 4762")] == ["head_washer", "screw"]
    with pytest.raises(Refused) as error:
        plan([plate, block], plate, flip=True)
    assert error.value.field == "/flip"
    with pytest.raises(Refused) as error:  # it would hit the bottom
        plan([plate, block], plate, length=40)
    assert error.value.field == "/length"
    shallow = hole(2, -7, 0, 6.8, blind=True)
    with pytest.raises(Refused, match="No preferred length"):
        plan([plate, shallow], plate)


def test_a_counterbore_takes_the_socket_head_without_a_washer():
    bore, neck, plate = hole(1, 11.4, 20, 15), hole(1, 5, 11.4, 9), hole(2, 0, 5, 9)
    for picked in (bore, neck, plate):
        joint = plan([bore, neck, plate], picked)
        assert joint.size == "M8" and joint.head_seat == 11.4 and not joint.head_washer
        assert joint.nut_washer and joint.grip == pytest.approx(11.4)
    with pytest.raises(Refused, match="counterbore is too narrow"):
        plan([bore, neck, plate], neck, washers="both")


@pytest.mark.parametrize("size", fastener_plan.SIZES)
def test_every_size_is_read_from_its_clearance_and_tap_drill(size):
    d = float(size[1:])
    clear, tap = std.CLEARANCE[size], d - std.PITCH[size]
    a, b = hole(1, 0, 2 * d, clear), hole(2, -3 * d, 0, tap, blind=True)
    assert plan([a], a).size == size
    joint = plan([a, b], a)
    assert joint.size == size and joint.threaded and joint.engagement >= d
    c = hole(2, -d, 0, clear)
    assert not plan([a, c], a).threaded


def test_what_does_not_fit_is_refused_with_the_argument_to_change():
    odd = hole(1, 0, 10, 7.6)
    with pytest.raises(Refused, match="7.6"):
        plan([odd], odd)
    big = hole(1, 0, 10, 10.2)
    assert plan([big], big, size="M8").size == "M8"  # a chosen size takes a wide hole
    with pytest.raises(Refused) as error:
        plan([big], big, size="M12")
    assert error.value.field == "/size"
    blind = hole(1, 0, 10, 9, blind=True)
    with pytest.raises(Refused, match="no flat face for a nut"):
        plan([blind], blind)
    ok = hole(1, 0, 10, 9)
    with pytest.raises(Refused) as error:
        plan([ok], ok, length=12)
    assert error.value.field == "/length"


def test_only_holes_that_touch_are_clamped_and_split_faces_count_once():
    top, half, far = hole(1, 10, 20, 9), hole(1, 10, 20, 9), hole(2, -30, -20, 9)
    joint = plan([top, half, far], top)
    assert joint.grip == 10 and len(joint.core) == 1
    with pytest.raises(Refused, match="Two parts"):
        plan([top, hole(2, 0, 10, 9), hole(3, 0, 10, 9)], top)


# ---- the modelling steps ------------------------------------------------------------

CASES = [("ISO 4762", 30), ("ISO 4017", 30), ("ISO 4032", None), ("ISO 7089", None)]


def _refs(value, n):
    """Step arguments with ``$k...`` placeholders replaced; each names an earlier step."""
    if isinstance(value, dict):
        return {k: _refs(v, n) for k, v in value.items()}
    if isinstance(value, list):
        return [_refs(v, n) for v in value]
    if isinstance(value, str) and value.startswith("$"):
        index, path = value[1:].split(".", 1)
        assert int(index) < n, value
        kind = path.split(".")[1].rstrip("s")
        return {"sketch": "s:1", "curve": "c:1", "bodie": "b:1"}[kind]
    return value


@pytest.mark.parametrize(("standard", "length"), CASES)
@pytest.mark.parametrize("size", ["M3", "M8", "M20"])
def test_the_steps_are_valid_batchable_calls(standard, length, size):
    steps = fastener_parts.steps(standard, size, length)
    for n, step in enumerate(steps):
        spec = catalogue.get(step["tool"])
        assert spec is not None and spec.batchable, step["tool"]
        spec.check(_refs(step["arguments"], n))
    assert steps[-1]["tool"] == "nx_create_reference_set"


@pytest.mark.parametrize(("standard", "length"), CASES)
@pytest.mark.parametrize("size", fastener_plan.SIZES)
def test_dimensions_drive_every_position_and_agree_with_the_drawn_curves(standard, length, size):
    """Each sketch has as many constraints and dimensions as degrees of freedom, and every
    formula gives the coordinate the curve was drawn at."""
    values, curves, seen = {}, {}, 0
    steps = fastener_parts.steps(standard, size, length)
    dof = {}
    for n, step in enumerate(steps):
        a = step["arguments"]
        if step["tool"] == "nx_set_expression":
            values[a["name"]] = float(a["formula"])
        if "curves" in a:
            row, sketch = 0, a.get("sketch", f"${n}.data.sketch")
            # nx_create_sketch lists refs, nx_create_sketch_curves rows that hold one (live)
            end = ".curve" if step["tool"] == "nx_create_sketch_curves" else ""
            for c in a["curves"]:
                if c["type"] == "circle":
                    curves[f"${n}.data.curves.{row}{end}"] = ([0, 0], c["diameter"])
                    dof[sketch] = dof.get(sketch, 0) + 3
                    row += 1
                else:
                    for p in c["points"]:
                        curves[f"${n}.data.curves.{row}{end}"] = (p, None)
                        row += 1
                    dof[sketch] = dof.get(sketch, 0) + 2 * len(c["points"])
        for c in a.get("constraints", ()):
            dof[a["sketch"]] -= {"fixed": 2, "concentric": 2}.get(c["type"], 1)
        for d in a.get("dimensions", ()):
            seen += 1
            dof[a["sketch"]] -= 1
            want = eval(d["value"], {"__builtins__": {}}, values)  # noqa: S307 - our formulas
            if d["kind"] == "diameter":
                got = curves[d["first"]][1]
            else:
                axis = 0 if d["kind"] == "horizontal" else 1
                p, q = (curves[d[k]["curve"]][0] for k in ("first", "second"))
                got = abs(p[axis] - q[axis])
            assert got == pytest.approx(want, abs=1e-6), d
            assert len(d["value"]) <= 40
    assert seen and set(dof.values()) == {0}


def test_part_names_are_file_names():
    assert std.part_name("ISO 4762", "M8", 30) == "iso4762_m8x30"
    assert std.part_name("ISO 4762", "M3", 12.5) == "iso4762_m3x12_5"
    assert std.part_name("ISO 7089", "M8", None) == "iso7089_m8"
    assert math.isclose(fastener_plan.head_size("ISO 4017", "M8"), 15.011)
