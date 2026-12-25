"""``nx_create_bearings``: rolling bearings on the seats of an assembly.

One call reads each seat (a shaft or a housing bore) with its shoulder, picks the bearing
(``bearing_sizes``), models a missing one next to the assembly file (``bearing_parts``) or
copies it from the library, adds it against the shoulder and constrains it with align/lock
(axis) and touch, align or distance (side face). The answer names the fits, the shoulder
limits and the alternatives.

- The shoulder is a planar face across the axis at an end of the seat that looks along it; a
  fillet between them may shorten the seat by up to ``FILLET``.
- Given as ``shoulder``, a face that looks away from the seat (the end of the shaft) works
  too: the bearing then sits ``distance`` inside it.
- Placing and checking are the fasteners' (``seating``, ``standard_stock``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any, Literal, NamedTuple, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, FaceRef, Items, Range, Text, forbid_extra
from nx_mcp.domains.assembly import bearing_parts, constraints, structure
from nx_mcp.domains.assembly import bearing_sizes as sizes
from nx_mcp.domains.assembly.seating import (
    ANGLE_TOL,
    Cylinder,
    Mate,
    coaxial,
    constrain,
    cylinders,
    expect_seated,
    plane,
    pose_at,
    round_face,
    span,
)
from nx_mcp.domains.assembly.standard_stock import PlacedPart, Stock
from nx_mcp.kit import bodies as kbodies
from nx_mcp.kit import facts, geom, model, parts, readback, result, select
from nx_mcp.kit import pose as kpose

FILLET = 5.0  # mm between the end of a seat and its shoulder
TOUCH = 1e-3
MAX_BEARINGS = 20
MAX_ALTERNATIVES = 5

BearingType = Literal["deep_groove", "needle", "drawn_cup"]


class _BearingAt(TypedDict):
    face: Annotated[FaceRef, Doc("Seat: cylindrical face of a shaft or a housing bore")]


class BearingAt(_BearingAt, total=False):
    designation: Annotated[str, Text(24), Doc("6204, 6204-2RS, NA4904, HK2016; default: chosen")]
    type: Annotated[BearingType, Doc("To choose from; default deep_groove")]
    housing: Annotated[FaceRef, Doc("Bore for the outer ring of a bearing on a shaft")]
    shoulder: Annotated[FaceRef, Doc("Planar face it sits against; default: at the seat's end")]
    distance: Annotated[float, Range(ge=0, le=10000), Doc("From the shoulder, mm")]


forbid_extra(BearingAt)


class Fits(TypedDict, total=False):
    shaft: str
    housing: str
    note: str


class Shoulders(TypedDict, total=False):
    shaft_shoulder_min: Annotated[float, Doc("Diameter, mm")]
    housing_shoulder_max: Annotated[float, Doc("Diameter, mm")]
    fillet_max: float
    actual: Annotated[float, Doc("Diameter of the shoulder used, mm")]


class BearingRow(TypedDict, total=False):
    seat: result.Row
    designation: str
    size: Annotated[list[float], Doc("Bore, outside diameter, width, mm")]
    component: result.Row
    fits: Annotated[Fits, Doc("ISO 286, recommended")]
    shoulders: Annotated[Shoulders, Doc("Recommended limits")]
    alternatives: Annotated[list[str], Doc("Others for this seat")]


class BearingData(TypedDict, total=False):
    bearings: list[BearingRow]
    parts: list[PlacedPart]
    constraints: int


class _Shoulder(NamedTuple):
    component: Any
    face: Any
    at: float  # along the seat's axis
    into: int  # +1 or -1: from the shoulder along the seat
    outward: bool  # the face looks away from the seat (end of the shaft)
    inner: float  # smallest and largest diameter of the face about the axis
    outer: float


class _Job(NamedTuple):
    seat: Cylinder
    shoulder: _Shoulder
    distance: float
    row: sizes.Bearing
    seals: str | None
    others: list[str]

    @property
    def side(self) -> list[float]:
        """Where the side face at the shoulder goes, on the axis."""
        t = self.shoulder.at + self.shoulder.into * self.distance
        return geom.add(self.seat["point"], geom.scale(self.seat["axis"], t))

    @property
    def along(self) -> list[float]:
        return geom.scale(self.seat["axis"], self.shoulder.into)


# ---------------------------------------------------------------------------
# Reading the seat


def _seat(tx, ref, every, field: str) -> Cylinder:
    face = select.resolve(tx, ref, "face", field=field)
    row = next((c for c in every if int(c["face"].Tag) == int(face.Tag)), None)
    if row is None:
        fail("NX_WRONG_GEOMETRY", "Pick a cylindrical face of a component of the work assembly",
             field=field, hint="nx_find_geometry(owner=<component>, kind='face', "
             "geometry_type='cylinder', radius=r)")  # fmt: skip
    return row


def _extent(tx, face, seat: Cylinder) -> tuple[float, float]:
    """The smallest and largest diameter the edges of a face reach about the seat's axis."""
    reach = []
    for edge in face.GetEdges():
        row = facts.edge(tx, edge)
        for p in (row["start"], row["end"], *(row.get("samples") or ())):
            off = geom.sub(p, seat["point"])
            along = geom.scale(seat["axis"], geom.dot(off, seat["axis"]))
            reach.append(2 * geom.norm(geom.sub(off, along)))
    return (min(reach), max(reach)) if reach else (0.0, 0.0)


