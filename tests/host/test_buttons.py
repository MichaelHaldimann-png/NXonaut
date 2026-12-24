"""The task buttons of the NXonaut ribbon tab: planning, recipes, the host and the files.

The recipes run against scripted tool results; every call they make is checked against the
real tool's schema, so a renamed argument fails here.
"""

import datetime
import re
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from nx_mcp import nx_setup
from nx_mcp.core import catalogue
from nx_mcp.core.errors import NXError
from nx_mcp.domains.drawing import layout as drawing_plan
from nx_mcp.host import button_input, button_plan, buttons
from tests.host.test_ui_recovery import _queue, host  # noqa: F401  (fixtures)

NX_APP = Path(__file__).resolve().parents[2] / "nx_app"
PAGE = {"next_offset": None}


def line(ref, a, b):
    vertical = a[0] == b[0]
    return {"id": ref, "type": "line", "start": list(a), "end": list(b),
            "center": [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2],
            "orientation": "vertical" if vertical else "horizontal",
            "length": abs(a[0] - b[0]) + abs(a[1] - b[1])}  # fmt: skip


def circle(ref, x, y, r, closed=True):
    return {"id": ref, "type": "circle", "start": [x + r, y], "center": [x, y], "radius": r,
            "end": [x + r, y] if closed else [x, y + r]}  # fmt: skip


PLATE = [line("e:1", (0, 0), (80, 0)), line("e:2", (0, 50), (80, 50)),
         line("e:3", (0, 0), (0, 50)), line("e:4", (80, 0), (80, 50)),
         circle("e:5", 20, 25, 4), circle("e:6", 60, 25, 4), circle("e:7", 0, 0, 5, False)]  # fmt: skip


def view(ref, bounds, name=None, type_="base", sheet="SHT1"):
    center = [(bounds[0] + bounds[2]) / 2, (bounds[1] + bounds[3]) / 2]
    return {"id": ref, "name": name or ref, "type": type_,
            "details": {"sheet": sheet, "bounds": list(bounds), "center": center}}  # fmt: skip


# ---- planning ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "size", [(100, 60, 40), (30, 30, 200), (400, 300, 5), (2000, 900, 700), (12, 8, 6)]
)
def test_the_planned_front_view_lies_on_the_sheet_clear_of_the_title_block(size):
    out = drawing_plan.drawing_layout((0, 0, 0), size)
    w, h = (v * out["scale"] for v in out["views"][0]["size"])
    x, y = out["front"]
    width, height = out["size"]
    assert x - w / 2 >= drawing_plan.BINDING and x + w / 2 <= width - drawing_plan.FRAME
    assert y + h / 2 <= height - drawing_plan.FRAME and y - h / 2 >= drawing_plan.FRAME
    in_block = x + w / 2 > width - 190 and y - h / 2 < 70
    assert not in_block


def test_the_picture_takes_a_free_place_at_a_smaller_scale_or_none():
    layout = drawing_plan.drawing_layout((0, 0, 0), (100, 60, 40))
    x, y = layout["front"]
    (cx, cy), scale = drawing_plan.pictorial(layout, [(x - 50, y - 30, x + 50, y + 30)])
    assert scale < layout["scale"]
    assert not (x - 55 < cx < x + 80 and y - 35 < cy < y + 60)
    assert drawing_plan.pictorial(layout, [(0, 0, *layout["size"])]) is None


def test_a_view_with_a_dimension_beside_it_stays_and_sizes_are_given_once():
    front = view("v:1", (50, 150, 150, 210))
    below, right = view("v:2", (50, 60, 150, 100)), view("v:3", (200, 150, 240, 210))
    dims = [{"id": "dm:1", "details": {"origin": [100, 220, 0]}}]
    left = drawing_plan.undimensioned([front, below, right], dims)
    assert [v["id"] for v in left] == ["v:2", "v:3"]
    assert drawing_plan.axes_of([front, below, right]) == {
        "v:1": (True, True), "v:2": (False, True), "v:3": (False, False)}  # fmt: skip
    assert drawing_plan.axes_of([front, right])["v:3"] == (True, False)


