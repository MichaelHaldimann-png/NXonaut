"""Plans of the gears NX has a feature of its own for (``nx_create_basic_part``), no NX.

Helical and internal gears, bevel gears and racks: NX builds the teeth (its cylinder gear,
bevel gear and rack features, ``native_gears.py``), driven by the plan's named expressions;
the plan adds what those features leave out: edge breaks, bore and hub. The other plan rules
are ``basic_part_plans``'s.

What NX 2512 builds, measured on 2026-12-25 (module 2, 24 teeth):

- the module of a helical gear or rack is the normal one, tip at pitch radius + module;
- an internal gear only with shaping as its machining type (hobbing is refused);
- a bevel gear has its apex in the axis point and lies on the side the axis points away
  from. Its flat ends stand 2.3 modules down the back cone from the pitch cone;
- a rack runs along the axis from its point, teeth to +Y, width to +Z for an axis along X.
  Its base height reaches to the tooth tips and it starts in the middle of a tooth space.

Volumes are integrated without the root fillets, hence :attr:`Plan.volume_rel`.
"""

from __future__ import annotations

import math

from nx_mcp.domains.modeling.basic_part_plans import (
    NATIVE,
    Plan,
    Refused,
    above_zero,
    bore_names,
    bore_outline,
    edge_break,
    hub_and_bore,
    pick,
    turned_volume,
)

DEDENDUM = 1.25
BEVEL_DEDENDUM = 1.2
BEVEL_BASE = 2.3  # modules from the pitch cone down the back cone to the flat end
N = 400


def _involute(angle: float) -> float:
    return math.tan(angle) - angle


class Teeth:
    """The transverse section of an involute gear: half the angle of a tooth at a radius."""

    def __init__(self, module: float, teeth: float, helix: float, pressure: float):
        helix, pressure = math.radians(helix), math.radians(pressure)
        self.count = teeth
        self.pitch = module * teeth / (2 * math.cos(helix))
        self.angle = math.atan(math.tan(pressure) / math.cos(helix))
        self.base = self.pitch * math.cos(self.angle)

    def half(self, radius: float) -> float:
        roll = math.acos(self.base / radius) if radius > self.base else 0.0
        return math.pi / (2 * self.count) + _involute(self.angle) - _involute(roll)

    def ring(self, inner: float, outer: float) -> float:
        """The area of the teeth between two radii."""
        step = (outer - inner) / N
        radii = (inner + (k + 0.5) * step for k in range(N))
        return 2 * self.count * step * sum(max(0.0, self.half(r)) * r for r in radii)


def _angles(plan: Plan, p: dict, *, needed: bool = False) -> tuple[float, float]:
    """The pressure and helix angle as expressions; a straight tooth has no helix."""
    pressure = pick(p.get("pressure_angle"), 20.0)
    helix = pick(p.get("helix_angle"), 0.0)
    if not 14.5 <= pressure <= 25:
        raise Refused("pressure_angle", "pressure_angle must be 14.5 to 25 degrees")
    if not (1 if needed or helix else 0) <= helix <= 45:
        raise Refused("helix_angle", "helix_angle must be 1 to 45 degrees; hand gives its sense")
    if p.get("hand") and not helix:
        raise Refused("hand", "hand needs a helix_angle")
    plan.give("deg", pressure_angle=pressure)
    if helix:
        plan.give("deg", helix_angle=helix)
    return pressure, helix


def _teeth(plan: Plan, feature: str, straight: str, slanted: str, p: dict, helix: float,
           sizes: dict[str, str], **choices: str) -> None:  # fmt: skip
    """The step for NX's own feature; ``sizes``: builder input to expression name."""
    named = {k: plan.prefix + v for k, v in sizes.items()}
    if helix:
        named["HelixAngle"] = plan.prefix + "helix_angle"
        choices["HandednessOfHelix"] = pick(p.get("hand"), "right")
    made = plan.add(NATIVE, feature=feature, type=slanted if helix else straight,
                    sizes=named, choices=choices)  # fmt: skip
    plan.body = made + ".data.bodies.0"


