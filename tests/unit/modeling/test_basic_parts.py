"""nx_create_basic_part: the plans (sketches solved, volumes) and the tool on the fake NX."""

import math

import pytest

from nx_mcp.core import catalogue, kernel
from nx_mcp.domains.modeling import basic_part_plans as plans
from nx_mcp.domains.modeling import basic_parts, common
from tests.kit import run
from tests.kit.sketch_solver import Sketch
from tests.unit.sketch.fakes import sketch_nx

GEAR = {"module": 2.0, "teeth": 30, "width": 20.0, "bore": 20.0}
CHAIN = {"chain": "08B", "teeth": 17, "bore": 20.0}
PULLEY = {"profile": "SPA", "datum_diameter": 125.0, "bore": 28.0, "grooves": 2}
BLOCK = {"bearing_outer": 47.0, "bearing_width": 14.0}
HUB = {"hub_diameter": 45.0, "hub_length": 15.0}


def sketches(plan):
    return [s["arguments"] for s in plan.steps if s["tool"] == "nx_create_sketch"]


def values(plan):
    return {plan.prefix + name: value for name, value in plan.number.items()}


@pytest.mark.parametrize(
    "kind, sizes, edited",
    [
        ("spur_gear", GEAR, {**GEAR, "teeth": 45, "module": 2.5, "width": 30.0}),
        ("spur_gear", {**GEAR, "teeth": 12, "bore": 10.0}, {**GEAR, "teeth": 17, "bore": 10.0}),
        ("spur_gear", {**GEAR, **HUB}, {**GEAR, **HUB, "hub_length": 25.0}),
        ("spur_gear", {**GEAR, "teeth": 200}, {**GEAR, "teeth": 150}),
        ("sprocket", CHAIN, {**CHAIN, "teeth": 25}),
        ("sprocket", {**CHAIN, "chain": "16B", "teeth": 9}, {**CHAIN, "chain": "16B"}),
        ("pulley", PULLEY, {**PULLEY, "datum_diameter": 160.0}),
        ("pulley", {**PULLEY, "profile": "SPZ", "datum_diameter": 63.0, "grooves": 1}, None),
        ("bearing_block", BLOCK, {**BLOCK, "center_height": 60.0, "bolt_spacing": 120.0}),
        ("bearing_block", {"bearing_outer": 110.0, "bearing_width": 27.0}, None),
    ],
)
def test_every_sketch_is_exactly_constrained_and_follows_an_edit(kind, sizes, edited):
    plan = plans.plan(kind, sizes)
    after = plans.plan(kind, edited or sizes)
    for drawn, wanted in zip(sketches(plan), sketches(after), strict=True):
        sketch = Sketch(drawn)
        assert sketch.solve(values(plan)) < 1e-6, drawn["name"]  # drawn where it is dimensioned
        for k in range(1, 5):  # an edit moves the curves to where a new part has them
            now, then = values(plan), values(after)
            sketch.solve({n: now[n] + (then[n] - now[n]) * k / 4 for n in now})
        assert sketch.x == pytest.approx(Sketch(wanted).x, abs=1e-6), drawn["name"]


def test_an_edited_size_reaches_everything_derived_from_it():
    """The formulas NX gets are the ones the numbers come from: no size is a bare number."""
    for kind, sizes in (("spur_gear", GEAR), ("sprocket", CHAIN), ("pulley", PULLEY),
                        ("bearing_block", BLOCK)):  # fmt: skip
        plan = plans.plan(kind, sizes)
        for name, formula, _units in plan.expressions:
            assert (name in plan.driving) == formula.replace(".", "").isdigit(), (name, formula)
        for sketch in sketches(plan):
            assert all(d["value"] in values(plan) for d in sketch["dimensions"])


def test_gear_flanks_follow_the_involute():
    for teeth in (12, 17, 30, 80):
        plan = plans.plan("spur_gear", {**GEAR, "module": 1.0, "teeth": teeth, "bore": 5.0})
        base, gap = plan["base_radius"], plan["gap"]
        for i in range(2):
            p = [(plan[f"flank_x{k}"], plan[f"flank_y{k}"]) for k in (i, i + 1)]
            r = plan[f"flank_r{i + 1}"]
            centre, _, _ = plans._arc_between(*p, r)
            for k in range(21):
                roll = plan[f"roll{i}"] + (plan[f"roll{i + 1}"] - plan[f"roll{i}"]) * k / 20
                a = gap + roll
                x = base * (math.cos(a) + roll * math.sin(a))
                y = base * (math.sin(a) - roll * math.cos(a))
                assert abs(math.dist((x, y), centre) - r) < 0.0065  # mm per mm of module
        # tooth and space share the pitch circle, less the backlash
        at = math.sqrt((plan["pitch_radius"] / base) ** 2 - 1)
        space = 2 * plan["pitch_radius"] * (gap + at - math.atan(at))
        assert space == pytest.approx(math.pi / 2 + 0.04, abs=1e-9)


