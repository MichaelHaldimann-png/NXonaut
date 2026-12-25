"""nx_create_basic_part: the plans (sketches solved, volumes) and the tool on the fake NX."""

import math
import sys
from types import SimpleNamespace as NS

import pytest

from nx_mcp.core import catalogue, kernel
from nx_mcp.domains.modeling import basic_part_plans as plans
from nx_mcp.domains.modeling import basic_parts, common, native_gear_plans
from tests.kit import run
from tests.kit.fake import Factories
from tests.kit.objects import Body, Feature
from tests.kit.sketch_solver import Sketch
from tests.unit.sketch.fakes import sketch_nx

GEAR = {"module": 2.0, "teeth": 30, "width": 20.0, "bore": 20.0}
CHAIN = {"chain": "08B", "teeth": 17, "bore": 20.0}
PULLEY = {"profile": "SPA", "datum_diameter": 125.0, "bore": 28.0, "grooves": 2}
BLOCK = {"bearing_outer": 47.0, "bearing_width": 14.0}
HELICAL = {"module": 2.0, "teeth": 24, "width": 20.0, "bore": 15.0, "helix_angle": 15.0}
RING = {"module": 2.0, "teeth": 60, "width": 20.0, "outer_diameter": 150.0}
BEVEL = {"module": 2.0, "teeth": 24, "mate_teeth": 36, "width": 12.0, "bore": 12.0}
RACK = {"module": 2.0, "length": 100.0, "width": 20.0, "height": 15.0}
NATIVE = [
    ("helical_gear", {**HELICAL, "hub_diameter": 35.0, "hub_length": 10.0}),
    ("internal_gear", RING),
    ("internal_gear", {**RING, "helix_angle": 15.0, "hand": "left"}),
    ("bevel_gear", BEVEL),
    ("bevel_gear", {**BEVEL, "helix_angle": 20.0}),
    ("rack", RACK),
    ("rack", {**RACK, "helix_angle": 15.0, "hand": "left"}),
]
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
        (
            "helical_gear",
            {**HELICAL, **HUB, "hub_diameter": 35.0},
            {**HELICAL, **HUB, "hub_diameter": 35.0, "teeth": 40, "helix_angle": 30.0},
        ),
        ("internal_gear", RING, {**RING, "teeth": 45, "width": 30.0}),
        ("bevel_gear", BEVEL, {**BEVEL, "teeth": 30, "bore": 15.0}),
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
                        ("bearing_block", BLOCK), *NATIVE):  # fmt: skip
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


def _bare(kind, sizes):
    """The volume of the plan before edge breaks, bore and hub, as good as."""
    plan = plans.plan(kind, {**sizes, "chamfer": 1e-6})
    if kind == "bevel_gear":
        return plan.volume + math.pi * sizes["bore"] ** 2 / 4 * (
            plan.facts["small_end_z"] - plan.facts["large_end_z"]
        )
    return plan.volume


def test_native_volumes_match_nx():
    """Against NX 2512's own features (live, 2026-12-25); NX adds root fillets."""
    narrow = {**BEVEL, "width": 0.3 * 43.2666153}
    for kind, sizes, volume in (
        ("bevel_gear", narrow, 16362.375),
        ("bevel_gear", {**narrow, "helix_angle": 20.0}, 16384.991),
        ("rack", RACK, 25885.196),
        ("rack", {**RACK, "helix_angle": 15.0}, 25858.009),
    ):
        rel = plans.plan(kind, sizes).volume_rel
        assert _bare(kind, sizes) == pytest.approx(volume, rel=0.75 * rel), kind
    for teeth, helix, volume in ((24, 0, 35694.417), (24, 15, 38295.856)):
        wheel = native_gear_plans.Teeth(2.0, teeth, helix, 20.0)
        root = wheel.pitch - 2.5
        area = math.pi * root**2 + wheel.ring(root, wheel.pitch + 2)
        assert 20 * area == pytest.approx(volume, rel=0.006)
    ring = native_gear_plans.Teeth(2.0, 60, 0, 20.0)
    area = math.pi * (75**2 - 58**2) - ring.ring(58, 62.5)
    assert 20 * area == pytest.approx(126623.491, rel=0.001)


def test_native_sizes():
    bevel = plans.plan("bevel_gear", BEVEL).facts
    assert bevel["large_end_z"] == pytest.approx(-38.55162, abs=1e-5)  # NX 2512
    pair = plans.plan("bevel_gear", {**BEVEL, "teeth": 36, "mate_teeth": 24}).facts
    assert bevel["pitch_angle"] + pair["pitch_angle"] == pytest.approx(90)
    assert bevel["cone_distance"] == pytest.approx(pair["cone_distance"])
    helical = plans.plan("helical_gear", HELICAL)
    assert helical.facts["tip_diameter"] / 2 == pytest.approx(26.8466, abs=1e-4)
    assert "left hand" in helical.notes[0]
    ring = plans.plan("internal_gear", {**RING, "helix_angle": 15.0})
    assert "right hand" in ring.notes[-1]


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
        ("helical_gear", {**HELICAL, "helix_angle": 60.0}, "helix_angle"),
        ("helical_gear", {**HELICAL, "width": 1.0}, "width"),
        ("internal_gear", {**RING, "outer_diameter": 126.0}, "outer_diameter"),
        ("internal_gear", {**RING, "hand": "left"}, "hand"),
        ("bevel_gear", {**BEVEL, "width": 20.0}, "width"),
        ("bevel_gear", {**BEVEL, "width": 10.0}, "width"),
        ("bevel_gear", {**BEVEL, "bore": 31.0}, "bore"),
        ("bevel_gear", {**BEVEL, "shaft_angle": 170.0}, "shaft_angle"),
        (
            "bevel_gear",
            {**BEVEL, "teeth": 32, "mate_teeth": 12, "shaft_angle": 107.0, "width": 9.0},
            "shaft_angle",
        ),
        ("rack", {**RACK, "height": 5.0}, "height"),
        ("rack", {**RACK, "length": 3.0}, "length"),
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
                # the fake measures in world XY
                args = {**args, "placement": {"principal": "xy"}}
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
        nx = _gears(sketch_nx())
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


