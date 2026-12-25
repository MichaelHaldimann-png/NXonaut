"""Plans of the basic parametric parts (``nx_create_basic_part``), no NX.

A plan is a list of named expressions and the tool calls that build one part from them:

- every size is an expression ``<prefix><name>``: the driving ones first, then the ones
  derived from them, so an edited size moves everything that depends on it;
- each formula is written once: NX gets it as text and :func:`_value` works it out here, for
  the coordinates the sketch is drawn at and for the expected volume;
- each sketch is one call, fully constrained, with exactly as many constraints and
  dimensions as it has degrees of freedom (``tests/unit/modeling/test_basic_parts.py`` solves
  them): one more would over-constrain it in NX;
- chamfers of turned faces are drawn in the profile, not picked as edges afterwards.

Formulas use lengths in mm, plain numbers and ``sin``/``cos``/``tan`` of plain degrees, which
NX reads without unit conversions.

**Spur gear.** The flank between the root and the tip is two arcs through three points of the
true involute (at roll angles t0, t1, t2), each with the involute's own radius of curvature at
its middle: within 6 um per mm of module. The bottom of the tooth space is one arc through
both flank starts that touches the root circle. Pairs down to 12 teeth turn without touching.

**Sprocket.** ISO 606 minimum tooth gap: seating arc and tangent flank arcs.
**Pulley.** ISO 4183 / DIN 2211 narrow V-belt grooves, sizes by datum width and diameter.
**Other gears** (helical, internal, bevel, rack): ``native_gear_plans``.
**Bearing block.** One-piece block for a rolling bearing with a shoulder behind its seat.
"""

from __future__ import annotations

import math
import re

DEG = 57.29577951308232
SLICES = 60
NATIVE = "native_gear"  # a step NX's own gear features make (native_gears.py), no tool


class Refused(Exception):
    """The sizes make no sound part: ``field`` is the parameter to change."""

    def __init__(self, field: str, message: str, hint: str | None = None):
        super().__init__(message)
        self.field, self.hint = field, hint


_FUNCTIONS = {
    "sqrt": math.sqrt,
    "max": max,
    "sin": lambda x: math.sin(math.radians(x)),
    "cos": lambda x: math.cos(math.radians(x)),
    "tan": lambda x: math.tan(math.radians(x)),
}
_NAME = re.compile(r"\{(\w+)\}")


def _value(formula: str, known: dict[str, float]) -> float:
    """The value of one of this module's own formulas (never text from outside)."""
    text = _NAME.sub(r"\1", formula).replace("^", "**")
    return float(eval(text, {"__builtins__": {}, **_FUNCTIONS}, known))


