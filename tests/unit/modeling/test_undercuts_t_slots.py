"""O-ring grooves, undercuts DIN 509 and T-slots DIN 650: sizes, geometry and the steps."""

import json
import math

import pytest

from nx_mcp.core.tx import Tx
from nx_mcp.domains.modeling import groove_plan, grooves, undercuts
from nx_mcp.kit import groove_sizes
from tests.kit import run
from tests.unit.modeling.fakes import modeling_nx
from tests.unit.modeling.test_grooves import RULES, Rig

# -- sizes -------------------------------------------------------------------------------


def test_the_undercut_choice_is_the_design_rules_table():
    table = json.loads(RULES.read_text(encoding="utf-8"))["topics"]["shaft"]["tables"]
    rows = []
    for over, to, r, t1, load in groove_sizes.UNDERCUT_CHOICE:
        f, g, t2 = groove_sizes.UNDERCUTS[(r, t1)]
        rows.append([over, to, r, t1, f, t2, g, load])
    assert table["undercuts_din509"]["rows"] == rows


@pytest.mark.parametrize("size", list(groove_sizes.UNDERCUTS))
def test_the_geometry_gives_the_tables_shoulder_width(size):
    """r, t2 and 8 degrees fix g; DIN 509 prints it rounded: an independent check."""
    _f, g, t2 = groove_sizes.UNDERCUTS[size]
    assert undercuts.shoulder_width(size[0], t2) == pytest.approx(g, abs=0.1)


def test_undercut_by_diameter_and_load():
    assert groove_sizes.undercut(25) == {"r": 0.8, "t1": 0.3, "f": 2.5, "g": 2.3, "t2": 0.2}
    assert groove_sizes.undercut(18)["r"] == 0.4
    assert groove_sizes.undercut(60, fatigue=True)["r"] == 1.6
    assert groove_sizes.undercut(10, fatigue=True) is None


def test_o_ring_grooves_squeeze_and_hold_the_ring():
    for cord, (b, still, sliding, r) in groove_sizes.O_RINGS.items():
        assert 0.15 <= 1 - still / cord <= 0.30 and 0.06 <= 1 - sliding / cord <= 0.20
        fill = math.pi * cord**2 / 4 / (b * still)
        assert 0.6 < fill < 0.9 and r < still
    assert groove_sizes.o_ring_groove(1.8)["b"] == 2.4  # the metric name of 1.78
    assert groove_sizes.o_ring_groove(2.62, dynamic=True)["t"] == 2.25
    assert groove_sizes.o_ring_groove(2.5) is None


def test_t_slots_hold_their_bolt():
    last = (0, 0, 0)
    for a, (b, c, h, h_max, bolt) in groove_sizes.T_SLOTS.items():
        assert float(bolt[1:]) < a < b and c < h < h_max
        assert (b, c, h) > last
        last = (b, c, h)
    assert groove_sizes.t_slot(14)["designation"] == "DIN 650 - 14"
    assert groove_sizes.t_slot(15) is None


# -- sketches on the real sketch tool ----------------------------------------------------


def _draw(plan, values):
    from tests.unit.sketch.fakes import sketch_nx

    for d in plan["dimensions"]:
        if isinstance(d["value"], str):
            assert len(d["value"]) <= 40
            d["value"] = eval(d["value"], {}, dict(values))  # noqa: S307 - our own formula
    return run(sketch_nx(), "nx_create_sketch", placement={"principal": "xy"}, finish=True, **plan)


@pytest.mark.parametrize("sign", [1, -1])
@pytest.mark.parametrize("form", ["E", "F"])
def test_the_undercut_plan_passes_the_real_sketch_tool(form, sign):
    behind = undercuts.corner_depth(0.8, 0.2) if form == "F" else 0.0
    top = 12.2 + undercuts.shoulder_width(0.8, 0.2) if form == "F" else 13.0
    e = 0.3 / math.tan(math.radians(15))
    plan = groove_plan.undercut_sketch({
        "name": "U", "ref": 20.0, "sign": float(sign), "radius": 12.5, "floor": 12.2, "top": top,
        "width": 2.5, "run_out": e, "behind": behind})  # fmt: skip
    values = {"U_u": 12.2, "U_e": e, "U_f": 2.5, "U_d": 25.0, "U_k": top, "U_p": behind}
    ok = _draw(plan, values)
    assert ok.ok, ok
    assert [loop["closed"] for loop in ok.data["loops"]] == [True]


def test_the_t_slot_plan_passes_the_real_sketch_tool():
    values = {"T_a": 14.0, "T_b": 23.0, "T_c": 9.0, "T_h": 23.0}
    plan = groove_plan.t_slot_sketch({"name": "T", "a": 14, "b": 23, "c": 9, "h": 23})
    ok = _draw(plan, values)
    assert ok.ok, ok
    assert [loop["closed"] for loop in ok.data["loops"]] == [True]


