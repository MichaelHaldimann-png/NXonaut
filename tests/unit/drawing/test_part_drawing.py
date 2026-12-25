"""nx_create_part_drawing: the plan, shaft diameters from the side and the one-call recipe."""

import math
from types import SimpleNamespace as NS

import pytest

from nx_mcp.core import catalogue
from nx_mcp.core.errors import NXError
from nx_mcp.core.tx import Tx
from nx_mcp.domains.drawing import common, layout, marks, placing, recipe
from nx_mcp.kit import drawing
from tests.kit import run
from tests.unit.drawing.fakes import arc_edge, drawing_nx, install_eval, make_view
from tests.unit.drawing.test_dimensions import dimension_hook

# ---- the plan --------------------------------------------------------------------------------


def step(ref, x, diameter, face):
    """The end circle of a shaft step, drawn edge-on at sheet x."""
    r = diameter / 2
    return {"id": ref, "type": "line", "start": [x, 100 - r], "end": [x, 100 + r],
            "center": [x, 100], "length": diameter, "orientation": "vertical",
            "edge_on": True, "diameter": diameter, "face": face}  # fmt: skip


SHAFT = [step("e:1", 0, 20, "fa:1"), step("e:2", 30, 20, "fa:1"), step("e:3", 30, 35, "fa:2"),
         step("e:4", 70, 35, "fa:2"), step("e:5", 70, 20, "fa:3"), step("e:6", 100, 20, "fa:3")]  # fmt: skip


def test_a_tolerance_finds_its_dimension_or_says_why_not():
    dims = [{"id": "dm:1", "kind": "diameter", "value": 20.0, "feature": "shaft"},
            {"id": "dm:2", "kind": "diameter", "value": 20.0},
            {"id": "dm:3", "kind": "length", "value": 40.0},
            {"id": "dm:4", "kind": "length", "value": 40.0},
            {"id": "dm:5", "kind": "length", "value": 12.0}]  # fmt: skip

    def ids(want):
        return [d["id"] for d in layout.toleranced(dims, want)[0]]

    assert ids({"diameter": 20, "fit": "k6"}) == ["dm:1", "dm:2"]
    assert ids({"diameter": 20, "fit": "H7"}) == ["dm:2"]  # never a hole class on a shaft
    assert ids({"length": 12, "upper": 0.1}) == ["dm:5"]
    assert "2 dimensions" in layout.toleranced(dims, {"length": 40, "upper": 0.1})[1]
    assert layout.toleranced(dims, {"diameter": 99, "fit": "h6"})[1]
    assert layout.tolerance_of({"diameter": 20, "fit": "k6"})["shaft"] == "k6"
    assert layout.tolerance_of({"length": 1, "upper": 0.1}) == {"type": "symmetric", "upper": 0.1}
    assert layout.tolerance_name({"length": 40, "upper": 0.1, "lower": -0.05}) == "40 +0.1/-0.05"


# ---- a diameter seen from the side -----------------------------------------------------------


def shaft_nx(sign=1):
    """A cylinder d 20 along x, seen from the front, with two silhouette curves."""
    nx = drawing_nx()
    view = make_view(nx, nx.make_sheet(), pos=(200, 150))
    end = arc_edge(nx, (40, 0, 0), 10, normal=(1, 0, 0))
    face = nx.face()
    end.GetFaces = lambda: [face]
    install_eval(nx, [end])
    nx.uf.Modeling.AskFaceData = lambda tag: (16, [0, 0, 0], [1, 0, 0], [0] * 6, 10.0, 0.0, sign)
    nx.uf.Modeling.TraceARay = lambda *a: (0, [])
    curves = [NS(Tag=9000 + i, GetLength=lambda: 40.0) for i in range(3)]
    parents = {9000: [int(end.Tag)], 9001: [int(face.Tag)], 9002: [int(face.Tag)]}
    view.DraftingBodies = [NS(DraftingCurves=curves)]
    nx.uf.Draw.AskDraftingCurveParents = lambda tag: (1, parents[int(tag)])
    objects = {int(o.Tag): o for o in (end, face)}
    nx.nx.TaggedObjectManager = NS(GetTaggedObject=lambda tag: objects[int(tag)])
    return nx, view, end, face, objects


