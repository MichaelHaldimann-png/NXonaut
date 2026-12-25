"""nx_check_drawing: faults of a finished sheet, their repair and the recipe's last look."""

import math
from types import SimpleNamespace as NS

import pytest

from nx_mcp.core.errors import NXError
from nx_mcp.domains.drawing import check_drawing, legible, recipe, undrawn
from nx_mcp.domains.drawing.legible import Label, Page, Span
from tests.kit import run
from tests.kit.objects import Object, point
from tests.unit.drawing.fakes import arc_edge, drawing_nx, install_eval, line_edge, make_view

FRAME = [20.0, 10.0, 410.0, 287.0]


def straight(ref, axis, low, high, at, along=None, width=13.2, height=3.5, out=1.0, foot=100.0):
    """A dimension whose text stands ``at`` across its axis and ``along`` it (its middle)."""
    along = (low + high) / 2 if along is None else along
    center = [along, at] if axis == 0 else [at, along]
    feet = tuple([v, foot] if axis == 0 else [foot, v] for v in (low, high))
    return Label(ref, ref, center, width, height, 90.0 * axis, list(center),
                 Span(axis, low, high, feet, out))  # fmt: skip


def leader(ref, pivot, center, width=9.0, level=False, angle=None):
    turn = math.degrees(math.atan2(center[1] - pivot[1], center[0] - pivot[0]))
    angle = legible.reading(turn) if angle is None else angle
    return Label(ref, ref, list(center), width, 3.5, 0.0 if level else angle, list(center),
                 pivot=pivot, level=level)  # fmt: skip


def kinds(labels, page=None):
    page = page or Page(FRAME)
    return {(f["id"], f["kind"]) for a in labels for f in legible.faults(a, labels, page)}


def repaired(labels, page=None, movable=None):
    page = page or Page(FRAME)
    moved = {m.ref: m for m in legible.repair(labels, page, movable)}
    after = [moved.get(a.ref, a) for a in labels]
    return moved, kinds(after, page)


def test_a_fit_that_starts_at_the_middle_runs_over_its_extension_line_and_is_centred():
    # The shaft as NX 2512 drew it on 2026-12-24: dia 25 g6 began at the line's middle.
    text = straight("dm:6", 1, 97.6, 122.5, 224.9, along=116.6)
    fine = straight("dm:1", 0, 102.5, 132.5, 134.0, width=5)
    assert kinds([text, fine]) == {("dm:6", "covered"), ("dm:6", "off_middle")}
    text.origin = [223.2, 110.0]  # NX's corner of the text
    moved, left = repaired([text, fine])
    assert left == set() and set(moved) == {"dm:6"}
    assert moved["dm:6"].center[1] == pytest.approx(110.05)
    assert moved["dm:6"].origin == pytest.approx([223.2, 103.45])  # moved as one piece


def test_a_text_too_long_for_its_line_stands_beside_it():
    over = straight("dm:1", 0, 100, 106, 120, width=14)
    moved, left = repaired([over])
    assert not left
    assert moved["dm:1"].center[0] == pytest.approx(100 - 7 - 1.5)
    beside = straight("dm:1", 0, 100, 106, 120, along=88, width=14)
    assert kinds([beside]) == set()


def test_texts_over_texts_lines_and_the_part_are_found_and_parted():
    a = straight("dm:1", 0, 100, 160, 120)
    b = straight("dm:2", 0, 100, 165, 121)
    assert {k for _r, k in kinds([a, b])} == {"covered"}
    moved, left = repaired([a, b])
    assert left == set() and len(moved) == 1  # one of them makes room
    # A diameter's text on the outline of a flange (6x dia 9 on the first sheets).
    page = Page(FRAME, circles=[([200.0, 150.0], 60.0)], views=[[140, 90, 260, 210]])
    hole = leader("dm:3", (155.0, 150.0), [142.0, 150.0])
    assert kinds([hole], page) == {("dm:3", "covered")}
    moved, left = repaired([hole], page)
    x, y = moved["dm:3"].center
    assert not left and math.hypot(x - 200, y - 150) > 60  # outside the part
    # Within the outline but on no line it stays where it is.
    assert kinds([leader("dm:3", (155.0, 150.0), [170.0, 150.0])], page) == set()


