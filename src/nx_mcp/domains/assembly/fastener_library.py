"""Standard parts modelled once and reused in every assembly of the workspace.

Modelling a screw takes NX many seconds (its sketches); copying its file takes none. A screw
or bearing NXonaut made is copied into the library when NXonaut saves it (``keep``, a
``kit.parts.SAVED_HOOKS`` hook) or when a later call finds it saved; ``fetch`` copies it
beside another assembly. Assemblies never point into the library: a project folder stays
complete on its own.

Only an unedited part gets in: its designation, its named expressions and its number of
features (recorded when it was modelled) must be the nominal ones. One folder per NX version,
because an older NX cannot open a newer part file.
"""

from __future__ import annotations

import shutil
import uuid
from pathlib import Path

from nx_mcp.core.errors import NXError
from nx_mcp.core.evidence import build_key
from nx_mcp.core.tx import publish_new
from nx_mcp.domains.assembly import bearing_parts, fastener_parts
from nx_mcp.domains.assembly.standard_item import Item
from nx_mcp.kit import expr, parts, records

MARK = "NXONAUT_STANDARD_PART"  # the ISO designation of a part this tool made
FEATURES = "NXONAUT_FEATURE_COUNT"


def folder(tx) -> Path | None:
    """The library of this NX version, or None when NX does not tell its version."""
    build = build_key(tx.services.build)
    return Path(tx.workspace.root) / ".nx-mcp" / "standard-parts" / build if build else None


def sign(tx, part, name: str) -> None:
    """Record on a finished part what it is and how many features it has."""
    count = str(len(list(part.Features)))
    for title, text in (("DESCRIPTION", name), (MARK, name), (FEATURES, count)):
        records.set_text(tx, part, title, text)


def _identity(stem: str) -> Item | None:
    """The standard part a file name stands for, or None."""
    return fastener_parts.identify(stem) or bearing_parts.identify(stem)


def nominal(tx, part) -> bool:
    """Whether ``part`` is a standard part as this tool models it, not edited since."""
    what = _identity(Path(parts.file_of(part)).stem)
    if what is None or records.get_text(tx, part, MARK) != what.name:
        return False
    if records.get_text(tx, part, FEATURES) != str(len(list(part.Features))):
        return False
    have = {str(e.Name): e for e in part.Expressions}
    for name, wanted in what.values().items():
        got = expr.value_or_none(tx, have[name]) if name in have else None
        if got is None or abs(got - wanted) > 1e-6:
            return False
    return True


def keep(tx, part) -> None:
    """Copy a saved, unedited standard part into the library (nothing for any other part)."""
    path = Path(parts.file_of(part))
    where = folder(tx)
    if where is None or _identity(path.stem) is None or bool(getattr(part, "IsModified", True)):
        return
    target = where / (path.stem.casefold() + ".prt")
    if target.exists() or not path.is_file() or not nominal(tx, part):
        return
    _copy(path, target)


def fetch(tx, path: Path) -> bool:
    """Put the library's copy of the part ``path`` names there; False when it has none."""
    where = folder(tx)
    source = where / (path.stem.casefold() + ".prt") if where is not None else None
    if source is None or not source.is_file():
        return False
    try:
        _copy(source, path)
    except OSError:  # an unreadable library copy: the part is modelled instead
        return False
    return True


def _copy(source: Path, target: Path) -> None:
    """Copy whole or not at all, never over an existing file."""
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(f"{target.stem}.{uuid.uuid4().hex}.tmp")
    try:
        shutil.copyfile(source, temp)
        publish_new(temp, target)
    except NXError as error:
        if error.code != "NX_ALREADY_EXISTS":  # another NX put the same part there
            raise
    finally:
        temp.unlink(missing_ok=True)


parts.SAVED_HOOKS.append(keep)