def test_view_edges_name_the_diameter_of_an_outside_cylinder_only():
    nx, view, end, face, _ = shaft_nx()
    row = run(nx, "nx_list_view_edges", view=view.ref).data["items"][0]
    assert row["id"] == end.ref and row["edge_on"] and row["diameter"] == 20.0
    assert row["face"] == face.ref
    nx, view, *_ = shaft_nx(sign=-1)  # a bore
    assert "diameter" not in run(nx, "nx_list_view_edges", view=view.ref).data["items"][0]


def test_view_edges_mark_the_rims_of_threaded_holes():
    nx, view, end, face, _ = shaft_nx()
    end_normal = arc_edge(nx, (40, 0, 0), 2.5, normal=(0, 0, 1))
    end_normal.GetFaces = lambda: [face]
    install_eval(nx, [end, end_normal])
    lookup = {int(o.Tag): o for o in (end, end_normal, face)}
    nx.nx.TaggedObjectManager = NS(GetTaggedObject=lambda tag: lookup[int(tag)])
    view.DraftingBodies = [NS(DraftingCurves=[NS(Tag=9100 + i, GetLength=lambda: 5.0)
                                              for i in range(2)])]  # fmt: skip
    parents = {9100: [int(end.Tag)], 9101: [int(end_normal.Tag)]}
    nx.uf.Draw.AskDraftingCurveParents = lambda tag: (1, parents[int(tag)])
    nx.part.Features = [NS(FeatureType="HOLE PACKAGE", GetEdges=lambda: [end_normal],
                           GetFeatureName=lambda: "M6 x 1.0 Gewindebohrung(3)",  # German NX
                           JournalIdentifier="THREADED HOLE(3)")]  # fmt: skip
    rows = {r["id"]: r for r in run(nx, "nx_list_view_edges", view=view.ref).data["items"]}
    assert rows[end_normal.ref]["threaded"] and "threaded" not in rows[end.ref]


def test_a_shaft_diameter_is_measured_between_the_silhouettes():
    nx, view, end, *_ = shaft_nx()
    nx.on_commit("LinearDimensionBuilder", dimension_hook(nx, 20.0))
    ok = run(nx, "nx_create_drawing_dimension", view=view.ref, kind="diameter", first=end.ref)
    assert ok.ok, ok
    assert ok.data["dimension"]["value"] == 20 and ok.data["dimension"]["expected"] == 20
    assert ok.data["origin"][0] > 240  # right of the shaft's right end, not across it
    assert nx.live_builders == 0


def test_a_shaft_diameter_falls_back_to_the_end_edge_and_never_keeps_a_wrong_value():
    nx, view, end, _face, objects = shaft_nx()
    nx.refuse("LinearDimensionBuilder")
    asked = []

    def cylindrical(first, second, _text, _origin):
        asked.extend([first.ObjectAssocModifier, second.ObjectAssocModifier])
        made = dimension_hook(nx, 20.0)(NS(Origin=NS(OriginPoint=NS(X=1.0, Y=2.0, Z=0.0))))
        objects[made.Tag] = made
        return made.Tag

    nx.nx.UF = NS(Drf=NS(Object=NS, Text=NS, AssocType=NS(TANGENCY=4)))
    nx.uf.Drf = NS(CreateCylindricalDim=cylindrical)
    ok = run(nx, "nx_create_drawing_dimension", view=view.ref, kind="diameter", first=end.ref)
    assert ok.ok, ok
    assert abs(asked[0] - asked[1]) == 50  # opposite sides of the circle, in %

    nx.uf.Drf.CreateCylindricalDim = lambda *a: 1 / 0
    bad = run(nx, "nx_create_drawing_dimension", view=view.ref, kind="diameter", first=end.ref)
    assert (
        bad.error["code"] == "NX_UNSUPPORTED_GEOMETRY" and len(bad.error["details"]["tried"]) == 2
    )


# ---- the whole drawing in one call -------------------------------------------------------------

PAGE = {"next_offset": None}


