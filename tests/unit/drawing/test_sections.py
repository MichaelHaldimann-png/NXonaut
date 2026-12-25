"""Keyways found on the model and the section views the drawing makes of them."""

import math
from types import SimpleNamespace as NS

import pytest

from nx_mcp.domains.drawing import placing, sections
from nx_mcp.domains.drawing import view_plan as vp
from nx_mcp.domains.drawing.sheets import SIZES
from tests.kit import run
from tests.unit.drawing.fakes import arc_edge, drawing_nx, install_eval, line_edge
from tests.unit.drawing.test_dimensions import dimension_hook
from tests.unit.drawing.test_part_drawing import Tools, shaft_nx
from tests.unit.drawing.test_view_plan import plan_nx
from tests.unit.drawing.test_views import views_nx


def shaft_with_keyway(nx, *, width=8.0, floor_z=11.0, ends=True, off=0.0):
    """A shaft d 30 along x with a keyway from x 42 to 62, open to +z."""
    half = width / 2
    floor, shaft = nx.face(kind="plane"), nx.face(kind="cylinder")
    walls = [nx.face(kind="plane"), nx.face(kind="plane")]
    low = [line_edge(nx, (42, off + s * half, floor_z), (62, off + s * half, floor_z))
           for s in (1, -1)]  # fmt: skip
    high = [line_edge(nx, (42, off + s * half, 14.4), (62, off + s * half, 14.4)) for s in (1, -1)]
    rounds = [arc_edge(nx, (x, off, floor_z), half, full=False) for x in (42, 62)]
    end = nx.face(kind="cylinder")
    end.GetEdges = lambda: rounds
    for e, x, way in zip(rounds, (42, 62), (1.0, -1.0), strict=True):  # half circles outward
        e.curve = ("arc", [x, off, floor_z], half, [0.0, way, 0.0], [-way, 0.0, 0.0], math.pi)
    rims = [arc_edge(nx, (x, 0, 0), 15, normal=(1, 0, 0)) for x in (30, 80)]
    cap = nx.face(kind="plane")
    for e in rims:
        e.GetFaces = lambda: [shaft, cap]
    for wall, a, b in zip(walls, low, high, strict=True):
        a.GetFaces = lambda wall=wall: [floor, wall]
        b.GetFaces = lambda wall=wall: [wall, shaft]
        wall.GetEdges = lambda a=a, b=b: [a, b]
    for e in rounds:
        e.GetFaces = lambda: [floor, end]
    edges = [*low, *(rounds if ends else [])]
    floor.GetEdges = lambda: edges
    shaft.GetEdges = lambda: [*high, *rims]
    install_eval(nx, [*low, *high, *rounds, *rims])
    data = {
        int(floor.Tag): (22, [50, 0, floor_z], [0, 0, 1], 0.0, 1),
        int(shaft.Tag): (16, [0, 0, 0], [1, 0, 0], 15.0, 1),
        int(cap.Tag): (22, [30, 0, 0], [1, 0, 0], 0.0, 1),
        int(end.Tag): (16, [42, 0, 0], [0, 0, 1], half, -1),
        **{int(w.Tag): (22, [50, off, 12], [0, 1, 0], 0.0, 1) for w in walls},
    }

    def ask(tag):
        kind, point, way, radius, sense = data[int(tag)]
        return kind, point, way, [0] * 6, radius, 0.0, sense

    nx.uf.Modeling.AskFaceData = ask
    body = NS(Tag=77, IsSolidBody=True, GetFaces=lambda: [floor, shaft, *walls, end])
    nx.part.Bodies = [body]
    return low, NS(uf=nx.uf, nx=nx.nx, part=nx.part, checkpoint=lambda: None,
                   ref=lambda o, kind: {"id": o.ref})  # fmt: skip


