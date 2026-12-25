"""``nx_create_grooves``: keyways, circlip, O-ring and plain turned grooves in one call.

Each groove names the cylindrical face it goes into (a shaft or a bore); its size comes from
the standard for that diameter (``kit.groove_sizes``: DIN 6885-1, DIN 471, DIN 472; an
O-ring groove from the ring's section) unless the call gives one. It makes ordinary, editable features:

- turned grooves (``retaining_ring``, ``o_ring``, ``groove``) on one axis of one body share
  one half profile sketch and one subtracting revolve; an O-ring groove's floor corners are
  then blended;
- a keyway is a sketch in the plane through the axis, extruded from its floor out past the
  shaft (or from the axis out to its floor in a hub);
- every size is a named expression (``RING1_d2``, ``KEYWAY1_b``), so changing one moves the
  groove; the sketches are fully constrained.

An axis off the principal directions, or a keyway turned about its axis, gets a datum plane
for its sketch. A keyway in a hub without ``length`` runs through the bore and everything
open beyond it (chamfers, counterbores), as a broach cuts it, but stops at solid material.

Keyways, circlip and plain grooves ran on live NX 2512 (2026-12-24); O-ring grooves have not.
Undercuts (``undercuts.py``) use the same cylinder, sketch placement and expressions.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Annotated, Any, Literal, NoReturn, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, FaceRef, Items, Length, Text, Vec3, forbid_extra
from nx_mcp.domains.modeling import common, groove_plan
from nx_mcp.kit import expr, facts, geom, groove_sizes, measure, result, select, units

MAX_GROOVES = 20
UNIT_AXES = ([1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0])
# principal sketch planes by their normal's axis (nx_create_sketch: xz has normal -Y)
PLANES = {0: ("yz", 1.0), 1: ("xz", -1.0), 2: ("xy", 1.0)}
STRAIGHT = 1e-9
STEMS = {"keyway": "KEYWAY", "retaining_ring": "RING", "o_ring": "ORING", "undercut": "UNDERCUT"}
END_ROOM_MM = 2.0  # a keyway of default length stays this far from the ends of its face


class _Groove(TypedDict):
    kind: Annotated[
        Literal["keyway", "retaining_ring", "o_ring", "groove"],
        Doc("retaining_ring: circlip; groove: own width, depth"),
    ]
    face: Annotated[FaceRef, Doc("Cylinder: shaft or bore")]


class Groove(_Groove, total=False):
    distance: Annotated[Length, Doc("From end to nearest side; keyway default: centred")]
    from_end: Annotated[Literal["start", "end"], Doc("Of face; start (default): lower x/y/z")]
    from_face: Annotated[FaceRef, Doc("Or this planar face")]
    width: Annotated[Length, Doc("Sizes default to the standard")]
    depth: Annotated[Length, Doc("Radial")]
    length: Annotated[Length, Doc("Keyway overall; bore: through")]
    cord: Annotated[Length, Doc("O-ring section")]
    dynamic: Annotated[bool, Doc("O-ring slides")]
    ends: Annotated[Literal["round", "square"], Doc("Shaft keyway; default round")]
    direction: Annotated[Vec3, Doc("Keyway side; default z, else y")]
    name: Annotated[str, Text(15, r"^[A-Za-z][A-Za-z0-9_]{0,14}$"), Doc("Expression prefix")]


forbid_extra(Groove)


class GrooveRow(TypedDict, total=False):
    name: str
    kind: str
    side: Literal["shaft", "bore"]
    standard: Annotated[str, Doc("Ring or key the size is for")]
    diameter: Annotated[float, Doc("Of the face")]
    width: float
    depth: float
    groove_diameter: float
    length: float
    distance: float
    corner_radius: float
    fit: Annotated[str, Doc("Usual tolerance of the width or groove diameter")]
    sketch: result.Row
    feature: result.Row


class GroovesData(TypedDict):
    grooves: list[GrooveRow]
    bodies: list[result.Row]
    volume_removed: float


class Cut:
    """One resolved groove: the cylinder it goes into and its place along the axis."""

    def __init__(self, tx, item: dict, field: str, kind: str):
        self.item, self.field, self.kind = item, field, kind
        self.mm = units.factor("mm", units.part_units(tx))  # part units per mm
        face = select.one(tx, item["face"], "face", field=self.field + "/face")
        select.owned(tx, face, self.field + "/face", "face")
        data = tx.uf.Modeling.AskFaceData(face.Tag)
        if int(data[0]) != select.FACE_CYLINDER:
            fail("NX_WRONG_GEOMETRY", "Select a cylindrical face (a shaft or a bore)",
                 field=self.field + "/face")  # fmt: skip
        self.body = common.body_of(face)
        self.radius = float(data[4])
        d = geom.unit([float(v) for v in data[2]])
        main = max(range(3), key=lambda k: (round(abs(d[k]), 6), k))
        self.d = d if d[main] > 0 else geom.scale(d, -1.0)
        p = [float(v) for v in data[1]]
        self.axis = geom.sub(p, geom.scale(self.d, geom.dot(p, self.d)))  # its foot: h = 0
        point, normal = facts.interior_samples(tx, face, 3)[0]
        off = geom.sub(point, self.axis)
        radial = geom.sub(off, geom.scale(self.d, geom.dot(off, self.d)))
        self.side: Any = "shaft" if geom.dot(normal, radial) > 0 else "bore"
        self.low, self.high = self._extent(tx, face)
        self.tol = units.part_tolerance(tx) * 10
        self.rows: dict = {"kind": self.kind, "side": self.side}
        self.name = item.get("name")
        self.corner: float | None = None  # radius of the groove's floor corners

    def _extent(self, tx, face) -> tuple[float, float]:
        at = []
        for e in face.GetEdges():
            row = facts.edge(tx, e)
            at += [geom.dot(p, self.d) for p in (row["start"], row["end"], *row.get("samples", ()))]
        if not at:
            fail("NX_WRONG_GEOMETRY", "The cylindrical face has no edges to measure from",
                 field=self.field + "/face")  # fmt: skip
        return min(at), max(at)

    def place(self, tx, size: float, distance: float) -> None:
        """``ref``, ``a`` and ``b`` (the groove along the axis) of a groove ``size`` long."""
        ref, forward = self.reference(tx)
        self.ref = ref
        near = ref + distance if forward else ref - distance
        far = near + size if forward else near - size
        self.a, self.b = min(near, far), max(near, far)

    def reference(self, tx) -> tuple[float, bool]:
        """``(h, forward)``: where ``distance`` starts and whether it runs to higher h."""
        ref = self.item.get("from_face")
        if ref is None:
            start = self.item.get("from_end", "start") == "start"
            return (self.low, True) if start else (self.high, False)
        field = self.field + "/from_face"
        if self.item.get("from_end") is not None:
            fail("NX_INVALID_ARGUMENT", "Give from_end or from_face, not both", field=field)
        _obj, origin, normal = select.planar(tx, ref, field)
        if not geom.parallel(normal, self.d, 1e-6):
            fail("NX_WRONG_GEOMETRY", "from_face must be square to the axis", field=field)
        h = geom.dot(origin, self.d)
        return h, h <= (self.low + self.high) / 2

    def inside(self) -> None:
        """Refuse a groove that leaves its face."""
        if self.a <= self.low + self.tol or self.b >= self.high - self.tol:
            say = [round(v / self.mm, 4) for v in (self.a - self.low, self.b - self.low)]
            fail(
                "NX_WRONG_GEOMETRY",
                f"The {self.kind} would run from {say[0]:g} to {say[1]:g} mm on a face "
                f"{(self.high - self.low) / self.mm:.6g} mm long: it must end inside the face",
                field=self.field + "/distance",
                hint="distance runs from the chosen end of the face (from_end) to the nearest "
                "side of the groove",
            )

    # -- turned grooves ----------------------------------------------------------------

    def turned(self, tx) -> None:
        item, sizes = self.item, None
        for key in ("length", "ends", "direction"):
            if key in item:
                fail("NX_INVALID_ARGUMENT", f"{key} is for keyways", field=f"{self.field}/{key}")
        width, depth = item.get("width"), item.get("depth")
        if self.kind == "o_ring":
            width, depth = self._o_ring(tx, width, depth)
        elif "cord" in item or "dynamic" in item:
            fail("NX_INVALID_ARGUMENT", "cord and dynamic are for o_ring", field=self.field)
        if self.kind == "retaining_ring" and (width is None or depth is None):
            sizes = groove_sizes.ring_groove(self.side, 2 * self.radius / self.mm)
            if sizes is None:
                self._no_ring()
            width = sizes["m"] * self.mm if width is None else width
            depth = abs(sizes["d2"] * self.mm / 2 - self.radius) if depth is None else depth
        if item.get("distance") is None:
            fail("NX_INVALID_ARGUMENT", "Give distance: from the end of the face to the groove",
                 field=self.field + "/distance")  # fmt: skip
        distance = self.size("distance", item["distance"])
        self.width, self.depth = self.size("width", width), self.size("depth", depth)
        if self.side == "shaft" and self.depth >= self.radius - self.tol:
            fail("NX_WRONG_GEOMETRY", "The groove would cut through the shaft",
                 field=self.field + "/depth")  # fmt: skip
        self.place(tx, self.width, distance)
        self.inside()
        out = 1.0 if self.side == "shaft" else -1.0
        self.floor = self.radius - out * self.depth
        self.air = self.radius + out * min(self.depth, self.radius / 2)
        self.sizes = {"a": distance, "m": self.width, "d2": 2 * self.floor}
        if self.corner is not None:
            self.corner = min(self.corner, 0.45 * float(self.width), 0.9 * float(self.depth))
            self.sizes["r"] = self.corner
            self.rows["corner_radius"] = self.corner
        self.rows.update(width=self.width, depth=self.depth, groove_diameter=2 * self.floor,
                         distance=distance)  # fmt: skip
        if sizes is not None:
            self.rows["standard"] = sizes["designation"]
            if sizes["d2_tolerance"]:
                self.rows["fit"] = f"width H13, groove diameter {sizes['d2_tolerance']}"
            self._ring_notes(tx, sizes)

    def _o_ring(self, tx, width, depth) -> tuple:
        """Width and depth of the O-ring groove for ``cord``; sets the corner radius."""
        cord = self.size("cord", self.item.get("cord"))
        dynamic = bool(self.item.get("dynamic"))
        sizes = groove_sizes.o_ring_groove(cord / self.mm, dynamic)
        if sizes is None:
            if width is None or depth is None:
                listed = ", ".join(f"{v:g}" for v in groove_sizes.O_RINGS)
                fail("NX_INVALID_ARGUMENT",
                     f"No groove is listed for an O-ring section of {cord / self.mm:.6g} mm",
                     field=self.field + "/cord",
                     hint=f"Listed: {listed} mm. Or give width and depth")  # fmt: skip
            return width, depth
        self.corner = sizes["r"] * self.mm
        self.rows["standard"] = sizes["designation"]
        if depth is None:
            tx.warn("NX_NOTE", f"{sizes['designation']}: the depth {sizes['t']:g} mm counts from "
                    "the sealing surface opposite; take off half the diametral clearance if it "
                    "matters")  # fmt: skip
        if not sizes["checked"]:
            tx.warn("NX_NOTE", f"{sizes['designation']}: published tables differ slightly for this "
                    "section; check it against the ring's data sheet")  # fmt: skip
        return (sizes["b"] * self.mm if width is None else width,
                sizes["t"] * self.mm if depth is None else depth)  # fmt: skip

    def _ring_notes(self, tx, sizes) -> None:
        room = min(self.a - self.low, self.high - self.b) / self.mm
        if room < sizes["n"] - 1e-6:
            tx.warn("NX_NOTE", f"{sizes['designation']}: only {room:.3g} mm from the groove to the "
                    f"end of the face; the standard asks for {sizes['n']:g} mm towards a free "
                    "shaft or bore end")  # fmt: skip
        if not sizes["checked"]:
            tx.warn("NX_NOTE", f"{sizes['designation']}: groove diameter {sizes['d2']:g} comes "
                    "from one source only; check it against the ring's data sheet")  # fmt: skip

    def _no_ring(self) -> NoReturn:
        d = 2 * self.radius / self.mm
        near = groove_sizes.nearest_rings(self.side, d)
        fail(
            "NX_INVALID_ARGUMENT",
            f"No {groove_sizes.STANDARD[self.side]} ring is listed for diameter {d:.6g} mm",
            field=self.field + "/face",
            hint=f"Next sizes: {', '.join(f'{v:g}' for v in near)} mm. Or give width and depth",
            details={"nearest": near},
        )

    def size(self, key: str, value) -> float:
        """``value`` as a positive length; missing or not positive is refused."""
        if value is None:
            fail("NX_INVALID_ARGUMENT", f"A {self.kind} here needs {key}",
                 field=f"{self.field}/{key}")  # fmt: skip
        if float(value) <= self.tol:
            fail("NX_INVALID_ARGUMENT", f"{key} must be greater than 0",
                 field=f"{self.field}/{key}")  # fmt: skip
        return expr.number(value)  # a formula stays one

    # -- keyways -----------------------------------------------------------------------

    def keyway(self, tx) -> None:
        item = self.item
        if "cord" in item or "dynamic" in item:
            fail("NX_INVALID_ARGUMENT", "cord and dynamic are for o_ring", field=self.field)
        width, depth = item.get("width"), item.get("depth")
        if width is None or depth is None:
            key = groove_sizes.key_size(2 * self.radius / self.mm)
            if key is None:
                fail("NX_INVALID_ARGUMENT",
                     f"DIN 6885-1 has no key for diameter {2 * self.radius / self.mm:.6g} mm "
                     "(over 6 to 150)", field=self.field + "/face",
                     hint="Give width and depth")  # fmt: skip
            self.rows["standard"] = key["designation"]
            t = key["t1"] if self.side == "shaft" else key["t2"]
            width = key["b"] * self.mm if width is None else width
            depth = t * self.mm if depth is None else depth
        self.width, self.depth = self.size("width", width), self.size("depth", depth)
        if self.width >= 2 * self.radius - self.tol:
            fail("NX_WRONG_GEOMETRY", "The keyway is wider than the shaft or bore",
                 field=self.field + "/width")  # fmt: skip
        if self.side == "shaft" and self.depth >= self.radius:
            fail("NX_WRONG_GEOMETRY", "The keyway floor would lie beyond the shaft's axis",
                 field=self.field + "/depth")  # fmt: skip
        self.normal = self._normal()
        if self.side == "shaft":
            self._shaft_keyway(tx)
        else:
            self._hub_keyway(tx)
        self.sizes = {"b": self.width, "t": self.depth, "d": 2 * self.radius,
                      "l": self.b - self.a}  # fmt: skip
        if self.dimensioned:
            self.sizes["a"] = self.distance
        self.rows.update(
            width=self.width, depth=self.depth, length=self.shown, distance=self.distance,
            fit="width N9 (P9 for alternating torque)" if self.side == "shaft"
            else "width JS9 (P9 for alternating torque)",
        )  # fmt: skip

    def _shaft_keyway(self, tx) -> None:
        room = self.high - self.low
        length = self.item.get("length")
        if length is None:
            longest = min(3 * self.radius, room - 2 * END_ROOM_MM * self.mm) / self.mm
            found = groove_sizes.key_length(longest)
            if found is None or found * self.mm <= self.width:
                fail("NX_INVALID_ARGUMENT", "No standard key length fits this face",
                     field=self.field + "/length", hint="Give length")  # fmt: skip
            length = found * self.mm
        length = self.size("length", length)
        self.round = self.item.get("ends", "round") == "round"
        if self.round and length <= self.width + self.tol:
            fail("NX_INVALID_ARGUMENT", "length must be greater than the width (round ends)",
                 field=self.field + "/length")  # fmt: skip
        given = self.item.get("distance")
        if given is None:  # centred on the face
            ref, forward = self.reference(tx)
            middle = (self.low + self.high) / 2
            given = (middle - ref if forward else ref - middle) - length / 2
        self.distance, self.dimensioned = expr.number(given), True
        self.place(tx, length, self.distance)
        self.inside()
        self.shown = length
        if self.distance <= self.tol:  # measured from a face beyond the near end
            fail("NX_INVALID_ARGUMENT", "distance must be greater than 0",
                 field=self.field + "/distance")  # fmt: skip

    def _hub_keyway(self, tx) -> None:
        """Square-ended cut; an end that reaches the bore's end runs on through open space."""
        if self.item.get("ends") == "round":
            fail("NX_INVALID_ARGUMENT", "A keyway in a bore has square ends",
                 field=self.field + "/ends")  # fmt: skip
        self.round = False
        length = self.item.get("length")
        self.distance = float(self.item.get("distance") or 0.0)
        if self.distance < 0:
            fail("NX_INVALID_ARGUMENT", "distance must not be negative",
                 field=self.field + "/distance")  # fmt: skip
        if length is None:
            ref, forward = self.reference(tx)
            length = (self.high - ref if forward else ref - self.low) - self.distance
        self.place(tx, self.size("length", length), self.distance)
        if self.a < self.low - self.tol or self.b > self.high + self.tol:
            fail("NX_WRONG_GEOMETRY", "The keyway is longer than the bore's face",
                 field=self.field + "/length")  # fmt: skip
        self.shown = self.b - self.a
        self.dimensioned = self.a > self.low + self.tol and self.b < self.high - self.tol
        bottom, top = self._reach(tx)
        if self.a <= self.low + self.tol:
            self.a = bottom
        if self.b >= self.high - self.tol:
            self.b = top
        if not self.dimensioned:  # dimension from beyond the cut: never a zero dimension
            self.ref = self.a - self.width

    def _reach(self, tx) -> tuple[float, float]:
        """How far the keyway may run past each end of the bore's face: past the body where
        the bore stays open (samples just inside its radius), else the face's own end."""
        low, high = measure.bounds(tx, [self.body])
        corners = [[(low, high)[i][0], (low, high)[j][1], (low, high)[k][2]]
                   for i in (0, 1) for j in (0, 1) for k in (0, 1)]  # fmt: skip
        along = [geom.dot(c, self.d) for c in corners]
        side = geom.cross(self.d, self.normal)
        out = []
        for end, limit, sign in ((self.low, min(along), -1.0), (self.high, max(along), 1.0)):
            gap = sign * (limit - end)
            open_ = True
            steps = 12
            for i in range(steps):
                h = end + sign * (self.tol + gap * i / steps)
                for u in (self.normal, side, geom.scale(self.normal, -1.0), geom.scale(side, -1.0)):
                    p = geom.add(self.axis, geom.scale(self.d, h))
                    p = geom.add(p, geom.scale(u, 0.9 * self.radius))
                    if gap > self.tol and sign * (limit - h) > 0:
                        state = int(tx.uf.Modeling.AskPointContainment(p, self.body.Tag))
                        open_ = open_ and state == common.OUTSIDE
            out.append(limit + sign * self.width if open_ else end)
        return out[0], out[1]

    def _normal(self) -> list[float]:
        """The side the keyway faces: square to the axis."""
        given = self.item.get("direction")
        candidates = [given] if given is not None else [UNIT_AXES[2], UNIT_AXES[1]]
        for v in candidates:
            v = geom.unit(v, self.field + "/direction")
            flat = geom.sub(v, geom.scale(self.d, geom.dot(v, self.d)))
            if geom.norm(flat) > (0.05 if given is not None else 0.5):
                return geom.unit(flat)
        fail("NX_INVALID_ARGUMENT", "direction runs along the axis: give one across it",
             field=self.field + "/direction")  # fmt: skip


