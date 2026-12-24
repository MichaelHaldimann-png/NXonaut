"""nx_run_journal and nx_save_snippet on the shared fake, real kernel; the script guard."""

import json
import tempfile
from pathlib import Path

import pytest

from nx_mcp.core import catalogue, kernel
from nx_mcp.domains.session import scripts as tools
from nx_mcp.kit import scripting
from tests.kit import run
from tests.kit.kernel import Result, services
from tests.unit.modeling.fakes import feature, modeling_nx, new_body
from tests.unit.parts_files.support import side

BLOCK = """
b = work_part.Features.CreateBlockFeatureBuilder(None)
f = b.CommitFeature()
b.Destroy()
result["feature"] = f.JournalIdentifier
result["size"] = ARGS["size"]
print("made", f.JournalIdentifier)
"""


@pytest.fixture
def nx(monkeypatch):
    monkeypatch.delenv(scripting.ENV, raising=False)
    fake = modeling_nx()
    fake.on_commit(
        "BlockFeatureBuilder",
        lambda b: feature(fake, "BLOCK", [new_body(fake, [0, 0, 0, 20, 20, 20])]),
    )
    return fake


def run_with_intent(nx, intent, **args) -> Result:
    spec = catalogue.load()["nx_run_journal"]
    return Result(kernel.run(spec, args, kernel.Context(services(nx), intent=intent)))


def root(nx) -> Path:
    return Path(services(nx).root)


def test_a_script_makes_a_block_and_returns_result_and_changes(nx):
    ok = run(nx, "nx_run_journal", code=BLOCK, args={"size": 20})
    assert ok.ok and ok.mutation_outcome == "committed", ok
    assert ok.data["result"]["size"] == 20 and ok.data["result"]["feature"]
    assert "made" in ok.data["stdout"] and ok.data["source"] == "code"
    created = ok.changes["created"]
    assert any(row.get("kind") == "feature" for row in created), ok.changes
    assert any(row.get("kind") == "body" for row in created), ok.changes
    log = (root(nx) / scripting.LOG).read_text(encoding="utf-8").splitlines()
    entry = json.loads(log[-1])
    assert entry["outcome"] == "committed" and entry["code"] == BLOCK


def test_a_script_runs_where_python_froze_os_without_a_file(nx, monkeypatch):
    monkeypatch.delattr("os.__file__")  # NX 2512's embedded Python 3.12
    ok = run(nx, "nx_run_journal", code="result['x'] = 1")
    assert ok.ok and ok.data["result"] == {"x": 1}, ok


def test_a_raising_script_rolls_back_and_returns_its_traceback(nx):
    code = BLOCK + "\nraise ValueError('wrong size')\n"
    bad = run_with_intent(nx, "try a block", code=code, args={"size": 1})
    assert not bad.ok and bad.mutation_outcome == "rolled_back"
    assert bad.error["category"] == "script" and bad.error["code"] == "NX_SCRIPT_FAILED"
    assert "ValueError: wrong size" in bad.error["details"]["traceback"]
    assert bad.error["details"]["line"] == 9
    assert list(nx.part.Bodies) == [] and list(nx.part.Features) == []  # part unchanged
    entry = json.loads((root(nx) / scripting.LOG).read_text(encoding="utf-8").splitlines()[-1])
    assert entry["outcome"] == "rolled_back" and entry["intent"] == "try a block"


def test_scripts_can_be_turned_off_by_environment_or_config(nx, monkeypatch):
    monkeypatch.setenv(scripting.ENV, "0")
    off = run(nx, "nx_run_journal", code="result['x'] = 1")
    assert off.error["code"] == "NX_SCRIPTS_DISABLED" and off.mutation_outcome == "not_started"
    monkeypatch.delenv(scripting.ENV)
    config = root(nx) / scripting.CONFIG
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text('{"allow_scripts": false}', encoding="utf-8")
    off = run(nx, "nx_run_journal", code="result['x'] = 1")
    assert off.error["code"] == "NX_SCRIPTS_DISABLED"
    config.write_text('{"allow_scripts": true}', encoding="utf-8")
    assert run(nx, "nx_run_journal", code="result['x'] = 1").ok


def test_scripts_are_on_by_default():
    assert scripting.allowed(None) == (True, "")


