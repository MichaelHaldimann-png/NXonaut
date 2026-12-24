"""Cable: a round cable routed between two points of an assembly or part.

Plain modelling (lines, arcs and a Tube feature), not NX Routing, which needs its own
license. The centreline comes from ``cable_route.plan``: straight runs with bends of one
radius, so the smallest allowed bend is kept by construction and the length is exact.

- The curves are ``Curves.CreateLine`` and ``Curves.CreateArc`` (centre, X, Y, radius,
  angles), as the sketch tools use them, but free in the part; the tube is
  ``CreateTubeBuilder`` as in ``nx_create_tube``. They are not associative to the
  connectors: a moved connector needs a new cable.
- ``bend_radius`` is the inside of the bend, the way cable data sheets give it: the
  centreline radius is half a diameter more.
- Gaps to other solids are NX's minimum distance, 0 for touching or overlapping.

Not yet run on live NX (2026-12-23).
"""

from __future__ import annotations

import math
from typing import Annotated, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import NXError, fail, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Items, Length, Point3, RefTo, Vec3, forbid_extra
from nx_mcp.domains.modeling import cable_route, common
from nx_mcp.kit import (
    args,
    builders,
    curve,
    expr,
    geom,
    kinematics,
    measure,
    readback,
    result,
    select,
    units,
)
from nx_mcp.kit import bodies as kbodies

BEND_FACTOR = 4.0  # default inside bend radius in cable diameters (rule of thumb, fixed cable)
MAX_CHECKED = 300  # solids measured against the cable
FORMULA_REL = 1e-3


class _Stop(TypedDict):
    point: Point3


class CableStop(_Stop, total=False):
    direction: Annotated[Vec3, Doc("Out of the connector; in via a clip's axis")]


forbid_extra(CableStop)


class CableBend(TypedDict):
    at: str  # the argument whose point this bend belongs to: start, via/0, end
    angle: float  # degrees
    center: Point3


class CableContact(TypedDict):
    body: result.Row
    distance: float  # 0: touching or overlapping
    points: list[Point3]  # on the cable, on the body
    expected: bool  # in connects, or it holds an end of the cable


class CableData(common.FeatureData):
    curves: list[result.Row]
    length: float  # centreline = cut length, part units
    bend_radius: float  # inside of the bends
    bends: list[CableBend]
    contacts: list[CableContact]
    collisions: int  # contacts that are not expected
    checked_bodies: int


def _label(stop: int, count: int) -> str:
    return "start" if stop == 0 else "end" if stop == count - 1 else f"via/{stop - 1}"


def _stops(start, end, via) -> list:
    out: list[tuple] = []
    given = [("/start", start), *((f"/via/{i}", v) for i, v in enumerate(via)), ("/end", end)]
    for name, item in given:
        p = args.vec3(item["point"], f"{name}/point")
        d = item.get("direction")
        d = None if d is None else geom.unit(d, f"{name}/direction")
        if name == "/end" and d is not None:
            d = geom.scale(d, -1.0)  # given out of the connector; the cable runs into it
        if out and geom.dist(out[-1][0], p) <= geom.tol(out[-1][0], p):
            fail("NX_INVALID_ARGUMENT", "The point repeats the one before", field=f"{name}/point")
        out.append((p, d))
    return out


def _plan(stops, inside, outer, straight):
    radius = inside + outer / 2
    try:
        return cable_route.plan(stops, radius, straight)
    except cable_route.RouteError as error:
        fits = None if error.radius is None else error.radius - outer / 2
        hint = "Move the points apart, add via points for a wider turn, or lower straight"
        if fits is not None and fits > 0:
            hint = f"About {fits:.4g} would fit here if the cable allows it. {hint}"
        where = _label(error.stop, len(stops))
        fail(
            "NX_WRONG_GEOMETRY",
            f"No route with bend_radius {inside:.6g} at {where}: {error}",
            field="/" + where,
            hint=hint,
            details={"bend_radius": inside, "fits": fits},
        )


def _curves(tx, pieces) -> list:
    nx, made = tx.nx, []
    with native(default="NX_BUILD_FAILED"):
        for p in pieces:
            if isinstance(p, cable_route.Line):
                made.append(tx.part.Curves.CreateLine(nx.Point3d(*p.start), nx.Point3d(*p.end)))
            else:
                made.append(
                    tx.part.Curves.CreateArc(
                        nx.Point3d(*p.center), nx.Vector3d(*p.x), nx.Vector3d(*p.y),
                        float(p.radius), 0.0, float(p.turn),
                    )
                )  # fmt: skip
    for i, (c, p) in enumerate(zip(made, pieces, strict=True)):
        ends = curve.ends(tx, c)
        limit = max(units.part_tolerance(tx), geom.tol(p.start, p.end))
        gap = max(geom.dist(ends[0], p.start), geom.dist(ends[1], p.end))
        readback.expect(gap <= limit, f"curves[{i}]", "A centreline curve is misplaced", gap=gap)
    return made


def _obstacles(tx) -> list:
    return [b for b in kbodies.scope(tx, "assembly") if getattr(b, "IsSolidBody", False)]


def _expected(tx, refs) -> set[int]:
    tags = set()
    for i, ref in enumerate(refs):
        obj = select.resolve(tx, ref, "component", "body", field=f"/connects/{i}", tree=True)
        tags |= {int(b.Tag) for b in kbodies.of(tx, obj, f"/connects/{i}")}
    return tags


def _holds_end(tx, body, ends) -> bool:
    tol = units.part_tolerance(tx, 0.01)
    try:
        return any(curve.point_distance(tx, body, p)[0] <= max(tol, geom.tol(p)) for p in ends)
    except NXError:
        return False