class Tools:
    """Scripted child calls; every call is checked against the real tool's schema."""

    def __init__(self, monkeypatch, **results):
        self.calls, self.results = [], results
        self.sheets, self.views, self.dims = [], [], 0
        monkeypatch.setattr(Tx, "run", lambda tx, tool, args, **kw: self.answer(tool, args, **kw))

    def answer(self, tool, args, mode):
        spec = catalogue.get(tool)
        spec.check(args)
        assert mode == "recipe" and spec.effect in ("model", "read") and spec.runs == "nx"
        self.calls.append((tool, args))
        found = self.results.get(tool)
        if found is None:
            found = getattr(self, tool, lambda a: {})
        data = found(args) if callable(found) else found
        if isinstance(data, Exception):
            raise data
        return {"data": data}

    def nx_measure_bounds(self, args):
        return {"min": [0, -17.5, -17.5], "max": [100, 17.5, 17.5]}

    def nx_create_drawing_sheet(self, args):
        self.sheets.append({"id": "sh:1", "kind": "drawing_sheet", "name": "SHT1",
                            "details": {"active": True, "size": [297, 210], "scale": [1, 1]}})  # fmt: skip
        return {"sheet": {"id": "sh:1"}}

    def nx_create_drawing_view(self, args):
        x, y = args["position"]
        ref = f"v:{len(self.views) + 1}"
        self.views.append({"id": ref, "kind": "drawing_view", "name": ref, "type": args["type"],
                           "orientation": args["orientation"],
                           "details": {"sheet": "SHT1", "center": [x, y],
                                       "bounds": [x - 50, y - 18, x + 50, y + 18]}})  # fmt: skip
        return {"view": {"id": ref}, "center": [x, y], "position": [x, y]}

    def nx_get_drawing_view(self, args):
        return next(v for v in self.views if v["id"] == args["view"])

    def nx_list_objects(self, args):
        rows = {"drawing_sheet": self.sheets, "drawing_view": self.views}.get(args["kind"], [])
        return {"items": rows, "page": PAGE}

    def nx_list_view_edges(self, args):
        x, y = self.nx_get_drawing_view(args)["details"]["center"]
        move = lambda p: [p[0] + x - 50, p[1] + y - 100]  # noqa: E731
        rows = [{**e, **{k: move(e[k]) for k in ("start", "end", "center")}} for e in SHAFT]
        return {"items": rows, "page": PAGE}

    def nx_create_drawing_dimension(self, args):
        self.dims += 1
        at = {e["id"]: e for e in SHAFT}
        value = at[args["first"]]["diameter"] if args["kind"] == "diameter" else abs(
            at[args["first"]]["center"][0] - at[args["second"]]["center"][0])  # fmt: skip
        x, y = args["origin"]
        return {"dimension": {"id": f"dm:{self.dims}", "value": value},
                "bounds": [x - 5, y - 5, x + 5, y + 5]}  # fmt: skip

    def nx_edit_dimension(self, args):
        fit = args.get("tolerance", {}).get("type") == "fit"
        return {"tolerance": {"shaft_upper": 0.015, "shaft_lower": 0.002} if fit else {}}

    def nx_edit_drawing_view(self, args):
        if "position" in args:  # the view and its border move together
            x, y = args["position"]
            row = self.nx_get_drawing_view(args)["details"]
            row.update(center=[x, y], bounds=[x - 50, y - 18, x + 50, y + 18])
        return {}

    def nx_get_attributes(self, args):
        return {"items": [{"attributes": []}]}

    def nx_get_material(self, args):
        return {"items": [{"material": "Steel"}]}

    def nx_get_drawing_table(self, args):
        return {"table": None}

    def made(self, tool):
        return [a for t, a in self.calls if t == tool]


