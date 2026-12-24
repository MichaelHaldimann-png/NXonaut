"""``nx_run_journal`` and ``nx_save_snippet``: the agent's own NX Open code, when no
catalogue tool fits (``kit/scripting.py`` holds the switch, guard, snippets and log).

The script runs in NX's own Python, in the running session, on the call's target part
(the ``part`` call key, default the work part), under the kernel's undo mark like every
model tool: a raised script, a refused step or a time-out rolls the part back to the mark
and the call fails. ``changes`` lists the features and bodies it made or deleted (the
kernel's before/after comparison). Names a script sees: ``NXOpen``, ``session``,
``work_part``, ``uf`` (``NXOpen.UF.UFSession``), ``ARGS`` (the ``args`` object),
``result`` (a dict returned as JSON), ``workspace`` (its root as a ``Path``), and ``nx``
(:class:`ToolCalls`): NXonaut's own batchable tools and NX reads as Python calls, so one
script builds a whole parametric part with loops and maths (2026-12-18: FreeCAD-style
speed, the tested tools' checks kept).

The time limit is cooperative (``kit/watchdog.py``): Python code stops at the limit; one
blocking NX call ends first.
"""

from __future__ import annotations

import ast
import contextlib
import io
import re
import sys
import time
import traceback
import types
from pathlib import Path
from typing import Annotated, Any, TypedDict

from nx_mcp.core import switching
from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import NXError, fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Json, PathTo, Range, Text
from nx_mcp.kit import scripting, watchdog
from nx_mcp.kit import sketch as ksketch

DEFAULT_TIMEOUT = 120
MAX_TIMEOUT = 600
STDOUT_MAX = 8000
RESULT_MAX = 60000  # characters of the JSON result
SnippetName = Annotated[str, Text(64, r"^[a-z][a-z0-9_]{0,63}$"), Doc("Snippet name, a-z 0-9 _")]


class JournalData(TypedDict, total=False):
    result: Annotated[dict, Doc("The script's result dict, as JSON")]
    stdout: str
    stderr: str
    seconds: float
    source: Annotated[str, Doc("code, path:<file> or snippet:<name>")]
    tool_calls: Annotated[int, Doc("NXonaut tools the script ran through nx")]
    loose_sketches: Annotated[list, Doc("Sketches the script made that are not fully constrained")]


class SnippetData(TypedDict):
    name: str
    path: str
    replaced: bool


def _summary(a, say) -> str:
    if a.get("snippet"):
        return f"Custom Script: snippet {a['snippet']}"
    if a.get("path"):
        return f"Custom Script: {Path(str(a['path'])).name}"
    return "Custom Script: NX Open code"


def _source(tx: Tx, code, path, snippet) -> tuple[str, str, str]:
    """``(code, source label, file name for tracebacks)``; refuses before NX is touched."""
    given = [n for n, v in (("code", code), ("path", path), ("snippet", snippet)) if v]
    if len(given) != 1:
        fail(
            "NX_INVALID_ARGUMENT",
            "Pass exactly one of code, path and snippet"
            + (f" (got {', '.join(given)})" if given else ""),
            field="/" + (given[1] if len(given) > 1 else "code"),
        )
    root = tx.workspace.root
    if code:
        return code, "code", "<nx_run_journal>"
    if path:
        file = Path(path)
        if file.suffix.casefold() != ".py":
            fail("NX_INVALID_ARGUMENT", "path must name a .py file", field="/path")
        try:
            text = file.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as error:
            fail("NX_FILE_NOT_FOUND", f"Cannot read {file.name}: {error}", field="/path")
        if len(text) > scripting.MAX_CODE:
            fail("NX_REQUEST_TOO_LARGE", f"{file.name} is over 64 KB", field="/path")
        return text, f"path:{file.name}", str(file)
    found = scripting.read_snippet(root, snippet)
    if found is None:
        names = [row["name"] for row in scripting.list_snippets(root)]
        fail(
            "NX_NOT_FOUND",
            f"No saved snippet {snippet!r}",
            field="/snippet",
            hint="Save one with nx_save_snippet; nx_find_tools lists the saved snippets",
            details={"snippets": names[:30]},
        )
    _info, text = found
    own = scripting.snippet_path(root, snippet)
    return text, f"snippet:{snippet}", str(own if own.is_file() else scripting.recipe_path(snippet))