def _across(tx, face, seat: Cylinder) -> tuple[float, int] | None:
    """``(position on the axis, +1 or -1 it looks along it)`` of a plane across the axis."""
    kind, point, direction = select.face_data(tx, face)
    if kind != select.FACE_PLANE or not geom.parallel(direction, seat["axis"], ANGLE_TOL):
        return None
    at = geom.dot(geom.sub(point, seat["point"]), seat["axis"])
    return at, 1 if geom.dot(direction, seat["axis"]) > 0 else -1


def _found_shoulders(tx, seat: Cylinder) -> list[_Shoulder]:
    """The shoulders at the ends of the seat, on its own component."""
    lo, hi = span(tx, seat["face"], seat["point"], seat["axis"])
    out: dict[int, _Shoulder] = {}
    for body in kbodies.of(tx, seat["component"]):
        for face in body.GetFaces():
            got = _across(tx, face, seat)
            if got is None:
                continue
            at, looks = got
            gap = lo - at if looks > 0 else at - hi  # past the end it looks away from
            if not -TOUCH <= gap <= FILLET:
                continue
            inner, outer = _extent(tx, face, seat)
            own = 2 * seat["radius"]
            beyond = inner < own - TOUCH if seat["hole"] else outer > own + TOUCH
            near = outer >= own - TOUCH if seat["hole"] else inner <= own + 2 * FILLET
            if beyond and near and (looks not in out or gap < abs(out[looks].at - (
                    lo if looks > 0 else hi))):  # fmt: skip
                out[looks] = _Shoulder(seat["component"], face, at, looks, False, inner, outer)
    return list(out.values())


def _given_shoulder(tx, ref, seat: Cylinder, field: str) -> _Shoulder:
    face = select.resolve(tx, ref, "face", field=field)
    owner = next((c for c in structure.direct_children(tx.part) if not c.IsSuppressed
                  and any(int(f.Tag) == int(face.Tag)
                          for b in kbodies.of(tx, c) for f in b.GetFaces())), None)  # fmt: skip
    got = _across(tx, face, seat)
    if owner is None or got is None:
        fail("NX_WRONG_GEOMETRY", "The shoulder is a planar face of a component, square to the "
             "seat's axis", field=field)  # fmt: skip
    at, looks = got
    lo, hi = span(tx, seat["face"], seat["point"], seat["axis"])
    into = 1 if at < (lo + hi) / 2 else -1
    return _Shoulder(owner, face, at, into, looks != into, *_extent(tx, face, seat))


def _shoulder(tx, one: BearingAt, seat: Cylinder, field: str) -> _Shoulder:
    ref = one.get("shoulder")
    if ref is not None:
        return _given_shoulder(tx, ref, seat, field + "/shoulder")
    found = _found_shoulders(tx, seat)
    if len(found) != 1:
        what = "Both ends of the seat have" if found else "The seat has no"
        fail("NX_INVALID_ARGUMENT", f"{what} a shoulder: say which face the bearing sits against",
             field=field + "/shoulder",
             hint="A shoulder face, or the end face of the shaft with distance",
             details={"shoulders": [tx.ref(s.face, "face") for s in found]})  # fmt: skip
    return found[0]


# ---------------------------------------------------------------------------
# Choosing


def _housing(tx, one: BearingAt, seat: Cylinder, every, field: str) -> float | None:
    """The diameter of the housing bore given with a shaft seat."""
    ref = one.get("housing")
    if ref is None:
        return None
    bore = _seat(tx, ref, every, field + "/housing")
    if seat["hole"] or not bore["hole"]:
        fail("NX_INVALID_ARGUMENT", "housing is a bore given together with a shaft as face",
             field=field + "/housing")  # fmt: skip
    if not coaxial(seat, bore):
        fail("NX_WRONG_GEOMETRY", "The housing bore is not in line with the shaft",
             field=field + "/housing", hint="Place the housing on the shaft's axis first")  # fmt: skip
    return 2 * bore["radius"]


