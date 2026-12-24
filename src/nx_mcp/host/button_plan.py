"""What the Explode button decides before NX does anything (NX-free, pure).

The drawing buttons plan in ``domains/drawing/layout.py``, shared with nx_create_part_drawing.
"""

from __future__ import annotations

import math


def explosion_offsets(boxes: dict[str, tuple], spread: float = 1.0) -> dict[str, list[float]]:
    """``{component id: [dx, dy, dz]}``: every component moves away from the assembly's
    middle by ``spread`` times its own distance from it. Components in the middle (a shaft
    with its bearings on one centre) line up along the longest axis instead."""
    if len(boxes) < 2:
        return {}
    low = [min(b[0][i] for b in boxes.values()) for i in range(3)]
    high = [max(b[1][i] for b in boxes.values()) for i in range(3)]
    middle = [(a + b) / 2 for a, b in zip(low, high, strict=True)]
    size = [b - a for a, b in zip(low, high, strict=True)]
    diagonal = math.dist(low, high) or 1.0
    axis = max(range(3), key=lambda i: size[i])
    volume = {k: math.prod(max(b[1][i] - b[0][i], 1e-6) for i in range(3))
              for k, b in boxes.items()}  # fmt: skip
    out, central = {}, []
    for key, (a, b) in boxes.items():
        away = [(p + q) / 2 - m for p, q, m in zip(a, b, middle, strict=True)]
        if math.hypot(*away) < 0.02 * diagonal:
            central.append(key)
        else:
            out[key] = [round(spread * v, 6) for v in away]
    # The largest central component stays; the others step out along the axis in turn.
    central.sort(key=lambda k: (-volume[k], k))
    for i, key in enumerate(central[1:]):
        step = (i // 2 + 1) * (1 if i % 2 == 0 else -1)
        offset = [0.0, 0.0, 0.0]
        offset[axis] = round(step * 0.75 * size[axis] * spread, 6)
        out[key] = offset
    return out