def _contacts(tx, cable, near, clearance, expected, ends) -> list[CableContact]:
    rows: list[CableContact] = []
    for i, body in enumerate(near):
        tx.checkpoint(i, len(near))
        distance, on_cable, on_body = kinematics.gap(tx, cable, [body])
        if distance > units.part_tolerance(tx) and distance >= clearance:
            continue
        rows.append({
            "body": tx.ref(body, kind="body"),
            "distance": distance,
            "points": [on_cable, on_body],
            "expected": int(body.Tag) in expected or _holds_end(tx, body, ends),
        })  # fmt: skip
    return rows


@tool(
    effect="model",
    label="Create cable",
    summary=lambda a, say: f"Cable {say('outer_diameter')} between two connectors",
    keywords=(
        "cable",
        "cable routing",
        "route wire",
        "harness",
        "hose routing",
        "cut length",
        "bend radius",
        "connector to connector",
    ),  # fmt: skip
    requires=("work_part", "no_active_sketch"),
    cost="long",
    previewable=True,
    example={
        "start": {"point": [0, 0, 0], "direction": [0, 0, 1]},
        "end": {"point": [200, 0, 0], "direction": [0, 0, 1]},
        "outer_diameter": 6,
    },
)
def nx_create_cable(
    tx: Tx,
    *,
    start: CableStop,
    end: CableStop,
    outer_diameter: Length,
    via: Annotated[list[CableStop], Items(0, 50), Doc("Way points, clips; in order")] | None = None,
    bend_radius: Annotated[Length, Doc("Inside of the bend; default 4 x diameter")] | None = None,
    straight: Annotated[Length, Doc("Run along each direction; default 1 x diameter")]
    | None = None,
    clearance: Annotated[Length, Doc("Report solids nearer than this")] = 0.0,
    connects: Annotated[
        list[Annotated[str, RefTo("component", "body")]],
        Items(0, 50),
        Doc("What it may touch"),
    ]
    | None = None,
) -> CableData:
    """Route a round cable between two connectors: straight runs, bends of one radius. Gives
    its (cut) length and the solids it hits, components too. A via point is rounded; one with
    direction is passed straight through. On a collision undo, retry with via points. Does not
    follow moved connectors. contacts: distance 0 touches or overlaps; expected: at an end or
    in connects."""
    outer = args.finite(outer_diameter, "/outer_diameter", positive=True)
    if bend_radius is None:
        inside = BEND_FACTOR * outer
    else:
        inside = args.finite(bend_radius, "/bend_radius", positive=True)
    lead = outer if straight is None else float(straight)
    gap = float(clearance)
    for name, value in (("straight", lead), ("clearance", gap)):
        if not (math.isfinite(value) and value >= 0):
            fail("NX_INVALID_ARGUMENT", f"{name} cannot be negative", field=f"/{name}")
    stops = _stops(start, end, via or [])
    pieces = _plan(stops, inside, outer, lead)
    length = cable_route.length(pieces)
    with tx.checks():
        expected = _expected(tx, connects or [])
        near = []
        for body in _obstacles(tx):
            low, high = measure.bounds(tx, [body])
            if cable_route.near_box(pieces, low, high, outer / 2 + gap):
                near.append(body)
    made = _curves(tx, pieces)
    try:
        with builders.build(tx, tx.part.Features.CreateTubeBuilder, None) as b:
            b.Tolerance = units.part_tolerance(tx)
            builders.curve_section(tx, made, start=stops[0][0], into=b.PathSection)
            expr.drive(b.OuterDiameter, outer_diameter)
            expr.drive(b.InnerDiameter, 0.0)
            b.OutputOption = tx.nx.Features.TubeBuilder.Output.MultipleSegments
            builders.boolean(tx, b.BooleanOption, None)
            feature = b.commit()
    except NXError as error:
        common.smooth_hint(error)
        raise
    bodies = common.feature_bodies(feature)
    common.swept_sound(tx, bodies)
    common.warn_coincident(tx, bodies, "cable")
    out = common.result_of(tx, feature)
    want = math.pi / 4 * outer**2 * length
    readback.expect(abs(out["volume"] - want) <= FORMULA_REL * want, "volume",
                    "The cable volume is not pi/4 D^2 L", volume=out["volume"],
                    expected=want)  # fmt: skip
    for c in made:
        c.Blank()  # the centreline stays in the part, hidden inside the cable
    if len(near) > MAX_CHECKED:
        tx.warn("NX_NOTE", f"Only {MAX_CHECKED} of {len(near)} solids near the cable were "
                "checked for collisions")  # fmt: skip
        near = near[:MAX_CHECKED]
    contacts = _contacts(tx, bodies, near, gap, expected, (stops[0][0], stops[-1][0]))
    collisions = [c for c in contacts if not c["expected"]]
    if collisions:
        what = f"comes nearer than {gap:g} to" if gap else "touches or runs through"
        tx.warn("NX_NOTE", f"The cable {what} {len(collisions)} solid(s) it is not meant to: see "
                "contacts; nx_check_interference tells touching from overlapping")  # fmt: skip
    return {
        **out,
        "curves": [tx.ref(c, kind="curve") for c in made],
        "length": length,
        "bend_radius": inside,
        "bends": [
            {
                "at": _label(p.stop, len(stops)),
                "angle": math.degrees(p.turn),
                "center": (p.center[0], p.center[1], p.center[2]),
            }
            for p in pieces
            if isinstance(p, cable_route.Bend)
        ],
        "contacts": contacts,
        "collisions": len(collisions),
        "checked_bodies": len(near),
    }