def _job(tx, one: BearingAt, every, field: str) -> _Job:
    seat = _seat(tx, one["face"], every, field + "/face")
    own = round(2 * seat["radius"], 4)
    bore = _housing(tx, one, seat, every, field)
    shoulder = _shoulder(tx, one, seat, field)
    distance = float(one.get("distance") or 0.0)
    lo, hi = span(tx, seat["face"], seat["point"], seat["axis"])
    room = (hi if shoulder.into > 0 else lo) - shoulder.at
    room = room * shoulder.into - distance
    where = {"bore": own} if seat["hole"] else {"shaft": own, "bore": bore}
    text = one.get("designation")
    try:
        if text is not None:
            row, seals = sizes.parse(text)
            others = sizes.choose(row.type, **where)
            if row not in others:
                raise sizes.Refused(
                    f"{row.code} is {row.bore:g} x {row.outer:g} x {row.width:g} mm and does not "
                    f"fit the {'bore' if seat['hole'] else 'shaft'} of {own:g} mm"
                    + (f" and the housing bore of {bore:g} mm" if bore else ""),
                    f"These fit: {', '.join(r.code for r in others[:MAX_ALTERNATIVES])}",
                )
        else:
            others = sizes.choose(one.get("type") or sizes.BALL, width=room, **where)
            row, seals = others[0], None
    except sizes.Refused as error:
        part = "/designation" if text is not None else "/housing" if bore else "/face"
        fail("NX_INVALID_ARGUMENT", str(error), field=field + part, hint=error.hint)
    if row.width > room + TOUCH:
        tx.warn("NX_NOTE", f"{row.code} is {row.width:g} mm wide, the seat has {max(room, 0):g} mm")  # fmt: skip
    job = _Job(seat, shoulder, distance, row, seals,
               [r.code for r in others if r is not row][:MAX_ALTERNATIVES])  # fmt: skip
    _expect_free(tx, job, every, field)
    _check_shoulder(tx, job)
    return job


def _expect_free(tx, job: _Job, every, field: str) -> None:
    """Refuse a seat another part already sits on."""
    seat, start = job.seat, job.shoulder.at + job.shoulder.into * job.distance
    end = start + job.shoulder.into * job.row.width
    for c in every:
        if (
            c["hole"] == seat["hole"]
            or int(c["component"].Tag) == int(seat["component"].Tag)
            or abs(c["radius"] - seat["radius"]) > 0.05
            or not coaxial(seat, c)
        ):
            continue
        lo, hi = span(tx, c["face"], seat["point"], seat["axis"])
        if min(hi, max(start, end)) - max(lo, min(start, end)) > TOUCH:
            fail("NX_ALREADY_EXISTS", f"{c['component'].Name} already sits on this seat",
                 field=field + "/face", details={"component": tx.ref(c["component"], "component")})  # fmt: skip


def _check_shoulder(tx, job: _Job) -> None:
    limits = sizes.shoulder(job.row)
    if not limits or job.shoulder.outward or job.distance:
        return
    middle = (job.row.bore + job.row.outer) / 2
    if job.seat["hole"]:
        actual, limit = job.shoulder.inner, limits["housing_shoulder_max"]
        low, high = actual > limit + TOUCH, 0 < actual < middle
        ring = "inner"
    else:
        actual, limit = job.shoulder.outer, limits["shaft_shoulder_min"]
        low, high = actual < limit - TOUCH, actual > middle
        ring = "outer"
    if low:
        tx.warn("NX_NOTE", f"The shoulder for {job.row.code} is {actual:g} mm in diameter; "
                f"{limit:g} mm is recommended for a firm seat")  # fmt: skip
    elif high:
        tx.warn("NX_NOTE", f"The shoulder for {job.row.code} is {actual:g} mm in diameter and "
                f"reaches the {ring} ring, which must turn freely")  # fmt: skip


def _row(tx, job: _Job, load: str, rotating: str) -> BearingRow:
    row = job.row
    limits: dict = sizes.shoulder(row)
    if limits and not job.shoulder.outward:
        limits["actual"] = round(job.shoulder.inner if job.seat["hole"] else job.shoulder.outer, 3)
    out: BearingRow = {
        "seat": tx.ref(job.seat["face"], "face"),
        "designation": sizes.title(row, job.seals),
        "size": [row.bore, row.outer, row.width],
        "fits": sizes.fits(row, load, rotating),  # type: ignore[typeddict-item]
        "alternatives": job.others,
    }
    if limits:
        out["shoulders"] = limits  # type: ignore[typeddict-item]
    return out


# ---------------------------------------------------------------------------
# The tool