class Plan:
    """The expressions and steps of one part."""

    def __init__(self, prefix: str):
        self.prefix = prefix
        self.expressions: list[tuple[str, str, str]] = []  # name, formula, units
        self.driving: list[str] = []
        self.number: dict[str, float] = {}
        self.steps: list[dict] = []
        self.volume = 0.0
        self.volume_rel = 1e-3  # tooth spaces and chamfer corners are taken in small steps
        self.facts: dict[str, float | str] = {}
        self.fits: list[dict] = []
        self.notes: list[str] = []
        self.body = ""

    # -- expressions -----------------------------------------------------------------
    def give(self, units: str = "mm", **values: float) -> None:
        """Driving sizes: the ones the engineer changes."""
        for name, value in values.items():
            self.put(name, f"{float(value):.12g}", units)
            self.driving.append(self.prefix + name)

    def put(self, name: str, formula: str, units: str = "mm") -> float:
        """An expression from a formula whose names are written ``{name}``."""
        self.number[name] = _value(formula, self.number)
        self.expressions.append((self.prefix + name, self.named(formula), units))
        return self.number[name]

    def named(self, text: str) -> str:
        return _NAME.sub(lambda m: self.prefix + m.group(1), text)

    def __getitem__(self, name: str) -> float:
        return self.number[name]

    # -- steps -----------------------------------------------------------------------
    def add(self, tool: str, **arguments) -> str:
        """Append a step; returns its ``$n`` prefix."""
        self.steps.append({"tool": tool, "arguments": arguments})
        return f"${len(self.steps) - 1}"

    def sketch(self, name: str, placement: dict, curves: list, constraints: list,
               dimensions: list, *, helper: bool = False) -> str:  # fmt: skip
        """A finished sketch; ``helper``: its first curve only holds the origin."""
        made = self.add("nx_create_sketch", name=(self.prefix + name).upper(),
                        placement=placement, curves=curves, constraints=constraints,
                        dimensions=dimensions, finish=not helper)  # fmt: skip
        sketch = made + ".data.sketch"
        if helper:
            self.add("nx_edit_sketch_curves", sketch=sketch, edits=[
                {"type": "construction", "curves": [made + ".data.curves.0"], "on": True}])  # fmt: skip
            self.add("nx_finish_sketch", sketch=sketch)
        return sketch

    def combine(self, operation: str) -> dict:
        return {"combine": {"operation": operation, "targets": [self.body]}} if self.body else {}

    def turned(self, name: str, points: list[tuple[str, str]], *, plane: str = "xz",
               axis: str = "z", how: str = "") -> float:  # fmt: skip
        """Revolve a closed half profile about ``axis``: ``points`` are names of (radius,
        height), ``"0"`` for zero, the first one the origin. ``how``: the boolean with the
        body so far. Returns the volume it turns."""
        xy = [(self.at(r), self.at(z)) for r, z in points]
        constraints, dimensions = self.outline(points, 0, first="$0", point="start")
        constraints.insert(0, fixed("$0", "start"))
        sketch = self.sketch(name, {"principal": plane},
                             [{"type": "polyline", "points": [list(p) for p in xy],
                               "closed": True}], constraints, dimensions)  # fmt: skip
        more = self.combine(how) if how else {}
        made = self.add("nx_create_revolve", sketch=sketch, axis=axis, **more)
        self.body = made + ".data.bodies.0"
        return turned_volume(xy)

    def ring(self, name: str, points: list[tuple[str, str]]) -> None:
        """Keep of the body so far what lies in a ring about z: ``points`` like ``turned``'s,
        none on the axis and the first at height ``"0"``; a helper line from the origin holds
        it. One boolean for bore, hub and edges: on a toothed body each one costs seconds."""
        xy = [(self.at(r), self.at(z)) for r, z in points]
        constraints, dimensions = self.outline(points, 1, first="$0", point="start")
        sketch = self.sketch(name, {"principal": "xz"},
                             [{"type": "line", "start": [0, 0], "end": list(xy[0])},
                              {"type": "polyline", "points": [list(p) for p in xy],
                               "closed": True}],
                             [fixed("$0", "start"), _level("horizontal", "$0"), *constraints],
                             dimensions, helper=True)  # fmt: skip
        made = self.add("nx_create_revolve", sketch=sketch, axis="z", **self.combine("intersect"))
        self.body = made + ".data.bodies.0"

    def at(self, name: str) -> float:
        """A name's value; ``"0"`` is zero and ``"-name"`` its negative."""
        if name == "0":
            return 0.0
        return -self.number[name[1:]] if name[0] == "-" else self.number[name]

    def outline(self, points, offset: int, *, first: str, point: str) -> tuple[list, list]:
        """The constraints and dimensions of a closed polyline whose lines are curves
        ``$offset``...: level and upright lines, then one dimension from the reference point
        (at the origin) to every coordinate those lines do not already carry on."""
        xy = [(self.at(u), self.at(v)) for u, v in points]
        n = len(xy)
        constraints: list[dict] = []
        known: list[set[int]] = [set(), set()]  # vertices whose u, v follow from others
        joined: tuple[dict, dict] = ({}, {})
        for i in range(n):
            j = (i + 1) % n
            for way, kind in ((0, "vertical"), (1, "horizontal")):
                if points[i][way] == points[j][way]:
                    constraints.append(_level(kind, f"${offset + i}"))
                    joined[way].setdefault(i, []).append(j)
                    joined[way].setdefault(j, []).append(i)
        dimensions = []
        for way, kind in ((0, "horizontal"), (1, "vertical")):
            # The first vertex is the fixed origin, or level with it by the helper line.
            seeds = [0] if offset == 0 or points[0][way] == "0" else []
            for i in [*seeds, *range(n)]:
                if i in known[way]:
                    continue
                if i not in seeds:
                    dimensions.append(apart(kind, first, point, f"${offset + i}", "start",
                                             self.size(points[i][way])))  # fmt: skip
                todo = [i]
                while todo:
                    k = todo.pop()
                    if k not in known[way]:
                        known[way].add(k)
                        todo += joined[way].get(k, [])
        return constraints, dimensions

    def size(self, name: str) -> str:
        return self.prefix + name.lstrip("-")

    def tooth_gaps(self, points: list[tuple[str, str]], radii: list[str], centre: str,
                   tip, zones: list[tuple[float, float]]) -> float:  # fmt: skip
        """Cut a tooth space of arcs and repeat it ``teeth`` times about z.

        ``points``: names (u, v) of the flank above local x from its start at the bottom to
        beyond the tip circle; ``radii``: the arc between each two of them, curved like a
        tooth; ``centre``: u of the bottom arc's centre. The volume removed is integrated
        over ``zones`` (z0, z1), ``tip(z)`` being the blank's radius there."""
        up = [(self.at(u), self.at(v)) for u, v in points]
        curves: list[dict] = [{"type": "circle", "center": [0, 0], "radius": self["root_radius"]}]
        c = self[centre]
        bottom = math.hypot(up[0][0] - c, up[0][1])
        turn = math.degrees(math.atan2(up[0][1], up[0][0] - c))
        curves.append({"type": "arc", "center": [c, 0], "radius": bottom,
                       "start_angle": turn, "end_angle": 360 - turn})  # fmt: skip
        line = [(c - bottom * math.cos(a), bottom * math.sin(a))
                for a in _steps(0, math.pi - math.radians(turn), 24)]  # fmt: skip
        ends: list[tuple[str, str, str, str]] = [("$1", "start", *points[0])]
        ends.append(("$1", "end", points[0][0], "-" + points[0][1]))
        dimensions: list[dict] = [
            {"kind": "diameter", "first": "$0", "value": self.size("root_diameter")},
            apart("horizontal", "$0", "center", "$1", "center", self.size(centre)),
        ]
        for i, radius in enumerate(radii):
            r = self[radius]
            (cu, cv), a, b = _arc_between(up[i], up[i + 1], r)
            line += [(cu + r * math.cos(t), cv + r * math.sin(t)) for t in _steps(a, b, 12)][1:]
            for side in (1, -1):
                start, end = (a, b) if side > 0 else (-b, -a)  # counter-clockwise
                curves.append({"type": "arc", "center": [cu, side * cv], "radius": r,
                               "start_angle": math.degrees(start),
                               "end_angle": math.degrees(end)})  # fmt: skip
                name = f"${len(curves) - 1}"
                # An arc that runs on tangent from the seat: NX adds the tangency itself, so its
                # radius would be one dimension too many.
                if i or abs(math.remainder(a + math.pi - math.radians(turn), math.pi)) > 1e-6:
                    dimensions.append(
                        {"kind": "radius", "first": name, "value": self.size(radius)})  # fmt: skip
                u, v = points[i + 1]
                ends.append((name, "end" if side > 0 else "start", u, v if side > 0 else "-" + v))
        curves.append({"type": "line", "start": [up[-1][0], up[-1][1]],
                       "end": [up[-1][0], -up[-1][1]]})  # fmt: skip
        for name, which, u, v in ends:
            dimensions += [apart("horizontal", "$0", "center", name, which, self.size(u)),
                           apart("vertical", "$0", "center", name, which, self.size(v))]  # fmt: skip
        sketch = self.sketch("tooth_gap", {"principal": "xy"}, curves, [fixed("$0", "center")],
                             dimensions, helper=True)  # fmt: skip
        cut = self.add("nx_create_extrude", sketch=sketch, end=self.size("width"),
                       direction=[0, 0, 1], **self.combine("subtract"))  # fmt: skip
        made = self.add("nx_create_pattern", layout="circular", features=[cut + ".data.feature"],
                        parameters={"axis": "z", "count": self.size("teeth"),
                                    "angle": self.size("tooth_angle")})  # fmt: skip
        self.body = made + ".data.bodies.0"
        areas = _gap_areas(line)
        removed = 0.0
        for z0, z1 in zones:
            step = (z1 - z0) / SLICES
            removed += sum(areas(tip(z0 + (k + 0.5) * step)) for k in range(SLICES)) * step
        return removed * self["teeth"]


