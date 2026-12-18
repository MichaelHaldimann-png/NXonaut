"""Layer scheme: sketches, curves and datums on layers of their own, apart from bodies.

Common NX practice, the defaults of the design-rule topic ``layers``: bodies 1, sketches
21, curves 41, datum planes, axes, points and coordinate systems 61. The engineer
changes a number (or ``off``) with ``nx_save_design_rule`` (topic ``layers``). kit
imports only core, so the host sets :data:`RULES` to ``design_rules.merged`` (the
profile with ``<workspace>/nxonaut-rules.json`` on top); unset, the defaults apply.

Drawing views hide, per view, layers that hold only construction objects
(``domains/drawing/style.py``): with the scheme they never share a layer with bodies.

- :func:`place` runs after every committed builder (``kit/builders``) and after a
  sketch is finished: a sketch with its curves, a datum feature with its entities.
- :func:`follow` puts curves added to a sketch (and all of them when it is finished)
  on the sketch's layer.
- :func:`tidy` moves the work part's construction objects off layers shared with
  bodies (drawing views, before they hide construction geometry).

``LayerManager.MoveDisplayableObjects(layer, objects)`` moves; a part without it (the
fake NX of the unit tests) is left as it is. Moving never fails a call: a refusal
becomes an ``NX_NOTE`` warning.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

DEFAULTS = {"sketches": 21, "curves": 41, "datums": 61}
TOPIC = "layers"
TOP = 256  # NX's user layers; higher ones are internal (flat patterns: 271)
SKETCH_TYPES = frozenset({"Sketch"})
DATUM_TYPES = frozenset(
    {"DatumPlane", "DatumAxis", "CartesianCoordinateSystem", "CoordinateSystem", "Point"}
)
DATUM_FEATURES = frozenset({"DatumPlaneFeature", "DatumAxisFeature", "DatumCsys", "PointFeature"})
USER_FILE = "nxonaut-rules.json"
RULES: Callable[[Any], dict] | None = None  # set by the host: design_rules.merged
_cache: dict = {}


def _number(text) -> int | None:
    match = re.match(r"\s*(\d+)", str(text or ""))
    if not match:
        return None  # "off" or anything without a number: leave that kind where it is
    n = int(match.group(1))
    return n if 1 <= n <= TOP else None


def scheme(tx) -> dict[str, int | None]:
    """``{kind: layer or None}`` from the design rules (defaults without a workspace)."""
    root = getattr(getattr(tx, "workspace", None), "root", None)
    if root is None or RULES is None:
        return dict(DEFAULTS)
    try:
        stamp = os.path.getmtime(Path(root) / USER_FILE)
    except OSError:
        stamp = None
    key = (str(root), stamp)
    if key not in _cache:
        try:
            rules = RULES(root)["topics"].get(TOPIC, {}).get("rules", {})
        except Exception:  # unreadable rules must never stop modelling
            rules = {}
        _cache.clear()
        _cache[key] = {k: _number(rules[k]) if k in rules else v for k, v in DEFAULTS.items()}
    return dict(_cache[key])


def _manager(tx):
    layers = getattr(getattr(tx, "part", None), "Layers", None)
    return layers if hasattr(layers, "MoveDisplayableObjects") else None


def _move(tx, layer, objects) -> int:
    manager = _manager(tx)
    objects = [o for o in objects if o is not None and _layer(o) not in (None, layer)]
    if manager is None or layer is None or not objects:
        return 0
    try:
        manager.MoveDisplayableObjects(layer, objects)
    except Exception as error:  # a display tidy-up never fails the modelling call
        tx.warn("NX_NOTE", f"Could not move {len(objects)} objects to layer {layer}: {error}")
        return 0
    return len(objects)


def _layer(obj) -> int | None:
    try:
        return int(obj.Layer)
    except Exception:
        return None


def kind(obj) -> str | None:
    """``sketches`` (a sketch), ``datums`` (a datum feature) or None."""
    name = type(obj).__name__
    if name in SKETCH_TYPES:
        return "sketches"
    if name in DATUM_FEATURES:
        return "datums"
    return None


def _members(obj) -> list:
    name = type(obj).__name__
    if name in SKETCH_TYPES:
        try:
            return [obj, *obj.GetAllGeometry()]
        except Exception:
            return [obj]
    if name in DATUM_FEATURES:
        try:
            return [e for e in obj.GetEntities() if type(e).__name__ in DATUM_TYPES]
        except Exception:
            return []
    return []


def place(tx, obj) -> int:
    """Move a new sketch (with its curves) or datum (feature) to its scheme layer."""
    what = kind(obj)
    if what is None or _manager(tx) is None:
        return 0
    return _move(tx, scheme(tx)[what], _members(obj))


def follow(tx, sketch, curves) -> int:
    """Put curves just added to ``sketch`` on the sketch's layer."""
    if _manager(tx) is None or scheme(tx)["sketches"] is None:
        return 0
    return _move(tx, _layer(sketch), list(curves))


def tidy(tx, part=None) -> dict[int, int]:
    """Move the part's sketches, curves and datums off layers that hold bodies.

    Returns ``{layer: moved}``; objects already on a layer without bodies stay there.
    """
    part = part or tx.part
    if _manager(tx) is None:
        return {}
    taken = {_layer(b) for b in getattr(part, "Bodies", [])}
    rules = scheme(tx)
    groups: dict[str, list] = {"sketches": [], "curves": [], "datums": []}
    sketched: set[int] = set()
    for sk in getattr(part, "Sketches", []):
        members = _members(sk)
        sketched.update(int(m.Tag) for m in members)
        groups["sketches"] += [m for m in members if _layer(m) in taken]
    uf_view = getattr(getattr(tx, "uf", None), "View", None)
    for curve in getattr(part, "Curves", []):
        if int(curve.Tag) in sketched or _layer(curve) not in taken:
            continue
        if uf_view is not None and uf_view.AskViewDependentStatus(curve.Tag)[0]:
            continue  # drawing curves (section lines, sheet sketches) stay
        groups["curves"].append(curve)
    for value in [*getattr(part, "Datums", []), *getattr(part, "CoordinateSystems", [])]:
        if _layer(value) in taken:
            groups["datums"].append(value)
    moved: dict[int, int] = {}
    for what, objects in groups.items():
        layer = rules[what]
        if layer is not None and layer not in taken:
            count = _move(tx, layer, objects)
            if count:
                moved[layer] = moved.get(layer, 0) + count
    return moved


def construction_layers(tx) -> set[int]:
    """The scheme's layers for sketches, curves and datums."""
    return {n for n in scheme(tx).values() if n is not None}