def _mates(tx, job: _Job, component) -> list[Mate]:
    s = job.shoulder
    side = plane(tx, component, job.side, geom.scale(job.along, -1.0))
    kind = "distance" if job.distance else "align" if s.outward else "touch"
    return [
        Mate("align_lock", component, round_face(tx, component, job.seat),
             job.seat["component"], job.seat["face"]),
        Mate(kind, component, side, s.component, s.face, job.distance or None),
    ]  # fmt: skip


def _summary(a, say) -> str:
    rows = a.get("bearings") or []
    names = [r["designation"] for r in rows if r.get("designation")]
    what = ", ".join(dict.fromkeys(names)) if names else "matching"
    return f"Insert {len(rows)} bearing{'s' if len(rows) != 1 else ''} ({what})"


@tool(
    effect="model",
    label="Create bearings",
    summary=_summary,
    keywords=(
        "rolling bearing",
        "ball bearing on shaft",
        "needle bearing",
        "standard part",
        "bearing seat fit shoulder",
        "6204 NA49 HK",
        "Lager einfügen",
        "Kugellager Nadellager",
    ),
    requires=("work_part", "no_active_sketch", "assembly"),
    cost="heavy",
    invalidates="deleted",
    example={"bearings": [{"face": "fc:21", "designation": "6204-2RS"}]},
)
def nx_create_bearings(
    tx: Tx,
    *,
    bearings: Annotated[list[BearingAt], Items(1, MAX_BEARINGS), Doc("One entry per seat")],
    load: Annotated[Literal["light", "normal"], Doc("For the fits")] = "normal",
    rotating: Annotated[Literal["shaft", "housing"], Doc("What turns, for the fits")] = "shaft",
    insert: Annotated[bool, Doc("false: return the choice only, change nothing")] = True,
) -> BearingData:
    """Put rolling bearings on shafts or in bores: choose, model, place and constrain. The seat
    diameter picks the size (a housing bore narrows it), the shoulder the position. Returns fits,
    shoulder limits and alternatives. Parts have standard outside dimensions and a simplified
    inside, lie beside the assembly file, are reused and named in the bill of materials."""
    with tx.checks():
        if tx.units.get("length") not in (None, "mm"):
            fail("NX_UNSUPPORTED_OPTION", "Bearings need an assembly in mm")
        file = parts.in_workspace(tx, tx.part, field=None)
        every = cylinders(tx)
        jobs = [_job(tx, one, every, f"/bearings/{i}") for i, one in enumerate(bearings)]
        _expect_apart(jobs)
        stock = Stock(tx, Path(file).parent)
        items = [bearing_parts.item(job.row, job.seals) for job in jobs]
        for item in items:
            stock.check(item)
    rows = [_row(tx, job, load, rotating) for job in jobs]
    if not insert:
        return {"bearings": rows}
    before = constraints.poses(tx.part)
    placed = []
    for i, (job, item) in enumerate(zip(jobs, items, strict=True)):
        tx.checkpoint(done=i, total=len(jobs))
        component = stock.add(item, pose_at(job.side, job.along))
        placed.append((component, structure.pose(component)))
        rows[i]["component"] = tx.ref(component, "component")
    model.update(tx)  # the occurrences show the parts as modelled
    mates = [m for job, (component, _pose) in zip(jobs, placed, strict=True)
             for m in _mates(tx, job, component)]  # fmt: skip
    constrain(tx, mates)
    for component, pose in placed:
        expect_seated(structure.pose(component), pose, component.Name)
    for component, pose in before.values():
        readback.expect(kpose.close(structure.pose(component), pose, 1e-6), "moved",
                        f"The solver moved {component.Name}")  # fmt: skip
    if any(row["created"] for row in stock.rows.values()):
        tx.warn("NX_NOTE", "The new bearings are not on disk yet: save each with "
                "nx_save_part(part=<parts[].part>), or all with nx_save_all")  # fmt: skip
    return {"bearings": rows, "parts": stock.data(), "constraints": len(mates)}


def _expect_apart(jobs: list[_Job]) -> None:
    """Refuse two bearings of one call in the same place."""
    for i, a in enumerate(jobs):
        for k, b in enumerate(jobs[:i]):
            if not coaxial(a.seat, b.seat):
                continue
            ends = []
            for job in (a, b):
                start = geom.dot(geom.sub(job.side, a.seat["point"]), a.seat["axis"])
                way = geom.dot(job.along, a.seat["axis"]) * job.row.width
                ends.append((min(start, start + way), max(start, start + way)))
            overlap = min(ends[0][1], ends[1][1]) - max(ends[0][0], ends[1][0])
            if overlap > TOUCH:
                fail("NX_INVALID_ARGUMENT", f"Bearings {k} and {i} would sit in the same place",
                     field=f"/bearings/{i}")  # fmt: skip