# -- O-ring grooves ----------------------------------------------------------------------


def _ring_edges(rig, monkeypatch, *spots, axis=(1, 0, 0)):
    """Circular edges of the body at ``(h, radius)``, as after the cut."""
    rows = {}
    for h, r in spots:
        e = rig.nx.edge((h, 0, r), (h, 0, r), body=rig.body, linear=False)
        rows[int(e.Tag)] = {"kind": "arc", "start": [h, 0.0, r], "end": [h, 0.0, r],
                            "center": [h, 0.0, 0.0], "radius": r}  # fmt: skip
        rig.body.edges.append(e)
    before = grooves.facts.edge

    def edge(tx, e):
        if isinstance(e, int):
            return before(tx, e)
        return rows.get(int(e.Tag), {"kind": "line"})

    monkeypatch.setattr(grooves.facts, "edge", edge)
    rig.body.GetEdges = lambda: rig.body.edges


def test_an_o_ring_groove_takes_its_size_from_the_section_and_rounds_the_floor(monkeypatch):
    rig = Rig(monkeypatch)
    _ring_edges(rig, monkeypatch, (10, 10.5), (13.6, 10.5), (10, 12.5), (13.6, 12.5))
    ok = rig.cut({"kind": "o_ring", "cord": 2.62, "distance": 10})
    assert ok.ok, ok
    row = ok.data["grooves"][0]
    assert (row["width"], row["depth"], row["groove_diameter"]) == (3.6, 2, 21)
    assert row["corner_radius"] == 0.6 and "static" in row["standard"]
    assert [c[0] for c in rig.calls] == ["nx_create_sketch", "nx_create_revolve",
                                         "nx_create_blend"]  # fmt: skip
    blend = rig.calls[-1][1]
    assert len(blend["edges"]) == 2 and blend["radius"] == "ORING1_r"
    assert rig.expressions()["ORING1_r"] == 0.6


@pytest.mark.parametrize(
    ("item", "field"),
    [
        ({"kind": "o_ring", "distance": 5}, "/grooves/0/cord"),
        ({"kind": "o_ring", "distance": 5, "cord": 2.5}, "/grooves/0/cord"),
        ({"kind": "groove", "distance": 5, "width": 2, "depth": 1, "cord": 2.62}, "/grooves/0"),
        ({"kind": "keyway", "dynamic": True}, "/grooves/0"),
    ],
)
def test_o_ring_refusals(monkeypatch, item, field):
    rig = Rig(monkeypatch)
    bad = rig.cut(item)
    assert not bad.ok and bad.error["field"] == field, bad.error
    assert not rig.calls


# -- undercuts ---------------------------------------------------------------------------


def _shoulder(rig, at=0.0, height=20.0, bore=False):
    """Solid beyond ``at`` (towards lower x) out to ``height`` (a bore: in to it)."""

    def solid(p):
        r = math.hypot(p[1], p[2])
        return 1 if p[0] < at and ((r > height) if bore else (r < height)) else 2

    rig.solid = solid


def _undercut(rig, **item):
    return run(rig.nx, "nx_create_undercuts", undercuts=[{"face": rig.face.ref, **item}])


@pytest.mark.parametrize("form", ["E", "F"])
def test_an_undercut_finds_its_shoulder_and_size(monkeypatch, form):
    rig = Rig(monkeypatch)
    _shoulder(rig)
    behind = undercuts.corner_depth(0.8, 0.2) if form == "F" else 0.0
    _ring_edges(rig, monkeypatch, (-behind, 12.2), (2.5, 12.5), (1.38, 12.2))
    ok = _undercut(rig, form=form)
    assert ok.ok, ok
    row = ok.data["undercuts"][0]
    assert row["standard"] == f"DIN 509 - {form} 0.8 x 0.3" and row["end"] == "start"
    assert ("shoulder_depth" in row) == (form == "F")
    assert [c[0] for c in rig.calls] == ["nx_create_sketch", "nx_create_revolve",
                                         "nx_create_blend"]  # fmt: skip
    assert len(rig.calls[-1][1]["edges"]) == 1
    points = rig.calls[0][1]["curves"][1]["points"]
    assert points[1] == pytest.approx([-behind, 12.2], abs=1e-6)
    assert points[3] == pytest.approx([2.5, 12.5])


@pytest.mark.parametrize("side", ["shaft", "bore"])
def test_the_derived_expressions_equal_the_drawn_lengths(side):
    class Stub:
        name, form = "U", "F"

    Stub.side = side
    r, t1, t2, d = 0.8, 0.3, 0.2, 25.0
    names = {"U_d": d, "U_f": 2.5, "U_t1": t1, "U_t2": t2, "U_r": r}
    names |= {"sin": lambda a: math.sin(math.radians(a)), "cos": lambda a: math.cos(math.radians(a)),
              "tan": lambda a: math.tan(math.radians(a))}  # fmt: skip
    for key, formula in undercuts._formulas(Stub).items():
        names[f"U_{key}"] = eval(formula, {}, names)  # noqa: S307 - our own formula
    out = 1 if side == "shaft" else -1
    assert names["U_u"] == pytest.approx(d / 2 - out * t1)
    assert names["U_p"] == pytest.approx(undercuts.corner_depth(r, t2))
    assert names["U_k"] == pytest.approx(names["U_u"] + out * undercuts.shoulder_width(r, t2))
    # the corner lies on the 8 degree line through the point where it leaves the shoulder
    rise = abs(names["U_k"] - names["U_u"])
    assert names["U_p"] / rise == pytest.approx(math.tan(math.radians(8)))