def test_dimension_calls_of_a_plate():
    calls = drawing_plan.dimension_calls("v:1", PLATE)
    got = [c["arguments"] for c in calls]
    assert got[0] == {"view": "v:1", "kind": "baseline", "datum": "e:3",
                      "objects": ["e:5", "e:6", "e:4"], "direction": "horizontal"}  # fmt: skip
    assert got[1]["direction"] == "vertical" and got[1]["datum"] == "e:1"
    assert calls[2] == {"arguments": {"view": "v:1", "kind": "diameter", "first": "e:5"},
                        "count": 2}  # fmt: skip
    assert got[3]["kind"] == "radius" and len(got) == 4
    # Face-on holes need both positions; without holes the shared size is left out.
    assert drawing_plan.dimension_calls("v:1", PLATE, (False, False))[:2] == calls[:2]
    plain = drawing_plan.dimension_calls("v:1", PLATE[:4], (False, True))
    assert [c["arguments"]["orientation"] for c in plain] == ["vertical"]


def test_an_existing_title_block_keeps_filled_and_locked_cells():
    def cell(row, column, value="", locked=False):
        return {"label": f"R{row}C{column}", "section": 0, "row": row, "column": column,
                "value": value, "text": value, "locked": locked}  # fmt: skip

    cells = [cell(0, 0, "Benennung:"), cell(0, 1), cell(1, 0, "Werkstoff"), cell(1, 1, "S235"),
             cell(2, 0, "Datum"), cell(2, 1, locked=True), cell(3, 0, "Freigabe"), cell(3, 1)]  # fmt: skip
    values = {"title": "Flansch", "material": "Al", "date": "01.02.2026"}
    assert drawing_plan.title_edits(cells, values) == [{"label": "R0C1", "text": "Flansch"}]


def test_an_explosion_spreads_components_and_separates_concentric_ones():
    boxes = {"o:1": ((0, 0, 0), (100, 10, 10)), "o:2": ((40, 0, 0), (60, 10, 10)),
             "o:3": ((-20, 0, 0), (0, 10, 10)), "o:4": ((100, 0, 0), (120, 10, 10))}  # fmt: skip
    out = button_plan.explosion_offsets(boxes)
    assert out["o:3"][0] < 0 < out["o:4"][0]
    assert "o:1" not in out and out["o:2"][0] != 0  # the big one on the centre stays
    assert button_plan.explosion_offsets({"o:1": boxes["o:1"]}) == {}


def test_dates_and_language_follow_the_profile():
    day = datetime.date(2026, 2, 1)
    assert drawing_plan.date_text("ch", day) == "01.02.2026"
    assert drawing_plan.date_text("iso", day) == "2026-02-01"
    assert drawing_plan.title_rows({"title": "A"}, drawing_plan.language("ch"))[0][0] == "Benennung"


# ---- recipes -----------------------------------------------------------------------------------


class Script:
    """Drives a recipe with scripted results; each call must fit the tool's schema."""

    def __init__(self, tmp_path, results, **inputs):
        self.results = {"nx_get_attributes": {"items": [{"attributes": []}]},
                        "nx_get_material": {"items": [{"material": "Steel"}]}, **results}  # fmt: skip
        self.calls = []
        self.run = buttons.Run(name="x", label="X", part="p:1", part_name="plate", root=tmp_path,
                               inputs=inputs)  # fmt: skip

    def answer(self, step):
        spec = catalogue.get(step.tool)
        spec.check(step.arguments)  # raises on a wrong name, type or value
        self.calls.append((step.tool, step.arguments))
        found = self.results.get(step.tool, {})
        if step.tool == "nx_list_objects":
            rows = self.results.get(step.arguments["kind"], [])
            return {"items": rows() if callable(rows) else rows, "page": PAGE}
        if callable(found):
            found = found(step.arguments)
        if isinstance(found, Exception):
            raise found
        return found

    def play(self, recipe):
        steps = recipe(self.run)
        step = next(steps, None)
        while step is not None:
            try:
                data = self.answer(step)
            except NXError as error:
                try:
                    if not step.optional:
                        step = steps.throw(error)
                        continue
                    data = None
                except StopIteration:
                    return self
            try:
                step = steps.send(data)
            except StopIteration:
                return self
        return self

    def tools(self):
        return [tool for tool, _ in self.calls]

    @property
    def text(self):
        return "\n".join(self.run.lines)


SHEET = {"id": "sh:1", "name": "SHT1", "details": {"active": True, "size": [420, 297],
                                                    "scale": [1.0, 1.0]}}  # fmt: skip