def test_volumes():
    """Against the same steps built with a CAD kernel (OpenCASCADE, 2026-12-24)."""
    for kind, sizes, volume in (
        ("spur_gear", {**GEAR, "hub_diameter": 40.0, "hub_length": 12.0}, 60819.9),
        ("spur_gear", {"module": 3.0, "teeth": 12, "width": 20.0, "bore": 12.0}, 17222.8),
        ("sprocket", {**CHAIN, "hub_diameter": 50.0, "hub_length": 20.0}, 54530.6),
        ("pulley", {**PULLEY, "hub_diameter": 60.0, "hub_length": 15.0}, 395117.1),
        ("bearing_block", BLOCK, 69299.5),
    ):
        assert plans.plan(kind, sizes).volume == pytest.approx(volume, rel=2e-4), kind


def test_known_sizes():
    gear = plans.plan("spur_gear", GEAR)
    assert (gear.facts["pitch_diameter"], gear.facts["tip_diameter"]) == (60, 64)
    wheel = plans.plan("sprocket", CHAIN)
    assert wheel.facts["pitch_diameter"] == pytest.approx(12.7 / math.sin(math.pi / 17))
    assert wheel["root_diameter"] == pytest.approx(wheel.facts["pitch_diameter"] - 1.01 * 8.51)
    for profile, rim in (("SPZ", 9.7), ("SPA", 12.7), ("SPB", 16.3), ("SPC", 22.0)):
        pulley = plans.plan("pulley", {**PULLEY, "profile": profile, "datum_diameter": 315.0})
        wide = plans.GROOVES[profile][0] + 2 * pulley["rim_height"] * math.tan(math.radians(17))
        assert wide == pytest.approx(rim, abs=0.25)  # DIN 2211: b1 at the rim
    assert plans.plan("pulley", PULLEY)["groove_angle"] == 38
    assert plans.plan("pulley", {**PULLEY, "datum_diameter": 118.0})["groove_angle"] == 34


@pytest.mark.parametrize(
    "kind, sizes, field",
    [
        ("spur_gear", {**GEAR, "bore": 52.0}, "bore"),
        ("spur_gear", {**GEAR, "hub_diameter": 40.0}, "hub_length"),
        ("spur_gear", {**GEAR, "hub_diameter": 60.0, "hub_length": 10.0}, "hub_diameter"),
        ("spur_gear", {**GEAR, "width": 0.5}, "width"),
        ("spur_gear", {**GEAR, "pressure_angle": 40.0}, "pressure_angle"),
        ("spur_gear", {**GEAR, "backlash": 2.0}, "backlash"),
        ("pulley", {**PULLEY, "datum_diameter": 30.0}, "datum_diameter"),
        ("bearing_block", {**BLOCK, "center_height": 20.0}, "center_height"),
        ("bearing_block", {**BLOCK, "bolt_spacing": 60.0}, "bolt_spacing"),
    ],
)
def test_sizes_that_make_no_part_are_refused_before_nx(kind, sizes, field):
    nx = sketch_nx()
    marks = len(nx.undo_marks)
    bad = run(nx, "nx_create_basic_part", kind=kind, parameters=sizes)
    assert not bad.ok and bad.error["field"] == f"/parameters/{field}", bad
    assert bad.mutation_outcome == "not_started" and not list(nx.part.Expressions)
    assert len(nx.undo_marks) <= marks + 1


