"""``nx_create_undercuts``: undercuts DIN 509 form E and F at the shoulders of shafts and bores.

Each undercut names the cylindrical face to be ground; the shoulder is found at its end (solid
material just past the end, beside the face). The size comes from the diameter
(``kit.groove_sizes``) or from ``size``. It makes ordinary, editable features: one sketch of
straight lines, one subtracting revolve, one edge blend of the corner. Form E relieves the
cylinder only; form F also goes ``t2`` into the shoulder and leaves it at 8 degrees. The width
``g`` on the shoulder follows from r, t1 and t2; the standard's table gives the same values
rounded. Every size is a named expression (``UNDERCUT1_f``), and the derived ones follow.

Not yet run on live NX (2026-12-24).
"""

from __future__ import annotations

import math
from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, FaceRef, Items, Text, forbid_extra
from nx_mcp.domains.modeling import common, groove_plan, grooves
from nx_mcp.kit import expr, geom, groove_sizes, measure, result, units

RUN_OUT, LEAN = 15.0, 8.0  # degrees: the run-out to the cylinder, form F's line in the shoulder


class _Undercut(TypedDict):
    face: Annotated[FaceRef, Doc("Cylinder: shaft or bore beside the shoulder")]


class UndercutItem(_Undercut, total=False):
    form: Annotated[Literal["E", "F"], Doc("E: cylinder ground; F (default): shoulder too")]
    end: Annotated[Literal["start", "end"], Doc("Start: lower x/y/z; needed with two shoulders")]
    size: Annotated[
        str, Text(9, r"^[0-9.]+ ?x ?[0-9.]+$"), Doc("r x t1, e.g. 0.6x0.3; default by diameter")
    ]
    fatigue: Annotated[bool, Doc("Default size for alternating load")]
    name: Annotated[str, Text(15, r"^[A-Za-z][A-Za-z0-9_]{0,14}$"), Doc("Expression prefix")]


forbid_extra(UndercutItem)


class UndercutRow(TypedDict, total=False):
    name: str
    standard: str
    side: Literal["shaft", "bore"]
    diameter: float
    end: Literal["start", "end"]
    radius: float
    depth: float
    width: float
    shoulder_depth: Annotated[float, Doc("Form F: t2")]
    shoulder_width: Annotated[float, Doc("Form F: g")]
    sketch: result.Row
    feature: result.Row
    blend: result.Row


class UndercutsData(TypedDict):
    undercuts: list[UndercutRow]
    bodies: list[result.Row]
    volume_removed: float


def shoulder_width(r: float, t2: float) -> float:
    """Form F's ``g``: from the groove floor to where the leaning line leaves the shoulder."""
    lean = math.radians(LEAN)
    return r + (r - (r - t2) * math.cos(lean)) / math.sin(lean)


def corner_depth(r: float, t2: float) -> float:
    """Form F: how far the sharp corner under the blend lies behind the shoulder."""
    lean = math.radians(LEAN)
    return r * (1 + math.sin(lean)) / math.cos(lean) - (r - t2)


class Relief(grooves.Cut):
    """One resolved undercut: ``a``/``b``, ``floor`` and ``corner`` as for a turned groove."""

    end: str
    form: str
    sign: float  # +1: the cylinder runs from the shoulder to higher h
    top: float  # radius where the cut starts, in the open or on the shoulder
    behind: float  # form F: the sharp corner lies this far behind the shoulder; E: 0


def _size(cut: Relief) -> groove_sizes.Undercut:
    d = 2 * cut.radius / cut.mm
    text = cut.item.get("size")
    if text is None:
        found = groove_sizes.undercut(d, bool(cut.item.get("fatigue")))
        if found is None:
            fail("NX_INVALID_ARGUMENT", f"DIN 509 names no undercut for diameter {d:.6g} mm",
                 field=cut.field + "/face", hint="Give size, e.g. 0.6x0.3")  # fmt: skip
        return found
    try:
        r, t1 = (float(v) for v in text.split("x"))
        found = groove_sizes.undercut_size(r, t1)
    except ValueError:
        found = None
    if found is None:
        listed = ", ".join(f"{a:g}x{b:g}" for a, b in groove_sizes.UNDERCUTS)
        fail("NX_INVALID_ARGUMENT", f"{text} is not an undercut of DIN 509",
             field=cut.field + "/size", hint=f"Listed: {listed}")  # fmt: skip
    return found


