"""Several NX windows at once: the registry of NX instances that host NXonaut.

Every graphical NX that runs the NXonaut host claims an instance id ("1", "2", ...) when
its host starts: the lowest id whose registry file is free or belongs to an NX process
that has ended. The registry file ``<descriptor folder>/instances/nx-<id>.json`` (next to
``interactive-bridge.json``, in the user's own ``%LOCALAPPDATA%/nx-mcp``) holds that
instance's bridge descriptor (port, token, pid, build) plus its workspace, start time and
how its NX was launched (:func:`launch_info`, so ``nx_instances`` can start another NX the
same way). Instance 1 also writes the classic ``interactive-bridge.json``, so a sidecar
that knows nothing about instances keeps talking to the first NX.

Each instance keeps its per-session files (heartbeat ``ui-state.json``, panel mode,
stop file, object references, part owners, activity log) in its own state folder,
:func:`state_dir`: ``<workspace>/.nx-mcp`` for instance 1 (unchanged), else
``<workspace>/.nx-mcp/nx-<id>``. Files that are keyed by an operation (receipts, staging,
results) stay shared under ``<workspace>/.nx-mcp``.

The sidecar reads the registry (:func:`live`) to list the instances and to route each
call to one of them (:mod:`nx_mcp.sidecar.instances`); one instance runs one call at a
time, as before. NX-free: standard library only.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

PRIMARY = "1"
PREFIX = "nx-"
FOLDER = "instances"
MAX_IDS = 64  # ids tried when claiming; far above any licence count
# Environment an NX launch needs again for a second NX (licence server, NX's folders,
# NXonaut's own switches). Nothing else of NX's environment is recorded.
LAUNCH_PREFIXES = ("UGII_", "SPLM_", "UGS_", "NX_", "NXONAUT_", "TC_")
LAUNCH_NAMES = ("PATH", "SYSTEMROOT")
CLAIM_SETTLE = 0.05  # seconds before a claimed dead slot is read back (two claimants)
_ID = re.compile(r"^(?:nx[-_ ]?)?(\d{1,3})$", re.IGNORECASE)


def registry_dir() -> Path:
    from nx_mcp.bridge import default_descriptor_path

    return default_descriptor_path().parent / FOLDER


def registry_path(instance: str) -> Path:
    return registry_dir() / f"{PREFIX}{instance}.json"


def normalize(value: Any) -> str | None:
    """``"2"`` for ``2``, ``"2"``, ``"nx2"``, ``"NX-2"``; None when it names no id."""
    if isinstance(value, bool) or value is None:
        return None
    match = _ID.match(str(value).strip())
    if not match or int(match.group(1)) < 1:
        return None
    return str(int(match.group(1)))


def state_dir(root, instance: str | None = None) -> Path:
    """The per-session state folder of ``instance`` (module notes)."""
    base = Path(root) / ".nx-mcp"
    if instance in (None, "", PRIMARY):
        return base
    return base / f"{PREFIX}{instance}"


def alive(pid: Any, claimed_at: Any = None) -> bool:
    """Whether NX process ``pid`` runs; unknown (off Windows) counts as running.

    ``claimed_at`` (the slot's claim time): a process started after it only reuses the
    number of an NX that ended (Windows gave a crashed NX's pid to an Edge process, and
    the next NX became "NX 2"), so it does not count."""
    started = _started(pid)
    with contextlib.suppress(TypeError, ValueError):
        if started is not None and claimed_at is not None and started > float(claimed_at) + 1:
            return False
    try:
        number = int(pid)
    except (TypeError, ValueError):
        return False
    if number <= 0:
        return False
    if sys.platform != "win32":
        if number == os.getpid():
            return True
        try:
            os.kill(number, 0)
        except ProcessLookupError:
            return False
        except OSError:
            return True
        return True
    from nx_mcp.host import dialogs

    return dialogs.process_alive(number) is not False


def _since(entry: dict) -> Any:
    """When the slot's NX was known to run: its claim, else its bridge registration."""
    return entry.get("claimed_at") or entry.get("started_at")


def _started(pid: Any) -> float | None:
    """When process ``pid`` started (Unix seconds); None: unknown."""
    try:
        number = int(pid)
    except (TypeError, ValueError):
        return None
    if number <= 0 or sys.platform != "win32":
        return None
    from nx_mcp.host import dialogs

    return dialogs.process_started(number)


def _read(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def _write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    temporary.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
    with contextlib.suppress(OSError):
        temporary.chmod(0o600)
    temporary.replace(path)


def claim(pid: int | None = None, *, folder: Path | None = None) -> str:
    """The instance id of NX process ``pid`` (this process by default): the one it
    already holds, else the lowest free id (a missing file or an ended NX's)."""
    pid = int(pid or os.getpid())
    folder = Path(folder) if folder is not None else registry_dir()
    folder.mkdir(parents=True, exist_ok=True)
    for number in range(1, MAX_IDS + 1):
        if (_read(folder / f"{PREFIX}{number}.json") or {}).get("pid") == pid:
            return str(number)
    for number in range(1, MAX_IDS + 1):
        path = folder / f"{PREFIX}{number}.json"
        entry = {"instance": str(number), "pid": pid, "claimed_at": time.time()}
        try:
            handle = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            current = _read(path)
            if current is not None and alive(current.get("pid"), _since(current)):
                continue
            _write(path, entry)  # an ended NX's slot (or an unreadable file)
            time.sleep(CLAIM_SETTLE)
            if (_read(path) or {}).get("pid") != pid:
                continue  # another NX claimed it at the same moment
            return str(number)
        except OSError:
            continue
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            file.write(json.dumps(entry))
        return str(number)
    raise RuntimeError(f"No free NX instance id (1-{MAX_IDS}) in {folder}")


OWNER_FILE = "host-owner.json"


REFUSED = "refused-"  # <workspace>/.nx-mcp/refused-<pid>: a refused NX's own files


class StateTaken(RuntimeError):
    """Another running NX already uses this instance's state folder (:func:`hold_state`)."""

    user_facing = True  # the startup app writes the message alone, no traceback


def tidy_refused(root) -> None:
    """Remove the ``refused-<pid>`` folders of refused NX that have ended."""
    import shutil

    with contextlib.suppress(OSError):
        for folder in (Path(root) / ".nx-mcp").glob(f"{REFUSED}*"):
            pid = folder.name[len(REFUSED) :]
            if folder.is_dir() and pid.isdigit() and not alive(int(pid)):
                shutil.rmtree(folder, ignore_errors=True)


def hold_state(root, instance: str, pid: int | None = None) -> Path:
    """Make ``instance``'s state folder in workspace ``root`` this NX's (``pid``), or
    StateTaken when another running NX holds it. Instance ids are unique per registry,
    so two NX with different registries (``NX_MCP_BRIDGE_DESCRIPTOR``) but one workspace
    could both be "1" and share refs, heartbeat, part owners and reload requests."""
    pid = int(pid or os.getpid())
    folder = state_dir(root, instance)
    path = folder / OWNER_FILE
    entry = {"pid": pid, "claimed_at": time.time(), "registry": str(registry_dir())}
    for _attempt in range(2):
        try:
            folder.mkdir(parents=True, exist_ok=True)
            handle = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            current = _read(path)
            theirs = (current or {}).get("pid")
            if current is not None and theirs != pid and alive(theirs, _since(current)):
                raise StateTaken(
                    f"Another NX (process {theirs}, registry {current.get('registry')}) "
                    f"already works as NX {instance} in {root}. Two NX windows with the "
                    "same workspace must use the same registry (NX_MCP_BRIDGE_DESCRIPTOR) "
                    "or each their own workspace (NX_MCP_WORKSPACE). NXonaut did not "
                    "start in this NX."
                ) from None
            _write(path, entry)  # ours already, or an ended NX's
            time.sleep(CLAIM_SETTLE)
            if (_read(path) or {}).get("pid") == pid:
                tidy_refused(root)
                return path
            continue  # another NX took it at the same moment: check again
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(entry, out)
        tidy_refused(root)
        return path
    raise StateTaken(f"Another NX took NX {instance}'s state folder in {root} at the same moment")


def register(instance: str, descriptor: dict, *, workspace, launch: dict | None = None,
             folder: Path | None = None) -> Path:  # fmt: skip
    """Write ``instance``'s registry file: the bridge ``descriptor`` and its workspace."""
    folder = Path(folder) if folder is not None else registry_dir()
    path = folder / f"{PREFIX}{instance}.json"
    entry = {
        **descriptor,
        "instance": str(instance),
        "workspace": str(workspace),
        "started_at": time.time(),
    }
    if launch:
        entry["launch"] = launch
    _write(path, entry)
    return path


def release(instance: str, token: str | None, *, folder: Path | None = None) -> None:
    """Remove ``instance``'s registry file when it is still this host's (its token)."""
    folder = Path(folder) if folder is not None else registry_dir()
    path = folder / f"{PREFIX}{instance}.json"
    current = _read(path)
    if current is None:
        return
    if (token and current.get("token") == token) or (
        not current.get("token") and current.get("pid") == os.getpid()
    ):
        with contextlib.suppress(OSError):
            path.unlink()


def _folder_key(path) -> str:
    return str(path).replace("\\", "/").rstrip("/").casefold()


def entries(*, folder: Path | None = None) -> list[dict]:
    """Every readable registry entry, by id (no liveness check)."""
    folder = Path(folder) if folder is not None else registry_dir()
    found = []
    with contextlib.suppress(OSError):
        for path in folder.glob(f"{PREFIX}*.json"):
            data = _read(path)
            instance = normalize(path.stem[len(PREFIX) :])
            if data is None or instance is None:
                continue
            found.append({**data, "instance": instance})
    return sorted(found, key=lambda e: int(e["instance"]))


def live(root=None, *, folder: Path | None = None, starting: bool = False) -> list[dict]:
    """The registered instances whose NX runs, by id: with a bridge (a port), or also
    those still ``starting`` (claimed, no bridge yet). ``root``: only those on this
    workspace (an entry without a workspace counts)."""
    rows = []
    for entry in entries(folder=folder):
        if not entry.get("port") and not starting:
            continue
        if (
            root is not None
            and entry.get("workspace")
            and (_folder_key(entry["workspace"]) != _folder_key(Path(root)))
        ):
            continue
        if not alive(entry.get("pid"), _since(entry)):
            continue
        rows.append(entry)
    return rows


def launch_info() -> dict:
    """How this NX was started, for starting another one the same way: its program,
    working folder and the NX-related part of its environment (LAUNCH_PREFIXES)."""
    info: dict[str, Any] = {"cwd": os.getcwd()}
    if sys.platform == "win32":  # pragma: no cover - needs Windows
        with contextlib.suppress(Exception):
            import ctypes

            buffer = ctypes.create_unicode_buffer(32768)
            if ctypes.windll.kernel32.GetModuleFileNameW(None, buffer, len(buffer)):
                info["exe"] = buffer.value
    if "exe" not in info:
        info["exe"] = sys.executable
    info["env"] = {
        key: value
        for key, value in os.environ.items()
        if key.upper().startswith(LAUNCH_PREFIXES) or key.upper() in LAUNCH_NAMES
    }
    return info