@pytest.fixture
def build(monkeypatch):
    """The tool on the fake: sketches run for real; features (the fake builds none from a
    sketch) are stood in for after their arguments pass gate 1."""
    real = kernel.run_child
    seen = []

    def child(spec, args, parent, *, prior=None, mode=None):
        if parent.spec.name != "nx_create_basic_part" or "sketch" in spec.name:
            if spec.name == "nx_create_sketch" and mode == "recipe":
                # the fake measures in world XY and has no tangent of a line and an arc
                keep = [c for c in args["constraints"] if c["type"] != "tangent"]
                args = {**args, "placement": {"principal": "xy"}, "constraints": keep}
            out = real(spec, args, parent, prior=prior, mode=mode)
            if spec.name in ("nx_create_sketch", "nx_finish_sketch"):
                out["data"]["fully_constrained"] = True  # NX's answer; the solver test is above
            return out
        checked = spec.check(args, placeholders=True)
        kernel._resolve_placeholders(checked, prior)
        seen.append((spec.name, checked.args))
        row = {"id": "b:1", "kind": "body"}
        if spec.effect == "read":
            return {"data": {"items": [{"id": f"e:{i}"} for i in range(checked.args["limit"])]}}
        return {"data": {"feature": {"id": "f:1"}, "bodies": [row]}}

    monkeypatch.setattr(kernel, "run_child", child)
    monkeypatch.setattr(kernel, "_gate_evidence", lambda *a, **k: None)

    def call(volume=None, **arguments):
        nx = sketch_nx()
        prefix = arguments.get("prefix")
        plan = plans.plan(arguments["kind"], arguments["parameters"], prefix)
        # NX evaluates the formulas; the fake only keeps their text
        create = basic_parts.expr.create

        def made(tx, name, formula, units="unitless"):
            exp = create(tx, name, formula, units)
            exp.Value = plan[name.removeprefix(plan.prefix)]
            return exp

        monkeypatch.setattr(basic_parts.expr, "create", made)
        monkeypatch.setattr(basic_parts.Tx, "resolve", _resolve(basic_parts.Tx.resolve, nx))
        monkeypatch.setattr(common, "size_of", lambda tx, b: volume or plan.volume)
        try:
            return nx, plan, run(nx, "nx_create_basic_part", **arguments)
        finally:
            monkeypatch.setattr(basic_parts.expr, "create", create)

    call.seen = seen
    return call


def _resolve(real, nx):
    from tests.kit.objects import Body

    body = Body("PART")
    body.OwningPart = nx.part

    def resolve(self, ref, *kinds, **more):
        return body if ref == "b:1" else real(self, ref, *kinds, **more)

    return resolve


@pytest.mark.parametrize(
    "kind, sizes",
    [("spur_gear", GEAR), ("sprocket", CHAIN), ("pulley", PULLEY), ("bearing_block", BLOCK)],
)
def test_the_tool_builds_the_plan_in_one_undo_step(build, kind, sizes):
    nx, plan, ok = build(kind=kind, parameters=sizes)
    assert ok.ok and ok.mutation_outcome == "committed", ok.error
    assert ok.data["sketches"] == len(sketches(plan)) == len(list(nx.part.Sketches))
    names = {str(e.Name) for e in nx.part.Expressions}
    assert {n for n, _, _ in plan.expressions} <= names
    assert set(ok.data["expressions"]) == set(plan.driving)
    assert ok.data["fits"][0]["tolerance"] == "H7"
    assert [name for name, _ in build.seen] == [
        s["tool"] for s in plan.steps if "sketch" not in s["tool"]
    ]


def test_a_wrong_solid_or_a_second_part_of_the_same_names_fails(build):
    nx, _plan, bad = build(volume=1.0, kind="spur_gear", parameters=GEAR)
    assert not bad.ok and bad.error["code"] == "NX_VERIFICATION_FAILED", bad
    nx, _plan, _ok = build(kind="spur_gear", parameters=GEAR)
    again = run(nx, "nx_create_basic_part", kind="spur_gear", parameters=GEAR)
    assert again.error["code"] == "NX_NAME_CONFLICT" and again.error["field"] == "/prefix"
    assert "gear2_" in again.error["hint"]


def test_inches_and_unknown_sizes_are_refused():
    bad = run(sketch_nx("in"), "nx_create_basic_part", kind="spur_gear", parameters=GEAR)
    assert bad.error["code"] == "NX_UNSUPPORTED_OPTION", bad
    bad = run(sketch_nx(), "nx_create_basic_part", kind="pulley", parameters=GEAR)
    assert bad.error["code"] == "NX_INVALID_ARGUMENT", bad
    assert catalogue.load()["nx_create_basic_part"].variant_values()