def name_cuts(tx, cuts: Sequence[Cut]) -> None:
    """A free name per groove: the given one, or RING1, GROOVE1, KEYWAY1 and up."""
    taken = {str(e.Name).upper() for e in tx.part.Expressions}
    sketches = {str(getattr(s, "Name", "")).upper() for s in tx.part.Sketches}

    def free(name: str) -> bool:
        start = name.upper() + "_"
        return name.upper() not in sketches and not any(t.startswith(start) for t in taken)

    used: set[str] = set()
    for cut in cuts:
        if cut.name is None:
            stem = STEMS.get(cut.kind, "GROOVE")
            n = 1
            while not free(f"{stem}{n}") or f"{stem}{n}" in used:
                n += 1
            cut.name = f"{stem}{n}"
        elif not free(cut.name) or cut.name.upper() in used:
            fail("NX_NAME_CONFLICT", f"The part already uses the name {cut.name}",
                 field=cut.field + "/name", hint="Choose another, or omit name")  # fmt: skip
        used.add(cut.name.upper())
        cut.rows["name"] = cut.name


def refuse_overlaps(cuts: list[Cut]) -> None:
    for i, one in enumerate(cuts):
        for other in cuts[:i]:
            if one.a < other.b + one.tol and other.a < one.b + one.tol:
                fail("NX_WRONG_GEOMETRY", f"{one.name} and {other.name} overlap",
                     field=one.field + "/distance")  # fmt: skip


