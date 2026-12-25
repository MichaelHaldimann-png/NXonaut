"""Where the dimensions of a one-call drawing go: the faults seen on live NX (2026-12-24)."""

import itertools
import math

import pytest

from nx_mcp.domains.drawing import layout, placing


def line(ref, a, b, **more):
    return {"id": ref, "type": "line", "start": list(a), "end": list(b),
            "center": [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2], "length": math.dist(a, b),
            "orientation": "vertical" if a[0] == b[0] else "horizontal", **more}  # fmt: skip


def circle(ref, x, y, r, whole=True, **more):
    return {"id": ref, "type": "circle", "start": [x + r, y], "center": [x, y], "radius": r,
            "end": [x + r, y] if whole else [x, y + r], **more}  # fmt: skip


def shaft(*steps, y=120.0, x=60.0):
    """Rows of a shaft along x: ``steps`` are (diameter, length)."""
    out = []
    for i, (d, length) in enumerate(steps):
        for at in (x, x + length):
            out.append(line(f"e:{len(out) + 1}", (at, y - d / 2), (at, y + d / 2),
                            edge_on=True, diameter=float(d), face=f"fa:{i}"))  # fmt: skip
        x += length
    return out


def flange(holes=6, first=0.0):
    rows = [circle("e:1", 200, 150, 60), circle("e:2", 200, 150, 20)]
    for i in range(holes):
        a = first + math.tau * i / holes
        rows.append(circle(f"e:{i + 3}", 200 + 45 * math.cos(a), 150 + 45 * math.sin(a), 4.5))
    return rows


def plate(threaded=True):
    rows = [line("e:1", (100, 100), (220, 100)), line("e:2", (100, 180), (220, 180)),
            line("e:3", (100, 100), (100, 180)), line("e:4", (220, 100), (220, 180))]  # fmt: skip
    more = {"threaded": True} if threaded else {}
    for i, (x, y) in enumerate(itertools.product((112, 160, 208), (112, 168))):
        rows.append(circle(f"e:{i + 5}", x, y, 2.5, **more))
    return [*rows, circle("e:11", 160, 140, 2.5), circle("e:12", 215, 175, 5, False)]


SHEET = (420.0, 297.0)
INSIDE = [22.0, 12.0, 408.0, 285.0]


def placed(edges, *, scale=1.0, size=SHEET, **more):
    """The view planned, centred on the sheet and its texts placed."""
    box = placing.outline(edges, [-1e6, -1e6, 1e6, 1e6])
    plan = placing.plan_view("v:1", box, edges, scale, **more)
    (dx, dy), fits = placing.arrange([plan], layout.free_areas(size))
    assert fits
    placing.shift(plan, dx, dy)
    taken = [layout.title_box(size), plan.box]
    lines = placing.stacked(plan, taken)
    inside = [22.0, 12.0, size[0] - 12, size[1] - 12]
    radials = placing.radial_points(plan, taken, inside)
    return plan, lines, radials


def text_boxes(lines, radials):
    out = []
    for row, point in lines:
        flat = row.side in ("top", "bottom")
        size = (row.text, 4.0) if flat else (4.0, row.text)
        out.append(placing.around(point, *size))
    return out + [placing.around(p, r.text, 4.0) for r, _ref, p in radials if p]


def drawn_segments(plan, row, point):
    """The dimension line's two extension lines, from the outline to past the line."""
    i = {"left": 0, "bottom": 1, "right": 2, "top": 3}[row.side]
    edge = plan.box[i]
    if row.side in ("top", "bottom"):
        return [((v, edge), (v, point[1])) for v in (row.low, row.high)]
    return [((edge, v), (point[0], v)) for v in (row.low, row.high)]


CASES = {
    "shaft": (shaft((20, 30), (35, 45), (25, 35)),
              {"tolerances": [{"diameter": 20, "fit": "k6"}, {"diameter": 25, "fit": "g6"}]}),
    "thin journals": (shaft((6, 15), (35, 45), (40, 10), (8, 20)),
                      {"tolerances": [{"diameter": 6, "fit": "h6"}, {"diameter": 8, "fit": "k6"}]}),
    "flange": (flange(), {}),
    "flange turned": (flange(first=math.pi / 7), {}),
    "flange odd": (flange(holes=5), {}),
    "plate": (plate(), {}),
    "plate short steps": ([*plate(), circle("e:20", 103, 103, 1)], {}),
}  # fmt: skip