def _gears(nx, faces=100):
    """NX's gear tools, with the members NX 2512 has."""
    made = Feature("GEAR")
    wheel = Body("GEAR")
    wheel.OwningPart = nx.part
    wheel.GetFaces = lambda: [None] * faces
    made.GetBodies = lambda: [wheel]
    kinds = NS(BooleanType=NS(Create="create"))
    nx.nx.GeometricUtilities = NS(BooleanOperation=kinds)
    hands = NS(RightHand="right", LeftHand="left")
    nx.part.Features.GCToolsFeatureCollection = Factories(nx)
    nx.part.Axes = NS(CreateAxis=lambda point, direction, _update: (point, direction))
    for name, enums in {
        "CylinderGear": {
            "Types": NS(ExternalHelical="eh", InternalSpur="is", InternalHelical="ih"),
            "EnumMachiningType": NS(Hobbing="hob", Shaping="shape"),
            "EnumHandednessOfHelixType": hands,
        },
        "BevelGear": {
            "Types": NS(Straight="s", Helical="h"),
            "EnumParameterType": NS(MatchingGearParameters="mate"),
            "EnumHandednessOfHelixType": NS(Righthand="right", Lefthand="left"),
        },
        "Rack": {
            "Types": NS(Spur="s", Helical="h"),
            "EnumParameterType": NS(Module="module"),
            "EnumHandednessOfHelixType": hands,
        },
    }.items():
        setattr(nx.nx.Features, name + "Builder", NS(**enums))
        nx.hooks[name + "Builder"] = lambda _builder: made
    return nx


def _resolve(real, nx):
    body = Body("PART")
    body.OwningPart = nx.part

    def resolve(self, ref, *kinds, **more):
        return body if ref == "b:1" else real(self, ref, *kinds, **more)

    return resolve


@pytest.mark.parametrize(
    "kind, sizes",
    [
        ("spur_gear", GEAR),
        ("sprocket", CHAIN),
        ("pulley", PULLEY),
        ("bearing_block", BLOCK),
        *NATIVE,
    ],
)
def test_the_tool_builds_the_plan_in_one_undo_step(build, kind, sizes):
    nx, plan, ok = build(kind=kind, parameters=sizes)
    assert ok.ok and ok.mutation_outcome == "committed", ok.error
    assert ok.data["sketches"] == len(sketches(plan)) == len(list(nx.part.Sketches))
    names = {str(e.Name) for e in nx.part.Expressions}
    assert {n for n, _, _ in plan.expressions} <= names
    assert set(ok.data["expressions"]) == set(plan.driving)
    if kind not in ("rack", "internal_gear"):
        assert ok.data["fits"][0]["tolerance"] == "H7"
    assert [name for name, _ in build.seen] == [
        s["tool"] for s in plan.steps if "sketch" not in s["tool"] and s["tool"] != plans.NATIVE
    ]


def test_nx_gets_the_sizes_as_expressions(build):
    nx, _plan, ok = build(kind="internal_gear", parameters={**RING, "helix_angle": 15.0})
    assert ok.ok, ok.error
    made = next(b for b in nx.builders if b.kind == "CylinderGearBuilder")
    assert made.TeethNumber.RightHandSide == "ring_teeth"
    assert made.OutsideDiameter.RightHandSide == "ring_blank_diameter"  # the cut turns the outside
    assert (made.Type, made.MachiningType, made.HandednessOfHelix) == ("ih", "shape", "right")
    assert made.destroyed
    nx, _plan, ok = build(kind="bevel_gear", parameters={**BEVEL, "helix_angle": 20.0})
    made = next(b for b in nx.builders if b.kind == "BevelGearBuilder")
    assert (made.Type, made.ParameterType, made.HandednessOfHelix) == ("h", "mate", "right")


def test_a_gear_nx_left_toothless_gets_a_nudged_helix(build, monkeypatch):
    """NX 2512, live 2026-12-25: no teeth at exactly 20 degrees, and no error."""
    plain = _gears
    monkeypatch.setattr(sys.modules[__name__], "_gears", lambda nx: plain(nx, faces=6))
    _nx, _plan, ok = build(kind="bevel_gear", parameters={**BEVEL, "helix_angle": 20.0})
    edits = [a["formula"] for name, a in build.seen if name == "nx_set_expression"]
    assert edits == ["20.01", "19.99"]  # the fake never grows teeth; NX's volume check decides
    assert ok.data["expressions"]["bevel_helix_angle"] == 19.99
    assert any("bevel_helix_angle is 19.99" in w["message"] for w in ok.warnings), ok.warnings


def test_an_nx_without_gear_features_says_so(build, monkeypatch):
    monkeypatch.setattr(sys.modules[__name__], "_gears", lambda nx: nx)
    _nx, _plan, bad = build(kind="rack", parameters=RACK)
    assert bad.error["code"] == "NX_VERSION_UNSUPPORTED", bad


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