def test_a_keyway_is_read_with_its_sizes_and_where_to_cut_it():
    low, tx = shaft_with_keyway(drawing_nx())
    (row,) = sections.keyways(tx)
    assert (row["width"], row["depth"], row["diameter"], row["count"]) == (8.0, 4.0, 30.0, 1)
    assert row["edges"] == [e.ref for e in low] and row["opens"] == [0, 0, 1]
    assert row["center"] == [42, 0, 11] and row["toward"] == [-1, 0, 0]  # out of the keyway
    assert row["other_cut"] == {"center": [62, 0, 11], "toward": [1, 0, 0]}
    (place,) = row["places"]  # 28 long, 8 from the shoulder at x 30
    assert (place["length"], place["distance"]) == (28.0, 8.0)
    assert place["shoulder_at"] == [30, 0, 0] and place["at"] == [[38, 0, 11], [66, 0, 11]]
    assert len(row["outline"]) == 6 and set(row["edges"]) < set(row["outline"])
    assert place["shoulder"] not in row["outline"]


def test_square_ends_give_no_cut_and_a_pocket_off_the_axis_is_no_keyway():
    _, tx = shaft_with_keyway(drawing_nx(), ends=False)
    (row,) = sections.keyways(tx)
    assert "center" not in row and sections.cut_of(row, [("v:1", FRONT)]) is None
    _, tx = shaft_with_keyway(drawing_nx(), off=3.0)
    assert sections.keyways(tx) == []


KEYWAY = {"kind": "keyway", "width": 8.0, "depth": 4.0, "diameter": 30.0, "axis": [1, 0, 0],
          "opens": [0, 0, 1], "edges": ["e:71", "e:72"], "rim": "e:73", "count": 1,
          "center": [42, 0, 11], "toward": [-1, 0, 0]}  # fmt: skip


FRONT = ((1, 0, 0), (0, 0, 1))  # right and up on the sheet, in part coordinates
RIGHT = ((0, 1, 0), (0, 0, 1))
LYING = ((0, 0, 1), (-1, 0, 0))  # the front view turned by -90 degrees


def test_the_section_looks_along_the_shaft_in_the_view_that_shows_it():
    assert sections.cut_of(KEYWAY, [("v:1", RIGHT), ("v:2", FRONT)]) == ("v:2", [-1, 0])
    upright = {**KEYWAY, "toward": [0, 0, 1]}
    assert sections.cut_of(upright, [("v:2", FRONT)]) == ("v:2", [0, 1])
    assert sections.cut_of(upright, [("v:2", LYING)]) == ("v:2", [1, 0])
    aslant = {**KEYWAY, "toward": [0.6, 0, 0.8]}
    assert sections.cut_of(aslant, [("v:2", FRONT)]) is None
    assert sections.cut_of(KEYWAY, [("v:2", None)]) is None


def test_the_keyway_gets_its_width_and_the_size_to_the_far_side():
    plan = sections.plan(KEYWAY, "v:9", RIGHT, [100, 100], 2.0, [{"length": 8, "fit": "P9"}])
    width, floor = plan.lines
    assert (width.side, width.low, width.high) == ("top", 92, 108)
    assert width.arguments["orientation"] == "horizontal"
    assert (floor.side, floor.low, floor.high) == ("right", 70, 122)  # 26 from the back
    assert floor.arguments["far_side"] and floor.arguments["second"] == "e:73"
    side = sections.plan({**KEYWAY, "opens": [0, -1, 0]}, "v:9", RIGHT, [100, 100], 1.0, [])
    assert [n.side for n in side.lines] == ["left", "top"]
    assert (side.lines[1].low, side.lines[1].high) == (89, 115)
    aslant = {**KEYWAY, "opens": [0, 0.6, 0.8]}
    assert sections.plan(aslant, "v:9", RIGHT, [0, 0], 1, []) is None