def drawing_results(sheets=()):
    have = list(sheets)
    views = []

    def make_sheet(args):
        have.append(SHEET)
        return {"sheet": {"id": "sh:1"}}

    def make_view(args):
        x, y = args.get("position", (100, 60))
        n = len(views) + 1
        views.append(view(f"v:{n}", (x - 40, y - 25, x + 40, y + 25), type_=args["type"]))
        views[-1]["orientation"] = args.get("orientation", "top")
        return {"view": {"id": f"v:{n}"}, "center": [x, y], "position": [x, y]}

    return {
        "drawing_sheet": lambda: list(have),
        "drawing_view": lambda: list(views),
        "nx_measure_bounds": {"min": [0, 0, 0], "max": [80, 50, 10]},
        "nx_create_drawing_sheet": make_sheet,
        "nx_create_drawing_view": make_view,
        "nx_get_drawing_view": lambda a: next(v for v in views if v["id"] == a["view"]),
        "nx_list_view_edges": {"items": PLATE, "page": PAGE},
        "nx_create_drawing_dimension": {"dimension": {"id": "dm:1"}},
        "nx_get_drawing_table": {"table": None, "tables": []},
    }


def test_finish_checks_draws_dimensions_and_exports_into_one_folder(tmp_path):
    loose = {"state": "under_constrained"}
    script = Script(tmp_path, {**drawing_results(), "sketch": [{"id": "s:1", "name": "S1"}],
                               "nx_check_sketch": loose,
                               "nx_check_model": {"issues": [], "complete": True}}).play(
        buttons.finish)  # fmt: skip
    tools = script.tools()
    assert "Sketch S1: under constrained" in script.text and script.run.problems == 1
    assert tools.index("nx_create_drawing_sheet") < tools.index("nx_create_drawing_dimension")
    assert dict(script.calls)["nx_export_model"] == {"path": "exports/plate/plate.step"}
    assert dict(script.calls)["nx_export_drawing"] == {"path": "exports/plate/plate.pdf"}
    table = dict(script.calls)["nx_create_drawing_table"]
    assert table["position"] == [410, 10] and any("Steel" in row for row in table["rows"])
    assert "nx_save_part" not in tools and "nx_check_interference" not in tools
    assert (
        "nx_edit_dimension",
        {"dimension": "dm:1", "appended": {"before": "2×"}},
    ) in script.calls


def test_finish_leaves_an_existing_drawing_alone_and_goes_on_after_a_failure(tmp_path):
    (tmp_path / "exports" / "plate").mkdir(parents=True)
    refused = NXError("NX_BUILD_FAILED", "NX said no")
    script = Script(tmp_path, {**drawing_results([SHEET]), "nx_check_model": refused}).play(
        buttons.finish)  # fmt: skip
    assert "NX said no" in script.text and script.run.problems == 1
    assert not any(t.startswith("nx_create_") for t in script.tools())
    path = dict(script.calls)["nx_export_model"]["path"]
    assert re.fullmatch(r"exports/plate_\d{8}-\d{6}/plate\.step", path)  # never overwritten


def test_dimension_skips_views_that_have_dimensions(tmp_path):
    results = drawing_results([SHEET])
    views = [view("v:1", (50, 150, 150, 210)), view("v:2", (50, 60, 150, 100), type_="projected")]
    results.update(
        drawing_view=views,
        dimension=[{"id": "dm:9", "details": {"origin": [100, 220, 0], "sheet": "SHT1"}},
                   {"id": "dm:8", "details": {"origin": [100, 80, 0], "sheet": "SHT2"}}],
        nx_get_drawing_view={"orientation": "front"},
    )  # fmt: skip
    script = Script(tmp_path, results).play(buttons.dimension_sheet)
    made = [a["view"] for t, a in script.calls if t == "nx_create_drawing_dimension"]
    assert set(made) == {"v:2"} and "1 views already have dimensions" in script.text


def test_explode_toggles_and_never_touches_another_explosion(tmp_path):
    parts = [{"id": f"o:{i}", "depth": 0} for i in (1, 2)] + [{"id": "o:3", "depth": 1}]
    boxes = {"o:1": 0, "o:2": 100}
    results = {
        "nx_list_components": {"items": parts, "page": PAGE},
        "nx_measure_bounds": lambda a: {"min": [boxes[a["bodies"][0]], 0, 0],
                                        "max": [boxes[a["bodies"][0]] + 10, 10, 10]},
        "nx_get_explosion": {"shown": False},
        "explosion": [{"id": "ex:1", "name": "MINE"}],
    }  # fmt: skip
    first = Script(tmp_path, results, assembly=True).play(buttons.explode)
    assert [p["component"] for p in dict(first.calls)["nx_create_explosion"]["placements"]] == [
        "o:1", "o:2"]  # fmt: skip
    results["explosion"] = [
        {"id": "ex:1", "name": "MINE"},
        {"id": "ex:2", "name": buttons.EXPLOSION},
    ]
    again = Script(tmp_path, results, assembly=True).play(buttons.explode)
    assert dict(again.calls)["nx_edit_explosion"]["explosion"] == "ex:2"
    results["nx_get_explosion"] = {"shown": True}
    back = Script(tmp_path, results, assembly=True).play(buttons.explode)
    assert back.calls[-1] == ("nx_set_explosion_display", {})


