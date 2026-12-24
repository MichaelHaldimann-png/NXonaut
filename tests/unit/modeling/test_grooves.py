"""nx_create_grooves: sizes, sketch plans and the steps it runs (children recorded)."""

import json
import math
from pathlib import Path

import pytest

import nx_mcp
from nx_mcp.core.tx import Tx
from nx_mcp.domains.modeling import groove_plan, grooves
from nx_mcp.kit import groove_sizes
from tests.kit import run
from tests.unit.modeling.fakes import modeling_nx

RULES = Path(nx_mcp.__file__).parent / "design_rules" / "profiles" / "iso.json"


# -- sizes -------------------------------------------------------------------------------


def test_the_key_table_is_the_design_rules_table():
    table = json.loads(RULES.read_text(encoding="utf-8"))["topics"]["shaft"]["tables"]
    assert [list(map(float, r)) for r in table["keys_din6885"]["rows"]] == [
        list(map(float, r)) for r in groove_sizes.KEYS
    ]


def test_ring_grooves_of_shaft_and_bore():
    r = groove_sizes.ring_groove("shaft", 25)
    assert r["designation"] == "DIN 471 - 25 x 1.2"
    assert (r["d2"], r["m"], r["n"], r["d2_tolerance"]) == (23.9, 1.3, 1.7, "h12")
    b = groove_sizes.ring_groove("bore", 47.0000004)
    assert (b["designation"], b["d2"], b["m"], b["n"]) == ("DIN 472 - 47 x 1.75", 49.5, 1.85, 3.8)
    assert groove_sizes.ring_groove("shaft", 20)["n"] == 1.5
    assert groove_sizes.ring_groove("shaft", 21.3) is None
    assert groove_sizes.nearest_rings("shaft", 21.3) == [20, 22]


@pytest.mark.parametrize("side", ["shaft", "bore"])
def test_every_ring_groove_is_plausible(side):
    depth = 0.0
    for d, (s, d2) in groove_sizes.RINGS[side].items():
        assert (d2 < d) if side == "shaft" else (d2 > d)
        assert s in groove_sizes.WIDTHS and s < groove_sizes.WIDTHS[s] <= s + 0.15 + 1e-9
        assert abs(d - d2) / 2 >= depth - 0.15 - 1e-9  # the depth grows with the size
        depth = max(depth, abs(d - d2) / 2)
    assert groove_sizes.UNCHECKED[side] <= set(groove_sizes.RINGS[side])


def test_key_sizes_and_lengths():
    assert groove_sizes.key_size(25)["designation"] == "DIN 6885-1 8 x 7"
    assert groove_sizes.key_size(22)["b"] == 6 and groove_sizes.key_size(22.5)["b"] == 8
    assert groove_sizes.key_size(6) is None and groove_sizes.key_size(151) is None
    assert groove_sizes.key_length(37) == 36 and groove_sizes.key_length(5) is None


# -- sketches ----------------------------------------------------------------------------


def test_turned_grooves_share_one_sketch_and_reference_lines():
    base = {"ref": 0.0, "floor": 9.5, "air": 10.5}
    plan = groove_plan.turned_sketch([
        {**base, "name": "A", "low": 3.0, "high": 4.3},
        {**base, "name": "B", "low": 20.0, "high": 21.3},
        {**base, "name": "C", "ref": 50.0, "low": 45.7, "high": 47.0},
    ])  # fmt: skip
    assert [c["type"] for c in plan["curves"]] == ["line"] * 2 + ["polyline"] * 3
    dims = plan["dimensions"]
    assert len(dims) == 12  # 4 a groove: 8 freedoms less 4 horizontal/vertical
    assert dims[2]["value"] == "A_d2/2" and dims[2]["second"] == {"curve": "$0", "point": "start"}
    # C is measured from the other end, to its nearer (higher) side: line 1 starts there
    assert dims[8]["second"]["curve"] == "$1" and dims[8]["first"]["curve"] == "$11"


def test_round_keyway_has_no_tangents_and_named_sizes():
    key = {"name": "K", "ref": 0.0, "low": 5.0, "high": 30.0, "width": 8.0, "round": True,
           "distance": True}  # fmt: skip
    plan = groove_plan.keyway_sketch(key)
    assert "tangent" not in [c["type"] for c in plan["constraints"]]
    assert [d["value"] for d in plan["dimensions"]] == ["K_b", "K_l-K_b", "K_a+K_b/2"]
    assert plan["dimensions"][2]["first"] == {"curve": "$4", "point": "center"}
    back = groove_plan.keyway_sketch({**key, "ref": 40.0})
    assert back["dimensions"][2]["first"] == {"curve": "$2", "point": "center"}
    longest = "A" * 15
    for d in groove_plan.keyway_sketch({**key, "name": longest})["dimensions"]:
        assert len(d["value"]) <= 40  # the dimension's formula limit


# -- the tool ----------------------------------------------------------------------------