def bush(nx, *, thread=False):
    """d 60 x 100 along z: a bore d 30 with a d 40 x 10 seat at z 0."""
    outer, seat, bore = (nx.face(kind="cylinder") for _ in range(3))
    bottom, top, floor = (nx.face(kind="plane") for _ in range(3))
    up = (0, 0, 1)
    rims = {name: arc_edge(nx, (0, 0, z), r, normal=up) for name, z, r in (
        ("o0", 0, 30), ("o1", 100, 30), ("s0", 0, 20), ("s1", 10, 20), ("b0", 10, 15),
        ("b1", 100, 15))}  # fmt: skip
    of = {"o0": [outer, bottom], "o1": [outer, top], "s0": [seat, bottom], "s1": [seat, floor],
          "b0": [bore, floor], "b1": [bore, top]}  # fmt: skip
    for name, edge in rims.items():
        edge.GetFaces = lambda name=name: of[name]
    faces = [outer, seat, bore, bottom, top, floor]
    for face in faces:
        face.GetEdges = lambda face=face: [rims[n] for n, f in of.items() if face in f]
    install_eval(nx, list(rims.values()))
    data = {int(outer.Tag): (16, 30.0, 1), int(seat.Tag): (16, 20.0, -1),
            int(bore.Tag): (16, 15.0, -1)}  # fmt: skip

    def ask(tag):
        kind, radius, sense = data.get(int(tag), (22, 0.0, 1))
        return kind, [0, 0, 0], list(up), [0] * 6, radius, 0.0, sense

    nx.uf.Modeling.AskFaceData = ask
    nx.part.Bodies = [NS(Tag=77, IsSolidBody=True, GetFaces=lambda: faces)]
    if thread:
        nx.part.Features = [NS(FeatureType="THREADED HOLE", GetEdges=lambda: [
            rims["b0"], rims["b1"]], JournalIdentifier="THREADED HOLE(3)",
            GetFeatureName=lambda: "M30")]  # fmt: skip
    return rims, NS(uf=nx.uf, nx=nx.nx, part=nx.part, checkpoint=lambda: None,
                    ref=lambda o, kind: {"id": o.ref})  # fmt: skip


def test_the_bores_of_a_turned_part_are_read_with_their_steps():
    rims, tx = bush(drawing_nx())
    (row,) = sections.read(tx, True)
    assert (row["kind"], row["diameter"], row["length"]) == ("bore", 60, 100)
    assert row["steps"] == [{"diameter": 30, "edge": rims["b1"].ref, "at": 50},
                            {"diameter": 40, "edge": rims["s0"].ref, "at": -50}]  # fmt: skip
    (depth,) = row["lengths"]
    assert (depth["first"], depth["from"], depth["to"]) == (rims["s0"].ref, -50, -40)
    assert depth["second"] in (rims["s1"].ref, rims["b0"].ref)
    assert sections.read(tx, False) == []  # another view shows them
    _, tx = bush(drawing_nx(), thread=True)
    assert [s["diameter"] for s in sections.read(tx, True)[0]["steps"]] == [40]


def test_the_bore_section_stands_in_line_under_its_view():
    _, tx = bush(drawing_nx())
    (row,) = sections.read(tx, True)
    assert sections.cut_of(row, [("v:1", LYING)]) == ("v:1", [0, -1])
    assert sections.cut_of(row, [("v:1", LYING)], first_angle=False) == ("v:1", [0, 1])
    assert sections.cut_of(row, [("v:1", FRONT)]) is None  # upright
    plan = sections.plan(row, "v:9", LYING, [150, 80], 1.0, [])
    assert [(n.side, n.low, n.high, n.feature) for n in plan.lines] == [
        ("right", 65, 95, "bore"), ("left", 60, 100, "bore"), ("bottom", 100, 110, "")]  # fmt: skip
    wide, high = sections.room(row, 1.0)
    x, y = sections.spot(row, [0, 0, wide, high], 1.0)
    assert x == wide / 2 and y + 30 < high - sections.LABEL and y - 30 > 10


