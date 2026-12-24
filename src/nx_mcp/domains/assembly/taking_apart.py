"""The automatic explosion of ``nx_create_explosion``: reads the shown geometry, lets
``spread`` compute the offsets and frames the result for its picture.

A component's faces are read on its occurrence (assembly coordinates); only planes and
cylinders say what blocks what, so the others count with their boxes alone. Of a part with
very many faces (a gear's teeth) the largest are read. The camera of the picture is fitted to
the exploded boxes: NX answers geometry queries at the assembled poses.
"""

from __future__ import annotations

from typing import Any, Literal, TypedDict

from nx_mcp.core.errors import fail, native
from nx_mcp.domains.assembly import animation, spread, structure
from nx_mcp.kit import bodies, capture, display, files, geom, measure, positioning, select

Level = Literal["components", "parts"]
MOST_FACES = 300  # per component
SIZE = (1600, 1000)  # pixels of the picture


class Step(TypedDict):
    id: str
    name: str
    offset: list[float]


def _pieces(tx, part, level: Level) -> list:
    """``(component, its shown bodies)``: the direct components, or every part."""
    found = structure.direct_children(part)
    if level == "parts":
        stack, found = list(reversed(found)), []
        while stack:
            c = stack.pop()
            inner = list(c.GetChildren())
            stack.extend(reversed(inner))
            if not inner:  # a subassembly's own bodies stay: its children move with it
                found.append(c)
    out = []
    for c in found:
        tx.checkpoint()
        shown = bodies.occurrences(c) if level == "parts" else bodies.of(tx, c)
        if shown:
            out.append((c, shown))
    return out


def _faces(tx, shown) -> tuple[spread.Face, ...]:
    out = []
    for body in shown:
        for face in body.GetFaces():
            with native():
                code = int(tx.uf.Modeling.AskFaceType(face.Tag))
                if code not in (select.FACE_PLANE, select.FACE_CYLINDER):
                    continue
                _code, point, way, box, radius, _rad, sense = tx.uf.Modeling.AskFaceData(face.Tag)
            flat = code == select.FACE_PLANE
            out.append(spread.Face(
                "plane" if flat else "cylinder", tuple(float(v) for v in point),
                tuple(geom.unit([float(v) for v in way])), tuple(float(v) for v in box),
                0.0 if flat else float(radius), not flat and int(sense) < 0,
            ))  # fmt: skip
    out.sort(key=lambda f: -geom.dist(f.box[:3], f.box[3:]))
    return tuple(out[:MOST_FACES])


def _under(component, tags: set[int]) -> bool:
    while component is not None:
        if int(component.Tag) in tags:
            return True
        component = getattr(component, "Parent", None)
    return False


def shapes(tx, part, level: Level) -> tuple[list[spread.Shape], int | None]:
    """The shapes of ``part``'s components and the tag of the one that stays: the fixed one
    (the largest of several), else None (``spread`` takes the largest)."""
    out = []
    pieces = _pieces(tx, part, level)
    tx.scale_budget(len(pieces), per_item=0.5)
    for c, shown in pieces:
        tx.checkpoint()
        low, high = measure.bounds(tx, shown)
        proto = getattr(c, "Prototype", None)
        out.append(spread.Shape(int(c.Tag), (*low, *high), _faces(tx, shown),
                                int(proto.Tag) if proto is not None else None))  # fmt: skip
    if len(out) < 2:
        hint = "auto=parts takes subassemblies apart too" if level == "components" else None
        fail("NX_INVALID_ARGUMENT", "An automatic explosion needs two components that show "
             "bodies", field="/auto", hint=hint)  # fmt: skip
    fixed = positioning.fixed(tx, part)
    held = [s for s in out if _under(next(c for c, _b in pieces if int(c.Tag) == s.key), fixed)]
    return out, max(held, key=lambda s: spread.footprint(s.box)).key if held else None  # type: ignore[return-value]


def frame(tx, part, points: list[Any]) -> None:
    """The model view, isometric, fitted to ``points``."""
    view = part.ModelingViews.WorkView
    display.orient(tx, view, "isometric", fit=False)
    animation.fit_points(tx, view, points)


def picture(tx, part, path: str) -> str:
    """The shown view as a new PNG at ``path``."""
    view = part.ModelingViews.WorkView
    with animation.clean_view(tx, part, view, True):
        capture.studio_png(tx, tx.files.stage(path), *SIZE)
    return files.metadata(tx.files.publish()[0], tx.workspace.root)["path"]