class Rig:
    """A body with one cylindrical face along ``axis`` and the child calls recorded."""

    def __init__(self, monkeypatch, radius=12.5, length=60.0, bore=False, axis=(1, 0, 0),
                 at=(0, 0, 0), units="mm", outer=40.0):  # fmt: skip
        self.nx = nx = modeling_nx(units)
        big = outer if bore else radius
        k = [abs(v) for v in axis].index(max(abs(v) for v in axis))
        size = [2 * big] * 3
        size[k] = length
        low = [at[i] - big for i in range(3)]
        low[k] = at[k]
        self.body = nx.block(*size, origin=tuple(low))
        self.face = nx.face(normal=axis, origin=at, kind="cylinder", body=self.body)
        self.face.radius = radius
        nx.remember(self.face)
        self.face.GetBody = lambda: self.body
        self.solid = lambda p: 2  # point containment of the body: 1 inside, 2 outside
        self.body.contains = lambda p: self.solid(p)
        d = [abs(v) for v in axis]
        out = [0.0, 0.0, 1.0] if d[2] < 0.5 else [0.0, 1.0, 0.0]
        point = [at[i] + radius * out[i] + 0.3 * length * axis[i] for i in range(3)]
        normal = [-v for v in out] if bore else out
        ends = [
            {"start": [at[i] + h * axis[i] + radius * out[i] for i in range(3)]}
            for h in (0, length)
        ]
        for e in ends:
            e["end"] = e["start"]
        self.face.GetEdges = lambda: [0, 1]
        monkeypatch.setattr(grooves.facts, "edge", lambda tx, e: ends[e])
        monkeypatch.setattr(grooves.facts, "interior_samples", lambda tx, f, n: [(point, normal)])
        self.calls = []

        def child(tx, tool, args, *, prior=None, mode=None):
            self.calls.append((tool, args))
            self.body.volume -= 10.0
            n = len(self.calls)
            return {"data": {"sketch": {"id": f"s:{n}"}, "feature": {"id": f"f:{n}"},
                             "datum_plane": {"id": f"d:{n}"}}}  # fmt: skip

        monkeypatch.setattr(Tx, "run", child)

    def cut(self, *items):
        return run(self.nx, "nx_create_grooves",
                   grooves=[{"face": self.face.ref, **i} for i in items])  # fmt: skip

    def expressions(self):
        return {e.Name: float(e.RightHandSide) for e in self.nx.part.Expressions}


def test_two_circlip_grooves_are_one_sketch_and_one_revolve(monkeypatch):
    rig = Rig(monkeypatch)
    ok = rig.cut({"kind": "retaining_ring", "distance": 3},
                 {"kind": "retaining_ring", "distance": 3, "from_end": "end"})  # fmt: skip
    assert ok.ok, ok
    assert [c[0] for c in rig.calls] == ["nx_create_sketch", "nx_create_revolve"]
    one, two = ok.data["grooves"]
    assert one["standard"] == "DIN 471 - 25 x 1.2" and one["groove_diameter"] == 23.9
    assert (one["name"], two["name"]) == ("RING1", "RING2") and one["sketch"] == two["sketch"]
    assert ok.data["volume_removed"] == 20
    exps = rig.expressions()
    assert exps["RING1_d2"] == pytest.approx(23.9) and exps["RING2_m"] == 1.3
    sketch = rig.calls[0][1]
    assert sketch["placement"] == {"principal": "xy", "origin": [0, 0, 0], "x_axis": [1, 0, 0]}
    assert sketch["finish"] is True
    second = sketch["curves"][-1]["points"]
    assert [p[0] for p in second[:2]] == pytest.approx([55.7, 57])
    assert rig.calls[1][1]["combine"]["operation"] == "subtract"


def test_a_shaft_keyway_takes_its_size_and_length_from_the_diameter(monkeypatch):
    rig = Rig(monkeypatch)
    ok = rig.cut({"kind": "keyway"})
    assert ok.ok, ok
    (row,) = ok.data["grooves"]
    assert (row["width"], row["depth"], row["length"]) == (8, 4, 36)  # 1.5 d = 37.5
    assert row["distance"] == 12 and row["side"] == "shaft"
    name, extrude = rig.calls[-1]
    assert name == "nx_create_extrude" and extrude["direction"] == [0, 0, 1]
    assert extrude["start"] == "KEYWAY1_d/2-KEYWAY1_t"


def test_a_hub_keyway_runs_through_open_ends_and_stops_at_a_bottom(monkeypatch):
    rig = Rig(monkeypatch, bore=True)
    ok = rig.cut({"kind": "keyway"})
    assert ok.ok, ok
    assert ok.data["grooves"][0]["depth"] == 3.3 and ok.data["grooves"][0]["length"] == 60
    xs = [p[0] for p in rig.calls[0][1]["curves"][1]["points"]]
    assert min(xs) < 0 and max(xs) > 60  # past both ends
    rig = Rig(monkeypatch, bore=True)
    rig.body.box = [0, -40, -40, 80, 40, 40]  # the bore ends at 60, solid beyond it
    rig.solid = lambda p: 1 if p[0] > 60 else 2
    assert rig.cut({"kind": "keyway"}).ok
    xs = [p[0] for p in rig.calls[0][1]["curves"][1]["points"]]
    assert min(xs) < 0 and max(xs) == 60


