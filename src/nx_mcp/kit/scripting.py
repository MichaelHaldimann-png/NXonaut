"""Custom NX Open scripts (``nx_run_journal``) and saved snippets: switch, guard, log.

NX-free, so the sidecar lists snippets and checks the switch without NX.

**Switch.** Scripts are on by default. The engineer turns them off with the environment
variable ``NXONAUT_ALLOW_SCRIPTS=0`` (``0``, ``false``, ``no``, ``off``) in the process
that checks it (NX or the MCP server), or with ``{"allow_scripts": false}`` in
``<workspace>/.nxonaut/config.json`` (both processes read it). Never a tool argument.

**Guard** (:func:`guard`). While a script runs on its thread, a process-wide audit hook
(PEP 578, installed once and never removed) refuses:

- processes (``subprocess``, ``os.system``, ``os.exec*``, ``os.spawn*``, ``os.startfile``),
  the network (``socket``, ``urllib``), ``ctypes`` and the Windows registry;
- writing, deleting, renaming or creating files outside the workspace, and reading files
  outside the workspace, Python's own folders and NX's install folder.

The script's ``import`` refuses those modules up front with a clear message. A refused
step raises :class:`ScriptBlocked` (a ``PermissionError``) in the script and is
remembered, so the call fails even when the script swallowed the error. It is a guard
rail for an agent's mistakes, not a sandbox against hostile code: Python code in NX's
process can always reach NX itself.

**Snippets** are ``<workspace>/.nxonaut/snippets/<name>.py`` with a header comment::

    # name: hole_row
    # description: Drill a row of holes on the top face
    # args: {"count": "int", "pitch": "mm"}

**Log.** Every run appends one JSON line to ``<workspace>/.nxonaut/scripts.log``: time,
intent, source, code, seconds, outcome, result or error.
"""

from __future__ import annotations

import builtins
import contextlib
import json
import os
import re
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

FOLDER = ".nxonaut"
SNIPPETS = FOLDER + "/snippets"
LOG = FOLDER + "/scripts.log"
CONFIG = FOLDER + "/config.json"
ENV = "NXONAUT_ALLOW_SCRIPTS"
OFF = frozenset({"0", "false", "no", "off", "disabled"})
MAX_CODE = 65536
MAX_LOG_BYTES = 5_000_000  # then scripts.log is renamed scripts.log.1 (one generation)
SNIPPET_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
BLOCKED_MODULES = frozenset(
    {
        "subprocess", "_subprocess", "_posixsubprocess", "multiprocessing", "pty",
        "socket", "_socket", "ssl", "_ssl", "select", "selectors", "asyncio",
        "http", "urllib", "urllib3", "requests", "httpx", "aiohttp", "ftplib", "smtplib",
        "poplib", "imaplib", "telnetlib", "xmlrpc", "webbrowser", "socketserver",
        "ctypes", "_ctypes", "winreg", "_winreg", "_winapi", "msvcrt",
    }
)  # fmt: skip
# Audit events refused outright (prefix match on the event name).
BLOCKED_EVENTS = (
    "subprocess.",
    "os.system",
    "os.exec",
    "os.spawn",
    "os.posix_spawn",
    "os.startfile",
    "os.fork",
    "os.forkpty",
    "os.kill",
    "os.putenv",
    "os.unsetenv",
    "socket.",
    "urllib.",
    "ctypes.",
    "winreg.",
    "_winapi.",
    "webbrowser.",
    "pty.",
)
# Audit events on paths: (event, indexes of the path arguments, writes).
PATH_EVENTS: dict[str, tuple[tuple[int, ...], bool]] = {
    "os.remove": ((0,), True),
    "os.rename": ((0, 1), True),
    "os.mkdir": ((0,), True),
    "os.rmdir": ((0,), True),
    "os.chmod": ((0,), True),
    "os.chown": ((0,), True),
    "os.link": ((0, 1), True),
    "os.symlink": ((0, 1), True),
    "os.truncate": ((0,), True),
    "os.utime": ((0,), True),
    "shutil.copyfile": ((0, 1), True),
    "shutil.copytree": ((0, 1), True),
    "shutil.move": ((0, 1), True),
    "shutil.rmtree": ((0,), True),
    "shutil.make_archive": ((0,), True),
    "shutil.unpack_archive": ((0, 1), True),
    "os.listdir": ((0,), False),
    "os.scandir": ((0,), False),
    "os.chdir": ((0,), False),
}
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC


