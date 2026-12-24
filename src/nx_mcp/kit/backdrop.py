"""Own backgrounds behind a transparent Studio PNG: a colour gradient or an image.

    rows = backdrop.gradient(1600, 1000, (0.95, 0.96, 0.98), (0.6, 0.65, 0.7))
    rows = backdrop.image("sky.png", 1600, 1000)   # cropped to the aspect, then scaled
    backdrop.behind(path, rows)                    # the PNG at path becomes opaque

NX-free and standard library only, as NX's Python has no imaging package. Runs of fully
clear or fully covered pixels are copied whole; only the pixels of soft edges are mixed.
"""

from __future__ import annotations

import re
from pathlib import Path

from nx_mcp.kit.capture import _bands, fit_png, read_png, write_png

CLEAR = re.compile(rb"\x00+")
SOFT = re.compile(rb"[^\x00\xff]")
Rgb = tuple[float, float, float]


def gradient(width: int, height: int, top: Rgb, bottom: Rgb) -> list[bytes]:
    """RGB rows running from ``top`` to ``bottom`` (components 0..1)."""
    rows = []
    for y in range(height):
        t = y / max(1, height - 1)
        pixel = bytes(round(255 * (a + (b - a) * t)) for a, b in zip(top, bottom, strict=True))
        rows.append(pixel * width)
    return rows


def image(path, width: int, height: int, *, scratch) -> list[bytes]:
    """RGB rows of the PNG at ``path`` covering ``width`` x ``height``: its middle, cropped
    to that aspect and scaled. ``scratch``: a file it may write. ValueError for a PNG kind
    ``read_png`` does not read."""
    src_w, src_h, channels, rows = read_png(path)
    if src_w * height > src_h * width:  # too wide
        cut_w, cut_h = max(1, src_h * width // height), src_h
    else:
        cut_w, cut_h = src_w, max(1, src_w * height // width)
    left, top = (src_w - cut_w) // 2, (src_h - cut_h) // 2
    rows = [r[left * channels : (left + cut_w) * channels] for r in rows[top : top + cut_h]]
    if channels == 4:
        rows = [_without_alpha(r) for r in rows]
    if cut_w > width and cut_h > height:  # averaged down, so a photo does not flicker
        try:
            write_png(scratch, cut_w, cut_h, 3, rows)
            fitted = (
                min(width, round(cut_w * height / cut_h)),
                min(height, round(cut_h * width / cut_w)),
            )
            fit_png(scratch, *fitted)
            cut_w, cut_h, _channels, rows = read_png(scratch)
        finally:
            Path(scratch).unlink(missing_ok=True)
    if (cut_w, cut_h) == (width, height):
        return rows
    columns = [x0 for x0, _x1 in _bands(cut_w, width)]
    wide: dict[int, bytes] = {}
    out = []
    for y, _stop in _bands(cut_h, height):
        if y not in wide:
            row = rows[y]
            wide[y] = b"".join(row[3 * x : 3 * x + 3] for x in columns)
        out.append(wide[y])
    return out


def _without_alpha(row: bytes) -> bytes:
    out = bytearray(len(row) // 4 * 3)
    for c in range(3):
        out[c::3] = row[c::4]
    return bytes(out)


def behind(path, backdrop: list[bytes]) -> None:
    """Put the RGB rows ``backdrop`` behind the RGBA PNG at ``path``, in place. ValueError
    when the PNG has no transparency or another size."""
    width, height, channels, rows = read_png(path)
    if channels != 4:
        raise ValueError("the picture has no transparent background")
    if len(backdrop) != height or len(backdrop[0]) != 3 * width:
        raise ValueError("the background has another size than the picture")
    out = []
    for row, back in zip(rows, backdrop, strict=True):
        alpha = row[3::4]
        line = bytearray(_without_alpha(row))
        for run in CLEAR.finditer(alpha):
            line[3 * run.start() : 3 * run.end()] = back[3 * run.start() : 3 * run.end()]
        for edge in SOFT.finditer(alpha):
            x = edge.start()
            a = alpha[x]
            for i in range(3 * x, 3 * x + 3):
                line[i] = (line[i] * a + back[i] * (255 - a) + 127) // 255
        out.append(bytes(line))
    write_png(path, width, height, 3, out)