def test_one_call_draws_dimensions_and_sets_the_given_tolerances(monkeypatch):
    tools = Tools(monkeypatch)
    ok = run(drawing_nx(), "nx_create_part_drawing", general_tolerance="ISO 2768-fH",
             tolerances=[{"diameter": 20, "fit": "k6"}, {"length": 30, "upper": 0.1, "lower": 0},
                         {"diameter": 50, "fit": "H7"}])  # fmt: skip
    assert ok.ok, ok
    data = ok.data
    assert data["sheet"]["id"] == "sh:1" and [v["type"] for v in data["views"]] == ["base", "base"]
    shafts = [d for d in data["dimensions"] if d.get("feature") == "shaft"]
    assert [(d["value"], d.get("tolerance")) for d in shafts] == [
        (20, "k6"),
        (35, None),
        (20, "k6"),
    ]
    given = [a["tolerance"] for a in tools.made("nx_edit_dimension")]
    assert given[0] == {"type": "fit", "shaft": "k6", "display": "symbol"}
    assert given[-1] == {"type": "bilateral", "upper": 0.1, "lower": 0}
    assert data["problems"] == 1 and any("⌀50 H7" in line for line in data["report"])
    # Ø20 has no room for its deviations: they stand in a note.
    assert tools.made("nx_create_note")[0]["text"] == ["<O>20 k6  +0,015 / +0,002"]
    line = tools.made("nx_create_centerline")
    assert line == [{"view": "v:1", "kind": "between_edges", "objects": ["e:1", "e:6"]}]
    picture = tools.made("nx_edit_drawing_view")[-1]
    assert picture["style"] == {"rendering": "fully_shaded", "hidden_font": "invisible"}
    rows = tools.made("nx_create_drawing_table")[0]["rows"]
    assert "ISO 2768-fH" in sum(rows, [])


def test_an_axis_nx_refuses_is_drawn_step_by_step(monkeypatch):
    def line(args):
        return NXError("NX_BUILD_FAILED", "no") if args["kind"] == "between_edges" else {"ok": 1}

    tools = Tools(monkeypatch, nx_create_centerline=line)
    assert run(drawing_nx(), "nx_create_part_drawing").data["problems"] == 0
    faces = [a["objects"] for a in tools.made("nx_create_centerline") if a["kind"] == "axis"]
    assert faces == [["fa:1"], ["fa:2"], ["fa:3"]]


def test_threaded_holes_get_a_callout_and_else_their_diameter(monkeypatch):
    def hole(ref, x):
        return {"id": ref, "type": "circle", "start": [x + 2.5, 100], "end": [x + 2.5, 100],
                "center": [x, 100], "radius": 2.5, "threaded": True}  # fmt: skip

    asked, refuse = [], []

    def dimension(args):
        asked.append(args["kind"])
        if args["kind"] == "hole_callout" and refuse:
            return NXError("NX_WRONG_KIND", "not a hole feature")
        return {"dimension": {"id": "dm:1", "value": 5.0},
                "callout": {"through": True} if args["kind"] == "hole_callout" else {}}  # fmt: skip

    edges = {"items": [hole("e:1", 80), hole("e:2", 120)], "page": PAGE}
    for kinds in (["hole_callout"], ["hole_callout", "diameter"]):
        asked.clear()
        tools = Tools(monkeypatch, nx_list_view_edges=edges, nx_create_drawing_dimension=dimension)
        ok = run(drawing_nx(), "nx_create_part_drawing")
        assert ok.data["problems"] == 0 and asked == ["linear", *kinds]
        through = {} if refuse else {"after": "through"}
        assert tools.made("nx_edit_dimension")[-1]["appended"] == {"before": "2\u00d7", **through}
        refuse.append(True)


def test_a_fit_nx_does_not_take_is_written_as_text(monkeypatch):
    def edit(args):
        return NXError("NX_INVALID_ARGUMENT", "no class s6") if "tolerance" in args else {"ok": 1}

    tools = Tools(monkeypatch, nx_edit_dimension=edit)
    ok = run(drawing_nx(), "nx_create_part_drawing", tolerances=[{"diameter": 35, "fit": "s6"}])
    assert ok.ok and ok.data["problems"] == 0
    assert tools.made("nx_edit_dimension")[-1]["appended"] == {"after": " s6"}


def test_a_refused_dimension_is_reported_and_a_refused_sheet_ends_the_call(monkeypatch):
    refused = NXError("NX_BUILD_FAILED", "no")
    Tools(monkeypatch, nx_create_drawing_dimension=refused)
    ok = run(drawing_nx(), "nx_create_part_drawing")
    assert ok.ok and ok.data["problems"] == 1 and ok.data["dimensions"] == []
    Tools(monkeypatch, nx_create_drawing_sheet=refused)
    assert run(drawing_nx(), "nx_create_part_drawing").error["code"] == "NX_BUILD_FAILED"