@pytest.mark.parametrize(
    "code",
    [
        "import subprocess",
        "import socket",
        "from urllib import request",
        "import os\nos.system('echo hi')",
        "import os\ntry:\n    os.system('echo hi')\nexcept Exception:\n    pass",  # swallowed
        "open(r'{outside}', 'w').write('x')",
        "open(r'{outside_read}').read()",
        "import os\nos.remove(r'{outside_read}')",
    ],
)
def test_the_guard_refuses_processes_network_and_files_outside(nx, code):
    # Outside the repository (pytest's basetemp may sit inside it, on sys.path: readable).
    tmp_path = Path(tempfile.mkdtemp(prefix="nxonaut-guard-"))
    outside = tmp_path / "outside" / "x.txt"
    outside.parent.mkdir()
    secret = tmp_path / "outside" / "secret.txt"
    secret.write_text("secret")
    code = code.format(outside=outside, outside_read=secret)
    bad = run(nx, "nx_run_journal", code=code)
    assert not bad.ok and bad.error["category"] == "script", bad.error
    assert bad.error["code"] == "NX_SCRIPT_BLOCKED"
    assert not outside.exists() and secret.exists()


def test_files_inside_the_workspace_are_fine(nx):
    code = (
        "p = workspace / 'out' / 'note.txt'\n"
        "p.parent.mkdir(exist_ok=True)\n"
        "p.write_text('hi')\n"
        "result['read'] = p.read_text()\n"
        "import json, math\n"
        "result['pi'] = round(math.pi, 2)\n"
    )
    ok = run(nx, "nx_run_journal", code=code)
    assert ok.ok, ok.error
    assert ok.data["result"] == {"read": "hi", "pi": 3.14}
    assert (root(nx) / "out" / "note.txt").read_text() == "hi"


def test_the_guard_is_off_outside_a_script(tmp_path):
    with scripting.guard(tmp_path / "ws"):
        pass
    target = tmp_path / "free.txt"
    target.write_text("ok")  # not refused after the block
    assert target.read_text() == "ok"


def test_a_script_past_its_time_limit_is_stopped_and_rolled_back(nx):
    code = BLOCK + "\nwhile True:\n    pass\n"
    bad = run(nx, "nx_run_journal", code=code, args={"size": 1}, timeout=1)
    assert bad.error["code"] == "NX_CANCELLED" and bad.mutation_outcome == "rolled_back"
    assert list(nx.part.Bodies) == []


def test_syntax_errors_and_argument_mixes_are_refused_before_running(nx):
    bad = run(nx, "nx_run_journal", code="def (:")
    assert bad.error["code"] == "NX_SCRIPT_FAILED" and bad.mutation_outcome == "not_started"
    assert bad.error["details"]["line"] == 1
    both = run(nx, "nx_run_journal", code="x = 1", snippet="a")
    assert both.error["code"] == "NX_INVALID_ARGUMENT" and both.error["field"] == "/snippet"
    none = run(nx, "nx_run_journal")
    assert none.error["code"] == "NX_INVALID_ARGUMENT"
    too_long = run(nx, "nx_run_journal", timeout=601, code="x = 1")
    assert not too_long.ok and too_long.error["field"] == "/timeout"


def test_non_json_results_come_back_as_repr(nx):
    ok = run(nx, "nx_run_journal", code="result['obj'] = object()\nresult['t'] = (1, 2)")
    assert ok.ok and ok.data["result"]["t"] == [1, 2]
    assert ok.data["result"]["obj"].startswith("<object")
    assert any("repr" in w["message"] for w in ok.warnings)