def test_a_leader_text_turns_with_its_leader_and_a_callout_stays_level():
    page = Page(FRAME, edges=[([120, 100], [120, 200])])
    turning = leader("dm:1", (100.0, 150.0), [120.0, 150.0])
    turning.origin = [115.5, 151.75]
    moved, left = repaired([turning], page)
    new = moved["dm:1"]
    assert not left
    arm = legible.turned([-4.5, 1.75], new.angle)
    assert new.origin == pytest.approx([new.center[0] + arm[0], new.center[1] + arm[1]])
    moved, _ = repaired([leader("dm:2", (100.0, 150.0), [120.0, 150.0], level=True)], page)
    assert moved["dm:2"].angle == 0.0


def test_frame_and_table_are_kept_clear():
    page = Page(FRAME, blocks=[[230, 10, 410, 45]])
    note = Label("a:1", "NOTE", [240.0, 43.0], 40, 4, note=True)
    out = straight("dm:1", 0, 100, 160, 286.5)
    assert kinds([note, out], page) == {("a:1", "in_table"), ("dm:1", "outside_frame")}
    _moved, left = repaired([note], page)
    assert not left
    # What may not move stays, and is still named.
    moved, left = repaired([note], page, movable=set())
    assert not moved and left == {("a:1", "in_table")}


def test_the_text_box_follows_the_corner_nx_places_the_text_by():
    center, _ = check_drawing.text_label([223.2, 110], 13.2, 3.5, [223.2, 110], 90.0)
    assert center == pytest.approx([224.95, 116.6])  # as on the first live sheet
    center, _ = check_drawing.text_label([223.2, 123.2], 13.2, 3.5, [223.2, 110], 90.0)
    assert center == pytest.approx([224.95, 116.6])  # an upright box gives the same text
    assert check_drawing.text_label([10, 20], 6, 4, [0, 0], 0.0)[0] == [13, 18]


# ---- the tool on the fake --------------------------------------------------------------------


class Dimension(Object):
    pass


def sheet_nx():
    """A 100 x 40 plate with a hole; one dimension of 100 whose text starts at the middle."""
    nx = drawing_nx()
    sheet = nx.make_sheet()
    view = make_view(nx, sheet, pos=(100, 100))
    corners = [(0, 0, 0), (100, 0, 0), (100, 40, 0), (0, 40, 0)]
    edges = [line_edge(nx, a, b) for a, b in zip(corners, corners[1:] + corners[:1], strict=True)]
    edges.append(arc_edge(nx, (30, 20, 0), 5))
    install_eval(nx, edges)
    curves = [
        NS(Tag=9000 + i, GetLength=lambda n=n: n) for i, n in enumerate((100, 40, 100, 40, 32))
    ]
    by_tag = {int(e.Tag): e for e in edges}
    view.DraftingBodies = [NS(DraftingCurves=curves)]
    nx.uf.Draw.AskDraftingCurveParents = lambda tag: (1, [int(edges[int(tag) - 9000].Tag)])
    nx.nx.TaggedObjectManager = NS(GetTaggedObject=lambda tag: by_tag[int(tag)])
    texts = {}

    def add(kind, value, origin, measured):
        dim = type(kind, (Object,), {})(kind)
        dim.ComputedSize, dim.AnnotationOrigin = value, point(*origin, 0.0)
        dim.OwningPart, dim.IsOccurrence = nx.part, False
        dim.NumberOfAssociativities = len(measured)
        dim.GetAssociativity = lambda i: NS(FirstObject=measured[i - 1], ObjectView=view)
        nx.part.Dimensions.append(dim)
        texts[int(dim.Tag)] = dim
        return dim

    length = add("HorizontalDimension", 100.0, (150, 160), [edges[3], edges[1]])

    def box(tag):
        at = texts[int(tag)].AnnotationOrigin
        return [at.X, at.Y, 0.0], 8.0, 3.5

    nx.uf.Drf = NS(AskAnnotationTextBox=box)
    sheet.View.AskVisibleObjects = lambda: list(nx.part.Dimensions)
    return nx, view, edges, length, add


