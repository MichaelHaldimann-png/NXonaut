"""What a standard part is and how it is modelled (no NX)."""

from __future__ import annotations

from collections.abc import Callable
from typing import NamedTuple

REFERENCE_SET = "SOLID"  # the bodies alone: the assembly shows no sketches or datums


class Item(NamedTuple):
    """``name``: the designation (parts list, attribute); ``stem``: the file name.

    ``steps()`` are ``nx_run_batch`` steps that model it in an empty mm part. A step may have
    ``circles``: ``{"body": <step index>, "at": [[radius, z], ...]}``, the circular edges of
    that step's first body it gets as ``edges``. ``values()``: its named expressions, nominal."""

    name: str
    stem: str
    steps: Callable[[], list[dict]]
    values: Callable[[], dict[str, float]]