def test_a_saved_snippet_runs_by_name_and_is_found(nx):
    ws = root(nx)
    saved = side(ws, tools.nx_save_snippet, name="make_block", code=BLOCK,
                 description="Make a 20 mm test block", args_schema={"size": "mm"})  # fmt: skip
    assert saved.ok, saved.error
    assert saved.data["path"] == ".nxonaut/snippets/make_block.py"
    text = (ws / ".nxonaut/snippets/make_block.py").read_text(encoding="utf-8")
    assert text.startswith("# name: make_block\n# description: Make a 20 mm test block")
    again = side(ws, tools.nx_save_snippet, name="make_block", code="x = 1", description="d")
    assert again.error["code"] == "NX_ALREADY_EXISTS"
    rows = scripting.find_snippets(ws, "test block")
    assert rows == [
        {"name": "make_block", "description": "Make a 20 mm test block", "args": {"size": "mm"}}
    ]
    assert scripting.find_snippets(ws, "gear") == []
    ok = run(nx, "nx_run_journal", snippet="make_block", args={"size": 20})
    assert ok.ok and ok.data["source"] == "snippet:make_block", ok.error
    missing = run(nx, "nx_run_journal", snippet="nope")
    assert missing.error["code"] == "NX_NOT_FOUND" and missing.error["details"]["snippets"][:2] == [
        "make_block",
        "bracket",
    ]


def test_a_snippet_must_compile(nx):
    bad = side(root(nx), tools.nx_save_snippet, name="bad", code="def (:", description="x")
    assert bad.error["code"] == "NX_INVALID_ARGUMENT" and bad.error["field"] == "/code"


def test_a_script_file_in_the_workspace_runs(nx):
    script = root(nx) / "scripts" / "one.py"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text("result['n'] = ARGS.get('n', 0) + 1\n", encoding="utf-8")
    ok = run(nx, "nx_run_journal", path=str(script), args={"n": 2})
    assert ok.ok and ok.data["result"] == {"n": 3} and ok.data["source"] == "path:one.py"


def test_the_undo_mark_names_the_intent(nx, monkeypatch):
    svc = services(nx)
    names = []
    original = svc.set_mark

    def set_mark(name, visible=True):
        names.append(name)
        return original(name, visible)

    monkeypatch.setattr(svc, "set_mark", set_mark)
    ok = run_with_intent(nx, "Fix the fillet", code="result['x'] = 1")
    assert ok.ok
    assert names[0] == "NX MCP: Custom Script: Fix the fillet"


# ---- nx: NXonaut's own tools from a script ---------------------------------------------

SKETCH_SCRIPT = """
s = nx.create_sketch(placement={"principal": "xy"})
for i in range(ARGS["n"]):
    nx.create_sketch_curves(sketch=s["sketch"], curves=[
        {"type": "line", "start": [10 * i, 0], "end": [10 * i + 10, 0]}])
done = nx("nx_finish_sketch", sketch=s["sketch"])
result["curves"] = done["curve_count"]
"""


def test_a_script_runs_nxonaut_tools_with_loops_under_one_mark():
    from tests.unit.sketch.fakes import sketch_nx

    nx = sketch_nx()
    marks = len(nx.undo_marks)
    ok = run(nx, "nx_run_journal", code=SKETCH_SCRIPT, args={"n": 3})
    assert ok.ok, ok
    assert ok.data["result"]["curves"] == 3 and ok.data["tool_calls"] == 5
    assert len(nx.undo_marks) == marks + 1  # the script's mark only


def test_a_tool_failing_in_a_script_rolls_the_whole_script_back():
    from tests.unit.sketch.fakes import sketch_nx

    nx = sketch_nx()
    code = SKETCH_SCRIPT.replace('nx("nx_finish_sketch", sketch=s["sketch"])',
                                 'nx.finish_sketch(sketch="sk:999999")')  # fmt: skip
    bad = run(nx, "nx_run_journal", code=code, args={"n": 2})
    assert not bad.ok and bad.mutation_outcome == "rolled_back", bad
    assert bad.error["code"] == "NX_SCRIPT_FAILED"


def test_a_script_cannot_call_tools_a_batch_would_refuse():
    from tests.unit.sketch.fakes import sketch_nx

    nx = sketch_nx()
    bad = run(nx, "nx_run_journal", code="nx.save_part()")
    assert not bad.ok and "cannot run in it: nx_save_part" in bad.error["message"], bad
    hidden = run(nx, "nx_run_journal", code="getattr(nx, 'save_part')()")  # found at run time
    assert "cannot run from a script" in hidden.error["message"], hidden
    assert kernel.scriptable(catalogue.load()["nx_find_geometry"])
    assert not kernel.scriptable(catalogue.load()["nx_save_part"])


# ---- built-in recipes: whole parts in one call ------------------------------------------