def test_the_tool_reads_the_sheet_names_faults_moves_and_missing_sizes():
    nx, view, edges, length, add = sheet_nx()
    ok = run(nx, "nx_check_drawing")
    assert ok.ok, ok
    data = ok.data
    assert data["texts"] == 1
    assert [(f["kind"], f["distance"]) for f in data["faults"]] == [("off_middle", 4.0)]
    assert data["fixes"] == [{"annotation": data["faults"][0]["id"], "position": [146.0, 160.0]}]
    assert [(m["kind"], m["size"], m["view"]) for m in data["missing"]] == [
        ("diameter", 10.0, view.ref), ("overall", 40.0, view.ref)]  # fmt: skip
    assert data["missing"][0]["edge"] == edges[4].ref
    length.AnnotationOrigin = point(146, 160, 0)
    add("VerticalDimension", 40.0, (215, 116), [edges[0], edges[2]])
    add("DiameterDimension", 10.0, (110, 170), [edges[4]])
    clean = run(nx, "nx_check_drawing", sheet="SHT1").data
    assert clean["texts"] == 3 and clean["missing"] == [] == clean["faults"] == clean["fixes"]


def test_a_sheet_without_views_and_a_text_nx_does_not_locate():
    nx = drawing_nx()
    nx.make_sheet()
    assert run(nx, "nx_check_drawing").error["field"] == "/sheet"
    nx, *_ = sheet_nx()
    nx.uf.Drf = NS(AskAnnotationTextBox=lambda tag: 1 / 0)
    data = run(nx, "nx_check_drawing").data
    assert data["unread"] == 1 and data["texts"] == 0


# ---- the recipe's last look ----------------------------------------------------------------------


def play(looks, *, own=True, dimensions=("dm:1",), refuse=()):
    """Run ``recipe.check`` on scripted looks; ``(report, calls)``."""
    report = recipe.Report(part_name="x", root=None)
    report.dimensions = [{"id": d} for d in dimensions]
    calls, looks = [], list(looks)
    steps = recipe.check(report, {"id": "sh:1"}, own)
    try:
        step = next(steps)
        while True:
            calls.append((step.tool, step.arguments))
            data = {}
            if step.tool == "nx_check_drawing":
                data = looks.pop(0)
            elif step.tool == "nx_create_drawing_dimension":
                data = {"dimension": {"id": "dm:7", "value": 9.0}}
            step = steps.send(None if step.tool in refuse else data)
    except StopIteration:
        return report, calls


FAULT = {"kind": "off_middle", "id": "dm:1", "text": "25"}
MOVE = {"annotation": "dm:1", "position": [1.0, 2.0]}
CLEAN = {"texts": 3, "faults": [], "fixes": [], "missing": []}


def test_the_recipe_moves_its_own_texts_and_looks_again():
    first = {"texts": 3, "faults": [FAULT, {**FAULT, "id": "dm:9"}], "missing": [],
             "fixes": [MOVE, {**MOVE, "annotation": "dm:9"}]}  # fmt: skip
    report, calls = play([first, CLEAN])
    assert [t for t, _ in calls] == ["nx_check_drawing", "nx_edit_annotation", "nx_check_drawing"]
    assert calls[1][1] == MOVE  # never the engineer's dm:9
    assert report.problems == 0 and "1 text moved, all clear" in report.lines[-1]
    _report, calls = play([CLEAN])
    assert len(calls) == 1  # nothing found: one look