def _steps(a: float, b: float, n: int) -> list[float]:
    return [a + (b - a) * k / n for k in range(n + 1)]


def fixed(curve: str, point: str) -> dict:
    return {"type": "fixed", "points": [{"curve": curve, "point": point}]}


def _level(kind: str, curve: str) -> dict:
    return {"type": kind, "curves": [curve]}


def apart(kind: str, a: str, pa: str, b: str, pb: str, value: str) -> dict:
    return {"kind": kind, "first": {"curve": a, "point": pa},
            "second": {"curve": b, "point": pb}, "value": value}  # fmt: skip


def turned_volume(points) -> float:
    """The volume of a closed (radius, height) outline turned about its height axis."""
    total = 0.0
    for (r, z), (s, w) in zip(points, [*points[1:], points[0]], strict=True):
        total += (r * r + r * s + s * s) * (w - z)
    return abs(total) * math.pi / 3


def _arc_between(p, q, radius):
    """``(centre, angle at p, angle at q)`` of the arc from ``p`` to ``q`` whose centre lies
    left of the way there: on the tooth's side of a flank."""
    du, dv = q[0] - p[0], q[1] - p[1]
    chord = math.hypot(du, dv)
    off = math.sqrt(radius * radius - chord * chord / 4) / chord
    c = ((p[0] + q[0]) / 2 - dv * off, (p[1] + q[1]) / 2 + du * off)
    a = math.atan2(p[1] - c[1], p[0] - c[0])
    b = math.atan2(q[1] - c[1], q[0] - c[0])
    return c, a, a + math.remainder(b - a, 2 * math.pi)


def _gap_areas(line):
    """``area(r)`` of a tooth space inside radius ``r``: twice the area between local x and
    the outline ``line``, up to that radius."""
    polar = [(math.hypot(u, v), math.atan2(v, u)) for u, v in line]

    def area(limit: float) -> float:
        total = 0.0
        for (r, a), (s, b) in zip(polar, polar[1:], strict=False):
            if r >= limit or s <= r:
                continue
            if s > limit:
                b = a + (b - a) * (limit - r) / (s - r)
                s = limit
            total += (a + b) * (s * s - r * r) / 2  # 2 x mean angle x ring
        return total

    return area


# ---------------------------------------------------------------------------
# Shared pieces


def above_zero(p: dict, *names: str) -> None:
    for name in names:
        if p.get(name) is not None and not (math.isfinite(p[name]) and p[name] > 0):
            raise Refused(name, f"{name} must be positive")


def edge_break(size: float) -> float:
    """A usual edge break for a turned part of this size."""
    return 0.5 if size <= 20 else 1.0 if size <= 80 else 1.5


