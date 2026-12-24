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
7. else the least busy instance (no call running, fewest agents) the engineer does not
   work in, which becomes the caller's own: agents with their own MCP session spread
   over the NX windows.

The engineer works in an NX (:meth:`Router.engineers`) while their own parts are loaded
there or they used it in the last ENGINEER_IDLE seconds: rule 7 takes it only when every
NX is one, and parallel ``jobs`` never go there unless a job names it.

``nx_instances jobs`` is the fast way to orchestrate: one call hands over independent
jobs (a tool with its arguments, or ``steps`` run in order in one NX, such as whole
parts with ``nx_run_batch`` or ``nx_run_journal``); every free NX takes the next job
until all ran, and the answer lists each job's result. A job naming a part loaded in an
NX, or ``instance``, runs there; an NX that jobs name is kept for them while other NX
take the rest. ``after`` (earlier jobs' names or numbers) starts a job once those
succeeded: one NX inserts and constrains each part in the assembly as soon as its part
job (built, saved and closed in another NX) is done. With ``start`` in the same call, the
new NX join in as soon as NXonaut runs in them. Fewer calls is the lever: most of a job's time was the
agent between calls.

Only rule 7 and ``nx_instances use`` set the caller's own instance: agents that share one
MCP session (subagents, chats of one desktop app) share it too, so one of them sending a
call elsewhere (rules 1, 4, 5) never moves the others.

``nx_instances`` lists the instances (id, state, running call, loaded parts, which is
yours), switches yours (``use``) and starts more NX (``start``): like a running NX was
started (its program and NX environment, recorded at host start), else the NX
installation found on this computer with NXonaut's startup folder. At most
``NXONAUT_MAX_INSTANCES`` (or ``max_nx_instances`` in ``<workspace>/.nxonaut/config.json``)
instances, default 4: each needs an NX licence; and a new NX starts only while Windows
reports NX_MEMORY_GB (``NXONAUT_NX_MEMORY_GB``, default 3.5 GB) of free memory for it.
"""

from __future__ import annotations

import asyncio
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
ENGINEER_IDLE = 600.0  # seconds after the engineer's last activity that an NX stays theirs
MEMORY_ENV = "NXONAUT_NX_MEMORY_GB"
NX_MEMORY_GB = 3.5  # free memory one more NX needs (about 14 GB for four NX on 32 GB)
JOBS_MAX = 50
STEPS_MAX = 20
JOB_KEYS = ("tool", "arguments", "steps", "instance", "name", "after", "part")
STEP_KEYS = ("tool", "arguments")
PATH_KEYS = ("path", "file", "assembly", "target", "source", "parent")
# An object reference names the NX session that made it (core/references.py).
REF_SESSION = re.compile(r"\bobj_([0-9a-f]{32})_[0-9a-f]{8,}")

DESCRIPTION = (
    "NX windows NXonaut works in: id, state, running call, parts; yours: where your calls "
    "go. One NX runs one call at a time. jobs: independent jobs ({tool, arguments} or "
    "steps, e.g. a whole part) run in parallel on the free NX in this one call, never "
    "where the engineer works. Pin only the assembly (instance, part: its file, after: "
    "the part jobs; it inserts each part as it finishes); parts go to any free NX. "
    'use: switch yours; start: open more NX. One call elsewhere: "instance": "2".'
)
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "use": {"type": "string"},
        "start": {"type": "integer", "minimum": 1, "maximum": START_MAX},
        "wait": {"type": "integer", "minimum": 0, "maximum": WAIT_MAX},
        "jobs": {
            "type": "array",
            "maxItems": JOBS_MAX,
            "items": {"type": "object"},
            "description": "{tool, arguments} or {steps}; name, instance, part, after: [earlier jobs]; "
            '"$0.data.x" = step 0\'s answer',
        },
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
        self.locks: dict[str, asyncio.Lock] = {}  # instance -> one job at a time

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

    def engineers(self, ids=None, *, now: float | None = None) -> set[str]:
        """The instances the engineer works in (module notes)."""
        now = time.time() if now is None else now
        found = set()
        for ident in ids if ids is not None else [r["instance"] for r in self.live()]:
            beat = self.beat(ident)
            seen = beat.get("engineer_active_at")
            recent = isinstance(seen, (int, float)) and now - seen <= ENGINEER_IDLE
            if (beat.get("engineer_parts") or 0) > 0 or beat.get("engineer_busy") or recent:
                found.add(ident)
        return found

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
        free = [i for i in ids if i not in self.engineers(ids)] or ids
        choice = min(free, key=lambda i: (*self.load(i), int(i)))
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
                "engineer": ident in self.engineers([ident]),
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

    # -- parallel jobs ------------------------------------------------------------------

    async def run_jobs(self, caller: str, jobs: list[dict], runner, *, rescan: float = POLL,
                       start_wait: float = 240.0, clock=time.monotonic) -> list[dict]:  # fmt: skip
        """Run ``jobs`` (from :func:`check_jobs`) in parallel, one at a time per NX (module
        notes): a job starts once the jobs it waits for (``after``) succeeded, on its
        named NX, or the NX that has its part, or any free NX. An NX a job names is kept
        for such jobs while another free NX can take the rest (one NX makes the assembly,
        the others its parts). ``runner(instance, tool, arguments)`` makes one call and
        returns its envelope. Returns one row per job, in the given order."""
        rows: list[dict | None] = [None] * len(jobs)
        live = {r["instance"] for r in self.live()}
        target: dict[int, str | None] = {}
        for index, job in enumerate(jobs):
            wanted = job.get("instance")
            if wanted is not None and wanted not in live:
                rows[index] = _job_row(index, job, wanted, error={
                    "code": "NX_INVALID_ARGUMENT",
                    "message": f"No NX instance {wanted} runs; running: "
                    f"{', '.join(sorted(live, key=int)) or 'none'}",
                })  # fmt: skip
                continue
            if wanted is None:
                named = {_stem(h) for h in job["hints"]}
                holders = [i for i in sorted(live, key=int)
                           if named and named & {_stem(f) for f in self.files(i)}]  # fmt: skip
                wanted = holders[0] if holders else None
            target[index] = wanted
        reserved = {t for t in target.values() if t is not None}
        pending = [i for i in range(len(jobs)) if rows[i] is None]
        running: dict[str, tuple[int, asyncio.Task]] = {}
        deadline = clock() + start_wait

        def ok(index: int) -> bool | None:
            row = rows[index]
            return None if row is None else bool(row.get("ok"))

        while True:
            for ident, (index, task) in list(running.items()):
                if task.done():
                    rows[index] = task.result()
                    del running[ident]
            for index in list(pending):  # a job whose prerequisite failed never runs
                failed = [d for d in jobs[index]["after"] if ok(d) is False]
                if failed:
                    pending.remove(index)
                    rows[index] = _job_row(index, jobs[index], target[index], error={
                        "code": "NX_CANCELLED",
                        "message": f"Not run: job {failed[0]} it waits for failed",
                    })  # fmt: skip
            ids = sorted((r["instance"] for r in self.live()), key=int)
            free = [i for i in ids if i not in self.engineers(ids)]
            open_free = [i for i in free if i not in reserved] or free
            for ident in ids:
                if ident in running:
                    continue
                for index in pending:
                    if not all(ok(d) for d in jobs[index]["after"]):
                        continue
                    if target[index] == ident or (target[index] is None and ident in open_free):
                        pending.remove(index)
                        task = asyncio.create_task(
                            self._run_job(ident, index, jobs[index], runner, clock)
                        )
                        running[ident] = (index, task)
                        break
            if not pending and not running:
                break
            if not running:
                starting = len(self.live(starting=True)) > len(ids)
                if not starting or clock() >= deadline:
                    reason = (
                        "every running NX is one the engineer works in"
                        if ids and not free
                        else "no NX with NXonaut runs"
                        if not ids
                        else "its NX is not running"
                    )
                    for index in pending:
                        rows[index] = _job_row(index, jobs[index], target[index], error={
                            "code": "NX_BRIDGE_UNAVAILABLE",
                            "message": f"Not run: {reason}",
                            "hint": "Start one with nx_instances start (or name an instance)",
                        })  # fmt: skip
                    break
            tasks = [task for _index, task in running.values()]
            await asyncio.wait(tasks or [asyncio.create_task(asyncio.sleep(rescan))],
                               timeout=rescan, return_when=asyncio.FIRST_COMPLETED)  # fmt: skip
        return [row for row in rows if row is not None]

    async def _run_job(self, ident: str, index: int, job: dict, runner, clock) -> dict:
        lock = self.locks.setdefault(ident, asyncio.Lock())
        async with lock:  # one job at a time per NX from this server
            self.enter(ident)
            began, started_at = clock(), _utc()
            steps: list[dict] = []
            done: list[dict] = []  # earlier steps' envelopes, for "$N.data..." references
            try:
                for tool, arguments in job["steps"]:
                    try:
                        envelope = await runner(ident, tool, resolve_refs(arguments, done))
                    except NXError as error:  # a "$N..." reference that names nothing
                        envelope = {"ok": False, "error": error.as_dict()}
                    except Exception as error:  # a sidecar fault: this job stops
                        envelope = {"ok": False, "error": {"code": "NX_ERROR",
                                    "message": f"{type(error).__name__}: {error}"}}  # fmt: skip
                    done.append(envelope)
                    steps.append({"tool": tool, **_essentials(envelope)})
                    if not envelope.get("ok"):
                        break
            finally:
                self.leave(ident)
        row = _job_row(index, job, ident, seconds=round(clock() - began, 1))
        row["started_at"], row["ended_at"] = started_at, _utc()  # timelines (demo, logs)
        row["ok"] = (
            bool(steps) and all(step["ok"] for step in steps) and (len(steps) == len(job["steps"]))
        )
        if len(job["steps"]) == 1:
            row.update({k: v for k, v in steps[0].items() if k != "ok"})
        else:
            row["steps"] = steps
            if len(steps) < len(job["steps"]):
                row["skipped"] = len(job["steps"]) - len(steps)
        return row

    # -- starting NX -------------------------------------------------------------------

    def start(self, count: int, wait: int, *, popen=None, run=None, clock=time.monotonic,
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
        need = memory_needed() * count
        free = free_memory_gb()
        if free is not None and free < need:
            raise NXError(
                "NX_TOO_MANY_OBJECTS",
                f"Not enough free memory for {count} more NX: {free:.1f} GB free, about "
                f"{need:.1f} GB needed. Nothing started.",
                field="/start",
                hint="Use the running NX (jobs wait for a free one), start fewer, or ask "
                "the engineer to close programs",
            )
        command, env, cwd, how = launch_plan(self.root, before)
        windows = sys.platform == "win32" or popen is not None
        popen = popen or subprocess.Popen
        Path(cwd).mkdir(parents=True, exist_ok=True)
        pids, tied = [], 0
        for _ in range(count):
            try:
                pid, free = spawn(command, env, Path(cwd), popen=popen, windows=windows, run=run)
            except OSError as error:
                raise NXError(
                    "NX_ERROR",
                    f"NX could not be started ({how}): {error}",
                    hint=f"The engineer can name NX's start program in {LAUNCHER_ENV}",
                ) from error
            pids.append(pid)
            tied += not free
        known = {row["instance"] for row in before}
        deadline = clock() + wait
        ready: list[str] = []
        while True:
            ready = [r["instance"] for r in self.live() if r["instance"] not in known]
            if len(ready) >= count or clock() >= deadline:
                break
            sleep(POLL)
        out: dict[str, Any] = {"pids": pids, "how": how, "ready": ready}
        if tied:
            out["warning"] = (
                f"{tied} NX started inside the MCP client's process group: it closes when "
                "the client ends, unsaved work included. Save its parts after each job."
            )
        if len(ready) < count:
            out["note"] = (
                "NX takes about a minute to start; nx_instances shows it as idle once "
                "NXonaut runs in it"
            )
        return out


def _utc() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _essentials(envelope: dict) -> dict:
    """``ok`` and what a job row keeps of a call's envelope: data or error, warnings,
    operation_id and the result_id of a compact result."""
    out: dict[str, Any] = {"ok": bool(envelope.get("ok"))}
    for key in ("operation_id", "mutation_outcome", "data", "error", "warnings", "result_id"):
        if envelope.get(key) not in (None, [], {}):
            out[key] = envelope[key]
    return out


def _job_row(index: int, job: dict, instance, *, seconds=None, error=None) -> dict:
    row: dict[str, Any] = {"job": index}
    if job.get("name"):
        row["name"] = job["name"]
    row["instance"] = instance
    if seconds is not None:
        row["seconds"] = seconds
    if error is not None:
        row.update({"ok": False, "error": error})
    return row


_REF = re.compile(r"^\$([0-9]+)((?:\.[A-Za-z0-9_]+)*)$")


def _step_refs(value: Any):
    """The step numbers ``"$N.data.x"`` strings in ``value`` name."""
    if isinstance(value, str):
        if match := _REF.match(value):
            yield match.group(1)
    elif isinstance(value, dict):
        for item in value.values():
            yield from _step_refs(item)
    elif isinstance(value, list):
        for item in value:
            yield from _step_refs(item)


def resolve_refs(value: Any, done: list[dict]) -> Any:
    """``value`` with each ``"$N.data.x.0"`` string replaced by that part of step N's
    answer (as nx_run_batch does); NX_INVALID_ARGUMENT when the answer has no such part."""
    if isinstance(value, dict):
        return {key: resolve_refs(item, done) for key, item in value.items()}
    if isinstance(value, list):
        return [resolve_refs(item, done) for item in value]
    match = _REF.match(value) if isinstance(value, str) else None
    if match is None:
        return value
    found: Any = done[int(match.group(1))]
    for key in match.group(2).split(".")[1:]:
        if isinstance(found, list) and key.isdigit() and int(key) < len(found):
            found = found[int(key)]
        elif isinstance(found, dict) and key in found:
            found = found[key]
        else:
            raise NXError("NX_INVALID_ARGUMENT", f"{value}: step {match.group(1)}'s answer has no {key}",
                          hint="Name a field the earlier step returned, e.g. $0.data.part")  # fmt: skip
    return found


def check_jobs(jobs: Any, refused: set[str], root=None) -> list[dict]:
    """``jobs`` as ``[{steps: [(tool, arguments)], instance, name, hints}]``, or
    NX_INVALID_ARGUMENT naming the first bad field. ``refused``: tools a job may not call
    (the gateways and this tool). A job's ``part`` is every step's ``part`` unless the step
    names one or makes or opens that file (its ``path``): an assembling NX holds the
    assembly and its components, and a call without ``part`` there is ambiguous.
    ``root`` (the workspace): new files that exist already refuse the whole call before
    anything runs (NX_NAME_CONFLICT; a repeated job list), instead of failing jobs midway."""

    def bad(message: str, field: str) -> NXError:
        return NXError("NX_INVALID_ARGUMENT", f"{field}: {message}", field=field)

    if not isinstance(jobs, list) or not 1 <= len(jobs) <= JOBS_MAX:
        raise bad(f"a list of 1 to {JOBS_MAX} jobs", "/jobs")
    out: list[dict] = []
    taken: list[tuple[str, str]] = []
    for index, job in enumerate(jobs):
        where = f"/jobs/{index}"
        if not isinstance(job, dict):
            raise bad("an object {tool, arguments} or {steps}", where)
        extra = sorted(set(job) - set(JOB_KEYS))
        if extra:
            raise bad(f"unknown key {extra[0]!r} (keys: {', '.join(JOB_KEYS)})", where)
        if ("steps" in job) == ("tool" in job):
            raise bad("give either tool (with arguments) or steps", where)
        raw = job["steps"] if "steps" in job else [{"tool": job["tool"],
                                                    "arguments": job.get("arguments", {})}]  # fmt: skip
        if not isinstance(raw, list) or not 1 <= len(raw) <= STEPS_MAX:
            raise bad(f"a list of 1 to {STEPS_MAX} steps", f"{where}/steps")
        steps, hints, explicit = [], [], job.get("instance")
        own = job.get("part")
        if own is not None and (not isinstance(own, str) or not own.strip() or len(own) > 260):
            raise bad("a loaded part's file name or workspace path", f"{where}/part")
        for number, step in enumerate(raw):
            at = f"{where}/steps/{number}" if "steps" in job else where
            if not isinstance(step, dict) or set(step) - set(STEP_KEYS):
                raise bad("an object {tool, arguments}", at)
            tool, arguments = step.get("tool"), step.get("arguments", {})
            if not isinstance(tool, str) or not tool:
                raise bad("tool is required", f"{at}/tool")
            if tool in refused:
                raise bad(
                    f"{tool} cannot run as a job; give the catalogue tool itself", f"{at}/tool"
                )
            if not isinstance(arguments, dict):
                raise bad("an object", f"{at}/arguments")
            for ref in _step_refs(arguments):
                if int(ref) >= number:
                    raise bad(
                        f"${ref} names a step that has not run yet ($0 is the job's first)",
                        f"{at}/arguments",
                    )
            makes = [v for k, v in arguments.items() if k in PATH_KEYS and isinstance(v, str)]
            opens_it = own is not None and any(_stem(v) == _stem(own) for v in makes)
            if own is not None and "part" not in arguments and not opens_it:
                arguments = {**arguments, "part": own}
            if root is not None:
                new = [v for k, v in arguments.items() if isinstance(v, str) and (
                    k == "new_path" or (k == "path" and tool == "nx_create_part"))]  # fmt: skip
                taken += [(f"{at}/arguments", v) for v in new if _exists(root, v)]
            arguments, inner, named = split(arguments)
            explicit = explicit if explicit is not None else inner
            hints += named
            steps.append((tool, arguments))
        instance = None
        if explicit is not None:
            instance = instances.normalize(explicit)
            if instance is None:
                raise bad(f"{explicit!r} names no NX instance", f"{where}/instance")
        name = job.get("name")
        if name is not None and (not isinstance(name, str) or len(name) > 60):
            raise bad("a text of at most 60 characters", f"{where}/name")
        after = job.get("after", [])
        after = after if isinstance(after, list) else [after]
        waits = []
        for given in after:  # an earlier job's name or number: never a cycle
            names = [i for i, earlier in enumerate(out) if earlier["name"] == given]
            if isinstance(given, int) and not isinstance(given, bool) and 0 <= given < index:
                waits.append(given)
            elif names:
                waits.append(names[0])
            else:
                raise bad(f"{given!r} names no earlier job (its name or number)", f"{where}/after")
        out.append({"steps": steps, "instance": instance, "name": name, "hints": hints,
                    "after": waits})  # fmt: skip
    if taken:
        files = ", ".join(v for _at, v in taken[:5]) + (" ..." if len(taken) > 5 else "")
        raise NXError(
            "NX_NAME_CONFLICT",
            f"{len(taken)} file(s) the jobs would create exist already: {files}. Nothing ran.",
            field=taken[0][0],
            hint="Use a fresh folder for each try (e.g. demo/run2/), or delete the old files",
        )
    return out


def _exists(root, value: str) -> bool:
    with contextlib.suppress(OSError, ValueError):
        path = Path(value)
        return (path if path.is_absolute() else Path(root) / path).exists()
    return False


def memory_needed() -> float:
    try:
        return max(0.5, float(os.environ.get(MEMORY_ENV) or NX_MEMORY_GB))
    except ValueError:
        return NX_MEMORY_GB


def free_memory_gb() -> float | None:
    """Free physical memory in GB (Windows), else None (unknown: not checked)."""
    if sys.platform != "win32":
        return None
    try:  # pragma: no cover - needs Windows
        import ctypes

        class Status(ctypes.Structure):
            _fields_ = [
                ("length", ctypes.c_ulong),
                ("load", ctypes.c_ulong),
                ("total", ctypes.c_ulonglong),
                ("available", ctypes.c_ulonglong),
                ("total_page", ctypes.c_ulonglong),
                ("available_page", ctypes.c_ulonglong),
                ("total_virtual", ctypes.c_ulonglong),
                ("available_virtual", ctypes.c_ulonglong),
                ("available_extended", ctypes.c_ulonglong),
            ]

        status = Status(length=ctypes.sizeof(Status))
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return None
        return status.available / 1024**3
    except Exception:
        return None


def _ours(value: str | None) -> bool:
    from nx_mcp import nx_setup

    return nx_setup.ours(value)


# Windows process creation flags (numbers: the subprocess names exist only on Windows).
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000
LAUNCH_SCRIPT = "start-nx.cmd"


def spawn(command, env, cwd: Path, *, popen, windows: bool, run=None) -> tuple[Any, bool]:
    """Start one NX; ``(pid, free)``. ``free``: NX outlives the MCP client. A client may
    run this server inside a Windows job object that ends its processes with it, and a
    detached child stays in that job. So: (1) leave the job (CREATE_BREAKAWAY_FROM_JOB),
    (2) if the job forbids that, let Windows' WMI service start NX (outside every job)
    through a small .cmd with NX's environment, (3) else start it detached but tied."""
    if not windows:
        return getattr(popen(command, env=env, cwd=str(cwd), close_fds=True), "pid", None), True
    detached = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    try:
        process = popen(command, env=env, cwd=str(cwd),
                        creationflags=detached | CREATE_BREAKAWAY_FROM_JOB, close_fds=True)  # fmt: skip
        return getattr(process, "pid", None), True
    except OSError:
        pass  # the job forbids breakaway (access denied)
    with contextlib.suppress(OSError, ValueError, subprocess.SubprocessError):
        pid = _wmi_start(command, env, cwd, run=run or subprocess.run)
        if pid is not None:
            return pid, True
    process = popen(command, env=env, cwd=str(cwd), creationflags=detached, close_fds=True)
    return getattr(process, "pid", None), False


def launch_script(command, env) -> str:
    """A .cmd that sets ``env`` and starts ``command`` (``set "K=V"``; ``%`` doubled)."""
    lines = ["@echo off"]
    for key, value in sorted(env.items()):
        if "=" in key or not key or "\n" in value or "\r" in value:
            continue
        lines.append(f'set "{key}={value.replace("%", "%%")}"')
    quoted = " ".join(f'"{part}"' for part in command)
    lines.append(f'start "" {quoted.replace("%", "%%")}')
    return "\r\n".join(lines) + "\r\n"


def _wmi_start(command, env, cwd: Path, *, run) -> int | None:
    script = cwd / LAUNCH_SCRIPT
    script.write_text(launch_script(command, env), encoding="utf-8")
    line = f'cmd.exe /c "{script}"'.replace("'", "''")
    folder = str(cwd).replace("'", "''")
    ps = ("$r = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments "
          f"@{{CommandLine='{line}'; CurrentDirectory='{folder}'}}; "
          "if ($r.ReturnValue -eq 0) { $r.ProcessId } else { exit 1 }")  # fmt: skip
    done = run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps],
               capture_output=True, text=True, timeout=60)  # fmt: skip
    if done.returncode != 0:
        return None
    text = (done.stdout or "").strip().splitlines()
    return int(text[-1]) if text and text[-1].strip().isdigit() else None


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