def test_the_cut_goes_through_the_end_whose_letters_stay_clear():
    row = {
        **KEYWAY,
        "rim_at": [80, 0, 0],
        "other_cut": {"center": [62, 0, 11], "toward": [1, 0, 0]},
    }
    line = lambda high: placing.Line({}, "top", 100, high, 6)  # noqa: E731
    view = placing.ViewPlan("v:1", [100, 85, 180, 115], [line(130), line(180)])
    rim = [{"id": "e:73", "center": [180, 100]}]
    # Through x 42 the letters stand at 175 to 182, where the line of the 80 runs.
    assert sections.clearest(row, FRONT, rim, view, 1.0)["center"] == [62, 0, 11]
    view.lines = [line(125)]  # now through x 62 they stand at 122 to 129
    assert sections.clearest(row, FRONT, rim, view, 1.0)["center"] == [42, 0, 11]
    assert sections.clearest(row, FRONT, [], view, 1.0) is row


def test_the_letters_of_a_cutting_line_are_kept_free():
    rows = [{"details": {"bounds": [10, 20, 13, 24], "text": ["<WID1*0@SX_SEG_START_LETTER_ATTR>"]}},
            {"details": {"bounds": [50, 50, 60, 60], "text": ["Note"]}}]  # fmt: skip
    assert sections.letters(rows, [-1, 0]) == [[-22, 20, 13, 24]]
    assert [sections.name_of(n) for n in (0, 8)] == ["A-A", "J-J"]


def test_the_plan_names_the_keyways():
    nx = plan_nx()
    nx.block(80, 50, 20)
    assert run(nx, "nx_get_drawing_plan").data["sections"] == []


class Cutting(Tools):
    """The scripted drawing of a shaft with one keyway."""

    keyways = (KEYWAY,)

    def nx_get_drawing_plan(self, args):
        return {"sections": list(self.keyways)}

    def nx_create_drawing_sheet(self, args):
        made = super().nx_create_drawing_sheet(args)
        self.sheets[-1]["details"]["size"] = list(SIZES[args["size"]])
        return made

    def nx_create_drawing_view(self, args):
        if args["type"] != "section":
            made = super().nx_create_drawing_view(args)
            self.views[-1]["sheet_axes"] = FRONT
            return made
        made = super().nx_create_drawing_view({**args, "orientation": "right"})
        return {**made, "sheet_axes": RIGHT}

    def nx_create_drawing_dimension(self, args):
        if args["first"] != "e:71":
            return super().nx_create_drawing_dimension(args)
        self.dims += 1
        return {
            "dimension": {"id": f"dm:{self.dims}", "value": 26.0 if args.get("far_side") else 8.0}
        }


def test_the_drawing_cuts_the_keyway_and_sets_the_fit_of_its_width(monkeypatch):
    tools = Cutting(monkeypatch)
    ok = run(drawing_nx(), "nx_create_part_drawing", tolerances=[{"length": 8, "fit": "P9"}])
    assert ok.ok, ok
    (cut,) = [a for a in tools.made("nx_create_drawing_view") if a["type"] == "section"]
    assert cut["parent"] == "v:1" and cut["center"] == [42, 0, 11]
    assert cut["arrow_direction"] == [-1, 0]
    width, floor = [a for a in tools.made("nx_create_drawing_dimension") if a["first"] == "e:71"]
    assert width["orientation"] == "horizontal" and width["second"] == "e:72"
    assert floor["far_side"] and floor["second"] == "e:73" and floor["orientation"] == "vertical"
    assert ["A-A"] in [a["text"] for a in tools.made("nx_create_note")]
    names = [t for t, _ in tools.calls]  # the cutting line stands before the dimensions
    assert names.index("nx_create_note") < names.index("nx_create_drawing_dimension")
    assert any(d.get("tolerance") == "P9" and d["value"] == 8 for d in ok.data["dimensions"])
    (left,) = [x for x in ok.data["report"] if x.startswith("!")]  # its length is still open
    assert "add its length" in left and ok.data["problems"] == 1


@pytest.mark.parametrize("change", [{"center": None}, {"toward": [0.6, 0, 0.8]}])
def test_a_keyway_without_a_section_is_named(monkeypatch, change):
    row = {k: v for k, v in {**KEYWAY, **change}.items() if v is not None}
    tools = Cutting(monkeypatch)
    tools.keyways = (row,)
    ok = run(drawing_nx(), "nx_create_part_drawing")
    assert not [a for a in tools.made("nx_create_drawing_view") if a["type"] == "section"]
    left = [t for t in ok.data["report"] if t.startswith("! Keyway 8 wide")]
    assert ok.data["problems"] == 2 and "length" in left[0] and "no section view" in left[1]