@pytest.mark.parametrize("name", CASES)
def test_no_text_lies_over_a_text_the_part_or_an_extension_line(name):
    edges, more = CASES[name]
    plan, lines, radials = placed(edges, **more)
    assert (lines or radials) and all(point for _r, _ref, point in radials)
    boxes = text_boxes(lines, radials)
    for a, b in itertools.combinations(boxes, 2):
        assert not placing.overlap(a, b)
    for box in boxes:
        assert not placing.overlap(box, plan.box)
        assert box[0] >= 20 and box[1] >= 10 and box[2] <= 410 and box[3] <= 287
        assert not placing.overlap(box, layout.title_box(SHEET))
        for row, point in lines:
            for a, b in drawn_segments(plan, row, point):
                assert not placing.crosses(a, b, box), (name, row.arguments)


def test_a_fit_shows_its_deviations_only_where_they_fit():
    _plan, lines, _ = placed(CASES["shaft"][0], **CASES["shaft"][1])
    shown = {r.arguments["first"]: r.display for r, _ in lines if r.feature}
    assert shown == {"e:1": "symbol", "e:3": "", "e:6": "symbol"}
    _plan, lines, _ = placed(shaft((60, 80), (70, 40)), tolerances=[{"diameter": 60, "fit": "k6"}])
    assert [r.display for r, _ in lines if r.feature] == ["symbol_and_deviations", ""]


def test_every_shaft_step_gets_one_diameter_and_the_shaft_one_axis():
    edges = shaft((20, 30), (35, 40), (20, 30))
    plan = placing.plan_view("v:1", [0, 0, 400, 300], edges, 1.0)
    got = [(r.side, r.arguments["first"]) for r in plan.lines if r.feature == "shaft"]
    assert got == [("left", "e:1"), ("right", "e:6"), ("left", "e:3")]
    assert plan.axes == [["e:1", "e:6", "fa:0", "fa:1", "fa:2"]]
    # A diameter another view shows face on is given there.
    assert [e["id"] for e in placing.turned_edges(edges, {20.0})] == ["e:3"]
    assert layout.face_on_diameters([circle("e:9", 0, 0, 10), *edges]) == {20.0}


def test_a_pitch_circle_replaces_the_positions_of_its_holes():
    plan, lines, radials = placed(flange())
    pitch = [r for r, _ in lines]
    assert len(pitch) == 1 and pitch[0].prefix == "<O>" and pitch[0].high - pitch[0].low == 90
    assert {pitch[0].arguments["first"], pitch[0].arguments["second"]} == {"e:3", "e:6"}
    assert [r.count for r, *_ in radials] == [1, 1, 6]
    assert plan.pitches == [[f"e:{i}" for i in range(3, 9)]]
    # Two diameters about one centre run at clearly different angles.
    centre = [(plan.box[i] + plan.box[i + 2]) / 2 for i in (0, 1)]
    a, b = (math.degrees(math.atan2(p[1] - centre[1], p[0] - centre[0]))
            for _r, _ref, p in radials[:2])  # fmt: skip
    assert min((a - b) % 180, (b - a) % 180) >= 25
    # No pair in line with the sheet: a slanted diameter; an odd count: the radius.
    _plan, lines, radials = placed(flange(first=math.pi / 7))
    assert not lines or all(not r.prefix for r, _ in lines)
    assert [r.prefix for r, *_ in radials].count("<O>") == 1
    _plan, lines, _ = placed(flange(holes=5))
    assert [(r.prefix, r.high - r.low) for r, _ in lines] == [("R", 45)]


def test_uneven_holes_are_no_pitch_circle():
    rows = flange()
    assert placing.pitch_circles(rows[:-1]) == []
    assert placing.pitch_circles(rows[2:]) == []  # nothing gives its centre


def test_threaded_holes_are_named_apart_from_plain_ones_of_the_same_size():
    _plan, _lines, radials = placed(plate())
    assert [(r.arguments["kind"], r.threaded, r.count) for r, *_ in radials] == [
        ("diameter", False, 1), ("diameter", True, 6), ("radius", False, 1)]  # fmt: skip


def test_views_stand_centred_with_their_dimensions_clear_of_the_frame():
    plan, lines, _ = placed(plate())
    top = max(p[1] for r, p in lines if r.side == "top")
    area = layout.free_areas(SHEET)[0]
    assert top + 3 <= area[3]
    above, below = area[3] - top, plan.box[1] - area[1]
    assert abs(above - below) < 25