def test_what_a_refused_step_made_is_taken_back(monkeypatch):
    nx = drawing_nx()
    undone = []
    undo = nx.session.UndoToMark
    monkeypatch.setattr(nx.session, "UndoToMark",
                        lambda *a: (undone.append(a[0]), undo(*a)), raising=False)  # fmt: skip
    tools = Tools(monkeypatch, nx_create_drawing_dimension=NXError("NX_BUILD_FAILED", "no"))
    ok = run(nx, "nx_create_part_drawing")
    assert (
        ok.ok
        and undone
        and len(undone) == len([c for c in tools.calls if c[0] == "nx_create_drawing_dimension"])
    )  # each half-made dimension, not the drawing


def test_a_datum_stands_straight_off_its_surface():
    target = marks.Target("fc:1", [100, 50], [140, 50], [0.0, -1.0])
    mark = marks.Mark("datum", 0, "v:1", "nx_create_gdt", {}, [target], 6.0, 6.0)
    for used in ([], [marks.Placed(target, [0, 0, 1, 1], [120, 50], [120, 40])]):
        spot = marks.place(mark, [95, 50, 145, 90], [], [], used, [20, 10, 200, 200])
        assert spot and spot.box[3] < 50 and spot.arrow[1] == 50
        assert spot.stub[0] == pytest.approx(spot.arrow[0])  # square to the surface
        assert spot.box[0] == pytest.approx(spot.stub[0] + marks.STUB)
        assert not used or abs(spot.arrow[0] - 120) >= marks.APART


def test_a_cancelled_step_stops_the_drawing(monkeypatch):
    Tools(monkeypatch, nx_set_sheet_borders=NXError("NX_CANCELLED", "stopped"))  # optional step
    assert run(drawing_nx(), "nx_create_part_drawing").error["code"] == "NX_CANCELLED"


@pytest.mark.parametrize(
    "want",
    [
        {"fit": "H7"},
        {"diameter": 5, "length": 5, "fit": "H7"},
        {"diameter": 5},
        {"diameter": 5, "fit": "H7", "upper": 1},
        {"length": 5, "upper": 0.1, "lower": 0.2},
        {"length": 5, "upper": -0.1},
    ],
)
def test_unclear_tolerances_are_refused_before_nx(monkeypatch, want):
    tools = Tools(monkeypatch)
    bad = run(drawing_nx(), "nx_create_part_drawing", tolerances=[want])
    assert bad.error["field"] == "/tolerances/0" and not tools.calls


def test_a_recipe_runs_any_nx_tool_but_no_session_tool(monkeypatch):
    nx = drawing_nx()
    make_view(nx, nx.make_sheet())
    seen = []

    def steps():
        seen.append((yield recipe.Step("nx_list_objects", {"kind": "drawing_view"})))
        seen.append((yield recipe.Step("nx_undo_operation", {}, optional=True)))

    def drawn(_run):
        yield from steps()
        return {"id": "sh:1", "name": "none"}

    monkeypatch.setattr(recipe, "drawn", drawn)
    ok = run(nx, "nx_create_part_drawing")
    assert ok.ok, ok
    assert len(seen[0]["items"]) == 1 and seen[1] is None


def test_a_warning_of_a_step_is_dropped_once_the_finished_sheet_was_checked(monkeypatch):
    warned = {"code": "NX_VIEW_OVERLAP", "message": "over a view"}
    other = {"code": "NX_UPDATE_WARNING", "message": "late"}
    clean = {"texts": 5, "faults": [], "fixes": [], "missing": []}
    refused = NXError("NX_UNSUPPORTED_OPTION", "no")
    for look, left in ((clean, [other]), (refused, [warned, other])):
        tools = Tools(monkeypatch, nx_check_drawing=look)

        def step(tx, tool, args, tools=tools, **kw):
            if tool == "nx_create_drawing_sheet":
                tx.warnings.extend([warned, other])
            return tools.answer(tool, args, **kw)

        monkeypatch.setattr(Tx, "run", step)
        ok = run(drawing_nx(), "nx_create_part_drawing")
        assert ok.ok and [w for w in ok.warnings if w in (warned, other)] == left
        assert not tools.made("nx_get_drawing_table")  # its own sheet has no title block yet