# ---- the dimension to the far side of a round --------------------------------------------------


def far_nx(monkeypatch=None):
    """A round d 20 seen face on with a floor edge 6 above its centre."""
    nx, view, rim, _face, objects = shaft_nx()
    rim_on = arc_edge(nx, (0, 0, 0), 10, normal=(0, 0, 1))
    rim_on.GetFaces = rim.GetFaces
    floor = line_edge(nx, (-3, 6, 0), (3, 6, 0))
    install_eval(nx, [rim_on, floor])
    objects.update({int(o.Tag): o for o in (rim_on, floor)})
    return nx, view, rim_on, floor, objects


def test_a_dimension_reaches_the_far_side_of_a_round():
    nx, view, rim, floor, _ = far_nx()
    nx.on_commit("LinearDimensionBuilder", dimension_hook(nx, 16.0))
    asked = {"view": view.ref, "kind": "linear", "first": floor.ref, "second": rim.ref}
    ok = run(nx, "nx_create_drawing_dimension", **asked, orientation="vertical", far_side=True)
    assert ok.ok, ok
    assert ok.data["dimension"]["value"] == 16 and ok.data["dimension"]["expected"] == 16
    assert nx.live_builders == 0
    bad = run(nx, "nx_create_drawing_dimension", **asked, orientation="aligned", far_side=True)
    assert bad.error["field"] == "/orientation"
    alone = {k: v for k, v in asked.items() if k != "second"}
    bad = run(nx, "nx_create_drawing_dimension", **{**alone, "kind": "diameter"}, far_side=True)
    assert bad.error["field"] == "/far_side"


def test_a_wrong_side_is_never_kept():
    nx, view, rim, floor, objects = far_nx()
    nx.refuse("LinearDimensionBuilder")
    tried = []

    def vertical(_first, second, _text, _origin):
        tried.append(second.ObjectAssocModifier)
        made = dimension_hook(nx, 16.0 if second.ObjectAssocModifier == 50 else 4.0)(
            NS(Origin=NS(OriginPoint=NS(X=1.0, Y=2.0, Z=0.0)))
        )
        objects[made.Tag] = made
        return made.Tag

    kinds = NS(TANGENCY=4, END_POINT=1, ARC_CENTER=2)
    nx.nx.UF = NS(Drf=NS(Object=NS, Text=NS, AssocType=kinds))
    nx.uf.Drf = NS(CreateVerticalDim=vertical)
    ok = run(nx, "nx_create_drawing_dimension", view=view.ref, kind="linear", first=floor.ref,
             second=rim.ref, orientation="vertical", far_side=True)  # fmt: skip
    assert ok.ok, ok
    assert tried == [0, 50] and ok.data["dimension"]["value"] == 16


# ---- an upright shaft lies on the sheet --------------------------------------------------------


def test_an_upright_shaft_is_turned():
    (row,) = vp.views_of([40, 40, 200], "turned")
    assert row == {"orientation": "front", "role": "base", "size": [200, 40], "turn": -90.0}
    assert "turn" not in vp.views_of([200, 40, 40], "turned")[0]
    nx = views_nx()
    angles = {}
    nx.uf.Draw.SetViewAngle = lambda tag, a: angles.update({int(tag): a})
    nx.uf.Draw.AskViewAngle = lambda tag: angles[int(tag)] % 360
    asked = {"sheet": nx.sheet_obj.ref, "orientation": "front", "turn": -90}
    ok = run(nx, "nx_create_drawing_view", type="base", **asked)
    assert ok.ok and list(angles.values()) == [-90.0]
    nx.uf.Draw.AskViewAngle = lambda tag: 0.0
    assert not run(nx, "nx_create_drawing_view", type="base", **asked).ok
    parent = ok.data["view"]["id"]
    bad = run(nx, "nx_create_drawing_view", type="projected", parent=parent, turn=90)
    assert bad.error["field"] == "/turn"