def test_built_in_recipes_are_listed_and_a_saved_snippet_replaces_one(tmp_path):
    rows = {r["name"]: r for r in scripting.list_snippets(tmp_path)}
    assert {"shaft", "plate", "flange", "disc", "bracket"} <= set(rows)
    assert rows["shaft"]["built_in"] and "sections" in rows["shaft"]["args"]
    assert [r["name"] for r in scripting.find_snippets(tmp_path, "stepped shaft")] == ["shaft"]
    assert [r["name"] for r in scripting.find_snippets(tmp_path, "flange with bolt circle")] == [
        "flange"
    ]
    assert scripting.find_snippets(tmp_path, "sheet metal flange") == []
    (tmp_path / ".nxonaut/snippets").mkdir(parents=True)
    (tmp_path / ".nxonaut/snippets/shaft.py").write_text("# description: mine\n", "utf-8")
    mine = {r["name"]: r for r in scripting.list_snippets(tmp_path)}["shaft"]
    assert mine["description"] == "mine" and "built_in" not in mine
    assert scripting.read_snippet(tmp_path, "plate")[0]["name"] == "plate"


def test_every_recipe_compiles():
    for path in scripting.RECIPES.glob("*" + scripting.RECIPE_SUFFIX):
        compile(path.read_text(encoding="utf-8"), str(path), "exec")


@pytest.mark.parametrize(
    "name, args, tool_calls",
    [
        ("shaft", {"sections": [[20, 30], [30, 50], [16, 20]]}, 6),
        ("plate", {"length": 100, "width": 60, "thickness": 8}, 6),
        ("flange", {"outer": 120, "bore": 40, "thickness": 12}, 6),
        (
            "plate",
            {
                "length": 100,
                "width": 60,
                "thickness": 8,
                "holes": {
                    "thread": "M6",
                    "grid": {
                        "rows": 2,
                        "cols": 3,
                        "pitch_x": 30,
                        "pitch_y": 40,
                        "x0": 20,
                        "y0": 10,
                    },
                },
            },
            7,
        ),
        (
            "flange",
            {
                "outer": 120,
                "bore": 40,
                "thickness": 12,
                "bolts": {"count": 6, "pitch": 90, "diameter": 9},
            },
            7,
        ),
        ("disc", {"sections": [[60, 20]], "chamfer": 0}, 2),
        (
            "disc",
            {
                "sections": [[200, 8], [80, 20]],
                "bore": 40,
                "bolt_circles": [{"count": 5, "pitch": 60, "thread": "M8", "at": 28}],
            },
            10,
        ),
        ("bracket", {"a": 60, "b": 40, "thickness": 5, "width": 30}, 8),
        (
            "bracket",
            {"a": 60, "b": 40, "thickness": 5, "width": 30, "holes": {"diameter": 6.6}},
            10,
        ),
    ],
)
def test_a_recipe_builds_a_fully_constrained_part_in_one_call(name, args, tool_calls, monkeypatch):
    """The sketch steps run for real on the fake; its feature steps (the fake builds no
    extrude or revolve from a sketch) are stood in for after their arguments pass gate 1."""
    from tests.unit.sketch.fakes import sketch_nx

    real = tools.ToolCalls.__call__

    def call(self, tool, **arguments):
        name = tool.removeprefix("nx_")
        if name in ("create_extrude", "create_revolve", "create_hole", "create_chamfer"):
            catalogue.load()["nx_" + name].check(tools._ref_ids(arguments))
            nx.status = (3, 0)  # NX, live: WellConstrained (the fake says UnderConstrained)
            self.calls += 1
            return {"feature": "fe:1"}
        if name == "find_geometry":  # the fake has no body to search
            catalogue.load()["nx_" + name].check(tools._ref_ids(arguments))
            self.calls += 1
            return {"items": [{"id": "e:1"}]}
        return real(self, tool, **arguments)

    monkeypatch.setattr(tools.ToolCalls, "__call__", call)
    nx = sketch_nx()
    marks = len(nx.undo_marks)
    ok = run(nx, "nx_run_journal", snippet=name, args=args)
    assert ok.ok, ok
    assert ok.data["tool_calls"] == tool_calls
    assert ok.data["result"]["expressions"]
    assert ok.data["result"]["free_curves"] == 0, ok.data  # NX itself counts DOF live
    assert "loose_sketches" not in ok.data, ok.data["loose_sketches"]
    assert len(nx.undo_marks) == marks + 1