def test_clashes_and_fem_report_numbers(tmp_path):
    pair = {"objects": [{"name": "A"}, {"name": "B"}], "overlap_volume": 12.5}
    found = {"pairs": [pair], "checked_pairs": 1, "skipped_pairs": 0}
    script = Script(tmp_path, {"nx_check_interference": found}, assembly=True).play(buttons.clashes)
    assert script.run.problems == 1 and "A and B" in script.text and "12.5" in script.text
    done = {"material": "Steel", "max_stress": 300.0, "max_displacement": 0.5,
            "safety_factor": 0.8, "sim": "fem/plate/plate.sim"}  # fmt: skip
    script = Script(tmp_path, {"nx_run_fem_analysis": done}, fixed=["fc:1"], loaded=["fc:2"],
                    force=500.0, direction=[0.0, 0.0, -1.0], units="mm").play(buttons.fem)  # fmt: skip
    assert "300 MPa" in script.text and "the part yields" in script.text


# ---- the host ------------------------------------------------------------------------------------


def _ready(host, rig):  # noqa: F811
    _queue(host, "ask")
    host.publish = Mock()
    host._refresh_snapshot = Mock()
    host._let_bridge_run = Mock()
    host._refresh_panel = Mock()
    rig.session.Parts.Work = rig.session.Parts.Display = rig.part
    rig.session.ListingWindow = NS(Open=Mock(), WriteFullline=Mock())
    rig.e.owned_parts.clear()  # the engineer's own part


def test_a_click_lends_the_part_for_the_buttons_own_calls_only(host, rig, monkeypatch):  # noqa: F811
    _ready(host, rig)
    seen = []

    def execute(method, params):
        seen.append((method, params["part"], rig.e.granted(rig.part), host.window_disabled))
        return {"ok": True, "data": {"items": [], "page": PAGE}}

    def recipe(run):
        yield buttons.Step("nx_list_objects", {"kind": "sketch"})
        yield buttons.Step("nx_create_extrude", {})
        run.say("done")

    host.execute = execute
    monkeypatch.setitem(buttons.BUTTONS, "check", buttons.Button("Check Part", recipe))
    assert "started for test.prt" in host.press_button("check")
    assert "still running" in host.press_button("check")
    host.simulated_busy = True
    host.tick()  # a read never waits for the engineer
    assert len(seen) == 1 and not rig.e.granted(rig.part)
    host.tick()
    assert len(seen) == 1  # a change waits until the engineer's command ends
    host.simulated_busy = False
    host.tick()
    assert [s[0] for s in seen] == ["nx_list_objects", "nx_create_extrude"]
    assert all(s[2] and s[3] for s in seen[1:]) and seen[0][1].startswith("p:")
    assert not rig.e.granted(rig.part) and not host.window_disabled
    assert host.button_run is None and "finished" in host.notice
    lines = [c.args[0] for c in rig.session.ListingWindow.WriteFullline.call_args_list]
    assert "done" in lines and (host.state_dir / buttons.REPORT_FILE).exists()


def test_a_failing_recipe_ends_with_a_report_and_the_grant_is_gone(host, rig, monkeypatch):  # noqa: F811
    _ready(host, rig)
    host.execute = Mock(side_effect=NXError("NX_SKETCH_ACTIVE", "A sketch is active"))
    monkeypatch.setitem(
        buttons.BUTTONS, "check",
        buttons.Button("Check Part", lambda run: iter_steps(buttons.Step("nx_create_extrude", {}))),
    )  # fmt: skip
    host.press_button("check")
    host.tick()
    assert host.button_run is None and "1 points" in host.notice
    assert not rig.e.granted(rig.part)


def iter_steps(*steps):
    yield from steps


def test_the_real_check_runs_on_the_engineers_part_through_the_kernel(host, rig):  # noqa: F811
    _ready(host, rig)
    host.press_button("check")
    for _ in range(20):
        host.tick()
    assert host.button_run is None and host.notice.startswith("Check Part: finished")


def test_buttons_without_a_part_unknown_ones_and_a_dialog_in_progress(host, rig):  # noqa: F811
    _ready(host, rig)
    assert "no button" in host.press_button("nope")
    rig.session.Parts.Display = None
    assert "open a part first" in host.press_button("draw")
    host.button_asking = True
    ticks = host.ticks
    host.tick()
    assert host.ticks == ticks