def _groups(cuts: list[Cut]) -> list[list[Cut]]:
    """Turned grooves that share a sketch: the same body, axis and side."""
    out: list[list[Cut]] = []
    for cut in cuts:
        for group in out:
            first = group[0]
            if (int(first.body.Tag) == int(cut.body.Tag) and first.side == cut.side
                    and geom.parallel(first.d, cut.d, 1e-6)
                    and geom.dist(first.axis, cut.axis) <= cut.tol):  # fmt: skip
                group.append(cut)
                break
        else:
            out.append([cut])
    for group in out:
        refuse_overlaps(group)
    return out


def write_expressions(tx, cut: Cut) -> None:
    unit = units.part_units(tx)
    for key, value in cut.sizes.items():  # a width given as a formula ("wall/2") stays one
        expr.create(tx, f"{cut.name}_{key}", expr.rhs(value), unit)


def _principal(v) -> int | None:
    return next((k for k in range(3) if abs(abs(v[k]) - 1.0) <= STRAIGHT), None)


def place_sketch(tx, cut: Cut, normal, plan: dict) -> dict:
    """The finished sketch of ``plan`` in the plane through the axis with ``normal``, x along
    the axis from its foot."""
    return sketch_on(tx, str(cut.name), cut.axis, normal, cut.d, plan)