def _filled(tx, cut: Relief, h: float, radius: float) -> bool:
    """Whether the body is solid all round at ``radius``, ``h`` along the axis."""
    one = grooves.across(cut.d)
    two = geom.cross(cut.d, one)
    for a, b in ((0.8, 0.6), (-0.6, 0.8), (-0.8, -0.6), (0.6, -0.8)):  # off the axes: keyways
        p = geom.add(cut.axis, geom.scale(cut.d, h))
        p = geom.add(p, geom.scale(geom.add(geom.scale(one, a), geom.scale(two, b)), radius))
        if int(tx.uf.Modeling.AskPointContainment(p, cut.body.Tag)) == common.OUTSIDE:
            return False
    return True


def _resolve(tx, cut: Relief) -> None:
    """The size, the shoulder and every length of one undercut."""
    size = _size(cut)
    out = 1.0 if cut.side == "shaft" else -1.0
    probe = 10 * cut.tol
    ends = [
        name
        for name, h, sign in (("start", cut.low, -1.0), ("end", cut.high, 1.0))
        if _filled(tx, cut, h + sign * probe, cut.radius + out * probe)
    ]
    asked = cut.item.get("end")
    if not ends or (asked is not None and asked not in ends):
        fail("NX_WRONG_GEOMETRY", "No shoulder at that end of the face" if asked else
             "The face has no shoulder at its ends", field=cut.field + ("/end" if asked else "/face"),
             hint="An undercut sits where the cylinder meets a plane shoulder without a fillet",
             details={"shoulders": ends})  # fmt: skip
    if asked is None and len(ends) > 1:
        fail("NX_INVALID_ARGUMENT", "Both ends of the face have a shoulder: give end",
             field=cut.field + "/end")  # fmt: skip
    cut.end = asked or ends[0]
    form = cut.item.get("form", "F")
    k = cut.mm
    r, t1, f, t2 = (v * k for v in (size["r"], size["t1"], size["f"], size["t2"]))
    sign = 1.0 if cut.end == "start" else -1.0
    cut.ref = cut.low if cut.end == "start" else cut.high
    cut.a, cut.b = sorted((cut.ref, cut.ref + sign * f))
    if cut.high - cut.low <= f + cut.tol:
        fail("NX_WRONG_GEOMETRY", f"The undercut is {size['f']:g} mm wide, the face only "
             f"{(cut.high - cut.low) / k:.6g} mm", field=cut.field + "/size")  # fmt: skip
    cut.floor = cut.radius - out * t1
    height = shoulder_width(r, t2) if form == "F" else r
    reach = cut.floor + out * height  # in a bore: towards the axis
    if reach <= cut.tol or not _filled(tx, cut, cut.ref - sign * probe, reach):
        fail("NX_WRONG_GEOMETRY",
             f"The shoulder is too low: form {form} {size['r']:g} x {size['t1']:g} reaches "
             f"{(height - t1) / k:.3g} mm up it", field=cut.field + "/size",
             hint="Choose a smaller size, or form E")  # fmt: skip
    cut.form, cut.sign, cut.corner, cut.behind = form, sign, r, 0.0
    # beyond the shoulder contact, in the open: where the cut starts
    cut.top = cut.floor + out * (height if form == "F" else max(r, 2 * t1))
    cut.sizes = {"d": 2 * cut.radius, "f": f, "t1": t1, "r": r}
    cut.rows.update(
        standard=f"DIN 509 - {form} {size['r']:g} x {size['t1']:g}", end=cut.end,
        radius=r, depth=t1, width=f,
    )  # fmt: skip
    if form == "F":
        cut.sizes["t2"] = t2
        cut.behind = corner_depth(r, t2)
        cut.rows.update(shoulder_depth=t2, shoulder_width=height)
    cut.rows.pop("kind", None)


