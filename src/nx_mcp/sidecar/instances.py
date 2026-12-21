"""Several NX windows at once: route each call to one NX instance, list and start them.

NX instances register themselves (:mod:`nx_mcp.instances`). This server sends every call
to exactly one of them; one instance still runs one call at a time (its own queue), so
agents work in parallel only in different NX windows. Which instance a call goes to:

1. ``instance`` in the call's arguments (``"2"``, ``2`` or ``"nx2"``): that one;
2. no instance registered (an older NXonaut host, or no NX): the classic single NX;
3. one instance: that one;
4. object references the call passes: the instance whose NX session made them;
5. a part the call names (``part``, or a ``.prt`` path) that an instance has loaded: that
   instance, so one part never lives in two NX sessions at once;
6. the caller's own instance;
7. else the least busy instance (no call running, fewest agents), which becomes the
   caller's own: agents with their own MCP session spread over the NX windows.

Only rule 7 and ``nx_instances use`` set the caller's own instance: agents that share one
MCP session (subagents, chats of one desktop app) share it too, so one of them sending a
call elsewhere (rules 1, 4, 5) never moves the others.

``nx_instances`` lists the instances (id, state, running call, loaded parts, which is
yours), switches yours (``use``) and starts more NX (``start``): like a running NX was
started (its program and NX environment, recorded at host start), else the NX
installation found on this computer with NXonaut's startup folder. At most
``NXONAUT_MAX_INSTANCES`` (or ``max_nx_instances`` in ``<workspace>/.nxonaut/config.json``)
instances, default 4: each needs an NX licence.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
import time
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from mcp.types import CallToolResult, Tool, ToolAnnotations

from nx_mcp import instances
from nx_mcp.core.errors import NXError
from nx_mcp.sidecar.proxy import failure, result

NAME = "nx_instances"
NAMES = (NAME,)
KEY = "instance"  # the call key that picks an instance
# The instance the call being handled goes to (None: the classic single NX).
ROUTE: ContextVar[str | None] = ContextVar("nx_instance", default=None)
MAX_ENV = "NXONAUT_MAX_INSTANCES"
LAUNCHER_ENV = "NXONAUT_NX_LAUNCHER"
CONFIG = Path(".nxonaut") / "config.json"
DEFAULT_MAX = 4
START_MAX = 3  # per call
WAIT_MAX = 120  # seconds
POLL = 2.0
FILES_SHOWN = 10
PATH_KEYS = ("path", "file", "assembly", "target", "source", "parent")
# An object reference names the NX session that made it (core/references.py).
REF_SESSION = re.compile(r"\bobj_([0-9a-f]{32})_[0-9a-f]{8,}")

DESCRIPTION = (
    "NX windows NXonaut works in: id, state, running call, parts; yours: where your calls "
    "go. One NX runs one call at a time, so parallel agents use separate ones. use: switch "
    'yours; start: open more NX (wait: s). One call elsewhere: "instance": "2" in its arguments.'
)
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "use": {"type": "string"},
        "start": {"type": "integer", "minimum": 1, "maximum": START_MAX},
        "wait": {"type": "integer", "minimum": 0, "maximum": WAIT_MAX},
    },
    "additionalProperties": False,
}


def tools() -> list[Tool]:
    return [
        Tool(
            name=NAME,
            description=DESCRIPTION,
            inputSchema=SCHEMA,
            annotations=ToolAnnotations(
                readOnlyHint=False,
                destructiveHint=False,
                idempotentHint=False,
                openWorldHint=False,
            ),  # fmt: skip
        )
    ]


def split(arguments: Any) -> tuple[Any, Any, list[str]]:
    """``(arguments, instance, hints)``: the call's arguments without the ``instance``
    key (top level or inside a gateway's ``arguments``), its value, and the part names
    the call mentions (routing rule 5)."""
    if not isinstance(arguments, dict):
        return arguments, None, []
    arguments = dict(arguments)
    explicit = arguments.pop(KEY, None)
    inner = arguments.get("arguments")
    if isinstance(inner, dict) and KEY in inner:
        inner = dict(inner)
        nested = inner.pop(KEY)
        explicit = nested if explicit is None else explicit
        arguments["arguments"] = inner
    hints: list[str] = []
    for source in (arguments, inner if isinstance(inner, dict) else {}):
        part = source.get("part")
        if isinstance(part, str) and part.strip():
            hints.append(part.strip())
        for key in PATH_KEYS:
            value = source.get(key)
            if isinstance(value, str) and value.casefold().endswith(".prt"):
                hints.append(value.strip())
    return arguments, explicit, hints


def ref_sessions(arguments: Any) -> set[str]:
    """The NX session ids of the object references in ``arguments`` (routing rule 4)."""
    try:
        text = json.dumps(arguments, default=str)
    except (TypeError, ValueError):
        return set()
    return set(REF_SESSION.findall(text))


def _stem(name: str) -> str:
    leaf = str(name).replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]
    return leaf[:-4].casefold() if leaf.casefold().endswith(".prt") else leaf.casefold()


def max_instances(root) -> int:
    value = os.environ.get(MAX_ENV)
    if value is None and root is not None:
        with contextlib.suppress(OSError, ValueError, TypeError):
            data = json.loads((Path(root) / CONFIG).read_text(encoding="utf-8"))
            value = data.get("max_nx_instances") if isinstance(data, dict) else None
    try:
        return max(1, int(value)) if value is not None else DEFAULT_MAX
    except (TypeError, ValueError):
        return DEFAULT_MAX


class Router:
    """Chooses the NX instance of each call (module notes) and counts the calls this
    server has in flight per instance."""

    def __init__(self, root, *, enabled: bool, folder: Path | None = None) -> None:
        self.root = root
        self.enabled = enabled
        self.folder = folder  # the registry folder (tests); None: the user's
        self.pins: dict[str, str] = {}  # caller id -> its own instance
        self.running: dict[str, int] = {}  # instance -> calls in flight from here

    def live(self, *, starting: bool = False) -> list[dict]:
        if not self.enabled:
            return []
        try:
            return instances.live(self.root, folder=self.folder, starting=starting)
        except Exception:
            return []

    def beat(self, instance: str) -> dict:
        from nx_mcp.host import heartbeat

        try:
            return heartbeat.read(self.root, instance) or {}
        except Exception:
            return {}

    def files(self, instance: str) -> list[str]:
        beat = self.beat(instance)
        names = [str(n) for n in (beat.get("loaded_files") or []) if n]
        for key in ("work", "display"):
            row = (beat.get("parts") or {}).get(key)
            name = row.get("file") or row.get("name") if isinstance(row, dict) else None
            if isinstance(name, str) and name:
                names.append(name)
        return names

    def load(self, instance: str) -> tuple[int, int]:
        busy = self.running.get(instance, 0) + (
            1 if self.beat(instance).get("running_method") else 0
        )
        agents = sum(1 for pinned in self.pins.values() if pinned == instance)
        return busy, agents

    def choose(self, caller: str, explicit: Any = None, hints=(), sessions=(), *, pin: bool = True):
        """The instance id for a call of ``caller`` (module notes), or None for the
        classic single NX; NX_INVALID_ARGUMENT for an ``explicit`` id that runs no NX.
        ``pin``: whether rule 7 may make the choice the caller's own."""
        rows = self.live()
        ids = [row["instance"] for row in rows]
        if explicit is not None:
            wanted = instances.normalize(explicit)
            if wanted is None or wanted not in ids:
                raise NXError(
                    "NX_INVALID_ARGUMENT",
                    f"/instance: no NX instance {explicit!r} runs; running: "
                    f"{', '.join(ids) or 'none'}. Nothing ran.",
                    field="/instance",
                    hint="nx_instances lists the NX instances and starts more",
                )
            return wanted
        if not ids:
            return None
        if len(ids) == 1:
            return ids[0]
        pinned = self.pins.get(caller)
        if sessions:
            made = [i for i in ids if self.beat(i).get("session_id") in set(sessions)]
            if made:
                return made[0]
        named = {_stem(h) for h in hints if h}
        if named:
            holders = [i for i in ids if named & {_stem(f) for f in self.files(i)}]
            if holders:
                return pinned if pinned is not None and pinned in holders else holders[0]
        if pinned is not None and pinned in ids:
            return pinned
        choice = min(ids, key=lambda i: (*self.load(i), int(i)))
        return self._pin(caller, choice, pin)

    def _pin(self, caller: str, instance: str, pin: bool) -> str:
        if pin:
            self.pins[caller] = instance
        return instance

    def enter(self, instance: str | None) -> None:
        if instance is not None:
            self.running[instance] = self.running.get(instance, 0) + 1

    def leave(self, instance: str | None) -> None:
        if instance is not None:
            self.running[instance] = max(0, self.running.get(instance, 0) - 1)

    # -- the tool ----------------------------------------------------------------

    def rows(self, caller: str) -> list[dict]:
        entries = self.live(starting=True)
        mine = self.pins.get(caller)
        if mine is None and len(entries) == 1:
            mine = entries[0]["instance"]
        out = []
        for entry in entries:
            ident = entry["instance"]
            beat = self.beat(ident)
            files = [f for f in (beat.get("loaded_files") or []) if f]
            work = (beat.get("parts") or {}).get("work")
            row: dict[str, Any] = {
                "id": ident,
                "pid": entry.get("pid"),
                "build": entry.get("nx_version"),
                "state": (
                    "starting"
                    if not entry.get("port")
                    else "busy"
                    if beat.get("running_method") or self.running.get(ident)
                    else "idle"
                ),  # fmt: skip
                "yours": ident == mine,
                "agents": sum(1 for p in self.pins.values() if p == ident),
            }
            if beat.get("running_method"):
                row["running"] = beat["running_method"]
            if isinstance(work, dict) and (work.get("file") or work.get("name")):
                row["work_part"] = work.get("file") or work.get("name")
            if files:
                row["loaded"] = len(files)
                row["files"] = files[:FILES_SHOWN]
            out.append(row)
        return out

    def call(self, caller: str, arguments: dict, *, launcher=None) -> CallToolResult:
        arguments = arguments if isinstance(arguments, dict) else {}
        extra = sorted(set(arguments) - set(SCHEMA["properties"]) - {"intent", "operation_id"})
        try:
            if extra:
                raise NXError(
                    "NX_INVALID_ARGUMENT", f"Unknown argument {extra[0]!r}", field=f"/{extra[0]}"
                )
            data: dict[str, Any] = {}
            outcome = "not_applicable"
            if arguments.get("use") is not None:
                data["yours"] = self.choose(caller, arguments["use"])
                self.pins[caller] = data["yours"]
            start = arguments.get("start")
            if start is not None:
                if (
                    isinstance(start, bool)
                    or not isinstance(start, int)
                    or not 1 <= start <= START_MAX
                ):
                    raise NXError(
                        "NX_INVALID_ARGUMENT", f"/start: 1 to {START_MAX}", field="/start"
                    )
                wait = arguments.get("wait") or 0
                if isinstance(wait, bool) or not isinstance(wait, int) or not 0 <= wait <= WAIT_MAX:
                    raise NXError("NX_INVALID_ARGUMENT", f"/wait: 0 to {WAIT_MAX} s", field="/wait")
                data["started"] = (launcher or self.start)(start, wait)
                outcome = "committed"
            data["instances"] = self.rows(caller)
            data["max"] = max_instances(self.root)
            if not data["instances"]:
                data["note"] = (
                    "No NX instance is registered: one NX with an older NXonaut, or none. "
                    "Calls go to the classic single NX."
                )
        except NXError as error:
            return result(failure(NAME, error, "not_started"))
        return result({"ok": True, "tool": NAME, "mutation_outcome": outcome, "data": data})

    # -- starting NX -------------------------------------------------------------------

    def start(self, count: int, wait: int, *, popen=None, clock=time.monotonic,
              sleep=time.sleep) -> dict:  # fmt: skip
        """Start ``count`` more NX like a running one (module notes); wait up to ``wait``
        seconds for their bridges."""
        if sys.platform != "win32" and popen is None:
            raise NXError(
                "NX_UNSUPPORTED_OPTION", "Starting NX needs Windows (NX runs there)", field="/start"
            )
        limit = max_instances(self.root)
        before = self.live(starting=True)
        if len(before) + count > limit:
            raise NXError(
                "NX_TOO_MANY_OBJECTS",
                f"At most {limit} NX instances run with NXonaut; {len(before)} run or start "
                f"already, so {count} more would be too many. Nothing started.",
                field="/start",
                hint=f"The engineer raises the limit with {MAX_ENV} or max_nx_instances in "
                f"{CONFIG.as_posix()} (each NX needs a licence)",
            )
        command, env, cwd, how = launch_plan(self.root, before)
        popen = popen or subprocess.Popen
        flags = 0
        if sys.platform == "win32":  # pragma: no cover - needs Windows
            flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        Path(cwd).mkdir(parents=True, exist_ok=True)
        pids = []
        for _ in range(count):
            try:
                process = popen(command, env=env, cwd=str(cwd), creationflags=flags, close_fds=True)
            except OSError as error:
                raise NXError(
                    "NX_ERROR",
                    f"NX could not be started ({how}): {error}",
                    hint=f"The engineer can name NX's start program in {LAUNCHER_ENV}",
                ) from error
            pids.append(getattr(process, "pid", None))
        known = {row["instance"] for row in before}
        deadline = clock() + wait
        ready: list[str] = []
        while True:
            ready = [r["instance"] for r in self.live() if r["instance"] not in known]
            if len(ready) >= count or clock() >= deadline:
                break
            sleep(POLL)
        out: dict[str, Any] = {"pids": pids, "how": how, "ready": ready}
        if len(ready) < count:
            out["note"] = (
                "NX takes about a minute to start; nx_instances shows it as idle once "
                "NXonaut runs in it"
            )
        return out


def _ours(value: str | None) -> bool:
    from nx_mcp import nx_setup

    return nx_setup.ours(value)


def launch_plan(root, running: list[dict]) -> tuple[list[str], dict, Path, str]:
    """``(command, environment, working folder, how)`` for one more NX (module notes)."""
    env = dict(os.environ)
    cwd = Path(root) / ".nx-mcp" / "nx-cwd"
    launcher = os.environ.get(LAUNCHER_ENV)
    template = next(
        (r.get("launch") for r in running if isinstance(r.get("launch"), dict)
         and str(r["launch"].get("exe", "")).casefold().endswith("ugraf.exe")),
        None,
    )  # fmt: skip
    if launcher:
        command = [launcher]
        if launcher.casefold().endswith((".bat", ".cmd")):
            command = ["cmd.exe", "/c", launcher]
        how = f"{LAUNCHER_ENV} {launcher}"
    elif template is not None:
        env.update({str(k): str(v) for k, v in (template.get("env") or {}).items()})
        command = [str(template["exe"])]
        if template.get("cwd") and Path(template["cwd"]).is_dir():
            cwd = Path(template["cwd"])
        how = f"like the running NX ({template['exe']})"
    else:
        from nx_mcp import nx_launch, nx_setup

        try:
            base, line = nx_launch.resolve_nx_root(None, env)
        except LookupError as error:
            raise NXError(
                "NX_ERROR",
                f"No NX installation found to start: {error}",
                hint=f"Start NX once by hand, or the engineer names NX's start program in "
                f"{LAUNCHER_ENV}",
            ) from error
        env["UGII_BASE_DIR"] = str(base)
        command = [str(Path(base) / "NXBIN" / "ugraf.exe")]
        how = line
        nx_app = nx_setup.nx_app_folder()
        if nx_app is not None and not (
            _ours(env.get("UGII_USER_DIR")) or _ours(env.get("UGII_GROUP_DIR"))
        ):
            if not env.get("UGII_USER_DIR"):
                env["UGII_USER_DIR"] = str(nx_app)
            elif not env.get("UGII_GROUP_DIR"):
                env["UGII_GROUP_DIR"] = str(nx_app)
    env["NX_MCP_WORKSPACE"] = str(root)  # the same workspace as this server
    return command, env, cwd, how
