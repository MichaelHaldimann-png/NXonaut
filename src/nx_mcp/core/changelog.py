"""Change log: what the agent changed in each part, readable by the engineer.

Every model call that changed a part (committed, or partly applied) appends one entry to
``<workspace>/nxonaut-changelog/<part>.md``, newest last: the local time, what ran, the
agent's note (``intent``), the request, the expression values that changed (before ->
after, with the feature the expression belongs to), and the objects it created, changed
and deleted. An undo is an entry of its own. The engineer opens the file from the panel
("Change log") or any text editor; ``nx_get_change_log`` reads it back. Nothing is
logged for reads, refusals and calls that rolled back (the model is as it was).

Expression values are read before and after the call (``Services.expression_values``:
``{name: (formula, value, obj)}``, two attribute reads per expression); a part with more
than ``MAX_EXPRESSIONS`` is logged without values. Writing never fails a call: a log
that cannot be written is skipped. A file over ``MAX_BYTES`` moves to ``<part>.old.md``.
NX-free (standard library only).
"""

from __future__ import annotations

import contextlib
import json
import re
from datetime import datetime
from pathlib import Path

FOLDER = "nxonaut-changelog"
MAX_BYTES = 2_000_000
MAX_EXPRESSIONS = 5000
MAX_ROWS = 12  # objects named per list; the rest are counted
MAX_VALUES = 40  # changed values listed per entry
REQUEST_CHARS = 400

_OUTCOME = {
    "committed": "done",
    "partial": "PARTLY APPLIED - check the model",
}


def folder(root) -> Path:
    return Path(root) / FOLDER


def log_name(part_path: str) -> str:
    """``smoke/a/bracket.prt`` -> ``smoke__a__bracket.md`` (one file per part file)."""
    text = str(part_path or "part").replace("\\", "/").strip("/")
    if text.casefold().endswith(".prt"):
        text = text[:-4]
    text = text.replace(":", "").replace("/", "__")
    text = re.sub(r"[^\w.\- ]", "_", text).strip(" .") or "part"
    return text[:150] + ".md"


def read_values(services, part) -> dict | None:
    """``{name: (formula, value, obj)}`` of the part's expressions, or None when the
    services cannot read them (or the part has too many)."""
    reader = getattr(services, "expression_values", None)
    if reader is None or part is None:
        return None
    try:
        values = reader(part, MAX_EXPRESSIONS)
    except Exception:
        return None
    return values if isinstance(values, dict) else None


def _number(value) -> str:
    if isinstance(value, float):
        return f"{value:.6g}"
    return "" if value is None else str(value)


def _shown(formula, value, unit: str) -> str:
    text = str(formula if formula is not None else "")
    number = _number(value)
    unit = "" if unit in ("", "unitless") else " " + unit
    if not number or text.replace(" ", "") == number:
        return (text or number) + unit
    return f"{text} (= {number}{unit})"


def value_changes(services, before: dict | None, after: dict | None) -> list[str]:
    """Lines ``name (owner): before -> after`` for expressions whose formula or value
    changed, appeared or disappeared."""
    if before is None or after is None:
        return []
    describe = getattr(services, "expression_label", None)
    lines: list[str] = []
    for name in sorted(set(before) | set(after), key=str.casefold):
        old, new = before.get(name), after.get(name)
        if old is not None and new is not None and old[:2] == new[:2]:
            continue
        obj = (new if new is not None else old or (None, None, None))[2]
        unit, owner = "", ""
        if describe is not None:
            with contextlib.suppress(Exception):
                unit, owner = describe(obj)
        label = f"{name} ({owner})" if owner else name
        was = _shown(old[0], old[1], unit) if old is not None else "(new)"
        now = _shown(new[0], new[1], unit) if new is not None else "(deleted)"
        lines.append(f"{label}: {was} -> {now}")
    return lines


