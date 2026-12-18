"""``nx_get_change_log``: what the agent changed in a part, from its change log.

The kernel writes one Markdown file per changed part (``core/changelog.py``,
``<workspace>/nxonaut-changelog/``); this tool lists those files or returns a part's
newest entries. It runs in the sidecar and answers while NX is busy or closed.
"""

from __future__ import annotations

import contextlib
from datetime import datetime
from typing import Annotated, TypedDict

from nx_mcp.core import changelog
from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Range, Text


class LogFile(TypedDict):
    file: Annotated[str, Doc("Log file name")]
    changed_at: Annotated[str, Doc("Last entry, local time")]


class ChangeLogData(TypedDict):
    folder: Annotated[str, Doc("The change log folder")]
    logs: Annotated[list[LogFile] | None, Doc("Logged parts, newest first (no part given)")]
    file: Annotated[str | None, Doc("The part's log file")]
    entries: Annotated[list[str] | None, Doc("Newest entries, oldest first, Markdown")]
    total: Annotated[int | None, Doc("Entries in the log")]


@tool(
    effect="read",
    label="Get change log",
    summary="Read the change log of {name}",
    keywords=(
        "change log",
        "what did you change",
        "history of edits",
        "audit",
        "before and after values",
        "protocol",
        "changelog",
    ),  # fmt: skip
    cost="light",
    runs="sidecar",
    example={"name": "bracket.prt", "last": 5},
)
def nx_get_change_log(
    tx: Tx,
    *,
    name: Annotated[
        str, Text(260), Doc("Part file name or workspace path; empty lists the logs")
    ] = "",
    last: Annotated[int, Range(ge=1, le=100), Doc("Newest entries to return")] = 10,
) -> ChangeLogData:
    """What the agent changed in a part, from its change log. Each entry: time, the agent's
    note, the request, created/changed/deleted objects and expression values before ->
    after. The engineer's own edits are not logged. Without a name, lists logged parts."""
    root = tx.services.workspace.root
    folder = changelog.folder(root)
    out: ChangeLogData = {
        "folder": str(folder), "logs": None, "file": None, "entries": None, "total": None,
    }  # fmt: skip
    text = " ".join(str(name or "").split())
    if not text:
        files = sorted(folder.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)
        out["logs"] = [
            LogFile(file=p.name, changed_at=_local(p.stat().st_mtime))
            for p in files
            if not p.name.endswith(".old.md")
        ][:200]
        return out
    path = _find(folder, text)
    if path is None:
        fail(
            "NX_NOT_FOUND",
            f"No change log for {text!r}: the agent has not changed that part yet",
            field="/name",
            hint="Call nx_get_change_log without a name to list the logged parts",
        )
    content = path.read_text(encoding="utf-8", errors="replace")
    entries = changelog.entries(content)
    out["file"], out["total"], out["entries"] = path.name, len(entries), entries[-last:]
    return out


def _find(folder, text: str):
    """The log of ``text``: its workspace path, else the only log of that file name."""
    exact = folder / changelog.log_name(text)
    if exact.is_file():
        return exact
    stem = changelog.log_name(text.replace("\\", "/").rsplit("/", 1)[-1])
    matches = [p for p in folder.glob("*.md") if p.name == stem or p.name.endswith("__" + stem)]
    if len(matches) > 1:
        fail(
            "NX_AMBIGUOUS_PART",
            f"{len(matches)} logged parts are called {text!r}",
            field="/name",
            hint="Pass the workspace path: " + ", ".join(sorted(p.name for p in matches)[:5]),
        )
    return matches[0] if matches else None


def _local(seconds: float) -> str:
    with contextlib.suppress(Exception):
        return datetime.fromtimestamp(seconds).strftime("%Y-%m-%d %H:%M")
    return ""