def plane_normal(normal) -> list[float]:
    """The normal a sketch square to ``normal`` gets: a principal plane has its own sign."""
    k = _principal(normal)
    return list(normal) if k is None else geom.scale(UNIT_AXES[k], PLANES[k][1])


def sketch_on(tx, name: str, origin, normal, x, plan: dict) -> dict:
    """The finished sketch of ``plan``, its zero at ``origin`` and its x along ``x``: on a
    principal plane, or on a datum plane for any other ``normal``."""
    k = _principal(normal)
    got = plane_normal(normal)
    if k is not None:
        placement: dict = {"principal": PLANES[k][0], "origin": origin, "x_axis": x}
        zero = origin
    else:
        made = tx.run("nx_create_datum_plane",
                      {"method": "point_normal", "origin": origin, "normal": normal},
                      mode="recipe")["data"]  # fmt: skip
        placement = {"on": made["datum_plane"]["id"], "x_direction": x}
        zero = geom.scale(normal, geom.dot(origin, normal))  # the part origin dropped on it
    y = geom.cross(got, x)
    shift = geom.sub(origin, zero)
    args = {"placement": placement, "name": name, "finish": True,
            **_moved(plan, geom.dot(shift, x), geom.dot(shift, y))}  # fmt: skip
    return tx.run("nx_create_sketch", args, mode="recipe")["data"]