def test_a_thread_without_a_depth_is_named(monkeypatch):
    rim = {"id": "e:1", "type": "circle", "start": [82.5, 100], "end": [82.5, 100],
           "center": [80, 100], "radius": 2.5, "threaded": True}  # fmt: skip
    callout = {"through": False, "text": ["M6"], "parameters": {"major_diameter": 6.0}}

    def drawn():
        Tools(monkeypatch, nx_list_view_edges={"items": [rim], "page": PAGE},
              nx_create_drawing_dimension={"dimension": {"id": "dm:1", "value": 5.0},
                                           "callout": callout})  # fmt: skip
        return " ".join(run(drawing_nx(), "nx_create_part_drawing").data["report"])

    assert "the depth of the thread" in drawn()
    callout["parameters"]["depth"] = 12.0
    assert "the depth of the thread" not in drawn()


# ---- functional surfaces ---------------------------------------------------------------------


class Marking(Tools):
    """Also draws symbols and frames: NX takes the origin as the upper left corner."""

    def __init__(self, monkeypatch, **results):
        super().__init__(monkeypatch, **results)
        self.boxes = {}

    def _mark(self, args, width, height):
        ref = f"an:{len(self.boxes) + 1}"
        x, y = args["origin"]
        self.boxes[ref] = [x, y - height, x + width, y]
        return {"annotation": {"id": ref}, "box": self.boxes[ref]}

    def nx_create_gdt(self, args):
        return self._mark(args, 8 if "letter" in args else 40, 7)

    def nx_create_drawing_symbol(self, args):
        return self._mark(args, 24, 10)

    def nx_edit_annotation(self, args):
        a, b, c, d = self.boxes[args["annotation"]]
        x, y = args["position"]
        self.boxes[args["annotation"]] = [x, y - (d - b), x + c - a, y]
        return {}


def seats(a, b):
    ground = {"ra": 0.8, "process": "ground"}
    runout = {"characteristic": "circular_runout", "tolerance": 0.02, "datums": ["A-B"]}
    return [{"face": a, **ground, "datum": "A"}, {"face": b, **ground, "datum": "B"},
            {"diameter": 35, "ra": 1.6, "geometry": [runout]}]  # fmt: skip


def test_surfaces_get_their_symbols_datums_and_frames(monkeypatch):
    nx = drawing_nx()
    a, b = nx.face().ref, nx.face().ref
    tools = Marking(monkeypatch)
    edges = tools.nx_list_view_edges
    placed, real = [], marks.place_all

    def place_all(*args):
        placed.extend(found := real(*args))
        return found

    monkeypatch.setattr(marks, "place_all", place_all)

    def with_faces(args):
        data, spans = edges(args), {a: (0, 1), b: (4, 5)}  # rows of SHAFT at its ends
        data["faces"] = [
            {"id": f, "seen": "outline", "diameter": 20.0, "out": [[0, 1], [0, -1]],
             "lines": [[data["items"][k][side] for k in spans[f]] for side in ("end", "start")]}
            for f in args.get("faces", [])
        ]  # fmt: skip
        return data

    tools.results["nx_list_view_edges"] = with_faces
    ok = run(nx, "nx_create_part_drawing", surfaces=seats(a, b), general_roughness=3.2)
    assert ok.ok, ok
    gdt, finish = tools.made("nx_create_gdt"), tools.made("nx_create_drawing_symbol")
    assert [g["letter"] for g in gdt[:2]] == ["A", "B"]  # before the frame that names them
    frame = gdt[2]["frame"]
    assert frame["datums"] == ["A-B"] and frame["comma"]  # 0,02, as the dimensions
    for one in placed:  # no leader runs through the text of another mark
        assert not any(
            placing.crosses(one.arrow, one.stub, other.box) for other in placed if other is not one
        )
        assert all(math.dist(one.arrow, other.arrow) >= marks.APART
                   for other in placed if other is not one)  # fmt: skip
    assert gdt[2]["object"] == "fa:2"
    assert [(s["roughness_ra"], s.get("process")) for s in finish] == [
        ("0,8", "ground"), ("0,8", "ground"), ("1,6", None), ("3,2", None)]  # fmt: skip
    assert "object" not in finish[-1]
    assert tools.made("nx_create_note")[-1]["text"] == ["(Ra 0,8  Ra 1,6)"]
    boxes = list(tools.boxes.values())
    for i, box in enumerate(boxes):
        assert box[0] > 20 and box[2] < 287 and box[1] > 10 and box[3] < 200
        assert not any(placing.overlap(box, other) for other in boxes[i + 1 :])
    assert {m["surface"] for m in ok.data["marks"]} == {a, b, "⌀35"}
    assert ok.data["problems"] == 0, ok.data["report"]


