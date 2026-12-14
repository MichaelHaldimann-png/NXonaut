"""nx_create_view_dimensions: the NX-free plan and the calls it makes on the fake."""

from types import SimpleNamespace as NS

import pytest

from nx_mcp.core.errors import fail
from nx_mcp.domains.drawing import auto_dimensions as auto
from nx_mcp.domains.drawing import dimension_kinds as more
from nx_mcp.domains.drawing import dimensions as dims
from tests.kit import run
from tests.unit.drawing.fakes import arc_edge, drawing_nx, install_eval, line_edge


def v(x, length=10.0):
    return {"type": "line", "orientation": "vertical", "center": [x, 50.0], "length": length}


def h(y, length=10.0):
    return {"type": "line", "orientation": "horizontal", "center": [50.0, y], "length": length}


def c(x, y, r, closed=True):
    return {"type": "circle", "center": [x, y], "radius": r, "closed": closed}


def test_positions_dedupe_lines_and_holes_and_start_at_the_datum():
    rows = [("e:1", v(100)), ("e:2", v(10, 40)), ("e:3", v(10.0001, 5)), ("e:4", c(40, 30, 4)),
            ("e:5", c(10, 30, 4)), ("e:6", h(0))]  # fmt: skip
    assert auto.positions(rows, 0) == [("e:2", 10), ("e:4", 40), ("e:1", 100)]
    assert [p[0] for p in auto.positions(rows, 0, datum="e:1")] == ["e:1", "e:2", "e:4"]
    assert auto.positions(rows, 1) == [("e:6", 0.0), ("e:4", 30)]


def test_sizes_group_holes_and_arcs_by_radius():
    rows = [("e:1", c(0, 0, 4)), ("e:2", c(9, 0, 4)), ("e:3", c(5, 5, 10)),
            ("e:4", c(1, 1, 3, closed=False)), ("e:5", {"type": "circle", "center": [0, 0]})]  # fmt: skip
    assert auto.sizes(rows, closed=True) == [("e:3", 10.0, 1), ("e:1", 4.0, 2)]
    assert auto.sizes(rows, closed=False) == [("e:4", 3.0, 1)]


def test_plan_overall_only_takes_the_extremes():
    rows = [("e:1", v(0)), ("e:2", v(30)), ("e:3", v(80)), ("e:4", h(0)), ("e:5", h(20))]
    todo = auto.plan(rows, ["overall"])
    assert [p[0] for p in todo["x"]] == ["e:1", "e:3"] and todo["overall"]
    assert todo["holes"] == [] and todo["radii"] == []


def plate_nx():
    nx = drawing_nx()
    sheet = nx.make_sheet()
    view = nx.make_view(sheet, "TOP@1", pos=(100, 100), scale=1.0)
    edges = NS(
        left=line_edge(nx, (0, 0, 20), (0, 50, 20)),
        right=line_edge(nx, (80, 0, 20), (80, 50, 20)),
        bottom=line_edge(nx, (0, 0, 20), (80, 0, 20)),
        top=line_edge(nx, (0, 50, 20), (80, 50, 20)),
        hole1=arc_edge(nx, (20, 25, 20), 4),
        hole2=arc_edge(nx, (60, 25, 20), 4),
    )
    every = list(vars(edges).values())
    install_eval(nx, every)
    curves = [NS(Tag=9000 + i, GetLength=lambda: 1.0) for i in range(len(every))]
    parents = {9000 + i: (1, [int(e.Tag)]) for i, e in enumerate(every)}
    view.DraftingBodies = [NS(DraftingCurves=curves)]
    nx.uf.Draw.AskDraftingCurveParents = lambda tag: parents[int(tag)]
    by_tag = {int(e.Tag): e for e in every}
    nx.nx.TaggedObjectManager = NS(GetTaggedObject=lambda tag: by_tag[int(tag)])
    return nx, view, edges


@pytest.fixture
def calls(monkeypatch):
    made = []

    def dimension_set(tx, view, kind, objects, snap, direction, origin, datum):
        made.append((kind, direction, datum[0], list(objects)))
        rows = [{"id": f"a:{len(made)}{i}"} for i in range(len(objects))]
        return {"dimension_set": {"id": f"a:{len(made)}"}, "dimensions": rows}

    def radial(tx, view, ref, kind, origin):
        made.append((kind, ref))
        if kind == "radius":
            fail("NX_BUILD_FAILED", "refused")
        return {"dimension": {"id": f"a:r{len(made)}"}}

    monkeypatch.setattr(more, "dimension_set", dimension_set)
    monkeypatch.setattr(dims, "_radial", radial)
    monkeypatch.setattr(auto.dimension_text, "write_appended", lambda d, w: made.append(w))
    return made


def test_dimension_view_makes_baseline_sets_and_one_diameter_per_size(calls):
    nx, view, e = plate_nx()
    ok = run(nx, "nx_create_view_dimensions", view=view.ref)
    assert ok.ok, ok
    sets = [m for m in calls if m[0] == "baseline"]
    assert sets[0][1:] == ("horizontal", e.left.ref, [e.hole1.ref, e.hole2.ref, e.right.ref])
    assert sets[1][1] == "vertical" and sets[1][2] == e.bottom.ref
    assert sets[1][3] == [e.hole1.ref, e.top.ref]
    assert ("diameter", e.hole1.ref) in calls
    assert len(ok.data["dimension_sets"]) == 2 and ok.data["counts"]["skipped"] == 0


def test_dimension_view_refuses_overall_with_positions_and_unknown_datums(calls):
    nx, view, _ = plate_nx()
    bad = run(nx, "nx_create_view_dimensions", view=view.ref, include=["positions", "overall"])
    assert not bad.ok and bad.error["field"] == "/include"
    bad = run(nx, "nx_create_view_dimensions", view=view.ref, datum_x="e:99999")
    assert not bad.ok