def pick(value, default):
    return default if value is None else value


def _wheel(plan: Plan, p: dict, *, root: float, rim: list) -> float:
    """The turned blank with its optional hub, then the bore. ``rim``: names of the outline
    from the lower to the upper face. Returns the volume."""
    hub, top = hub_and_bore(plan, p, root=root)
    volume = plan.turned("blank", [("0", "0"), *rim, *hub, ("0", top)])
    return volume - bore_cut(plan, p, top)


def hub_and_bore(plan: Plan, p: dict, *, root: float) -> tuple[list, str]:
    """The sizes of the bore and the optional hub: the outline of the hub above the upper
    face (empty without one) and the name of the total height."""
    bore, hub, length = p["bore"], p.get("hub_diameter"), p.get("hub_length")
    if bore >= root * 0.9:
        raise Refused("bore", f"bore must be below {root * 0.9:.4g}: the root is at {root:.4g}")
    if (hub is None) != (length is None):
        raise Refused("hub_length" if length is None else "hub_diameter",
                      "Give hub_diameter and hub_length together")  # fmt: skip
    edge = pick(p.get("chamfer"), edge_break(bore))
    plan.give(bore=bore, bore_chamfer=edge)
    top, points = "width", []
    if hub is not None and length is not None:
        if not bore + 4 * edge < hub <= root:
            raise Refused("hub_diameter", f"hub_diameter must lie between the bore and {root:.4g}")
        plan.give(hub_diameter=hub, hub_length=length)
        plan.put("hub_radius", "{hub_diameter}/2")
        plan.put("hub_edge", "{hub_radius}-{bore_chamfer}")
        plan.put("height", "{width}+{hub_length}")
        plan.put("hub_top", "{height}-{bore_chamfer}")
        if length <= edge:
            raise Refused("hub_length", f"hub_length must exceed the chamfer {edge:g}")
        points = [("hub_radius", "width"), ("hub_radius", "hub_top"), ("hub_edge", "height")]
        top = "height"
    if plan["width"] <= 2 * edge:
        raise Refused("width", f"width must exceed two chamfers of {edge:g}")
    return points, top


def bore_names(plan: Plan, p: dict, top: str) -> None:
    """The names of the chamfered bore's outline and its fit."""
    plan.put("bore_radius", "{bore}/2")
    plan.put("bore_mouth", "{bore_radius}+{bore_chamfer}")
    plan.put("bore_top", f"{{{top}}}-{{bore_chamfer}}")
    plan.fits.append({"size": plan.prefix + "bore", "diameter": p["bore"], "class": "H7"})


def bore_outline(top: str) -> list[tuple[str, str]]:
    return [
        ("0", "0"), ("bore_mouth", "0"), ("bore_radius", "bore_chamfer"),
        ("bore_radius", "bore_top"), ("bore_mouth", top), ("0", top),
    ]  # fmt: skip


def bore_cut(plan: Plan, p: dict, top: str) -> float:
    """Cut the chamfered bore from the lower face to ``top``; returns its volume."""
    bore_names(plan, p, top)
    return plan.turned("bore_cut", bore_outline(top), how="subtract")


# ---------------------------------------------------------------------------
# Spur gear


