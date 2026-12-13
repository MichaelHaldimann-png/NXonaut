"""Dimension a whole drawing view at once: feature positions, sizes, holes and radii.

The plan is NX-free (``plan``): it reads the edges the view draws (``view_edges``) in
sheet coordinates and picks

- positions along x and y: one point per distinct vertical (horizontal) edge line and per
  hole center, measured from a datum (default: the left / bottom edge) as one baseline,
  chain or ordinate set, or as one linear dimension when there are only two points. A
  baseline set's last dimension is the overall size, so ``overall`` adds a separate
  overall dimension only when positions are left out (no double dimensions, ISO 129-1);
- one diameter per distinct hole size, "n×" before it when several holes share it;
- one radius per distinct fillet or arc radius.

Every dimension is made by the same code as nx_create_drawing_dimension (value checked
against the model, text outside the view, stepped past annotations already there), so the
sets sit above (x) and right of (y) the view, clear of the part. A dimension NX refuses is
reported in ``skipped`` and the others are kept.
"""

from __future__ import annotations

from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import NXError, fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, EdgeRef, Items
from nx_mcp.domains.drawing import dimension_kinds as more
from nx_mcp.domains.drawing import dimension_text
from nx_mcp.domains.drawing import dimensions as dims
from nx_mcp.domains.drawing.common import ViewArg, view_of
from nx_mcp.domains.drawing.view_edges import shown_edges
from nx_mcp.kit import drawing, facts, result

TOL = 1e-3  # sheet units: two edge lines closer than this are one position
MAX_POINTS = dims.MAX_ORDINATES + 1  # datum + objects of one set
Part = Literal["positions", "overall", "holes", "radii"]
ALL_PARTS: tuple[Part, ...] = ("positions", "holes", "radii")


class Skipped(TypedDict, total=False):
    what: str
    code: str
    message: str


class AutoDimensionData(TypedDict, total=False):
    view: result.Row
    scheme: str
    dimensions: list[result.Row]
    dimension_sets: list[result.Row]
    skipped: list[Skipped]
    counts: dict


# ---- the NX-free plan ---------------------------------------------------------------------


def _group(items, key):
    """Items sorted by ``key``, one per distinct value (within TOL): the first seen of
    each, so a line given before a hole center at the same place wins."""
    chosen: list = []
    for item in items:
        if not any(abs(key(item) - key(c)) <= TOL for c in chosen):
            chosen.append(item)
    return sorted(chosen, key=key)


def positions(rows, axis, datum=None):
    """Position points along sheet ``axis`` (0: x, 1: y): ``[(ref, coordinate)]`` with the
    datum first. ``rows`` are ``(ref, facts)``; lines across the axis (vertical for x)
    and hole centers count. ``datum``: a ref among them, else the lowest coordinate."""
    across = "vertical" if axis == 0 else "horizontal"
    lines = [(r, f) for r, f in rows if f["type"] == "line" and f.get("orientation") == across]
    lines.sort(key=lambda rf: -rf[1].get("length", 0.0))  # longest line of a position wins
    holes = [(r, f) for r, f in rows if f["type"] == "circle" and f.get("closed")]
    points = _group(
        [(r, f["center"][axis]) for r, f in lines] + [(r, f["center"][axis]) for r, f in holes],
        key=lambda p: p[1],
    )
    if datum is not None:
        at = [p for p in points if p[0] == datum]
        if at:
            points = at + [p for p in points if abs(p[1] - at[0][1]) > TOL]
    return points


def sizes(rows, closed):
    """``[(ref, radius, count)]``: one circle per distinct model radius, full circles
    (``closed``: holes, shown as diameters) or arcs (radii), largest first."""
    found: dict[float, list] = {}
    for r, f in rows:
        if f["type"] != "circle" or "radius" not in f or bool(f.get("closed")) != closed:
            continue
        key = round(float(f["radius"]), 6)
        found.setdefault(key, []).append(r)
    return [(refs[0], radius, len(refs)) for radius, refs in sorted(found.items(), reverse=True)]


def plan(rows, parts, datum_x=None, datum_y=None):
    """What to dimension: ``{"x": points, "y": points, "holes": [...], "radii": [...],
    "overall": bool}`` (see :func:`positions` and :func:`sizes`)."""
    want = set(parts)
    out: dict = {"x": [], "y": [], "holes": [], "radii": [], "overall": False}
    if "positions" in want or "overall" in want:
        x, y = positions(rows, 0, datum_x), positions(rows, 1, datum_y)
        if "positions" in want:
            out["x"], out["y"] = x, y
        else:  # overall only: the extreme positions
            ends = lambda p: [min(p, key=lambda q: q[1]), max(p, key=lambda q: q[1])]  # noqa: E731
            out["x"] = ends(x) if len(x) >= 2 else []
            out["y"] = ends(y) if len(y) >= 2 else []
            out["overall"] = True
    if "holes" in want:
        out["holes"] = sizes(rows, closed=True)
    if "radii" in want:
        out["radii"] = sizes(rows, closed=False)
    return out


# ---- making the dimensions -----------------------------------------------------------------


def _new_dimension(tx, before):
    """The dimension made since ``before`` (a set of tags), or None."""
    for d in tx.part.Dimensions:
        if int(d.Tag) not in before:
            return d
    return None