def _rows(rows) -> str:
    names = []
    for row in rows or ():
        if not isinstance(row, dict):
            continue
        name = str(row.get("name") or row.get("display_name") or row.get("id") or "")
        kind = str(row.get("kind") or "").replace("_", " ")
        names.append(f"{name} ({kind})" if kind and name else name or kind)
    shown = ", ".join(n for n in names[:MAX_ROWS] if n)
    more = len(names) - MAX_ROWS
    return shown + (f" and {more} more" if more > 0 else "")


def _request(arguments) -> str:
    if not isinstance(arguments, dict) or not arguments:
        return ""
    from nx_mcp.core.receipts import redact

    try:
        text = json.dumps(redact(arguments), ensure_ascii=False, default=str)
    except Exception:
        text = str(arguments)
    return text if len(text) <= REQUEST_CHARS else text[: REQUEST_CHARS - 3] + "..."


def entry(spec, envelope: dict, *, intent=None, arguments=None, values=(), when=None) -> str:
    """One Markdown entry of the log."""
    stamp = (when or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
    outcome = str(envelope.get("mutation_outcome") or "")
    lines = [f"## {stamp}  {spec.label}", ""]
    note = " ".join(str(intent or "").split())
    if note:
        lines.append(f"- Agent's note: {note[:300]}")
    request = _request(arguments)
    if request:
        lines.append(f"- Request ({spec.name}): `{request}`")
    else:
        lines.append(f"- Tool: {spec.name}")
    changes = envelope.get("changes") or {}
    for key, title in (("created", "New"), ("modified", "Changed"), ("deleted", "Deleted")):
        text = _rows(changes.get(key))
        if text:
            lines.append(f"- {title}: {text}")
    values = list(values)
    if values:
        lines.append("- Values (before -> after):")
        lines.extend(f"  - {line}" for line in values[:MAX_VALUES])
        if len(values) > MAX_VALUES:
            lines.append(f"  - and {len(values) - MAX_VALUES} more")
    result = _OUTCOME.get(outcome, outcome)
    error = envelope.get("error") or {}
    if outcome == "partial" and isinstance(error, dict) and error.get("message"):
        result += f" ({str(error['message'])[:200]})"
    lines.append(f"- Result: {result}; operation `{envelope.get('operation_id', '')}`")
    return "\n".join(lines) + "\n\n"


def _header(part_path: str) -> str:
    return (
        f"# Change log: {part_path}\n\n"
        "Every change the NXonaut agent made to this part, newest last. Values show the\n"
        "part's expressions (feature dimensions) before -> after. Your own edits in NX are\n"
        "not listed.\n\n"
    )


def write(root, part_path: str, text: str) -> Path | None:
    """Append ``text`` to the part's log; None when it cannot be written."""
    try:
        directory = folder(root)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / log_name(part_path)
        if path.exists() and path.stat().st_size > MAX_BYTES:
            path.replace(path.with_suffix(".old.md"))
        new = not path.exists()
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            if new:
                handle.write(_header(part_path))
            handle.write(text)
        return path
    except Exception:
        return None


def part_file(services, part) -> str | None:
    """The part's file (workspace-relative where it lies inside), read before the call."""
    if part is None:
        return None
    try:
        return str(services.part_path(part))
    except Exception:
        return None


def record(services, spec, envelope: dict, part_path, *, intent, arguments, before, after) -> None:
    """Gate 14: log a model call that changed the part ``part_path`` (never raises)."""
    with contextlib.suppress(Exception):
        if spec.effect != "model" or not part_path:
            return
        if envelope.get("mutation_outcome") not in _OUTCOME:
            return
        workspace = getattr(services, "workspace", None)
        root = getattr(workspace, "root", None)
        if root is None:
            return
        values = value_changes(services, before, after)
        text = entry(spec, envelope, intent=intent, arguments=arguments, values=values)
        write(root, part_path, text)


ENTRY_START = re.compile(r"^## \d{4}-\d{2}-\d{2} ", re.MULTILINE)


def entries(text: str) -> list[str]:
    """The entries of a log file, oldest first."""
    starts = [m.start() for m in ENTRY_START.finditer(text)]
    return [text[a:b].strip() for a, b in zip(starts, [*starts[1:], len(text)], strict=True)]