def _moved(plan: dict, dx: float, dy: float) -> dict:
    """``plan`` with its curves shifted by ``(dx, dy)`` in the sketch."""

    def at(p):
        return [round(p[0] + dx, 6) + 0.0, round(p[1] + dy, 6) + 0.0]

    curves = []
    for c in plan["curves"]:
        c = dict(c)
        for key in ("start", "end", "center"):
            if key in c:
                c[key] = at(c[key])
        if "points" in c:
            c["points"] = [at(p) for p in c["points"]]
        curves.append(c)
    return {**plan, "curves": curves}


def across(d) -> list[float]:
    """A direction square to ``d``, principal when one is."""
    for v in (UNIT_AXES[2], UNIT_AXES[1], UNIT_AXES[0]):
        if abs(geom.dot(v, d)) <= STRAIGHT:
            return v
    return geom.unit(geom.cross(d, UNIT_AXES[2]))


def subtract(tx, cut: Cut) -> dict:
    return {"operation": "subtract", "targets": [tx.ref(cut.body, kind="body")["id"]]}


def _turn(tx, group: list[Cut]) -> dict:
    """One sketch and one revolve for the turned grooves of an axis; the feature's data."""
    first = group[0]
    for cut in group:
        write_expressions(tx, cut)
    plan = groove_plan.turned_sketch([
        {"name": str(c.name), "ref": c.ref, "low": c.a, "high": c.b, "floor": c.floor,
         "air": c.air} for c in group
    ])  # fmt: skip
    sketch = place_sketch(tx, first, across(first.d), plan)
    made = tx.run("nx_create_revolve", {
        "sketch": sketch["sketch"]["id"], "axis": {"origin": first.axis, "direction": first.d},
        "combine": subtract(tx, first)}, mode="recipe")["data"]  # fmt: skip
    for cut in group:
        cut.rows.update(sketch=sketch["sketch"], feature=made["feature"])
    for cut in group:
        if cut.corner is not None:
            blend_corners(tx, cut, [(cut.a, cut.floor), (cut.b, cut.floor)])
    return made