def test_what_stays_wrong_is_named():
    covered = {"kind": "covered", "id": "dm:1", "text": "⌀9", "by": ["dm:2", "the part"]}
    left = {
        **CLEAN,
        "faults": [covered],
        "missing": [{"kind": "overall", "size": 40.0, "view": "v:1"}],
    }
    report, _ = play([{**left, "fixes": [MOVE]}, left])
    assert report.problems == 2
    assert "⌀9: covered by another text or line and the part" in report.lines[-2]
    assert "Missing size: 40" in report.lines[-1]


def test_a_missing_size_is_added_once_on_a_sheet_of_its_own():
    gap = {**CLEAN, "missing": [{"kind": "diameter", "size": 9.0, "view": "v:1", "edge": "e:1"}]}
    report, calls = play([gap, CLEAN])
    assert calls[1] == ("nx_create_drawing_dimension",
                        {"view": "v:1", "kind": "diameter", "first": "e:1"})  # fmt: skip
    assert report.problems == 0 and report.dimensions[-1]["value"] == 9.0
    report, calls = play([gap], own=False)
    assert len(calls) == 1 and report.problems == 0
    report, _ = play([None])
    assert report.problems == 1 and "could not be checked" in report.lines[-1]


def test_a_refused_check_does_not_undo_the_drawing(monkeypatch):
    from tests.unit.drawing.test_part_drawing import Tools

    Tools(monkeypatch, nx_check_drawing=NXError("NX_UNSUPPORTED_OPTION", "no"))
    ok = run(drawing_nx(), "nx_create_part_drawing")
    assert ok.ok and ok.data["problems"] == 1 and "could not be checked" in ok.data["report"][-1]


# ---- what NX draws with the frame ------------------------------------------------------------------


def framed(nx, extra):
    """The sheet shows the inner frame, the arrow at its bottom middle and ``extra``."""
    sheet = next(iter(nx.part.DrawingSheets))
    width, height = sheet.Length, sheet.Height
    mid = width / 2

    def line(a, b):
        made = type("Line", (Object,), {})("Line")
        made.StartPoint, made.EndPoint = point(*a, 0.0), point(*b, 0.0)
        return made

    corners = [(20, 10), (width - 10, 10), (width - 10, height - 10), (20, height - 10)]
    lines = [line(a, b) for a, b in zip(corners, corners[1:] + corners[:1], strict=True)]
    lines += [line((mid, 10), (mid, 15)), line((mid - 3.5, 13), (mid + 3.5, 13)),
              line((mid, 7), (mid, 16)), line((60, 60), (60, 65))]  # fmt: skip
    sheet.View.AskVisibleObjects = lambda: [*lines, *extra, *nx.part.Dimensions]
    return mid


def test_a_table_under_a_mark_of_the_frame_is_named(monkeypatch):
    nx, *_ = sheet_nx()
    table = type("TableSection", (Object,), {})("TableSection")
    table.OwningPart, table.IsOccurrence = nx.part, False
    mid = framed(nx, [table])
    boxes = {int(table.Tag): [mid - 40, 10, mid + 100, 45]}
    real = check_drawing.drawing.annotation_box

    def box(tx, obj, sh):
        found = boxes.get(int(obj.Tag))
        return (found, found) if found else real(tx, obj, sh)

    monkeypatch.setattr(check_drawing.drawing, "annotation_box", box)

    def named():
        faults = run(nx, "nx_check_drawing").data["faults"]
        return [f["by"] for f in faults if f["text"].startswith("Table")]

    assert named() == [["the frame"]]
    boxes[int(table.Tag)] = [mid + 4.5, 10, mid + 100, 45]  # beside the arrow
    assert named() == []