def _pitch_radius(plan: Plan, helix: float) -> None:
    slant = "/cos({helix_angle})" if helix else ""
    plan.put("pitch_radius", "{module}*{teeth}/2" + slant)


def _turned(plan: Plan, outline: list[tuple[str, str]]) -> float:
    return turned_volume([(plan.at(r), plan.at(z)) for r, z in outline])


def _mate(plan: Plan, helix: float, hand: str | None, *, same: bool = False) -> None:
    if helix:
        hand = pick(hand, "right")
        other = hand if same else {"right": "left", "left": "right"}[hand]
        plan.notes.append(f"The mate needs the same module and helix angle, {other} hand")


def helical_gear(prefix: str, p: dict) -> Plan:
    above_zero(p, "module", "width", "bore", "hub_diameter", "hub_length")
    m, z, width = p["module"], p["teeth"], p["width"]
    plan = Plan(prefix)
    plan.give(module=m)
    plan.give("unitless", teeth=z)
    pressure, helix = _angles(plan, p, needed=True)
    plan.give(width=width, tip_chamfer=0.2 * m)
    c = plan["tip_chamfer"]
    if width <= 2 * c:
        raise Refused("width", f"width must exceed {2 * c:.4g} at this module")
    _pitch_radius(plan, helix)
    plan.put("tip_radius", "{pitch_radius}+{module}")
    root, tip = plan["pitch_radius"] - DEDENDUM * m, plan["tip_radius"]
    hub, top = hub_and_bore(plan, p, root=2 * root)
    # As tall as the hub: the one cut below shapes everything but the flanks.
    _teeth(plan, "CylinderGear", "ExternalSpur", "ExternalHelical", p, helix, {
        "Module": "module", "TeethNumber": "teeth", "PressureAngle": "pressure_angle",
        "FaceWidth": top})  # fmt: skip
    plan.put("tip_edge", "{tip_radius}-{tip_chamfer}")
    plan.put("rim_radius", "{tip_radius}+{tip_chamfer}")
    plan.put("rim_low", "2*{tip_chamfer}")
    plan.put("rim_top", "{width}-{rim_low}")
    if plan["rim_top"] <= plan["rim_low"]:
        raise Refused("width", f"width must exceed {4 * c:.4g} at this module")
    bore_names(plan, p, top)
    plan.ring("blank", [
        ("bore_mouth", "0"), ("tip_edge", "0"), ("rim_radius", "rim_low"),
        ("rim_radius", "rim_top"), ("tip_edge", "width"), *hub, ("bore_mouth", top),
        ("bore_radius", "bore_top"), ("bore_radius", "bore_chamfer"),
    ])  # fmt: skip
    teeth = Teeth(m, z, helix, pressure)
    volume = (math.pi * root * root + teeth.ring(root, tip)) * width
    steps = 10
    for k in range(steps):  # both ends
        volume -= 2 * teeth.ring(tip - c * (k + 0.5) / steps, tip) * c / steps
    if hub:
        volume += _turned(plan, [("0", "width"), *hub, ("0", top)])
    plan.volume = volume - _turned(plan, bore_outline(top))
    plan.volume_rel = 0.012 if z >= 17 else 0.03  # NX undercuts few teeth like a hob does
    plan.facts = {
        "pitch_diameter": 2 * plan["pitch_radius"], "tip_diameter": 2 * tip,
        "root_diameter": 2 * root,
        "center_distance": f"{m:g} * (teeth + teeth of the mate) / (2 * cos({helix:g}))",
    }  # fmt: skip
    _mate(plan, helix, p.get("hand"))
    return plan