def test_undercut_refusals(monkeypatch):
    rig = Rig(monkeypatch)
    rig.solid = lambda p: 2
    assert "no shoulder" in _undercut(rig).error["message"]
    _shoulder(rig, height=13.0)
    assert "too low" in _undercut(rig).error["message"]
    _shoulder(rig)
    bad = _undercut(rig, size="0.7x0.3")
    assert bad.error["field"] == "/undercuts/0/size" and "0.8x0.3" in bad.error["hint"]
    assert _undercut(rig, end="end").error["field"] == "/undercuts/0/end"
    rig.solid = lambda p: 1 if p[0] < 0 or p[0] > 60 else 2
    assert "Both ends" in _undercut(rig).error["message"]
    assert not rig.calls


def test_a_bore_undercut_reaches_towards_the_axis(monkeypatch):
    rig = Rig(monkeypatch, bore=True)
    rig.solid = lambda p: 1 if p[0] < 0 else 2  # a blind bore's flat bottom
    behind = undercuts.corner_depth(0.8, 0.2)
    _ring_edges(rig, monkeypatch, (-behind, 12.8))
    ok = _undercut(rig)
    assert ok.ok, ok
    points = rig.calls[0][1]["curves"][1]["points"]
    assert points[1][1] == pytest.approx(12.8) and points[0][1] < 12.5


# -- T-slots -----------------------------------------------------------------------------


class Plate:
    def __init__(self, monkeypatch, size=(300, 200, 50)):
        self.nx = nx = modeling_nx()
        self.body = nx.block(*size)
        self.top = self.body.faces[0]
        self.top.box = [0, 0, size[2], size[0], size[1], size[2]]
        nx.remember(self.top)
        inside = lambda p: all(0 < v < s for v, s in zip(p, size, strict=True))  # noqa: E731
        self.body.contains = lambda p: 1 if inside(p) else 2
        self.calls = []

        def child(tx, tool, args, *, prior=None, mode=None):
            self.calls.append((tool, args))
            self.body.volume -= 100.0
            n = len(self.calls)
            return {"data": {"sketch": {"id": f"s:{n}"}, "feature": {"id": f"f:{n}"},
                             "datum_plane": {"id": f"d:{n}"}}}  # fmt: skip

        monkeypatch.setattr(Tx, "run", child)

    def cut(self, **args):
        return run(self.nx, "nx_create_t_slots", face=self.top.ref, **args)


def test_a_row_of_t_slots_is_one_sketch_one_cut_and_a_pattern(monkeypatch):
    plate = Plate(monkeypatch)
    ok = plate.cut(size=14, count=3, pitch=63)
    assert ok.ok, ok
    assert [c[0] for c in plate.calls] == ["nx_create_sketch", "nx_create_extrude",
                                           "nx_create_pattern"]  # fmt: skip
    assert (ok.data["head_width"], ok.data["depth"], ok.data["bolt"]) == (23, 23, "M12")
    sketch, extrude, pattern = (c[1] for c in plate.calls)
    assert extrude["direction"] == [1, 0, 0] and extrude["end"] == 328  # the long side, and past
    assert sketch["placement"]["principal"] == "yz"
    x, y = sketch["placement"]["x_axis"], sketch["placement"]["origin"]
    assert abs(y[1] - 100) == 63 and y[2] == 50 and y[0] == -14
    assert pattern["parameters"]["spacing"] == "TSLOT1_pitch"
    assert pattern["parameters"]["direction"] == x
    # x across, y out of the face: normal x x-axis = +z
    assert grooves.geom.cross([1, 0, 0], x) == pytest.approx([0, 0, 1])


def test_t_slot_refusals(monkeypatch):
    plate = Plate(monkeypatch)
    assert plate.cut(size=15).error["field"] == "/size"
    assert plate.cut(size=14, count=2).error["field"] == "/pitch"
    assert plate.cut(size=14, count=2, pitch=20).error["field"] == "/pitch"
    assert plate.cut(size=14, count=5, pitch=63).error["field"] == "/count"
    assert "underside" in plate.cut(size=36).error["message"]
    assert plate.cut(size=14, direction=[0, 0, 1]).error["field"] == "/direction"
    assert plate.cut(size=14, depth=8).error["field"] == "/depth"
    assert not plate.calls