def _ref_ids(value):
    """A ref row a tool returned (``{"id": "f:12", "kind": ...}``) passed back in as its
    id, in lists and dicts too (as nx_run_batch's ``$n`` references)."""
    if isinstance(value, dict):
        if isinstance(value.get("id"), str) and "kind" in value:
            return value["id"]
        return {k: _ref_ids(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_ref_ids(v) for v in value]
    return value


_NX_CALL = re.compile(r"\bnx\.([a-z][a-z0-9_]*)\s*\(|\bnx\(\s*[\"'](nx_[a-z0-9_]+)[\"']")


def _require_scriptable(source: str) -> None:
    """Refuse, before NX runs anything, a script that calls ``nx.<tool>`` for a tool that
    does not exist or cannot run in a script (live: nx_set_appearance was found only after
    31 s of building, and the whole run rolled back)."""
    from nx_mcp.core import catalogue, kernel

    bad: dict[str, str] = {}
    for m in _NX_CALL.finditer(source):
        name = m.group(2) or "nx_" + m.group(1)
        spec = catalogue.get(name)
        if spec is None:
            bad[name] = "unknown tool"
        elif not kernel.scriptable(spec):
            bad[name] = "not in scripts: call it after the script"
    if bad:
        fail(
            "NX_UNSUPPORTED_OPTION",
            "The script calls tools that cannot run in it: "
            + ", ".join(f"{k} ({v})" for k, v in bad.items()),
            field="/code",
            hint="Scripts call batchable tools and NX reads (nx_find_tools: batchable); "
            "make the other calls before or after nx_run_journal",
            details={"tools": bad},
        )


class ToolCalls:
    """``nx`` in a script: NXonaut's own tools under the script's undo mark.

    ``nx.create_extrude(sketch=s["sketch"], distance=20)`` runs ``nx_create_extrude`` with
    the kernel's checks (schema, refs, part, units) and returns its ``data``; a refused or
    failing tool raises, so the whole script rolls back. Batchable tools (sketches,
    constraints, dimensions, features, components, assembly constraints, annotations) and
    NX reads (nx.find_geometry, nx.measure_distance, ...) run; ``nx("nx_create_hole",
    ...)`` is the same call by full name."""

    def __init__(self, tx: Tx, filename: str = "") -> None:
        self._tx = tx
        self._filename = filename
        self.calls = 0
        self.log: list[dict] = []  # the calls so far: line, tool, what each made

    def __call__(self, tool: str, /, **arguments: Any) -> dict:
        name = tool if tool.startswith("nx_") else "nx_" + tool
        row: dict[str, Any] = {"tool": name}
        line = _script_line(self._filename)
        if line:
            row["line"] = line
        self.log.append(row)
        try:
            with scripting.unguarded():  # NXonaut's own code: not the script's guard
                child = self._tx.run(name, _ref_ids(arguments), mode="script")
        except NXError as error:
            row["error"] = {k: v for k, v in (("code", error.code), ("field", error.field),
                                              ("hint", error.hint)) if v}  # fmt: skip
            raise
        self.calls += 1
        data = child.get("data")
        made = _made(data)
        if made:
            row["made"] = made
        return data if isinstance(data, dict) else {"value": data}

    def __getattr__(self, name: str):
        if name.startswith("_"):
            raise AttributeError(name)
        return lambda **arguments: self(name, **arguments)


def _script_line(filename: str) -> int | None:
    """The script line that is calling now (its innermost own frame)."""
    if not filename:
        return None
    frame: types.FrameType | None = sys._getframe(1)
    while frame is not None:
        if frame.f_code.co_filename == filename:
            return frame.f_lineno
        frame = frame.f_back
    return None


MADE_KEYS = ("sketch", "feature", "features", "body", "component")


def _made(data) -> dict:
    """The ids a call's data names as made (sketch, feature, body, component)."""
    out: dict = {}
    if not isinstance(data, dict):
        return out
    for key in MADE_KEYS:
        value = data.get(key)
        if isinstance(value, dict) and value.get("id"):
            out[key] = value["id"]
        elif isinstance(value, str):
            out[key] = value
        elif isinstance(value, list):
            ids = [v.get("id") for v in value if isinstance(v, dict) and v.get("id")]
            if ids:
                out[key] = ids[:5]
    return out


def _compile(code: str, filename: str):
    try:
        return compile(code, filename, "exec")
    except SyntaxError as error:
        fail(
            "NX_SCRIPT_FAILED",
            f"The script does not compile: {error.msg} (line {error.lineno})",
            field="/code",
            hint="Fix the syntax; nothing ran",
            details={"line": error.lineno, "offset": error.offset, "text": error.text},
        )


def _traceback(error: BaseException, filename: str) -> str:
    """The traceback from the script's own frames on (the host's frames left out)."""
    frames = traceback.extract_tb(error.__traceback__)
    own = [i for i, f in enumerate(frames) if f.filename == filename]
    keep = frames[own[0] :] if own else frames
    text = "".join(traceback.format_list(keep)) + "".join(
        traceback.format_exception_only(type(error), error)
    )
    return scripting.clip("Traceback (most recent call last):\n" + text, 6000)


@tool(
    effect="model",
    label="Custom Script",
    summary=_summary,
    keywords=(
        "script",
        "journal",
        "nx open",
        "nxopen",
        "python",
        "custom code",
        "snippet",
        "macro",
    ),  # fmt: skip
    requires=("work_part",),
    display_bound=True,  # sketches are activated: NX faults on one outside the shown part
    cost="long",
    refresh_annotations=True,
    example={
        "code": "b = work_part.Features.CreateBlockFeatureBuilder(None)\n...\nresult['ok'] = True",
        "args": {"size": 20},
    },
)
def nx_run_journal(
    tx: Tx,
    *,
    code: Annotated[str, Text(scripting.MAX_CODE), Doc("NX Open Python source, max 64 KB")]
    | None = None,
    path: Annotated[str, PathTo("read", ".py")] | None = None,
    snippet: SnippetName | None = None,
    args: Annotated[dict, Json(), Doc("Available in the script as ARGS")] | None = None,
    timeout: Annotated[int, Range(ge=1, le=MAX_TIMEOUT), Doc("Seconds, default 120")] = (
        DEFAULT_TIMEOUT
    ),
) -> JournalData:
    """Run Python in the running NX session: a whole part in one call. nx.<tool>(...)
    runs NXonaut tools (batchable ones and reads) and returns their data, e.g.
    s = nx.create_sketch(placement={"principal": "xy"}); loops and maths are plain Python.
    Also NXOpen, session, work_part, uf, ARGS, result (dict returned), workspace. One undo
    mark: an exception, time-out or refused step rolls back. No processes, network or
    files outside the workspace. Save reusable code with nx_save_snippet."""
    with tx.checks():  # refusals: nothing ran (not_started)
        root = tx.workspace.root
        on, why = scripting.allowed(root)
        if not on:
            fail(
                "NX_SCRIPTS_DISABLED",
                f"Custom scripts are turned off by {why}",
                hint="Ask the engineer; they turn scripts on again there. Use catalogue tools",
            )
        source, label, filename = _source(tx, code, path, snippet)
        compiled = _compile(source, filename)
        _require_scriptable(source)
        session, work_part = tx.session, tx.part
    result: dict = {}
    calls = ToolCalls(tx, filename)
    before = _sketch_tags(work_part)
    namespace: dict[str, Any] = {
        "__builtins__": scripting.script_builtins(),
        "__name__": "__nx_run_journal__",
        "__file__": filename,
        "NXOpen": tx.nx,
        "session": session,
        "work_part": work_part,
        "uf": tx.uf,
        "ARGS": dict(args or {}),
        "result": result,
        "workspace": Path(root),
        "nx": calls,
    }
    out, err = io.StringIO(), io.StringIO()
    started = time.monotonic()
    entry: dict[str, Any] = {
        "intent": tx.intent,
        "operation_id": getattr(tx, "operation_id", None),
        "source": label,
        "code": source,
        "args": args or {},
    }
    error: BaseException | None = None
    violations: list[str] = []
    tx.touched = True  # from here on a failure rolls back
    try:
        with (
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
            scripting.guard(root) as violations,
            watchdog.deadline(float(timeout)),
        ):
            exec(compiled, namespace)  # noqa: S102 - the agent's own script, guarded
    except watchdog.ProbeTimeout as stop:
        error = stop
    except Exception as raised:  # noqa: BLE001 - the script's failure is the result
        error = raised
    seconds = round(time.monotonic() - started, 3)
    stdout = scripting.clip(out.getvalue(), STDOUT_MAX)
    stderr = scripting.clip(err.getvalue(), STDOUT_MAX)
    final = namespace.get("result", result)
    data, lossy = scripting.jsonable(final if isinstance(final, dict) else {"value": final})
    entry.update(seconds=seconds, stdout=stdout[-2000:], stderr=stderr[-2000:])
    failure = _failure(error, violations, filename, timeout, stdout, stderr)
    if failure is not None and calls.log:
        _name_the_step(failure, calls.log)
    if failure is not None:
        entry.update(
            outcome="rolled_back", error={"code": failure.code, "message": failure.message}
        )
        _log(tx, root, entry)
        raise failure
    import json

    text = json.dumps(data, ensure_ascii=False)
    if len(text) > RESULT_MAX:
        data = {"truncated": True, "json_head": text[:RESULT_MAX]}
        tx.warn("NX_NOTE", f"The result was {len(text)} characters; only its start is returned")
    if lossy:
        tx.warn("NX_NOTE", "Some result values were not JSON and come back as their repr()")
    if not isinstance(final, dict):
        tx.warn("NX_NOTE", "result was rebound to a non-dict; it comes back as result.value")
    entry.update(outcome="committed", result=data)
    _log(tx, root, entry)
    out_data: JournalData = {"result": data, "seconds": seconds, "source": label}
    if calls.calls:
        out_data["tool_calls"] = calls.calls
    loose = _loose_sketches(tx, work_part, before)
    if loose:
        out_data["loose_sketches"] = loose
        tx.warn(
            "NX_NOTE",
            f"{len(loose)} sketch(es) the script made are not fully constrained "
            "(loose_sketches): add their constraints and named dimensions "
            "(nx.create_sketch_constraints/dimensions) unless the engineer's rule "
            "modelling/fully_constrained is off",
        )
    if stdout:
        out_data["stdout"] = stdout
    if stderr:
        out_data["stderr"] = stderr
    return out_data


def _sketch_tags(part) -> set[int]:
    try:
        return {int(x.Tag) for x in getattr(part, "Sketches", None) or []}
    except Exception:  # noqa: BLE001 - the check is advice, never the run's failure
        return set()


def _loose_sketches(tx: Tx, part, before: set[int]) -> list[dict]:
    """The sketches with curves the script made that NX does not call well constrained:
    ``[{sketch, state, free_curves}]``. Speed must not cost the engineer's rule that every
    sketch is fully constrained, so the result says which ones are not. Reading the state
    activates the sketch, and NX dies (access violation) on one of a part it does not
    display: such a part is not checked."""
    out: list[dict] = []
    if not switching.displayed(tx.services, part):
        if _sketch_tags(part) - before:
            tx.warn(
                "NX_NOTE",
                "The script's sketches were not checked for full constraint: NX does not "
                "display their part; check them with nx_check_sketch",
            )
        return out
    for sk in list(getattr(part, "Sketches", None) or []):
        try:
            if int(sk.Tag) in before or not ksketch.geometry(sk):
                continue
            with ksketch.editing(tx, sk, read=True) as editing:
                state = ksketch.status(tx, editing)
            name = ksketch.snake(state["status"])
            if name != "well_constrained":
                row = {"sketch": tx.ref(sk, "sketch"), "state": name}
                if state.get("dof") is not None:
                    row["free_curves"] = state["dof"]
                out.append(row)
        except Exception:  # noqa: BLE001 - an unreadable sketch is left out, never fatal
            continue
    return out


def _failure(error, violations, filename, timeout, stdout, stderr) -> NXError | None:
    """The call's error for a failed run, or None."""
    if isinstance(error, watchdog.ProbeTimeout):
        return NXError(
            "NX_CANCELLED",
            f"The script ran longer than its {timeout} s limit and was stopped at "
            f"{error.where}; its changes were rolled back",
            hint="Make the script faster, or pass a larger timeout (at most 600)",
            details={"timeout_seconds": timeout, "traceback": error.stack, "stdout": stdout},
        )
    if violations:
        return NXError(
            "NX_SCRIPT_BLOCKED",
            f"The script guard refused: {violations[0]}; the part was rolled back",
            hint="Scripts may not start processes, use the network or ctypes, or touch files "
            "outside the workspace",
            details={"refused": violations[:10], "stdout": stdout, "stderr": stderr},
        )
    if error is not None:
        line = None
        for frame in reversed(traceback.extract_tb(error.__traceback__)):
            if frame.filename == filename:
                line = frame.lineno
                break
        return NXError(
            "NX_SCRIPT_FAILED",
            f"The script raised {type(error).__name__}: {str(error)[:300]}"
            + (f" (line {line})" if line else "")
            + "; the part was rolled back",
            details={
                "exception": type(error).__name__,
                "line": line,
                "traceback": _traceback(error, filename),
                "stdout": stdout,
                "stderr": stderr,
            },
        )
    return None


STEPS_SHOWN = 6


def _name_the_step(failure: NXError, log: list[dict]) -> None:
    """Name the nx call that failed and what the calls before it made (seen live: a
    pattern failed on a parent two steps back and nothing said which)."""
    failure.details["steps"] = log[-STEPS_SHOWN:]
    last = log[-1]
    if "error" in last:
        where = f" at line {last['line']}" if last.get("line") else ""
        made = [f"{r['tool'].removeprefix('nx_')} {', '.join(map(str, r['made'].values()))}"
                for r in log[:-1] if r.get("made")][-3:]  # fmt: skip
        failure.message += f". Failing call: {last['tool']}{where}" + (
            f"; built just before it: {'; '.join(made)}" if made else ""
        )
        failure.hint = last["error"].get("hint") or failure.hint


def _log(tx: Tx, root, entry: dict) -> None:
    problem = scripting.log_run(root, entry)
    if problem:
        tx.warn("NX_NOTE", f"Could not write {scripting.LOG}: {problem}")


@tool(
    effect="file",
    label="Save snippet",
    summary=lambda a, say: f"Save snippet {a['name']}",
    keywords=("save snippet", "save script", "reuse script", "journal library", "macro"),
    cost="light",
    runs="sidecar",
    example={
        "name": "hole_row",
        "description": "Drill a row of holes",
        "code": "result['n'] = ARGS['count']",
        "args_schema": {"count": "int"},
    },
)
def nx_save_snippet(
    tx: Tx,
    *,
    name: SnippetName,
    code: Annotated[str, Text(scripting.MAX_CODE), Doc("NX Open Python source, max 64 KB")],
    description: Annotated[str, Text(300), Doc("One line: what it does")],
    args_schema: Annotated[dict, Json(), Doc("ARGS keys and their types/units")] | None = None,
    replace: Annotated[bool, Doc("Overwrite a snippet of that name")] = False,
) -> SnippetData:
    """Save reusable NX Open code as a snippet for nx_run_journal (its snippet argument).
    Written to .nxonaut/snippets/<name>.py with a header (name, description, ARGS schema);
    nx_find_tools lists matching snippets. The code must compile; never overwrites unless
    replace."""
    root = tx.workspace.root
    problem = scripting.check_name(name)
    if problem:
        fail("NX_INVALID_ARGUMENT", problem, field="/name")
    if not description.strip():
        fail("NX_INVALID_ARGUMENT", "description must not be empty", field="/description")
    try:
        ast.parse(code)
    except SyntaxError as error:
        fail(
            "NX_INVALID_ARGUMENT",
            f"The code does not compile: {error.msg} (line {error.lineno})",
            field="/code",
        )
    target = scripting.snippet_path(root, name)
    existed = target.exists()
    if existed and not replace:
        fail(
            "NX_ALREADY_EXISTS",
            f"A snippet named {name} exists",
            field="/name",
            hint="Pass replace true to overwrite it, or choose another name",
        )
    tx.touched = True
    target.parent.mkdir(parents=True, exist_ok=True)
    text = scripting.header(name, description, args_schema) + scripting.body(code)
    staged = target.with_suffix(".py.tmp")
    staged.write_text(text, encoding="utf-8")
    staged.replace(target)
    return {"name": name, "path": f"{scripting.SNIPPETS}/{name}.py", "replaced": existed}