def test_a_turned_direction_gets_a_datum_plane_and_the_origin_shift(monkeypatch):
    rig = Rig(monkeypatch, at=(0, 5, 7))
    ok = rig.cut({"kind": "keyway", "direction": [0, 1, 1]})
    assert ok.ok, ok
    datum, sketch, _extrude = rig.calls
    assert datum[0] == "nx_create_datum_plane"
    assert sketch[1]["placement"]["on"] == "d:1"
    # y = normal x X: the axis point (0, 5, 7) lies (5 - 7)/sqrt 2 or its opposite off
    assert abs(sketch[1]["curves"][0]["start"][1]) == pytest.approx(math.sqrt(2), abs=1e-5)


def test_inch_parts_get_the_millimetre_sizes(monkeypatch):
    rig = Rig(monkeypatch, radius=12.5 / 25.4, length=60 / 25.4, units="in")
    ok = rig.cut({"kind": "retaining_ring", "distance": "3 mm"})
    assert ok.ok, ok
    assert ok.data["grooves"][0]["groove_diameter"] == pytest.approx(23.9 / 25.4)


@pytest.mark.parametrize(
    ("item", "field"),
    [
        ({"kind": "retaining_ring"}, "/grooves/0/distance"),
        ({"kind": "retaining_ring", "distance": 59.5}, "/grooves/0/distance"),
        ({"kind": "groove", "distance": 3, "width": 2}, "/grooves/0/depth"),
        ({"kind": "groove", "distance": 3, "width": 2, "depth": 13}, "/grooves/0/depth"),
        ({"kind": "keyway", "length": 7}, "/grooves/0/length"),
        ({"kind": "keyway", "direction": [1, 0, 0]}, "/grooves/0/direction"),
        ({"kind": "groove", "distance": 3, "width": 2, "depth": 1, "ends": "round"},
         "/grooves/0/ends"),
    ],
)  # fmt: skip
def test_refusals_come_before_nx(monkeypatch, item, field):
    rig = Rig(monkeypatch)
    bad = rig.cut(item)
    assert not bad.ok and bad.error["field"] == field, bad.error
    assert bad.mutation_outcome == "not_started" and not rig.calls


def test_a_size_without_a_ring_names_its_neighbours(monkeypatch):
    bad = Rig(monkeypatch, radius=10.6).cut({"kind": "retaining_ring", "distance": 3})
    assert bad.error["details"]["nearest"] == [20, 22] and "20, 22" in bad.error["hint"]


def test_overlapping_grooves_are_refused(monkeypatch):
    rig = Rig(monkeypatch)
    bad = rig.cut({"kind": "retaining_ring", "distance": 3},
                  {"kind": "retaining_ring", "distance": 4})  # fmt: skip
    assert "overlap" in bad.error["message"] and not rig.calls


def test_a_groove_too_close_to_the_end_and_an_unconfirmed_size_are_noted(monkeypatch):
    ok = Rig(monkeypatch, radius=20).cut({"kind": "retaining_ring", "distance": 2})
    text = " ".join(w["message"] for w in ok.warnings)
    assert "3.8 mm" in text and "one source" in text


@pytest.mark.parametrize("shape", ["turned", "round", "square"])
def test_the_plans_pass_the_real_sketch_tool(shape):
    """Every curve, constraint and dimension is one nx_create_sketch accepts and draws; the
    reference lines are construction, so only the groove is a profile."""
    from tests.unit.sketch.fakes import sketch_nx

    values = {"A_a": 5.0, "A_m": 1.3, "A_d2": 23.9, "A_b": 8.0, "A_l": 25.0}
    if shape == "turned":
        plan = groove_plan.turned_sketch(
            [{"name": "A", "ref": 0.0, "low": 5.0, "high": 6.3, "floor": 11.95, "air": 13.0}]
        )
    else:
        plan = groove_plan.keyway_sketch(
            {"name": "A", "ref": 0.0, "low": 5.0, "high": 30.0, "width": 8.0,
             "round": shape == "round", "distance": True}
        )  # fmt: skip
    for d in plan["dimensions"]:  # the fake part has no expressions: their values instead
        if isinstance(d["value"], str):
            d["value"] = eval(d["value"], {}, dict(values))  # noqa: S307 - our own formula
    ok = run(sketch_nx(), "nx_create_sketch", placement={"principal": "xy"}, finish=True, **plan)
    assert ok.ok, ok
    assert [loop["closed"] for loop in ok.data["loops"]] == [True]