def test_save_all_reports_what_nx_left_unsaved(host, rig):  # noqa: F811
    _ready(host, rig)
    rig.part.IsModified = True
    rig.session.Parts.SaveAll = Mock()
    assert "not saved: test.prt" in host.press_button("save")
    rig.session.Parts.SaveAll = lambda: setattr(rig.part, "IsModified", False)
    assert "1 parts saved" in host.press_button("save")
    assert "nothing to save" in host.press_button("save")


def test_fem_is_refused_before_any_question_until_it_is_released(host, rig, monkeypatch):  # noqa: F811
    _ready(host, rig)
    monkeypatch.setenv("NX_MCP_DEV", "0")
    asked = Mock()
    monkeypatch.setattr(button_input, "pick_faces", asked)
    assert "first test" in host.press_button("fem")
    asked.assert_not_called()


# ---- the FEM questions ------------------------------------------------------------------------------


def test_forces_are_read_with_units_comma_and_axis():
    assert button_input.read_force("500") == (500.0, None)
    assert button_input.read_force(" 1,5 kN -Z ") == (1500.0, "-z")
    assert button_input.read_force("20 n +x") == (20.0, "x")
    for bad in ("", "0", "abc", "-5", "5 mm"):
        with pytest.raises(NXError):
            button_input.read_force(bad)


def test_the_input_dialog_template_is_aligned_and_holds_the_texts():
    data = button_input.dialog_template("T", "Force in N", "1000")
    assert int.from_bytes(data[8:10], "little") == 4
    for text in ("Force in N", "1000", "OK", "Cancel"):
        at = data.index(text.encode("utf-16-le") + b"\0\0")
        head = at - 4 - 22  # class (two words) after a 22 byte item header
        assert head % 4 == 0 and data[at - 4 : at - 2] == b"\xff\xff"


# ---- the files NX loads -----------------------------------------------------------------------------


def test_menu_ribbon_journals_and_icons_agree_with_the_buttons():
    men = (NX_APP / "startup" / "nxonaut.men").read_text(encoding="utf-8")
    defined = dict(re.findall(r"\n  BUTTON NXONAUT_(\w+)\n  LABEL ([^\n]+)", men))
    assert defined == {
        "START": "Start NXonaut", **{k.upper(): b.label for k, b in buttons.BUTTONS.items()}}  # fmt: skip
    shown = re.findall(r"BUTTON NXONAUT_(\w+)", (NX_APP / "startup" / "nxonaut.rtb").read_text())
    assert sorted(shown) == sorted(defined)
    app = NX_APP / "application"
    assert set(re.findall(r"\n  ACTIONS (\S+)", men)) == {p.name for p in app.glob("*.py")}
    for name in buttons.BUTTONS:
        text = (app / f"nxonaut_do_{name}.py").read_text(encoding="utf-8")
        assert text.startswith("# nx: threaded\n") and f'"BUTTON": "{name}"' in text
    for icon in re.findall(r"BITMAP (\S+)", men):
        assert all((app / (icon + end)).is_file() for end in (".bmp", "_16.bmp", ".png"))


def test_a_button_file_reaches_the_running_bootstrap(monkeypatch, capsys):
    import runpy
    import sys

    pressed = []
    module = NS(press=lambda name: pressed.append(name) or "started")
    monkeypatch.setitem(sys.modules, "nx_mcp_startup", module)
    runpy.run_path(str(NX_APP / "application" / "nxonaut_do_finish.py"))
    assert pressed == ["finish"] and "started" in capsys.readouterr().out
    monkeypatch.setitem(sys.modules, "nx_mcp_startup", NS())  # loaded before an update
    with pytest.raises(RuntimeError, match="restart NX"):
        runpy.run_path(str(NX_APP / "application" / "nxonaut_do_finish.py"))


def test_a_site_launchers_folder_gets_every_button_and_loses_them_again(tmp_path):
    nx_setup.install_loader(NX_APP, tmp_path)
    app = tmp_path / "application"
    assert {p.name for p in app.iterdir()} == {
        p.name for p in (NX_APP / "application").iterdir()
        if p.name.startswith("nxonaut")}  # fmt: skip
    text = (app / "nxonaut_do_finish.py").read_text(encoding="utf-8")
    assert repr(str(NX_APP / "application" / "nxonaut_do_finish.py")) in text
    (app / "own.py").write_text("x")
    nx_setup.remove_loader(tmp_path)
    assert [p.name for p in app.iterdir()] == ["own.py"]