def test_what_cannot_be_drawn_is_named(monkeypatch):
    Marking(monkeypatch)
    wanted = [
        {"diameter": 20, "ra": 0.8, "datum": "A"},  # two seats of that size
        {"diameter": 35, "geometry": [
            {"characteristic": "concentricity", "tolerance": 0.02, "datums": ["A"]},
            {"characteristic": "circular_runout", "tolerance": 0.02, "datums": ["A"]}]},
        {"diameter": 99, "ra": 0.8},
    ]  # fmt: skip
    report = " | ".join(run(drawing_nx(), "nx_create_part_drawing", surfaces=wanted).data["report"])
    assert "2 surfaces have this diameter" in report and "name its face" in report
    assert "concentricity belongs to the axis" in report
    assert "circular_runout left out, datum A" in report
    assert "⌀99: no view shows this surface" in report


@pytest.mark.parametrize(
    "surface",
    [
        {"ra": 0.8},
        {"diameter": 20},
        {"diameter": 20, "datum": "A", "process": "ground"},
        {"diameter": 20, "geometry": [{"characteristic": "circular_runout", "tolerance": 0.1}]},
        {"diameter": 20, "geometry": [
            {"characteristic": "position", "tolerance": 0.1, "datums": ["C"]}]},
        {"diameter": 20, "datum": "A", "geometry": [
            {"characteristic": "flatness", "tolerance": 0.1, "datums": ["A"]}]},
    ],
)  # fmt: skip
def test_unclear_surfaces_are_refused_before_nx(monkeypatch, surface):
    tools = Marking(monkeypatch)
    refused = run(drawing_nx(), "nx_create_part_drawing", surfaces=[surface])
    assert not refused.ok and refused.error["code"] == "NX_INVALID_ARGUMENT" and not tools.calls


# ---- where a leader ends -----------------------------------------------------------------------


def test_a_leader_ends_on_the_outline_nearest_to_its_text():
    nx, view, end, face, _ = shaft_nx()  # d 20 along x, its end at x = 40
    start = arc_edge(nx, (0, 0, 0), 10, normal=(1, 0, 0))
    install_eval(nx, [end, start])
    face.GetEdges = lambda: [start, end]
    nx.uf.Modeling.AskFaceData = lambda tag: (16, [0, 0, 0], [1, 0, 0], [0] * 6, 10.0, 0.0, 1)
    nx.uf.Modeling.AskPointContainment = lambda p, tag: 1
    rows = run(nx, "nx_list_view_edges", view=view.ref, faces=[face.ref]).data["faces"]
    assert rows[0]["seen"] == "outline" and rows[0]["diameter"] == 20.0
    (up, down), (above, below) = rows[0]["lines"], rows[0]["out"]
    assert abs(up[0][1] - down[0][1]) == pytest.approx(20) and above == [-v for v in below]
    tx = NS(uf=nx.uf, nx=nx.nx, part=nx.part)
    for line, way in ((up, above), (down, below)):
        far = [line[0][0] + 5, line[0][1] + 30 * way[1]]
        spot = common._nearest_rim(tx, view, face, far)
        at = drawing.to_sheet(tx, view, spot)
        assert at[1] == pytest.approx(line[0][1])  # that side of the shaft, not its middle
        wanted = [(line[0][0] + line[1][0]) / 2 + 1.3, line[0][1]]
        spot = common._nearest_rim(tx, view, face, far, wanted)
        at = drawing.to_sheet(tx, view, spot)
        assert at[:2] == pytest.approx(wanted)  # where the caller wants its end


def test_a_bore_has_no_outline_outside_a_section():
    nx, view, _end, face, _ = shaft_nx(sign=-1)
    assert common.outline_of(NS(uf=nx.uf, nx=nx.nx, part=nx.part), view, face) == []