def test_a_stack_too_tall_for_the_sheet_becomes_ordinates():
    rows = [line("e:1", (0, 0), (200, 0)), line("e:2", (0, 80), (200, 80)),
            line("e:3", (0, 0), (0, 80)), line("e:4", (200, 0), (200, 80))]  # fmt: skip
    rows += [circle(f"e:{i + 5}", 20 + 25 * i, 40, 4) for i in range(6)]
    plan = placing.plan_view("v:1", [0, 0, 200, 80], rows, 1.0)
    assert len(plan.side("top")) == 7
    _shift, fits = placing.arrange([plan], [[26, 51, 281, 194]])
    assert fits and not plan.side("top")
    assert plan.ordinates[0]["datum"] == "e:3" and len(plan.ordinates[0]["objects"]) == 7
    many = [*rows, *(circle(f"e:{i + 20}", 30 + 25 * i, 20, 4) for i in range(6))]
    assert placing.plan_view("v:1", [0, 0, 200, 80], many, 1.0).ordinates


def test_dimensions_stay_out_of_the_gap_to_another_view():
    plan = placing.plan_view("v:1", [0, 0, 400, 300], plate(), 1.0, blocked=["right", "top"])
    assert {r.side for r in plan.lines} == {"left", "bottom"}
    views = [{"id": f"v:{i}", "details": {"center": c}}
             for i, c in enumerate([(100, 200), (100, 100), (300, 200)])]  # fmt: skip
    assert layout.neighbours(views) == {"v:0": ["bottom", "right"], "v:1": ["top"], "v:2": ["left"]}


def test_a_free_place_is_searched_from_the_corner():
    assert layout.free_place((297, 210), [], 40, 20, low=True) == [46, 26]
    assert layout.free_place((297, 210), [], 40, 20) == [261, 184]
    assert layout.free_place((297, 210), [[0, 0, 297, 210]], 40, 20) is None
    text = layout.deviation_text({"diameter": 20, "fit": "k6"},
                                 {"shaft_upper": 0.015, "shaft_lower": 0.002})  # fmt: skip
    assert text == "<O>20 k6  +0.015 / +0.002"


def test_nx_gets_the_top_left_corner_of_each_text():
    # NX 2512: a text starts at its origin and hangs below it, turned with the text.
    assert placing.corner([100, 50], 14) == [93, 51.75]
    assert placing.corner([100, 50], 14, 90) == [98.25, 43]
    assert placing.corner([100, 50], 14, 270) == [98.25, 43]  # never upside down
    assert placing.corner([100, 50], 14, 180) == [93, 51.75]
    x, y = placing.corner([100, 50], 14, 200)  # a leader to the lower left reads upwards
    assert x < 100 and y < 50
    plan, _lines, radials = placed(plate())
    turned = {r.threaded: placing.reads_along(r, ref, p) for r, ref, p in radials}
    assert turned[True] == 0.0 and turned[False] != 0.0
    assert [r.text for r in placed(flange())[0].radials] == [
        pytest.approx(n * placing.CHAR + placing.ROUND_SIGN) for n in (4, 3, 5)
    ]


def test_the_title_block_keeps_clear_of_the_centring_mark():
    rows = layout.title_rows({"title": "shaft", "number": "shaft", "material": "Steel"}, "de")
    a4, a3 = (297.0, 210.0), (420.0, 297.0)
    assert layout.title_place(a3, rows) == ([410.0, 10.0], list(layout.TITLE_COLUMNS))
    at, widths = layout.title_place(a4, rows)
    assert at == [287.0, 10.0] and 287 - sum(widths) >= 148.5 + 4.5
    rows[0][1] = "a title too long for the narrow title block of an A4"
    at, widths = layout.title_place(a4, rows)  # full width, above the mark
    assert at == [287.0, 17.0] and widths == list(layout.TITLE_COLUMNS)
    assert layout.title_box(a4)[3] == 10 + 5 * 7 + 7


def test_a_callouts_leader_stays_off_its_own_text():
    # The plate of 2026-12-25: NX's leader always leaves the left end of the text.
    holes = [placing.Circle(f"e{i}", [x, y], 2.5) for i, (x, y) in enumerate(
        (x, y) for x in (12.0, 60.0, 108.0) for y in (12.0, 68.0))]  # fmt: skip
    plan = placing.ViewPlan("v", [0.0, 0.0, 120.0, 80.0])
    radial = placing.Radial({}, holes, 46.0, count=6, threaded=True)
    plan.radials.append(radial)
    taken = [[0.0, 86.0, 120.0, 118.0], [128.0, 0.0, 150.0, 80.0]]
    ((_r, ref, point),) = placing.radial_points(plan, taken, [-150.0, -100.0, 250.0, 180.0])
    center = next(c.center for c in holes if c.ref == ref)
    text = placing.around(point, radial.text, placing.LETTER)
    end = [point[0] - radial.text / 2 - 4.4, point[1] - 2.8]  # as measured on the sheets
    assert not placing.crosses(center, end, text)
