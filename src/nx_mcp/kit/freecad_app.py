"""An installed FreeCAD, run without a window to complete a file (``freecad_finish``).

Only NXonaut's own script runs, and only on a file NXonaut just wrote. FreeCAD gets an empty
settings folder of its own (the user's add-ons and preferences stay out) and an environment
without NX's Python and library paths."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

VARIABLE = "NXONAUT_FREECAD"  # freecadcmd, or the folder FreeCAD is installed in
TIMEOUT = 300
SCRIPT = Path(__file__).parents[1] / "freecad_finish.py"  # run by FreeCAD, never imported here
NAMES = ("freecadcmd.exe", "FreeCADCmd.exe", "freecadcmd", "FreeCADCmd")


class FreecadFailed(Exception):
    """FreeCAD did not complete the file (the text says why)."""


def _in(folder: Path) -> str | None:
    for name in NAMES:
        for where in (folder / "bin" / name, folder / name):
            if where.is_file():
                return str(where)
    return None


def _version(folder: Path) -> list[int]:
    return [int(n) for n in re.findall(r"\d+", folder.name)]


def find() -> str | None:
    """``freecadcmd`` of the newest FreeCAD found, else None."""
    given = os.environ.get(VARIABLE)
    if given:
        path = Path(given)
        return str(path) if path.is_file() else _in(path)
    roots = [os.environ.get(n) for n in ("ProgramFiles", "ProgramW6432")]
    local = os.environ.get("LOCALAPPDATA")
    roots += [os.path.join(local, "Programs")] if local else []
    folders = {f for r in roots if r for f in Path(r).glob("FreeCAD*") if f.is_dir()}
    for folder in sorted(folders, key=_version, reverse=True):
        found = _in(folder)
        if found:
            return found
    return shutil.which("freecadcmd") or shutil.which("FreeCADCmd")


def _environment(exe: str, home: Path, job: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("PYTHON", "UGII", "QT_", "CSF_", "LD_", "DYLD_"))}  # fmt: skip
    if sys.platform == "win32":
        system = os.environ.get("SYSTEMROOT", r"C:\Windows")
        env["PATH"] = os.pathsep.join([str(Path(exe).parent), system + r"\System32", system])
    env.update(FREECAD_USER_HOME=str(home), NXONAUT_JOB=str(job))
    return env


def finish(exe: str, job: dict, folder: Path) -> dict:
    """Run ``freecad_finish`` on ``job`` in ``folder`` (scratch); its answer."""
    folder.mkdir(parents=True, exist_ok=True)
    home = folder / "home"
    home.mkdir(exist_ok=True)
    answer = folder / "answer.json"
    task = folder / "job.json"
    task.write_text(json.dumps({**job, "result": str(answer)}), encoding="utf-8")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        done = subprocess.run([exe, str(SCRIPT)], cwd=folder,
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=TIMEOUT,
                              env=_environment(exe, home, task), creationflags=flags)  # fmt: skip
    except subprocess.TimeoutExpired:
        raise FreecadFailed(f"FreeCAD did not finish in {TIMEOUT} s") from None
    except OSError as error:
        raise FreecadFailed(f"FreeCAD did not start: {error}") from None
    if not answer.is_file():
        raise FreecadFailed(f"FreeCAD stopped without an answer (exit code {done.returncode})")
    got = json.loads(answer.read_text(encoding="utf-8"))
    if got.get("error"):
        raise FreecadFailed(got["error"].strip().splitlines()[-1][:300])
    if not Path(job["target"]).is_file():
        raise FreecadFailed("FreeCAD saved no file")
    return got