class ScriptBlocked(PermissionError):
    """A script tried something the guard refuses (see the module notes)."""


# ---------------------------------------------------------------------------
# Switch


def allowed(root: str | Path | None) -> tuple[bool, str]:
    """Whether scripts may run, and why not: the environment variable first, then the
    workspace's ``.nxonaut/config.json``. Default on."""
    value = os.environ.get(ENV)
    if value is not None and value.strip().casefold() in OFF:
        return False, f"the environment variable {ENV}={value.strip()}"
    if root is not None:
        config = Path(root) / CONFIG
        try:
            data = json.loads(config.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        if isinstance(data, dict) and data.get("allow_scripts") is False:
            return False, f'"allow_scripts": false in {CONFIG}'
    return True, ""


# ---------------------------------------------------------------------------
# Guard


class _State(threading.local):
    active: dict | None = None
    busy: bool = False


_STATE = _State()
_INSTALLED: list[bool] = []


def _norm(path: str) -> str:
    return os.path.normcase(os.path.realpath(os.path.abspath(path)))


def _under(path: str, roots: tuple[str, ...]) -> bool:
    return any(path == root or path.startswith(root.rstrip("\\/") + os.sep) for root in roots)


def _read_roots() -> tuple[str, ...]:
    """Folders a script may read besides the workspace: Python's own (its library and
    packages) and NX's install folder (templates, standards)."""
    found = {
        sys.prefix,
        sys.base_prefix,
        sys.exec_prefix,
        os.path.dirname(getattr(os, "__file__", "")),
    }
    # NX's embedded Python freezes os (no __file__) and may keep its library in a zip.
    found.update(p for p in sys.path if p and os.path.exists(p))
    for name in ("UGII_BASE_DIR", "UGII_ROOT_DIR", "UGII_USER_DIR"):
        value = os.environ.get(name)
        if value:
            found.add(value)
    return tuple(sorted({_norm(p) for p in found if p}))


def _path_text(value: Any) -> str | None:
    if isinstance(value, bytes):
        value = os.fsdecode(value)
    if isinstance(value, os.PathLike):
        value = os.fspath(value)
    return value if isinstance(value, str) else None


def _refuse(state: dict, message: str) -> None:
    state["violations"].append(message)
    raise ScriptBlocked(message + " (nx_run_journal: refused by the NXonaut script guard)")


def _check_path(state: dict, event: str, value: Any, write: bool) -> None:
    text = _path_text(value)
    if text is None:  # a file descriptor: the open that made it was checked
        return
    path = _norm(text)
    if _under(path, state["workspace"]):
        return
    if _under(path, state["read"]) and (
        not write or path.endswith(".pyc")  # Python's own bytecode cache of an import
    ):
        return
    what = "write" if write else "read"
    _refuse(state, f"{event}: may not {what} {text} (outside the workspace)")


def _hook(event: str, args: tuple) -> None:
    state = _STATE.active
    if state is None or _STATE.busy:
        return
    _STATE.busy = True
    try:
        if event.startswith(BLOCKED_EVENTS):
            _refuse(state, f"{event} is not allowed in a script (no processes, network or ctypes)")
        if event == "open":
            path, mode, flags = (tuple(args) + (None, None, None))[:3]
            write = bool(
                (isinstance(mode, str) and any(c in mode for c in "wax+"))
                or (isinstance(flags, int) and flags & _WRITE_FLAGS)
            )
            _check_path(state, event, path, write)
            return
        rule = PATH_EVENTS.get(event)
        if rule is not None:
            indexes, write = rule
            for i in indexes:
                if i < len(args):
                    _check_path(state, event, args[i], write)
    finally:
        _STATE.busy = False


def _install() -> None:
    if not _INSTALLED:
        sys.addaudithook(_hook)
        _INSTALLED.append(True)


def blocked_import(name: str, *args: Any, **kwargs: Any):
    """The script's ``__import__``: refuses the modules of :data:`BLOCKED_MODULES`."""
    top = str(name).split(".", 1)[0]
    if top in BLOCKED_MODULES:
        state = _STATE.active
        message = f"import {name} is not allowed in a script (no processes, network or ctypes)"
        if state is not None:
            state["violations"].append(message)
        raise ScriptBlocked(message)
    return builtins.__import__(name, *args, **kwargs)


def script_builtins() -> dict:
    """The builtins a script sees: Python's, with :func:`blocked_import`."""
    out = dict(vars(builtins))
    out["__import__"] = blocked_import
    return out


@contextlib.contextmanager
def guard(workspace: str | Path) -> Iterator[list[str]]:
    """Refuse processes, network, ctypes and files outside ``workspace`` on this thread
    while the block runs; yields the list of refused steps."""
    _install()
    violations: list[str] = []
    state = {
        "workspace": (_norm(str(workspace)),),
        "read": _read_roots(),
        "violations": violations,
    }
    previous = _STATE.active
    _STATE.active = state
    try:
        yield violations
    finally:
        _STATE.active = previous


@contextlib.contextmanager
def unguarded() -> Iterator[None]:
    """Lift :func:`guard` while NXonaut's own code runs inside a script (a catalogue tool
    the script calls through ``nx``)."""
    previous = _STATE.active
    _STATE.active = None
    try:
        yield
    finally:
        _STATE.active = previous


# ---------------------------------------------------------------------------
# Snippets


def snippet_dir(root: str | Path) -> Path:
    return Path(root) / SNIPPETS


def check_name(name: str) -> str | None:
    """Why ``name`` is not a snippet name, or None."""
    if not SNIPPET_NAME.fullmatch(name or ""):
        return "a snippet name is 1-64 of a-z, 0-9 and _, starting with a letter"
    return None


def header(name: str, description: str, args_schema: dict | None) -> str:
    lines = [
        f"# name: {name}",
        f"# description: {' '.join(description.split())}",
        f"# args: {json.dumps(args_schema or {}, ensure_ascii=False, sort_keys=True)}",
        "# saved by NXonaut nx_save_snippet; run with nx_run_journal snippet",
    ]
    return "\n".join(lines) + "\n"


def parse_header(text: str) -> dict:
    """``{name, description, args}`` from a snippet's leading comment lines."""
    out: dict[str, Any] = {}
    for line in text.splitlines():
        if not line.startswith("#"):
            if line.strip():
                break
            continue
        key, sep, value = line[1:].strip().partition(":")
        key = key.strip().casefold()
        if not sep or key not in ("name", "description", "args"):
            continue
        value = value.strip()
        if key == "args":
            try:
                out["args"] = json.loads(value) if value else {}
            except ValueError:
                out["args"] = value
        else:
            out[key] = value
    return out


HEADER_KEYS = ("# name:", "# description:", "# args:", "# saved by NXonaut")


def body(text: str) -> str:
    """A snippet's code without the header :func:`header` wrote."""
    lines = text.splitlines(keepends=True)
    i = 0
    while i < len(lines) and lines[i].startswith(HEADER_KEYS):
        i += 1
    return "".join(lines[i:])


def snippet_path(root: str | Path, name: str) -> Path:
    return snippet_dir(root) / f"{name}.py"


# Recipes shipped with NXonaut: whole parts in one nx_run_journal call (``snippet``), built
# from NXonaut's own tools through ``nx``. A workspace snippet of the same name wins.
RECIPES = Path(__file__).resolve().parent.parent / "recipes"
RECIPE_SUFFIX = ".nxpy"


def recipe_path(name: str) -> Path:
    return RECIPES / f"{name}{RECIPE_SUFFIX}"


def read_snippet(root: str | Path, name: str) -> tuple[dict, str] | None:
    """``(header, code)`` of a saved snippet, else of a built-in recipe, or None."""
    for path in (snippet_path(root, name), recipe_path(name)):
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        info = parse_header(text)
        info.setdefault("name", name)
        return info, text
    return None


def list_snippets(root: str | Path | None) -> list[dict]:
    """``[{name, description, args}]`` of the saved snippets, by name, then the built-in
    recipes (``built_in: true``) no saved snippet replaces."""
    paths: list[Path] = []
    if root is not None:
        try:
            paths = sorted(snippet_dir(root).glob("*.py"))
        except OSError:
            paths = []
    own = {p.stem for p in paths}
    with contextlib.suppress(OSError):
        paths += [p for p in sorted(RECIPES.glob("*" + RECIPE_SUFFIX)) if p.stem not in own]
    out = []
    for path in paths:
        if check_name(path.stem) is not None:
            continue
        try:
            info = parse_header(path.read_text(encoding="utf-8")[:4000])
        except OSError:
            continue
        row = {
            "name": path.stem,
            "description": str(info.get("description") or "")[:200],
            "args": info.get("args") or {},
        }
        if path.suffix == RECIPE_SUFFIX:
            row["built_in"] = True
        out.append(row)
    return out


def find_snippets(root: str | Path | None, query: str) -> list[dict]:
    """Snippets whose name or description shares a word with ``query`` (all for ''); a
    built-in recipe when the query names it and has no word its description lacks."""
    found = list_snippets(root)
    wanted = {w for w in re.split(r"[^a-z0-9]+", (query or "").casefold()) if len(w) > 1}
    if not wanted:
        return found
    hits = []
    for row in found:
        text = f"{row['name']} {row['description']}".casefold()
        have = set(re.split(r"[^a-z0-9]+", text))
        if row.get("built_in"):
            # a built-in recipe only for a query that is all about it: "sheet metal flange"
            # is a sheet-metal tool, not the flange recipe
            if row["name"] in wanted and all(
                w in text for w in wanted if len(w) > 3 and w not in RECIPE_FILLER
            ):
                hits.append(row)
        elif wanted & have or any(w in text for w in wanted if len(w) > 3):
            hits.append(row)
    return hits


RECIPE_FILLER = frozenset({"with", "from", "make", "build", "create", "part", "model", "new"})


# ---------------------------------------------------------------------------
# Log and results


def log_run(root: str | Path, entry: dict) -> str | None:
    """Append ``entry`` (plus the time) to ``.nxonaut/scripts.log``; the error text when
    it could not be written (a run never fails because of its log)."""
    path = Path(root) / LOG
    line = json.dumps(
        {"time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **entry}, ensure_ascii=False, default=repr
    )
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_file() and path.stat().st_size > MAX_LOG_BYTES:
            os.replace(path, path.with_name(path.name + ".1"))
        with path.open("a", encoding="utf-8") as stream:
            stream.write(line + "\n")
    except OSError as error:
        return str(error)
    return None


def jsonable(value: Any, *, depth: int = 0) -> tuple[Any, bool]:
    """``value`` as JSON data, and whether something had to become its ``repr``."""
    if value is None or isinstance(value, (bool, int, str)):
        return value, False
    if isinstance(value, float):
        return (
            (value, False) if value == value and abs(value) != float("inf") else (repr(value), True)
        )
    if depth > 20:
        return repr(value)[:2000], True
    if isinstance(value, dict):
        out, lossy = {}, False
        for key, item in value.items():
            data, changed = jsonable(item, depth=depth + 1)
            out[str(key)] = data
            lossy = lossy or changed or not isinstance(key, str)
        return out, lossy
    if isinstance(value, (list, tuple, set, frozenset)):
        items = [jsonable(v, depth=depth + 1) for v in value]
        return [d for d, _ in items], any(c for _, c in items) or isinstance(
            value, (set, frozenset)
        )
    return repr(value)[:2000], True


def clip(text: str, limit: int) -> str:
    """The last ``limit`` characters of ``text``, marked when cut."""
    if len(text) <= limit:
        return text
    return f"[... {len(text) - limit} characters cut]\n" + text[-limit:]