def gear(prefix: str, p: dict) -> Plan:
    m, z = p["module"], p["teeth"]
    angle, width = pick(p.get("pressure_angle"), 20.0), p["width"]
    above_zero(p, "module", "width", "bore", "hub_diameter", "hub_length")
    if not 14.5 <= angle <= 25:
        raise Refused("pressure_angle", "pressure_angle must be 14.5 to 25 degrees")
    backlash = pick(p.get("backlash"), 0.04 * m)
    if not 0 <= backlash <= 0.3 * m:
        raise Refused("backlash", f"backlash must be 0 to {0.3 * m:.3g}")
    plan = Plan(prefix)
    plan.give(module=m)
    plan.give("unitless", teeth=z, pressure_angle=angle)
    plan.give(width=width, backlash=backlash, tip_chamfer=0.2 * m)
    plan.put("pitch_radius", "{module}*{teeth}/2")
    plan.put("base_radius", "{pitch_radius}*cos({pressure_angle})")
    plan.put("tip_radius", "{pitch_radius}+{module}")
    plan.put("root_radius", "{pitch_radius}-1.25*{module}")
    plan.put("root_diameter", "2*{root_radius}")
    plan.put("tooth_angle", "360/{teeth}", "deg")
    # Half the tooth space at the base circle, radians; the flank unrolls from there.
    plan.put("gap", f"3.141592653589793/(2*{{teeth}})+{{backlash}}/(2*{{pitch_radius}})"
             f"-tan({{pressure_angle}})+{{pressure_angle}}/{DEG!r}", "unitless")  # fmt: skip
    start = "(({root_radius}+0.25*{module})/{base_radius})^2-1"
    plan.put("roll0", f"sqrt(max(0,{start}))", "unitless")
    plan.put("roll2", "sqrt((({tip_radius}+0.25*{module})/{base_radius})^2-1)", "unitless")
    plan.put("roll1", "({roll0}+{roll2})/2", "unitless")
    for i in range(3):
        plan.put(f"turn{i}", f"({{gap}}+{{roll{i}}})*{DEG!r}", "unitless")
        plan.put(f"flank_x{i}", f"{{base_radius}}*(cos({{turn{i}}})+{{roll{i}}}*sin({{turn{i}}}))")
        plan.put(f"flank_y{i}", f"{{base_radius}}*(sin({{turn{i}}})-{{roll{i}}}*cos({{turn{i}}}))")
    for i in range(2):
        plan.put(f"flank_r{i + 1}", f"{{base_radius}}*({{roll{i}}}+{{roll{i + 1}}})/2")
    plan.put("root_sag", "{flank_x0}-{root_radius}")
    plan.put("root_centre",
             "{root_radius}+({flank_y0}^2+{root_sag}^2)/(2*{root_sag})")  # fmt: skip
    c = plan["tip_chamfer"]
    if width <= 2 * c:
        raise Refused("width", f"width must exceed {2 * c:.4g} at this module")
    plan.put("tip_edge", "{tip_radius}-{tip_chamfer}")
    plan.put("tip_top", "{width}-{tip_chamfer}")
    ra, rf = plan["tip_radius"], plan["root_radius"]
    volume = _wheel(plan, p, root=2 * rf, rim=[
        ("tip_edge", "0"), ("tip_radius", "tip_chamfer"), ("tip_radius", "tip_top"),
        ("tip_edge", "width"),
    ])  # fmt: skip
    plan.volume = volume - plan.tooth_gaps(
        [(f"flank_x{i}", f"flank_y{i}") for i in range(3)], ["flank_r1", "flank_r2"],
        "root_centre", lambda h: ra - max(0.0, c - h, h - width + c),
        [(0, c), (c, width - c), (width - c, width)],
    )  # fmt: skip
    plan.facts = {
        "pitch_diameter": m * z, "tip_diameter": 2 * ra, "root_diameter": 2 * rf,
        "center_distance": f"{m:g} * (teeth + teeth of the mate) / 2",
    }  # fmt: skip
    if z < 17:
        plan.notes.append(
            f"{z} teeth: below 17 a hobbed gear is undercut; this one keeps the full flank"
        )
    return plan


# ---------------------------------------------------------------------------
# Roller chain sprocket (ISO 606)

# chain: pitch, roller diameter, inner width (mm)
CHAINS = {
    "05B": (8.0, 5.0, 3.0), "06B": (9.525, 6.35, 5.72), "08B": (12.7, 8.51, 7.75),
    "10B": (15.875, 10.16, 9.65), "12B": (19.05, 12.07, 11.68), "16B": (25.4, 15.88, 17.02),
}  # fmt: skip


def sprocket(prefix: str, p: dict) -> Plan:
    pitch, roller, inner = CHAINS[p["chain"]]
    z = p["teeth"]
    above_zero(p, "bore", "hub_diameter", "hub_length")
    plan = Plan(prefix)
    plan.give(chain_pitch=pitch, roller_diameter=roller)
    plan.give("unitless", teeth=z)
    plan.give(width=round((0.93 if pitch <= 12.7 else 0.95) * inner, 2))
    plan.put("half_angle", "180/{teeth}", "unitless")
    plan.put("tooth_angle", "360/{teeth}", "deg")
    plan.put("pitch_radius", "{chain_pitch}/(2*sin({half_angle}))")
    # Tip diameter: the middle of what ISO 606 allows, d + p (1 - 1.6/z) - d1 to d + 1.25 p - d1.
    plan.put("tip_radius", "{pitch_radius}+({chain_pitch}*(1.125-0.8/{teeth})-{roller_diameter})/2")
    plan.put("seat_radius", "0.505*{roller_diameter}")
    plan.put("root_radius", "{pitch_radius}-{seat_radius}")
    plan.put("root_diameter", "2*{root_radius}")
    plan.put("seat_angle", "70-45/{teeth}", "unitless")  # half the seating angle, degrees
    plan.put("flank_radius", "0.12*{roller_diameter}*({teeth}+2)")
    plan.put("seat_x", "{pitch_radius}-{seat_radius}*cos({seat_angle})")
    plan.put("seat_y", "{seat_radius}*sin({seat_angle})")
    plan.put("flank_x", "{pitch_radius}-({seat_radius}+{flank_radius})*cos({seat_angle})")
    plan.put("flank_y", "({seat_radius}+{flank_radius})*sin({seat_angle})")
    plan.put("open_x", "{tip_radius}+0.05*{roller_diameter}")
    plan.put("open_y", "{flank_y}-sqrt({flank_radius}^2-({open_x}-{flank_x})^2)")
    plan.put("bevel", "0.13*{chain_pitch}")  # the chain finds its way onto the tooth
    plan.put("bevel_radius", "{tip_radius}-0.49*{chain_pitch}")
    plan.put("bevel_top", "{width}-{bevel}")
    ra, rf, width = plan["tip_radius"], plan["root_radius"], plan["width"]
    b, low = plan["bevel"], plan["bevel_radius"]
    volume = _wheel(plan, p, root=2 * rf, rim=[
        ("bevel_radius", "0"), ("tip_radius", "bevel"), ("tip_radius", "bevel_top"),
        ("bevel_radius", "width"),
    ])  # fmt: skip
    plan.volume = volume - plan.tooth_gaps(
        [("seat_x", "seat_y"), ("open_x", "open_y")], ["flank_radius"], "pitch_radius",
        lambda h: ra - (ra - low) / b * max(0.0, b - h, h - width + b),
        [(0, b), (b, width - b), (width - b, width)],
    )  # fmt: skip
    plan.facts = {
        "chain": f"ISO 606 {p['chain']}-1", "pitch_diameter": 2 * plan["pitch_radius"],
        "tip_diameter": 2 * ra, "root_diameter": 2 * rf,
    }  # fmt: skip
    plan.notes.append("The tooth form follows the chain pitch and roller; for another chain "
                      "change both, and width")  # fmt: skip
    return plan