def blend_corners(tx, cut: Cut, corners: list[tuple[float, float]]) -> dict:
    """Blend the turned edges at ``corners`` (place along the axis, radius) with the
    expression ``<name>_r``."""
    tol, refs = cut.tol, []
    for e in cut.body.GetEdges():
        row = facts.edge(tx, e)
        if row["kind"] != "arc":
            continue
        h = geom.dot(row["start"], cut.d)
        off = geom.sub(geom.sub(row["start"], cut.axis), geom.scale(cut.d, h))
        if any(abs(h - at) <= tol and abs(geom.norm(off) - r) <= tol for at, r in corners) and (
            geom.dist(geom.sub(row["center"], geom.scale(cut.d, h)), cut.axis) <= tol
        ):
            refs.append(tx.ref(e, kind="edge")["id"])
    if len(refs) < len(corners):
        fail("NX_VERIFICATION_FAILED", f"{cut.name}: the edges of the groove floor were not found",
             field=cut.field, details={"found": len(refs), "expected": len(corners)})  # fmt: skip
    return tx.run("nx_create_blend", {"edges": refs, "radius": f"{cut.name}_r"},
                  mode="recipe")["data"]  # fmt: skip


def _cut_keyway(tx, cut: Cut) -> dict:
    write_expressions(tx, cut)
    plan = groove_plan.keyway_sketch(
        {"name": str(cut.name), "ref": cut.ref, "low": cut.a, "high": cut.b,
         "width": cut.width, "round": cut.round, "distance": cut.dimensioned}
    )  # fmt: skip
    sketch = place_sketch(tx, cut, cut.normal, plan)
    n = cut.name
    if cut.side == "shaft":
        limits = {"start": f"{n}_d/2-{n}_t", "end": f"{n}_d/2+{n}_t"}
    else:
        limits = {"end": f"{n}_d/2+{n}_t"}
    made = tx.run("nx_create_extrude", {
        "sketch": sketch["sketch"]["id"], "direction": cut.normal, **limits,
        "combine": subtract(tx, cut)}, mode="recipe")["data"]  # fmt: skip
    cut.rows.update(sketch=sketch["sketch"], feature=made["feature"])
    return made