def internal_gear(prefix: str, p: dict) -> Plan:
    above_zero(p, "module", "width", "outer_diameter")
    m, z, width, outer = p["module"], p["teeth"], p["width"], p["outer_diameter"]
    plan = Plan(prefix)
    plan.give(module=m)
    plan.give("unitless", teeth=z)
    pressure, helix = _angles(plan, p)
    plan.give(width=width, outer_diameter=outer, tip_chamfer=0.2 * m,
              chamfer=pick(p.get("chamfer"), edge_break(outer)))  # fmt: skip
    plan.give("unitless", cutter_teeth=max(12, z // 2))
    c, edge = plan["tip_chamfer"], plan["chamfer"]
    _pitch_radius(plan, helix)
    plan.put("tip_radius", "{pitch_radius}-{module}")
    root, tip = plan["pitch_radius"] + DEDENDUM * m, plan["tip_radius"]
    if outer < 2 * (root + m + edge):
        raise Refused("outer_diameter", f"outer_diameter must be at least {2 * (root + m + edge):.4g}:"
                      f" the tooth roots are at {2 * root:.4g}")  # fmt: skip
    if width <= max(4 * c, 2 * edge):
        raise Refused("width", f"width must exceed {max(4 * c, 2 * edge):.4g}")
    plan.put("blank_diameter", "{outer_diameter}+2*{module}")
    _teeth(plan, "CylinderGear", "InternalSpur", "InternalHelical", p, helix, {
        "Module": "module", "TeethNumber": "teeth", "PressureAngle": "pressure_angle",
        "FaceWidth": "width", "OutsideDiameter": "blank_diameter",
        "CutterTeethNumber": "cutter_teeth"}, MachiningType="shaping")  # fmt: skip
    plan.put("tip_edge", "{tip_radius}+{tip_chamfer}")
    plan.put("plug_radius", "{tip_radius}-{tip_chamfer}")
    plan.put("plug_low", "2*{tip_chamfer}")
    plan.put("plug_top", "{width}-{plug_low}")
    plan.put("outer_radius", "{outer_diameter}/2")
    plan.put("outer_edge", "{outer_radius}-{chamfer}")
    plan.put("outer_top", "{width}-{chamfer}")
    plan.ring("blank", [
        ("tip_edge", "0"), ("outer_edge", "0"), ("outer_radius", "chamfer"),
        ("outer_radius", "outer_top"), ("outer_edge", "width"), ("tip_edge", "width"),
        ("plug_radius", "plug_top"), ("plug_radius", "plug_low"),
    ])  # fmt: skip
    spaces = Teeth(m, z, helix, pressure)  # a tooth space has the shape of the mate's tooth
    volume = math.pi * (outer**2 / 4 - tip * tip) - spaces.ring(tip, root)
    volume *= width
    steps = 10
    for k in range(steps):
        r = tip + c * (k + 0.5) / steps
        volume -= 2 * (math.pi * (r * r - tip * tip) - spaces.ring(tip, r)) * c / steps
    volume -= 2 * math.pi * edge * edge * (outer / 2 - edge / 3)
    plan.volume, plan.volume_rel = volume, 0.012
    plan.facts = {
        "pitch_diameter": 2 * plan["pitch_radius"], "tip_diameter": 2 * tip,
        "root_diameter": 2 * root,
        "center_distance": f"{m:g} * (teeth - teeth of the pinion) / 2"
        + (f" / cos({helix:g})" if helix else ""),
    }  # fmt: skip
    plan.notes.append("The pinion needs at least 10 teeth fewer, or the tips collide")
    _mate(plan, helix, p.get("hand"), same=True)
    return plan


def bevel_gear(prefix: str, p: dict) -> Plan:
    above_zero(p, "module", "width", "bore")
    m, z, mate, width = p["module"], p["teeth"], p["mate_teeth"], p["width"]
    shaft = pick(p.get("shaft_angle"), 90.0)
    if not 30 <= shaft <= 120:
        raise Refused("shaft_angle", "shaft_angle must be 30 to 120 degrees")
    plan = Plan(prefix)
    plan.give(module=m)
    plan.give("unitless", teeth=z, mate_teeth=mate)
    plan.give("deg", shaft_angle=shaft)
    pressure, helix = _angles(plan, p)
    plan.give(width=width, bore=p["bore"],
              bore_chamfer=pick(p.get("chamfer"), edge_break(p["bore"])))  # fmt: skip
    if mate / z + math.cos(math.radians(shaft)) <= 0.05:
        raise Refused("shaft_angle", "At this shaft_angle and ratio the wheel is no outer cone")
    # The slope of the pitch cone from the ratio, the cone distance from that.
    plan.put("slope", "sin({shaft_angle})/({mate_teeth}/{teeth}+cos({shaft_angle}))", "unitless")
    plan.put("cone_distance", "{module}*{teeth}*sqrt(1+{slope}^2)/(2*{slope})")
    plan.put("breadth", "{width}/{cone_distance}", "unitless")
    distance = plan["cone_distance"]
    if not distance / 4 <= width <= distance / 3:  # NX's own limits
        raise Refused("width", f"width must be {distance / 4:.4g} to {distance / 3:.4g}: a quarter"
                      f" to a third of the cone distance {distance:.4g}")  # fmt: skip
    cone = math.atan(plan["slope"])

    def at(along: float, up: float) -> tuple[float, float]:
        """(radius, height) of a point on the pitch cone, ``up`` along the back cone."""
        return (along * math.sin(cone) + up * math.cos(cone),
                -along * math.cos(cone) + up * math.sin(cone))  # fmt: skip

    inner, low = distance - width, -BEVEL_BASE * m
    shrink = width * BEVEL_DEDENDUM * m / distance  # the clearance stays the same all along
    top, bottom = at(inner, low), at(distance, low)
    if at(inner, m)[1] > -0.1 * m:  # the bore's cut starts level with the apex
        raise Refused(
            "shaft_angle", "The wheel is nearly flat: take a smaller shaft_angle or ratio"
        )
    edge = plan["bore_chamfer"]
    if p["bore"] + 2 * edge >= 1.9 * top[0]:
        limit = 1.9 * top[0] - 2 * edge
        raise Refused("bore", f"bore must be below {max(limit, 0):.4g}: the small end is flat to "
                      f"{2 * top[0]:.4g}", "Take more teeth or a smaller width")  # fmt: skip
    if bottom[1] >= top[1] - 2 * edge:
        raise Refused("width", "The wheel is too thin at its bore: take a larger width")
    _teeth(plan, "BevelGear", "Straight", "Helical", p, helix, {
        "OutModule": "module", "TeethNumber": "teeth", "MatchTeethNumber": "mate_teeth",
        "ShaftAngle": "shaft_angle", "PressureAngle": "pressure_angle",
        "ToothBreadthFactor": "breadth"}, ParameterType="matching")  # fmt: skip
    # One cut for the bore: its 45 degree mouths run on past the flat ends.
    cos, sin = "/sqrt(1+{slope}^2)", "*{slope}/sqrt(1+{slope}^2)"
    down = f"{BEVEL_BASE}*{{module}}{sin}"
    plan.put("large_end", f"{{cone_distance}}{cos}+{down}")
    plan.put("small_end", f"({{cone_distance}}-{{width}}){cos}+{down}")
    plan.put("bore_radius", "{bore}/2")
    plan.put("bore_mouth", "{bore_radius}+2*{bore_chamfer}")
    plan.put("rim_radius", "{module}*({teeth}/2+2)")
    plan.put("cut_low", "{large_end}+{bore_chamfer}")
    plan.put("bore_low", "{large_end}-{bore_chamfer}")
    plan.put("bore_top", "{small_end}+{bore_chamfer}")
    plan.put("cut_top", "{small_end}-{bore_chamfer}")
    plan.ring("blank", [
        ("bore_mouth", "0"), ("rim_radius", "0"), ("rim_radius", "-cut_low"),
        ("bore_mouth", "-cut_low"), ("bore_radius", "-bore_low"), ("bore_radius", "-bore_top"),
        ("bore_mouth", "-cut_top"),
    ])  # fmt: skip
    blank = turned_volume([at(distance, m), bottom, (0, bottom[1]), (0, top[1]), top,
                           at(inner, m - shrink)])  # fmt: skip
    # The spaces: the section of a cylinder gear on the back cone, shrinking to the apex.
    virtual = Teeth(m, z / math.cos(cone), 0, pressure)
    spaces, steps = 0.0, 40
    for k in range(steps):
        along = inner + (k + 0.5) * width / steps
        scale = along / distance
        tip = virtual.pitch + (m - (distance - along) * BEVEL_DEDENDUM * m / distance) / scale
        root = virtual.pitch - BEVEL_DEDENDUM * m
        ring = math.pi * (tip * tip - root * root) - virtual.ring(root, tip)
        spaces += ring * math.cos(cone) * scale * scale * width / steps
    r = p["bore"] / 2
    plan.volume = blank - spaces - math.pi * r * r * (top[1] - bottom[1])
    plan.volume -= 2 * math.pi * edge * edge * (r + edge / 3)
    plan.volume_rel = 0.04
    plan.facts = {
        "pitch_diameter": m * z, "pitch_angle": math.degrees(cone), "cone_distance": distance,
        "tip_diameter": 2 * at(distance, m)[0], "large_end_z": bottom[1], "small_end_z": top[1],
        "mounting_distance": -bottom[1],
    }  # fmt: skip
    plan.fits.append({"size": prefix + "bore", "diameter": p["bore"], "class": "H7"})
    plan.notes.append(
        "The pitch cone's apex is at the origin and the large end below it: put the origins of "
        "both gears on one point and turn one by half a tooth"
    )
    plan.notes.append("After an edit, width must still be 1/4 to 1/3 of the cone distance")
    _mate(plan, helix, p.get("hand"))
    return plan


def rack(prefix: str, p: dict) -> Plan:
    above_zero(p, "module", "length", "width", "height")
    m, length, width, height = p["module"], p["length"], p["width"], p["height"]
    plan = Plan(prefix)
    plan.give(module=m)
    pressure, helix = _angles(plan, p)
    plan.give(length=length, width=width, height=height,
              chamfer=pick(p.get("chamfer"), edge_break(min(width, height))))  # fmt: skip
    c = plan["chamfer"]
    if height < 2.25 * m + max(m, 2 * c):
        raise Refused("height", f"height, foot to tooth tip, must be at least "
                      f"{2.25 * m + max(m, 2 * c):.4g}")  # fmt: skip
    if width <= 2 * c:
        raise Refused("width", f"width must exceed two chamfers of {c:g}")
    pitch = math.pi * m / math.cos(math.radians(helix))
    if length < pitch:
        raise Refused("length", f"length must be at least one pitch, {pitch:.4g}")
    _teeth(plan, "Rack", "Spur", "Helical", p, helix, {
        "Module": "module", "PressureAngle": "pressure_angle", "Length": "length",
        "FaceWidth": "width", "BaseHeight": "height"}, ParameterType="module")  # fmt: skip
    # The foot's two long edges; the teeth are on the other side.
    feet = [
        plan.add("nx_find_geometry", owner=plan.body, kind="edge", geometry_type="line",
                 near=[length / 2, 0, z], limit=1) for z in (0, width)
    ]  # fmt: skip
    made = plan.add("nx_create_chamfer", offset=plan.size("chamfer"),
                    edges=[f"{foot}.data.items.0" for foot in feet])  # fmt: skip
    plan.body = made + ".data.bodies.0"
    tan = math.tan(math.radians(pressure)) / math.cos(math.radians(helix))
    space = (1 + DEDENDUM) * m * pitch / 2 + tan * m * m * (1 - DEDENDUM**2)
    volume = width * (length * height - space * length / pitch)
    plan.volume = volume - c * c * length
    # A cut tooth space at an end is at most half a space off the average.
    plan.volume_rel = 0.005 + space * width / 2 / plan.volume
    plan.facts = {
        "pitch": pitch, "pitch_line_height": height - m,
        "center_distance": "pitch_line_height + pitch radius of the pinion",
    }  # fmt: skip
    _mate(plan, helix, p.get("hand"))
    return plan