# ---------------------------------------------------------------------------
# V-belt pulley (narrow belts)

# profile: datum width, datum line to rim, datum line to groove bottom, groove spacing, first
# groove to the face, largest datum diameter with a 34 degree groove
GROOVES = {
    "SPZ": (8.5, 2.0, 9.0, 12.0, 8.0, 80.0), "SPA": (11.0, 2.8, 11.2, 15.0, 10.0, 118.0),
    "SPB": (14.0, 3.5, 14.5, 19.0, 12.5, 190.0), "SPC": (19.0, 4.8, 19.2, 25.5, 17.0, 315.0),
}  # fmt: skip
SMALLEST = {"SPZ": 63, "SPA": 90, "SPB": 140, "SPC": 224}  # usual smallest datum diameter


def pulley(prefix: str, p: dict) -> Plan:
    wide, above, below, spacing, side, limit = GROOVES[p["profile"]]
    datum, count = p["datum_diameter"], pick(p.get("grooves"), 1)
    above_zero(p, "datum_diameter", "bore", "hub_diameter", "hub_length")
    if datum < 4 * below:
        raise Refused("datum_diameter", f"{p['profile']} needs {SMALLEST[p['profile']]} or more")
    plan = Plan(prefix)
    plan.give(datum_diameter=datum)
    plan.give("unitless", grooves=count, groove_angle=34.0 if datum <= limit else 38.0)
    plan.give(datum_width=wide, rim_height=above, groove_depth=below, groove_spacing=spacing,
              side=side, groove_chamfer=0.3)  # fmt: skip
    plan.put("width", "2*{side}+({grooves}-1)*{groove_spacing}")
    plan.put("rim_radius", "{datum_diameter}/2+{rim_height}")
    plan.put("rim_diameter", "2*{rim_radius}")
    plan.put("floor_radius", "{datum_diameter}/2-{groove_depth}")
    plan.put("lip_radius", "{rim_radius}-{groove_chamfer}")
    plan.put("over_radius", "{rim_radius}+1")
    plan.put("slope", "tan({groove_angle}/2)", "unitless")
    plan.put("floor_half", "{datum_width}/2-{groove_depth}*{slope}")
    plan.put("lip_half", "{datum_width}/2+({rim_height}-{groove_chamfer})*{slope}")
    for name, half in (("floor", "{floor_half}"), ("lip", "{lip_half}"),
                       ("mouth", "{lip_half}+{groove_chamfer}")):  # fmt: skip
        plan.put(f"{name}_low", f"{{side}}-({half})")
        plan.put(f"{name}_high", f"{{side}}+({half})")
    volume = _wheel(plan, p, root=2 * plan["floor_radius"],
                    rim=[("rim_radius", "0"), ("rim_radius", "width")])  # fmt: skip
    points = [
        ("floor_radius", "floor_low"), ("lip_radius", "lip_low"), ("rim_radius", "mouth_low"),
        ("over_radius", "mouth_low"), ("over_radius", "mouth_high"),
        ("rim_radius", "mouth_high"), ("lip_radius", "lip_high"), ("floor_radius", "floor_high"),
    ]  # fmt: skip
    constraints, dimensions = plan.outline(points, 1, first="$0", point="center")
    sketch = plan.sketch(
        "groove", {"principal": "xz"},
        [{"type": "circle", "center": [0, 0], "radius": plan["rim_radius"]},
         {"type": "polyline", "points": [[plan[u], plan[v]] for u, v in points], "closed": True}],
        [fixed("$0", "center"), *constraints],
        [{"kind": "diameter", "first": "$0", "value": plan.size("rim_diameter")}, *dimensions],
        helper=True,
    )  # fmt: skip
    made = plan.add("nx_create_revolve", sketch=sketch, axis="z", **plan.combine("subtract"))
    if count > 1:
        made = plan.add("nx_create_pattern", layout="linear", features=[made + ".data.feature"],
                        parameters={"direction": "z", "count": plan.size("grooves"),
                                    "spacing": plan.size("groove_spacing")})  # fmt: skip
    else:
        plan.notes.append("One groove is not patterned: for more grooves build the part anew")
    plan.body = made + ".data.bodies.0"
    inside = [points[i] for i in (0, 1, 2, 5, 6, 7)]  # without the piece above the rim
    plan.volume = volume - count * turned_volume([(plan[u], plan[v]) for u, v in inside])
    plan.facts = {
        "datum_diameter": datum, "outside_diameter": 2 * plan["rim_radius"],
        "width": plan["width"], "groove_angle": plan["groove_angle"],
    }  # fmt: skip
    if datum < SMALLEST[p["profile"]]:
        plan.notes.append(
            f"Below the usual smallest datum diameter for {p['profile']} "
            f"({SMALLEST[p['profile']]}): the belt lasts less long"
        )
    plan.notes.append(f"The groove angle is {plan['groove_angle']:g} degrees for this diameter "
                      f"(34 up to {limit:g}, else 38): change it with the diameter")  # fmt: skip
    return plan