def _formulas(cut: Relief) -> dict[str, str]:
    """The lengths that follow from the named sizes: floor radius u, run-out e and for form F
    the corner behind the shoulder p and the radius k where the cut leaves it."""
    n = cut.name
    minus, plus = ("-", "+") if cut.side == "shaft" else ("+", "-")
    out = {"u": f"{n}_d/2{minus}{n}_t1", "e": f"{n}_t1/tan({RUN_OUT:g})"}
    if cut.form == "F":
        out["p"] = f"{n}_r*(1+sin({LEAN:g}))/cos({LEAN:g})-({n}_r-{n}_t2)"
        out["k"] = (f"{n}_u{plus}({n}_r+({n}_r-({n}_r-{n}_t2)*cos({LEAN:g}))"
                    f"/sin({LEAN:g}))")  # fmt: skip
    return out


def _make(tx, cut: Relief) -> None:
    grooves.write_expressions(tx, cut)
    unit = units.part_units(tx)
    for key, formula in _formulas(cut).items():
        expr.create(tx, f"{cut.name}_{key}", formula, unit)
    plan = groove_plan.undercut_sketch({
        "name": str(cut.name), "ref": cut.ref, "sign": cut.sign, "radius": cut.radius,
        "floor": cut.floor, "top": cut.top, "width": abs(cut.b - cut.a),
        "run_out": abs(cut.radius - cut.floor) / math.tan(math.radians(RUN_OUT)),
        "behind": cut.behind,
    })  # fmt: skip
    sketch = grooves.place_sketch(tx, cut, grooves.across(cut.d), plan)
    made = tx.run("nx_create_revolve", {
        "sketch": sketch["sketch"]["id"], "axis": {"origin": cut.axis, "direction": cut.d},
        "combine": grooves.subtract(tx, cut)}, mode="recipe")["data"]  # fmt: skip
    at = cut.ref - cut.sign * cut.behind
    blend = grooves.blend_corners(tx, cut, [(at, cut.floor)])
    cut.rows.update(sketch=sketch["sketch"], feature=made["feature"], blend=blend["feature"])


@tool(
    effect="model",
    label="Cut undercuts",
    summary=lambda a, say: f"Cut {len(a.get('undercuts') or [])} undercut(s) DIN 509",
    keywords=("undercut", "relief groove", "Freistich", "DIN 509", "shaft shoulder", "grinding"),
    requires=("work_part", "no_active_sketch"),
    cost="heavy",
    batchable=True,
    previewable=True,
    example={"undercuts": [{"face": "fc:7", "form": "F"}]},
)
def nx_create_undercuts(
    tx: Tx,
    *,
    undercuts: Annotated[list[UndercutItem], Items(1, 20)],
) -> UndercutsData:
    """Cut undercuts DIN 509 form E or F at the shoulders of shafts and bores in one call.
    The shoulder is found and the size comes from the diameter. Needs a sharp corner there.
    Every size is a named expression."""
    with tx.checks():
        cuts = [
            Relief(tx, dict(item), f"/undercuts/{i}", "undercut")
            for i, item in enumerate(undercuts)
        ]
        for cut in cuts:
            _resolve(tx, cut)
        grooves.name_cuts(tx, cuts)
        spots = [(int(c.body.Tag), round(c.ref / c.tol), round(c.radius / c.tol)) for c in cuts]
        for i, spot in enumerate(spots):
            if spot in spots[:i]:
                fail("NX_INVALID_ARGUMENT", "Two undercuts at one shoulder", field=cuts[i].field)
    bodies = list({int(c.body.Tag): c.body for c in cuts}.values())
    before = measure.volume(tx, bodies)
    for done, cut in enumerate(cuts, 1):
        _make(tx, cut)
        tx.checkpoint(done=done, total=len(cuts))
    return {
        "undercuts": [_row(c) for c in cuts],
        "bodies": common.body_rows(tx, bodies),
        "volume_removed": result.denoise(before - measure.volume(tx, bodies)),
    }


def _row(cut: Relief) -> UndercutRow:
    row = {k: result.denoise(v) if isinstance(v, float) else v for k, v in cut.rows.items()}
    return {"diameter": result.denoise(2 * cut.radius), **row}