def test_centre_lines_nx_adds_by_itself_are_dropped():
    nx = views_nx()
    kept, own = NS(Tag=501), NS(Tag=502)
    nx.part.Annotations.Centerlines = [kept]
    make = nx.part.DraftingViews.UpdateViews

    def updated(views):  # NX with "create with centre lines" switched on
        if own not in nx.part.Annotations.Centerlines:
            nx.part.Annotations.Centerlines.append(own)
        return make(views)

    nx.part.DraftingViews.UpdateViews = updated
    dropped = []
    nx.session.UpdateManager.AddToDeleteList = dropped.extend
    nx.uf.Draw.SetViewAngle = lambda tag, a: None
    nx.uf.Draw.AskViewAngle = lambda tag: -90.0
    ok = run(nx, "nx_create_drawing_view", type="base", sheet=nx.sheet_obj.ref,
             orientation="front", turn=-90)  # fmt: skip
    assert ok.ok, ok
    assert dropped == [own]


def test_a_fit_too_long_for_its_bore_shows_only_its_class():
    wants = [{"diameter": 30, "fit": "H7"}]
    # Drawn on NX 2512: 34.7 mm with the deviations, 18 mm without.
    length, wide, display = placing._text(30, "⌀", wants[0], 30.0)
    assert (wide, display) == (False, "symbol") and abs(length - 18) < 0.5
    length, wide, display = placing._text(30, "⌀", wants[0], 60.0)
    assert (wide, display) == (True, "symbol_and_deviations") and abs(length - 34.7) < 0.5


# ---- the length and place of a keyway ----------------------------------------------------------

TOP = ((1, 0, 0), (0, 1, 0))  # looks into a keyway open to +z
PLACE = {"length": 28.0, "distance": 8.0, "shoulder": "e:74", "shoulder_at": [30, 0, 0],
         "ends": ["e:75", "e:76"], "at": [[38, 0, 11], [66, 0, 11]]}  # fmt: skip
PLACED = {**KEYWAY, "rim_at": [80, 0, 0], "places": [PLACE]}


def test_the_drawing_looks_into_the_keyway():
    def drawn(ext, opens):
        row = vp.views_of(ext, "turned", opens)[0]
        return row["orientation"], row.get("turn"), row["size"]

    assert drawn([80, 30, 30], [0, 0, 1]) == ("top", None, [80, 30])
    assert drawn([80, 30, 30], [0, 0, -1]) == ("bottom", None, [80, 30])
    assert drawn([80, 30, 30], [0, -1, 0]) == ("front", None, [80, 30])
    assert drawn([30, 80, 30], [1, 0, 0]) == ("right", None, [80, 30])
    assert drawn([30, 80, 30], [0, 0, 1]) == ("top", -90.0, [80, 30])
    assert drawn([30, 30, 80], [0, 1, 0]) == ("back", -90.0, [80, 30])
    aslant = [0, 0.6, 0.8]
    assert drawn([80, 30, 30], aslant) == drawn([80, 30, 30], None)
    assert vp.views_of([80, 50, 30], "prismatic", [0, 0, 1]) == vp.views_of(
        [80, 50, 30], "prismatic"
    )


def test_the_length_of_a_keyway_and_its_place_are_dimensioned_where_it_is_seen_face_on():
    rim = [{"id": "e:73", "center": [180, 100]}]
    view = placing.ViewPlan("v:1", [100, 85, 180, 115])
    fit = [{"length": 8, "fit": "P9"}]
    assert sections.lengthwise(PLACED, TOP, rim, view, 1.0, fit) == 1
    length, place = view.lines
    assert (length.side, length.low, length.high) == ("bottom", 138, 166)
    assert (length.arguments["first"], length.arguments["second"]) == ("e:75", "e:76")
    assert (place.low, place.high, place.arguments["first"]) == (130, 138, "e:74")
    assert place.arguments["far_side"] and place.arguments["orientation"] == "horizontal"
    assert place.display == ""  # P9 is the width's, not this 8
    side = placing.ViewPlan("v:1", [100, 85, 180, 115])
    assert sections.lengthwise(PLACED, FRONT, rim, side, 1.0, []) == 0 and side.lines == []