# ---------------------------------------------------------------------------
# Bearing block


def _bolt(bearing: float) -> float:
    """A clearance hole that suits the bearing size (M6 to M16, ISO 273 medium)."""
    for largest, hole in ((35, 6.6), (52, 9.0), (80, 11.0), (110, 13.5)):
        if bearing <= largest:
            return hole
    return 17.5


def bearing_block(prefix: str, p: dict) -> Plan:
    outer, seat = p["bearing_outer"], p["bearing_width"]
    above_zero(p, "bearing_outer", "bearing_width", "center_height", "bolt_hole", "bolt_spacing")
    wall = max(6.0, round(0.2 * outer))
    base = max(10.0, round(0.3 * outer))
    fillet = max(3.0, round(0.1 * outer))
    hole = pick(p.get("bolt_hole"), _bolt(outer))
    radius = outer / 2 + wall
    height = pick(p.get("center_height"), 5 * math.ceil((outer / 2 + base) / 5))
    foot = 2.5 * hole  # flat width a washer needs beside the arch
    spacing = pick(p.get("bolt_spacing"), math.ceil(2 * (radius + fillet) + foot))
    if height < outer / 2 + 5 or height - base <= fillet:
        raise Refused("center_height", f"center_height must be at least "
                      f"{max(outer / 2 + 5, base + fillet + 1):.4g}")  # fmt: skip
    if spacing / 2 - hole / 2 < radius + fillet:
        raise Refused("bolt_spacing", f"bolt_spacing must be at least "
                      f"{2 * (radius + fillet) + hole:.4g}")  # fmt: skip
    shoulder = max(2.0, round(0.07 * outer, 1))
    edge = edge_break(outer)
    plan = Plan(prefix)
    plan.give(bearing_outer=outer, bearing_width=seat, center_height=height,
              shoulder=shoulder, back_wall=max(4.0, round(0.12 * outer)), wall=wall,
              base_thickness=base, fillet=fillet, bolt_hole=hole, bolt_spacing=spacing,
              foot_edge=round(1.25 * hole, 1), chamfer=edge)  # fmt: skip
    plan.put("width", "{bearing_width}+{back_wall}")
    plan.put("seat_radius", "{bearing_outer}/2")
    plan.put("arch_radius", "{seat_radius}+{wall}")
    plan.put("half_length", "({bolt_spacing}+{bolt_hole})/2+{foot_edge}")
    plan.put("base_top", "{center_height}-{base_thickness}")
    if plan["width"] < hole + 4 * edge:
        raise Refused("bolt_hole", "The block is too narrow for this bolt_hole")
    a, h, s, r, f = (plan[n] for n in ("half_length", "center_height", "base_top",
                                       "arch_radius", "fillet"))  # fmt: skip
    line = [
        ([-a, -h], [a, -h]), ([a, -h], [a, -s]), ([a, -s], [r + f, -s]), None,
        ([r, f - s], [r, 0]), None, ([-r, 0], [-r, f - s]), None, ([-r - f, -s], [-a, -s]),
        ([-a, -s], [-a, -h]),
    ]  # fmt: skip
    arcs = {
        3: ([r + f, f - s], f, 180, 270),
        5: ([0, 0], r, 0, 180),
        7: ([-r - f, f - s], f, 270, 360),
    }
    curves = [
        {"type": "line", "start": c[0], "end": c[1]} if c else
        {"type": "arc", "center": arcs[i][0], "radius": arcs[i][1],
         "start_angle": arcs[i][2], "end_angle": arcs[i][3]}
        for i, c in enumerate(line)
    ]  # fmt: skip
    origin = {"first": {"curve": "$5", "point": "center"}}
    sketch = plan.sketch("block", {"principal": "xz"}, curves, [
        fixed("$5", "center"),
        *(_level("horizontal", f"${i}") for i in (0, 2, 8)),
        *(_level("vertical", f"${i}") for i in (1, 4, 6, 9)),
    ], [
        {"kind": "radius", "first": "$5", "value": plan.size("arch_radius")},
        {"kind": "radius", "first": "$3", "value": plan.size("fillet")},
        {"kind": "radius", "first": "$7", "value": plan.size("fillet")},
        *({"kind": kind, **origin, "second": {"curve": curve, "point": "start"},
           "value": plan.size(value)} for kind, curve, value in (
            ("horizontal", "$0", "half_length"), ("horizontal", "$1", "half_length"),
            ("vertical", "$0", "center_height"), ("vertical", "$2", "base_top"),
            ("vertical", "$9", "base_top"))),
    ])  # fmt: skip
    made = plan.add("nx_create_extrude", sketch=sketch, end=plan.size("width"),
                    direction=[0, 1, 0])  # fmt: skip
    plan.body = made + ".data.bodies.0"
    b, c = plan["width"], edge
    area = 2 * a * (h - s) + 2 * r * s + math.pi * r * r / 2 + 2 * f * f * (1 - math.pi / 4)
    volume = area * b
    # Both rims of the arch; the chamfer runs on along the fillets to the ends of the foot.
    arch = plan.add("nx_find_geometry", owner=plan.body, kind="edge", geometry_type="circle",
                    radius=r, limit=2)  # fmt: skip
    made = plan.add("nx_create_chamfer", edges=[f"{arch}.data.items.{i}" for i in range(2)],
                    offset=plan.size("chamfer"), chain=True)  # fmt: skip
    plan.body = made + ".data.bodies.0"
    around = math.pi * (r - c * 0.4) + 2 * (s - f) + math.pi * f + 2 * (a - r - f)
    volume -= around * c * c  # two rims, half a square each
    plan.put("seat_mouth", "{seat_radius}+{chamfer}")
    plan.put("back_radius", "{seat_radius}-{shoulder}")
    plan.put("back_mouth", "{back_radius}+{chamfer}")
    plan.put("back_edge", "{width}-{chamfer}")
    if seat <= edge or plan["back_radius"] <= 0:
        raise Refused("bearing_width", f"bearing_width must exceed the chamfer {edge:g}")
    volume -= plan.turned("seat", [
        ("0", "0"), ("seat_mouth", "0"), ("seat_radius", "chamfer"),
        ("seat_radius", "bearing_width"), ("back_radius", "bearing_width"),
        ("back_radius", "back_edge"), ("back_mouth", "width"), ("0", "width"),
    ], plane="xy", axis="y", how="subtract")  # fmt: skip
    plan.put("bolt_x", "{bolt_spacing}/2")
    plan.put("bolt_y", "{width}/2")
    at = [("$1", 1), ("$2", -1)]
    sketch = plan.sketch(
        "bolts", {"principal": "xy"},
        [{"type": "circle", "center": [0, 0], "diameter": outer},
         *({"type": "circle", "center": [side * spacing / 2, b / 2], "diameter": hole}
           for _, side in at)],
        [fixed("$0", "center")],
        [{"kind": "diameter", "first": "$0", "value": plan.size("bearing_outer")},
         *({"kind": "diameter", "first": one, "value": plan.size("bolt_hole")} for one, _ in at),
         *(apart(kind, "$0", "center", one, "center", plan.size(value)) for one, _ in at
           for kind, value in (("horizontal", "bolt_x"), ("vertical", "bolt_y")))],
        helper=True,
    )  # fmt: skip
    made = plan.add("nx_create_extrude", sketch=sketch, start=plan.size("base_top"),
                    end=plan.size("center_height"), direction=[0, 0, -1],
                    **plan.combine("subtract"))  # fmt: skip
    plan.body = made + ".data.bodies.0"
    volume -= math.pi / 2 * hole**2 * (h - s)
    plan.put("bolt_chamfer", "{chamfer}/2")
    rims = [
        plan.add("nx_find_geometry", owner=plan.body, kind="edge", geometry_type="circle",
                 radius=hole / 2, near=[side * spacing / 2, b / 2, -(h + s) / 2], limit=2)
        for _, side in at
    ]  # fmt: skip
    made = plan.add("nx_create_chamfer", offset=plan.size("bolt_chamfer"),
                    edges=[f"{rim}.data.items.{i}" for rim in rims for i in range(2)])  # fmt: skip
    plan.body = made + ".data.bodies.0"
    k = c / 2
    volume -= 4 * math.pi * k * k * (hole / 2 + k / 3)
    plan.volume = volume
    plan.fits = [
        {"size": prefix + "bearing_outer", "diameter": outer, "class": "H7"},
        {"size": prefix + "center_height", "length": height, "class": "js11"},
    ]
    plan.facts = {
        "length": 2 * a, "width": b, "height": h + r, "shoulder_diameter": 2 * plan["back_radius"],
    }  # fmt: skip
    plan.notes.append(
        "Seat and back bore are concentric by construction; check the shoulder diameter against "
        "the bearing's largest housing shoulder"
    )
    return plan


def _kinds() -> dict:
    from nx_mcp.domains.modeling import native_gear_plans as native  # it uses this module

    return {
        "spur_gear": ("gear_", gear),
        "helical_gear": ("gear_", native.helical_gear),
        "internal_gear": ("ring_", native.internal_gear),
        "bevel_gear": ("bevel_", native.bevel_gear),
        "rack": ("rack_", native.rack),
        "sprocket": ("sprocket_", sprocket),
        "pulley": ("pulley_", pulley),
        "bearing_block": ("block_", bearing_block),
    }


def plan(kind: str, parameters: dict, prefix: str | None = None) -> Plan:
    """The plan of one part; raises :class:`Refused`."""
    usual, make = _kinds()[kind]
    return make(prefix or usual, parameters)