def test_a_recipe_refuses_bad_arguments_and_rolls_back():
    from tests.unit.sketch.fakes import sketch_nx

    nx = sketch_nx()
    bad = run(nx, "nx_run_journal", snippet="shaft", args={"sections": [[20, 10], [20, 5]]})
    assert not bad.ok and "same diameter" in bad.error["message"], bad


def test_a_script_lists_the_sketches_it_left_loose():
    """Speed must not cost fully constrained sketches: the result names the loose ones."""
    from tests.unit.sketch.fakes import sketch_nx

    nx = sketch_nx()
    code = (
        's = nx.create_sketch(placement={"principal": "xy"})\n'
        'nx.create_sketch_curves(sketch=s["sketch"], curves=[\n'
        '    {"type": "line", "start": [0, 0], "end": [10, 0]}])\n'
        'nx.finish_sketch(sketch=s["sketch"])\n'
    )
    ok = run(nx, "nx_run_journal", code=code)
    assert ok.ok, ok
    loose = ok.data["loose_sketches"]
    assert len(loose) == 1 and loose[0]["sketch"]["kind"] == "sketch", loose
    assert any("not fully constrained" in w["message"] for w in ok.warnings)


def test_a_failing_script_names_the_failing_call_and_what_came_before():
    """Live: a pattern failed on a parent two steps back and nothing said which."""
    from tests.unit.sketch.fakes import sketch_nx

    nx = sketch_nx()
    code = (
        's = nx.create_sketch(placement={"principal": "xy"})\n'
        'nx.create_sketch_curves(sketch=s["sketch"], curves=[\n'
        '    {"type": "line", "start": [0, 0], "end": [10, 0]}])\n'
        'nx.create_sketch_dimensions(sketch=s["sketch"], dimensions=[\n'
        '    {"kind": "length", "first": "c:999999", "value": 5}])\n'
    )
    bad = run(nx, "nx_run_journal", code=code)
    assert bad.error["code"] == "NX_SCRIPT_FAILED", bad
    assert "Failing call: nx_create_sketch_dimensions at line 4" in bad.error["message"], bad
    assert "create_sketch s" in bad.error["message"], bad.error["message"]
    steps = bad.error["details"]["steps"]
    assert [r["tool"] for r in steps][-1] == "nx_create_sketch_dimensions"
    assert steps[-1]["error"]["code"] and steps[0]["made"]["sketch"]


def test_a_sketch_of_a_part_nx_does_not_display_is_never_activated_by_the_check():
    """NX 2512 died (access violation in Sketch.Activate) checking the second part's
    sketches while the first part was displayed."""
    from types import SimpleNamespace as NS

    from nx_mcp.domains.session import scripts
    from tests.unit.sketch.fakes import sketch_nx

    class Sketch(NS):
        def Activate(self, *_a):
            raise AssertionError("activated")

    nx = sketch_nx()
    part, warnings = NS(Tag=901, Sketches=[Sketch(Tag=902)]), []
    nx.session.Parts.Work = part  # Display stays the first part
    tx = NS(
        services=NS(session=nx.session),
        session=nx.session,
        warn=lambda code, text: warnings.append((code, text)),
    )
    assert scripts._loose_sketches(tx, part, set()) == []
    assert len(warnings) == 1 and "nx_check_sketch" in warnings[0][1], warnings
    assert scripts._loose_sketches(tx, part, {902}) == [] and len(warnings) == 1


def test_a_tool_that_cannot_run_in_a_script_is_refused_before_nx(nx):
    """Live: nx.set_appearance failed only after 31 s of building; now nothing runs."""
    code = BLOCK + "\nnx.set_appearance(objects=[], color='red')\nnx('nx_no_such_tool')\n"
    bad = run_with_intent(nx, "block and colour", code=code, args={"size": 1})
    assert bad.error["code"] == "NX_UNSUPPORTED_OPTION" and bad.mutation_outcome == "not_started"
    assert set(bad.error["details"]["tools"]) == {"nx_set_appearance", "nx_no_such_tool"}
    assert list(nx.part.Bodies) == []