def _summary(a, say) -> str:
    kinds = [g.get("kind") for g in a.get("grooves") or [] if isinstance(g, dict)]
    words = {"keyway": "keyway", "retaining_ring": "circlip groove", "o_ring": "O-ring groove",
             "groove": "groove"}  # fmt: skip
    parts = [f"{kinds.count(k)} {w}{'s' if kinds.count(k) > 1 else ''}"
             for k, w in words.items() if k in kinds]  # fmt: skip
    return "Cut " + (", ".join(parts) or "grooves")


@tool(
    effect="model",
    label="Cut grooves and keyways",
    summary=_summary,
    keywords=(
        "groove",
        "keyway",
        "keyseat",
        "circlip groove",
        "O-ring groove",
        "Passfedernut",
        "DIN 6885",
        "DIN 471",
    ),
    requires=("work_part", "no_active_sketch"),
    cost="heavy",
    batchable=True,
    previewable=True,
    example={"grooves": [{"kind": "retaining_ring", "face": "fc:7", "distance": 3}]},
)
def nx_create_grooves(
    tx: Tx,
    *,
    grooves: Annotated[list[Groove], Items(1, MAX_GROOVES)],
) -> GroovesData:
    """Cut keyways, circlip, O-ring and turned grooves into shafts and bores.
    Sizes come from the face's diameter (DIN 6885-1, 471, 472) or cord. Turned grooves on one
    axis share a sketch. Every size is a named expression."""
    with tx.checks():
        cuts = [
            Cut(tx, dict(item), f"/grooves/{i}", item["kind"]) for i, item in enumerate(grooves)
        ]
        for cut in cuts:
            if cut.kind == "keyway":
                cut.keyway(tx)
            else:
                cut.turned(tx)
        name_cuts(tx, cuts)
        groups = _groups([c for c in cuts if c.kind != "keyway"])
    bodies = list({int(c.body.Tag): c.body for c in cuts}.values())
    before = measure.volume(tx, bodies)
    jobs = len(groups) + sum(c.kind == "keyway" for c in cuts)
    done = 0
    for group in groups:
        _turn(tx, group)
        done += 1
        tx.checkpoint(done=done, total=jobs)
    for cut in cuts:
        if cut.kind == "keyway":
            _cut_keyway(tx, cut)
            done += 1
            tx.checkpoint(done=done, total=jobs)
    return {
        "grooves": [result_row(c) for c in cuts],
        "bodies": common.body_rows(tx, bodies),
        "volume_removed": result.denoise(before - measure.volume(tx, bodies)),
    }


def result_row(cut: Cut) -> GrooveRow:
    row = {k: result.denoise(v) if isinstance(v, float) else v for k, v in cut.rows.items()}
    return {"diameter": result.denoise(2 * cut.radius), **row}