def test_views_over_each_other_are_named():
    nx, view, edges, *_ = sheet_nx()
    assert not [f for f in run(nx, "nx_check_drawing").data["faults"] if "views" in f["kind"]]
    make_view(
        nx, next(iter(nx.part.DrawingSheets)), pos=(110, 105)
    ).DraftingBodies = view.DraftingBodies
    faults = run(nx, "nx_check_drawing").data["faults"]
    assert [f["by"] for f in faults if f["kind"] == "views_overlap"]


def test_a_text_on_a_mark_of_the_frame_is_covered():
    page = Page(FRAME, marks=[([215.0, 10.0], [215.0, 16.0])])
    note = Label("a:1", "NOTE", [214.0, 13.0], 20, 4, note=True)
    assert legible.covered(note, [note], page) == ["the frame"]
    assert repaired([note], page)[1] == set()


def test_a_callout_right_on_its_leader_is_named():
    nx, _view, edges, _length, add = sheet_nx()
    add("HoleDimension", 6.0, (150, 180), [edges[4]])  # 8 x 3.5: its underside is at 176.5
    at = [176.25]

    def data(tag, mask, cycle, ann):
        return (1, ann, 1, 5, 1, [0, 0], 0.0) if cycle == 0 else (0, ann, 0, 0, 0, [0, 0], 0.0)

    nx.uf.Drf.AskAnnData = data
    nx.uf.Drf.AskAnnLineSegEnds = lambda i, ann: (ann, [140.0, at[0], 158.0, at[0]])

    def own():
        faults = run(nx, "nx_check_drawing").data["faults"]
        return [f for f in faults if f.get("by") == ["its own line"]]

    assert len(own()) == 1
    at[0] = 175.3
    assert own() == []


def test_a_leader_is_read_from_the_two_boxes_nx_gives():
    lines = check_drawing.leader_lines
    # Read on live NX 2512: a frame right of its arrow, a surface symbol under it.
    frame = ([195, 156.5, 224.71, 162.5], [155, 152.5, 224.71, 162.5])
    assert lines("DraftingFcf", *frame, 1.0) == [((190, 159.5), (155, 152.5))]
    finish = ([167, 72.5, 189.45, 81.5], [155, 72.5, 189.45, 117.5])
    assert lines("DraftingSurfaceFinishSymbol", *finish, 1.0) == [((162, 72.5), (155, 117.5))]
    # The stub right of the frame, its arrow back past the left side.
    back = ([155, 90, 184, 96], [150.5, 90, 189, 115])
    assert lines("DraftingFcf", *back, 1.0) in (
        [((189, 93), (150.5, 115))], [((150.5, 93), (189, 115))])  # fmt: skip
    clear = ([155, 90, 184, 96], [120, 90, 189, 115])
    assert lines("DraftingFcf", *clear, 1.0) == [((189, 93), (120, 115))]
    alone = [97, 60, 119.45, 69]
    assert lines("DraftingSurfaceFinishSymbol", alone, alone, 1.0) == []
    # The stub under a symbol's own texts: its leader runs up through them.
    through = ([155, 72.5, 177, 85.5], [155, 72.5, 177, 117.5])
    assert lines("DraftingSurfaceFinishSymbol", *through, 1.0) == [((166, 72.5), (166, 117.5))]