def test_a_fit_goes_to_the_width_of_a_keyway_not_to_its_place():
    from nx_mcp.domains.drawing import layout

    rows = [{"id": "dm:1", "kind": "length", "value": 8.0, "feature": "keyway"},
            {"id": "dm:2", "kind": "length", "value": 8.0}]  # fmt: skip
    assert layout.toleranced(rows, {"length": 8, "fit": "P9"}) == ([rows[1]], "")


class FaceOn(Cutting):
    keyways = ({**PLACED, "rim": "e:6", "rim_at": [100, 0, 0], "outline": ["e:75", "e:76"]},)

    def nx_create_drawing_view(self, args):
        made = super().nx_create_drawing_view(args)
        if args["type"] != "section":
            self.views[-1]["sheet_axes"] = TOP
        return made

    def nx_list_view_edges(self, args):
        data = super().nx_list_view_edges(args)
        x, y = self.nx_get_drawing_view(args)["details"]["center"]
        arc = {"type": "circle", "radius": 4.0, "start": [x, y - 4], "end": [x, y + 4]}
        data["items"] += [{**arc, "id": r, "center": [x + dx, y]}
                          for r, dx in (("e:75", -8), ("e:76", 12))]  # fmt: skip
        return data

    def nx_create_drawing_dimension(self, args):
        if args["first"] in ("e:74", "e:75"):
            self.dims += 1
            return {"dimension": {"id": f"dm:{self.dims}",
                                  "value": 8.0 if args["first"] == "e:74" else 28.0}}  # fmt: skip
        return super().nx_create_drawing_dimension(args)


def test_the_drawing_gives_a_keyways_length_and_place(monkeypatch):
    tools = FaceOn(monkeypatch)
    ok = run(drawing_nx(), "nx_create_part_drawing", tolerances=[{"length": 8, "fit": "P9"}])
    assert ok.ok, ok
    assert tools.made("nx_create_drawing_view")[0]["orientation"] == "top"
    asked = tools.made("nx_create_drawing_dimension")
    pairs = {(a["first"], a["second"]) for a in asked if a["first"] in ("e:74", "e:75")}
    assert pairs == {("e:74", "e:75"), ("e:75", "e:76")}
    assert not [a for a in asked if a["kind"] == "radius"]  # the width says it
    assert ok.data["problems"] == 0, ok.data["report"]
    fits = [d for d in ok.data["dimensions"] if d.get("tolerance") == "P9"]
    assert len(fits) == 1


def test_a_dimension_takes_the_middle_of_a_round_end():
    nx, view, _rim, _face, objects = shaft_nx()
    ends = [arc_edge(nx, (x, 0, 0), 4, full=False) for x in (0, 20)]
    for e, way in zip(ends, (1.0, -1.0), strict=True):
        x = e.curve[1][0]
        e.curve = ("arc", [x, 0.0, 0.0], 4.0, [0.0, way, 0.0], [-way, 0.0, 0.0], math.pi)
    install_eval(nx, ends)
    objects.update({int(o.Tag): o for o in ends})
    nx.on_commit("LinearDimensionBuilder", dimension_hook(nx, 28.0))
    asked = {"view": view.ref, "kind": "linear", "first": ends[0].ref, "second": ends[1].ref,
             "far_side": True}  # fmt: skip
    ok = run(nx, "nx_create_drawing_dimension", **asked, orientation="horizontal")
    assert ok.ok, ok
    assert ok.data["dimension"]["expected"] == 28
    bad = run(nx, "nx_create_drawing_dimension", **asked, orientation="vertical")
    assert bad.error["code"] == "NX_WRONG_GEOMETRY"
    assert nx.live_builders == 0
