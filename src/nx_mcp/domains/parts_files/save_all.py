"""``nx_save_all``: save every modified part the agent may save, in one call.

Each part is saved and audited like ``nx_save_part`` (``_saving.verified_save``):
components before the assemblies that show them, so an assembly NX marks modified by its
component's save is saved after it. Skipped, and listed with the reason:

- ``excluded``: named in ``exclude``;
- ``not_owned``: not created or opened by an agent call and not granted on the panel: the
  engineer's parts, and a component NX loaded with an assembly and flags modified only
  because of the load. They are never saved behind the engineer's back;
- ``modified_by_load``: a part an open loaded that NX updated on load and no call changed
  since (an old assembly opened for reference): ``nx_save_part`` saves it when wanted;
- ``outside_workspace``: no file in the workspace (an unsaved new part: use
  ``nx_save_part`` with path);
- ``failed``: its save failed; the others are still saved (``partial`` true).
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, TypedDict

from nx_mcp.core import busy
from nx_mcp.core import marks as undo_marks
from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import NXError, fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Items
from nx_mcp.domains.parts_files import _saving
from nx_mcp.domains.parts_files.parts import LoadedPart, _rel, _row, loaded_part
from nx_mcp.kit import parts, result


class Skipped(TypedDict, total=False):
    part: result.Row
    path: str
    reason: str
    error: dict


class SaveAllData(TypedDict, total=False):
    saved: Annotated[list[result.Row], Doc("Parts saved, in save order")]
    saved_files: list[str]
    skipped: Annotated[list[Skipped], Doc("Modified parts left unsaved, with the reason")]
    unchanged: Annotated[int, Doc("Loaded parts without unsaved changes")]
    partial: Annotated[bool, Doc("true: some saves failed (skipped reason failed)")]


def _is_assembly(part) -> bool:
    try:
        return part.ComponentAssembly.RootComponent is not None
    except Exception:  # noqa: BLE001 - no assembly data: a piece part
        return False


def _reason(tx, part) -> str | None:
    """Why the agent may not save ``part`` (a skip reason), or None."""
    granted = busy._granted(tx.services, part)
    if (busy.engineer(tx.services, part) and not granted) or not tx.services.owns(part):
        return "not_owned"
    path = parts.file_of(part)
    if not path or not Path(path).is_absolute():
        return "outside_workspace"
    try:
        tx.workspace.ensure_inside(path)
    except Exception:  # noqa: BLE001 - any refusal: not in the workspace
        return "outside_workspace"
    if busy.modified_by_load(tx.services, part):
        return "modified_by_load"  # only NX's update on load: save it with nx_save_part
    return None


@tool(
    target="none",
    effect="file",
    label="Save all parts",
    summary=lambda a, say: (
        "Save all modified parts" + (f" except {len(a['exclude'])}" if a.get("exclude") else "")
    ),
    keywords=(
        "save all",
        "save everything",
        "save modified parts",
        "save assembly",
        "save session",
    ),
    cost="long",
    example={"exclude": ["fixture.prt"]},
)
def nx_save_all(
    tx: Tx,
    *,
    exclude: Annotated[list[LoadedPart], Items(1, 100), Doc("Parts to leave unsaved")]
    | None = None,
) -> SaveAllData:
    """Save every modified part the agent created, opened or was granted, in one call.
    Components go before their assemblies, each verified like nx_save_part. The engineer's
    parts, parts only loaded with an assembly (modified by the load) and exclude stay
    unsaved, listed under skipped with the reason. Expires NX undo marks."""
    with tx.checks():
        excluded = {
            int(loaded_part(tx, text, field=f"/exclude/{i}").Tag)
            for i, text in enumerate(exclude or [])
        }
        loaded = list(tx.session.Parts)
    todo: list = []
    skipped: list[Skipped] = []
    unchanged = 0
    for part in loaded:
        if parts.unchanged_on_disk(part):
            unchanged += 1
            continue
        why = "excluded" if int(part.Tag) in excluded else _reason(tx, part)
        if why is None:
            todo.append(part)
        else:
            skipped.append(
                {"part": _row(tx, part), "path": _rel(tx, parts.file_of(part)), "reason": why}
            )
    todo.sort(key=_is_assembly)  # components first: their save flags the assembly
    saved, saved_files = [], []
    failed = False
    if todo:
        tx.warn("NX_NOTE", "Saving expires NX undo marks and checkpoints")
    for part in todo:
        if parts.unchanged_on_disk(part):  # saved with an earlier one
            unchanged += 1
            continue
        try:
            audit = _saving.verified_save(tx, part)
        except NXError as error:
            failed = True
            skipped.append(
                {
                    "part": _row(tx, part),
                    "path": _rel(tx, parts.file_of(part)),
                    "reason": "failed",
                    "error": {"code": error.code, "message": error.message[:300]},
                }
            )
            continue
        undo_marks.own_save(tx.services, tx.services.part_key(part))
        saved.append(_row(tx, part))
        saved_files.extend(audit.get("saved_files") or [])
    if failed and not saved:
        first = next(s for s in skipped if s.get("reason") == "failed")
        fail(
            "NX_SAVE_FAILED",
            f"No part could be saved; first failure: {first.get('error', {}).get('message')}",
            details={"skipped": skipped[:20]},
        )
    if not saved and not failed:
        tx.outcome = "not_applicable"
        tx.warn("NX_NO_EFFECT", "No modified part to save" + (
            f" ({len(skipped)} left unsaved, see skipped)" if skipped else ""))  # fmt: skip
    out: SaveAllData = {
        "saved": saved,
        "saved_files": saved_files,
        "skipped": skipped,
        "unchanged": unchanged,
    }
    if failed:
        out["partial"] = True
    return out