def test_a_leader_over_a_text_is_named(monkeypatch):
    nx, *_ = sheet_nx()
    real, boxes = check_drawing.drawing.annotation_box, {}

    def mark(text, bounds):
        obj = type("DraftingFcf", (Object,), {})("DraftingFcf")
        obj.AnnotationOrigin = point(text[0], text[3], 0.0)
        obj.OwningPart, obj.IsOccurrence = nx.part, False
        obj.GetText = lambda: ["ground"]
        boxes[int(obj.Tag)] = (bounds, text)
        return obj

    seat = mark([60, 56, 72, 60], [60, 56, 72, 60])
    other = mark([20, 36, 32, 40], [20, 36, 90, 70])  # its leader: from (37, 38) to (90, 70)
    sheet = next(iter(nx.part.DrawingSheets))
    sheet.View.AskVisibleObjects = lambda: [*nx.part.Dimensions, seat, other]
    monkeypatch.setattr(check_drawing.drawing, "annotation_box",
                        lambda tx, obj, sh: boxes.get(int(obj.Tag)) or real(tx, obj, sh))  # fmt: skip

    def covered():
        faults = run(nx, "nx_check_drawing").data["faults"]
        return [len(f["by"]) for f in faults if f["kind"] == "covered" and f["text"] == "ground"]

    assert covered() == [1]
    boxes[int(other.Tag)] = ([20, 6, 90, 40], [20, 36, 32, 40])
    assert covered() == []
    boxes[int(other.Tag)] = ([5, 36, 37, 42], [20, 36, 32, 40])  # back over its own text
    faults = run(nx, "nx_check_drawing").data["faults"]
    assert [f["by"] for f in faults if f["text"] == "ground"] == [["its own line"]]


def test_a_part_with_fillets_is_checked_with_the_rows_the_views_give(monkeypatch):
    from tests.unit.drawing.test_worth import forged

    nx, _view, edges, *_ = sheet_nx()
    rows = [{k: v for k, v in row.items() if k != "id"} for row in forged(extra=1)]  # as read
    monkeypatch.setattr(check_drawing, "shown_edges",
                        lambda *a, **k: [(edges[0], dict(row)) for row in rows])  # fmt: skip
    checked = run(nx, "nx_check_drawing")
    assert checked.ok, checked
    sizes = {(m["kind"], m["size"]) for m in checked.data["missing"]}
    assert ("diameter", 20) in sizes and ("radius", 25.739) not in sizes


def test_a_bore_diameter_in_a_section_is_checked_against_its_extension_lines(monkeypatch):
    """d 30 H7 whose deviations run over the upper extension line (seen on NX 2512)."""
    nx, view, edges, _length, add = sheet_nx()
    rim = arc_edge(nx, (100, 20, 0), 15, normal=(1, 0, 0))
    install_eval(nx, [*edges, rim])
    face = NS(GetEdges=lambda: [rim])
    monkeypatch.setattr(
        check_drawing.undrawn, "read",
        lambda tx, threaded=(): [undrawn.Face("cylinder", [0, 20, 0], [1, 0, 0], 15.0, face, True)],
    )  # fmt: skip
    dim = add("CylindricalDimension", 30.0, (216, 106), [])
    monkeypatch.setattr(check_drawing, "_rebind_view", lambda obj: view)
    before = nx.uf.Drf.AskAnnotationTextBox
    nx.uf.Drf.AskAnnotationTextBox = lambda tag: (
        ([216.0, 106.0, 0.0], 34.7, 3.5) if int(tag) == int(dim.Tag) else before(tag))  # fmt: skip
    rows = [f for f in run(nx, "nx_check_drawing").data["faults"] if f["text"] == "⌀30"]
    assert rows and rows[0]["kind"] == "covered" and "its own line" in rows[0]["by"]


def test_a_size_to_the_outside_of_a_round_end_is_measured_there():
    from nx_mcp.domains.drawing.check_drawing import measured_span

    ends = [{"type": "circle", "center": [x, 50.0], "radius": 4.0} for x in (42.0, 62.0)]
    span = measured_span("HorizontalDimension", 28.0, ends, [52.0, 20.0])
    assert (span.low, span.high, span.out) == (38.0, 66.0, -1.0)
    span = measured_span("HorizontalDimension", 20.0, ends, [52.0, 20.0])  # between the centres
    assert (span.low, span.high) == (42.0, 62.0)
    assert measured_span("HorizontalDimension", 25.0, ends, [52.0, 20.0]) is None