def _run(tx, out, what, make):
    """Run one dimension step; record its rows, or its refusal in ``skipped``."""
    tx.checkpoint()
    try:
        made = make()
    except NXError as error:
        out["skipped"].append({"what": what, "code": error.code, "message": str(error.message)})
        return None
    if "dimension_set" in made:
        out["dimension_sets"].append(made["dimension_set"])
        out["dimensions"].extend(made.get("dimensions", []))
    elif "dimensions" in made:  # ordinate dimensions
        out["dimensions"].extend(made["dimensions"])
    elif "dimension" in made:
        out["dimensions"].append(made["dimension"])
    return made


def _along(tx, out, view_id, points, direction, scheme):
    if len(points) < 2:
        return
    what = f"{direction} positions"
    if len(points) > MAX_POINTS:
        out["skipped"].append({
            "what": what, "code": "NX_INVALID_ARGUMENT",
            "message": f"{len(points)} positions; only the first {MAX_POINTS} are dimensioned",
        })  # fmt: skip
        points = points[:MAX_POINTS]
    refs = [p[0] for p in points]
    if len(points) == 2:
        _run(tx, out, what, lambda: dims.linear(tx, view_id, refs[0], refs[1], direction, None))
    elif scheme == "ordinate":
        _run(tx, out, what, lambda: dims._ordinate(
            tx, view_id, refs[0], "auto", refs[1:], "auto", direction, None))  # fmt: skip
    else:
        _run(tx, out, what, lambda: more.dimension_set(
            tx, view_id, scheme, refs[1:], "auto", direction, None, (refs[0], "auto")))  # fmt: skip


def _radial(tx, out, view_id, ref, kind, count):
    before = {int(d.Tag) for d in tx.part.Dimensions}
    made = _run(tx, out, f"{kind} {ref}", lambda: dims._radial(tx, view_id, ref, kind, None))
    if made and count > 1:
        native = _new_dimension(tx, before)
        if native is not None:
            dimension_text.write_appended(native, {"before": f"{count}×"})
            made["dimension"]["count"] = count


@tool(
    effect="model",
    label="Dimension drawing view",
    summary="Dimensions in {view}",
    keywords=(
        "auto dimension",
        "dimension whole view",
        "automatic dimensioning",
        "rapid dimension",
        "dimension all holes",
        "baseline chain ordinate",
        "datum edge",
    ),
    requires=("work_part", "no_active_sketch"),
    cost="heavy",
    invalidates="deleted",
    example={"view": "v:7", "scheme": "baseline"},
)
def nx_create_view_dimensions(
    tx: Tx,
    *,
    view: ViewArg,
    scheme: Annotated[
        Literal["baseline", "chain", "ordinate"], Doc("How positions are measured from the datum")
    ] = "baseline",
    include: Annotated[list[Part], Items(1, 4)] | None = None,
    datum_x: Annotated[EdgeRef, Doc("Vertical edge or hole x is measured from; default left")]
    | None = None,
    datum_y: Annotated[EdgeRef, Doc("Horizontal edge or hole y is measured from; default bottom")]
    | None = None,
) -> AutoDimensionData:
    """Dimension a whole drawing view at once. Positions of edges and hole centers from a
    datum (baseline/chain/ordinate sets above and right of the view), one diameter per hole
    size ("4×" when shared) and one radius per arc size. include: positions, overall (only
    without positions), holes, radii; default positions, holes, radii. Refused ones are
    listed in skipped; check with nx_capture_view."""
    parts = list(dict.fromkeys(include or ALL_PARTS))
    if "overall" in parts and "positions" in parts:
        fail("NX_INVALID_ARGUMENT", "positions already end with the overall size: give "
             "overall only without positions", field="/include")  # fmt: skip
    shown, sheet = view_of(tx, view)
    drawing.freshen(tx, [shown])  # a view that lags the model shows old edges
    rows = []
    for edge, found in shown_edges(tx, shown, sheet):
        if found["type"] == "circle" and "radius" in found:
            found["closed"] = bool(facts.edge(tx, edge).get("closed"))
        rows.append((tx.ref(edge, "edge")["id"], found))
    known = {r for r, _ in rows}
    for name, ref in (("datum_x", datum_x), ("datum_y", datum_y)):
        if ref is not None and ref not in known:
            fail("NX_INVALID_ARGUMENT", f"{name} {ref} is not an edge this view draws visible",
                 field=f"/{name}", hint="Pick it with nx_list_view_edges")  # fmt: skip
    todo = plan(rows, parts, datum_x, datum_y)
    view_row = tx.ref(shown, "drawing_view")
    view_id = view_row["id"]
    out: dict = {"view": view_row, "scheme": scheme, "dimensions": [], "dimension_sets": [],
                 "skipped": []}  # fmt: skip
    _along(tx, out, view_id, todo["x"], "horizontal", scheme)
    _along(tx, out, view_id, todo["y"], "vertical", scheme)
    for ref, _radius, count in todo["holes"]:
        _radial(tx, out, view_id, ref, "diameter", count)
    for ref, _radius, count in todo["radii"]:
        _radial(tx, out, view_id, ref, "radius", count)
    out["counts"] = {"dimensions": len(out["dimensions"]), "skipped": len(out["skipped"])}
    if not out["dimensions"]:
        tx.warn("NX_NO_EFFECT", "No dimension was made: the view draws no edges to dimension "
                "along x or y, no holes and no arcs" if not out["skipped"] else
                "No dimension was made: NX refused every one (see skipped)")  # fmt: skip
    if not out["skipped"]:
        del out["skipped"]
    return out  # type: ignore[return-value]
