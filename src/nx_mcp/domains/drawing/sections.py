"""Which section views a part needs so its sizes can be read: keyways and bores of a shaft.

A keyway's width and depth show only across the shaft, the bores of a turned part only along
its axis. ``read`` finds them on the model; the lower half (NX-free) says how a section is
taken from a view that shows the shaft from the side and where its dimensions go. Live on
NX 2512 (2026-12-24/25): a cut through the centre of the keyway's round end takes both floor
edges, seen as points; the cutting line reaches 18 mm past the outline of its view and its
letters stand 8 to 16 mm outside it; NX writes no name over the section. A keyway with square
ends has no point to cut through and is named without a cut.
"""

from __future__ import annotations

import contextlib
import math
from collections.abc import Callable, Collection, Sequence
from typing import Any

from nx_mcp.domains.drawing import placing
from nx_mcp.domains.drawing.undrawn import _chamfer
from nx_mcp.kit import bodies, facts, features, geom, select

SAME = 1e-3  # part units
SQUARE = 1e-6
MAX_STEPS = 8  # bore diameters of one section
LABEL = 14.0  # mm over a section view: its name
CUT_LINE = 22.0  # mm outside a view: past the ends and letters of a cutting line
LETTER_AT = (32.5, 40.5)  # mm from the cutting line to its letters, with a little air
ARROW_LONG = 25.0
ARROW = 40.0  # mm from the cutting line to the far side of its letters
LENGTHWISE = 10.0  # mm more under a shaft: its keyway's length and place
LETTERS = "ABCDEFGHJKLMNPRSTUVWXYZ"  # NX leaves out I, O and Q


def _along(a, b) -> bool:
    return abs(geom.dot(a, b)) >= 1 - SQUARE


def _square(a, b) -> bool:
    return abs(geom.dot(a, b)) <= SQUARE


def _data(tx, face) -> tuple[int, list[float], list[float], float, float]:
    data = tx.uf.Modeling.AskFaceData(face.Tag)
    point, way = ([float(v) for v in data[i]] for i in (1, 2))
    return int(data[0]), point, geom.unit(way), float(data[4]), float(data[6])


def _beside(edge, face):
    """The other face of ``edge``."""
    return next((f for f in edge.GetFaces() if int(f.Tag) != int(face.Tag)), None)


def _keyway(tx, floor) -> dict[str, Any] | None:
    """The keyway whose floor this plane is, else None."""
    code, at, normal, *_ = _data(tx, floor)
    if code != select.FACE_PLANE:
        return None
    walls, ends = [], []
    for edge in floor.GetEdges():
        found, wall = facts.edge(tx, edge), _beside(edge, floor)
        if found["kind"] == "arc" and not found.get("closed"):
            ends.append(found["center"])
        elif found["kind"] == "line" and wall is not None:
            kind, _point, way, *_ = _data(tx, wall)
            if kind == select.FACE_PLANE and _square(way, normal):
                run = geom.unit(geom.sub(found["end"], found["start"]))
                walls.append((edge, wall, found["start"], run))
    for i, (first, wall, start, run) in enumerate(walls):
        for second, _wall, other, way in walls[i + 1 :]:
            side = geom.cross(run, normal)
            width = abs(geom.dot(geom.sub(other, start), side))
            if not _along(run, way) or width <= SAME:
                continue
            for edge in wall.GetEdges():
                shaft = _beside(edge, wall)
                if shaft is None:
                    continue
                kind, point, axis, radius, sense = _data(tx, shaft)
                if kind != select.FACE_CYLINDER or sense < 0 or not _along(axis, run):
                    continue
                high = geom.dot(geom.sub(at, point), normal)
                if not SAME < high < radius - SAME:
                    continue
                # A key sits in the middle of its shaft: anything else is a pocket.
                middle = geom.scale(geom.add(start, other), 0.5)
                if abs(geom.dot(geom.sub(middle, point), side)) > SAME:
                    continue
                round_ = [e for e in floor.GetEdges()
                          if facts.edge(tx, e)["kind"] == "arc"]  # fmt: skip
                return {
                    "kind": "keyway",
                    "width": round(width, 4),
                    "depth": round(radius - high, 4),
                    "diameter": round(2 * radius, 4),
                    "axis": [round(v, 6) for v in axis],
                    "opens": [round(v, 6) for v in normal],
                    "edges": [tx.ref(e, "edge")["id"] for e in (first, second)],
                    "outline": _outline(tx, floor),
                    "places": _place(tx, shaft, axis, round_),
                    **_rim(tx, shaft),
                    **_cut(ends, axis),
                    **({"length": round(math.dist(*ends) + width, 4)} if len(ends) == 2 else {}),
                }
    return None


def _outline(tx, floor) -> list[str]:
    """The edges of a keyway: of its floor and the walls around it."""
    walls = [f for f in (_beside(e, floor) for e in floor.GetEdges()) if f is not None]
    edges = {int(e.Tag): e for f in (floor, *walls) for e in f.GetEdges()}
    return [tx.ref(e, "edge")["id"] for e in edges.values()]


def _place(tx, shaft, axis, ends) -> list[dict[str, Any]]:
    """What a keyway's length and place are dimensioned with: its round ``ends`` (the one
    nearer to the shoulder first) and the end of the shaft's step nearest to them."""
    if len(ends) != 2:
        return []
    found = [facts.edge(tx, e) for e in ends]
    apart = geom.unit(geom.sub(found[1]["center"], found[0]["center"]))
    tops = [geom.add(f["center"], geom.scale(apart, s * f["radius"]))
            for f, s in zip(found, (-1, 1), strict=True)]  # fmt: skip
    shoulders = []
    for edge in shaft.GetEdges():
        with contextlib.suppress(Exception):  # an edge NX cannot evaluate
            edge = _end_face_edge(tx, edge, shaft)
            rim = facts.edge(tx, edge)
            if rim.get("closed"):
                away = [abs(geom.dot(geom.sub(t, rim["center"]), axis)) for t in tops]
                shoulders.append((min(away), away, edge, rim["center"]))
    row: dict[str, Any] = {"length": round(math.dist(*tops), 4)}
    order = [0, 1]
    if shoulders:
        gap, away, edge, at = min(shoulders, key=lambda s: s[0])
        order.sort(key=lambda i: away[i])
        row.update(shoulder=tx.ref(edge, "edge")["id"], shoulder_at=_rounded(at),
                   distance=round(gap, 4))  # fmt: skip
    row["ends"] = [tx.ref(ends[i], "edge")["id"] for i in order]
    row["at"] = [_rounded(tops[i]) for i in order]
    return [row]


def _end_face_edge(tx, edge, shaft):
    """``edge`` of the shaft, or past a chamfer there the edge of the end face."""
    cone = _beside(edge, shaft)
    if cone is None or _data(tx, cone)[0] != select.FACE_CONE or _chamfer(tx, cone) is None:
        return edge
    return next(e for e in cone.GetEdges() if int(e.Tag) != int(edge.Tag))


def _rounded(point) -> list[float]:
    return [round(float(v), 6) for v in point]


def _cut(ends: Sequence[Sequence[float]], axis) -> dict[str, Any]:
    """The round end the section is cut through and the way to it from the middle;
    ``other_cut``: the same through the other end."""
    if len(ends) != 2:
        return {}

    def through(a, b):
        way = geom.scale(axis, 1.0 if geom.dot(geom.sub(a, b), axis) > 0 else -1.0)
        return {"center": [round(float(v), 6) for v in a], "toward": [round(v, 6) for v in way]}

    a, b = ends
    return {**through(a, b), "other_cut": through(b, a)}


def _rim(tx, shaft) -> dict[str, Any]:
    """A full edge of the shaft, to dimension to its far side, and its centre."""
    for edge in shaft.GetEdges():
        with contextlib.suppress(Exception):  # an edge NX cannot evaluate
            found = facts.edge(tx, edge)
            if found.get("closed"):
                at = [round(float(v), 6) for v in found["center"]]
                return {"rim": tx.ref(edge, "edge")["id"], "rim_at": at}
    return {}


def keyways(tx) -> list[dict[str, Any]]:
    """The keyways of the work part's shafts, equal ones once with their ``count``."""
    out: dict[tuple, dict[str, Any]] = {}
    for face in _faces(tx):
        found = None
        with contextlib.suppress(Exception):  # geometry NX cannot evaluate
            found = _keyway(tx, face)
        if found is None:
            continue
        key = tuple(round(found[k], 3) for k in ("width", "depth", "diameter"))
        if key in out:
            out[key]["count"] += 1
            for name in ("places", "outline"):
                out[key][name] += [{**p, "opens": found["opens"]} if name == "places" else p
                                   for p in found[name]]  # fmt: skip
        else:
            out[key] = {**found, "count": 1}
    return list(out.values())


def opening(rows: Sequence[dict]) -> Sequence[float] | None:
    """The way out of the first keyway among the sections, for the view that shows it."""
    return next((r["opens"] for r in rows if r["kind"] == "keyway"), None)


def _faces(tx):
    for body in bodies.scope(tx, "part"):
        if getattr(body, "IsSolidBody", True) and hasattr(body, "GetFaces"):
            tx.checkpoint()
            yield from body.GetFaces()


def _threaded(tx) -> set[int]:
    tags: set[int] = set()
    for feature in getattr(tx.part, "Features", None) or []:
        if features.is_thread(feature):
            with contextlib.suppress(Exception):  # a feature without an edge listing
                tags |= {int(e.Tag) for e in feature.GetEdges()}
    return tags


class _Rounds:
    """The full cylinders of the part and the full circles on the axis of its largest."""

    def __init__(self, tx, threaded: Collection[int] = ()):
        self.tx = tx
        self.cylinders: list[tuple[Any, list[float], list[float], float, bool, list]] = []
        self.circles: list[tuple[Any, dict]] = []  # every full circle once
        seen: set[int] = set()
        for face in _faces(tx):
            with contextlib.suppress(Exception):  # geometry NX cannot evaluate
                code, point, axis, radius, sense = _data(tx, face)
                rims = [(e, facts.edge(tx, e)) for e in face.GetEdges()]
                rims = [(e, f) for e, f in rims if f.get("closed")]
                for e, f in rims:
                    if int(e.Tag) not in seen:
                        seen.add(int(e.Tag))
                        self.circles.append((e, f))
                core = any(int(e.Tag) in threaded for e, _f in rims)
                if code == select.FACE_CYLINDER and rims and not core:
                    self.cylinders.append((face, point, axis, radius, sense < 0, rims))
        outside = [c for c in self.cylinders if not c[4]]
        self.main = max(outside, key=lambda c: c[3], default=None)

    def on_axis(self, point) -> bool:
        assert self.main is not None
        off = geom.sub(point, self.main[1])
        along = geom.dot(off, self.main[2])
        return math.sqrt(max(0.0, geom.dot(off, off) - along * along)) <= SAME

    def _opens(self, edge) -> bool:
        """Whether a bore (or its chamfer) starts at this edge."""
        for face in edge.GetFaces():
            code, *_, sense = _data(self.tx, face)
            if sense < 0 and code in (select.FACE_CYLINDER, select.FACE_CONE):
                return True
        return False

    def _chamfered(self, edge) -> bool:
        return any(
            _data(self.tx, f)[0] == select.FACE_CONE and _chamfer(self.tx, f) is not None
            for f in edge.GetFaces()
        )

    def bores(self) -> dict[str, Any] | None:
        """The bores on the main axis with the lengths that place their steps."""
        if self.main is None:
            return None
        axis = self.main[2]
        inside = [c for c in self.cylinders if c[4] and _along(c[2], axis) and self.on_axis(c[1])]
        ends = [(geom.dot(f["center"], axis), e) for e, f in self.circles
                if self.on_axis(f["center"])]  # fmt: skip
        if not inside or len(ends) < 2:
            return None
        low, high = min(t for t, _e in ends), max(t for t, _e in ends)
        middle = (low + high) / 2
        mouths = [(t, e) for t, e in ends if min(t - low, high - t) <= SAME and self._opens(e)]
        ref = lambda edge: self.tx.ref(edge, "edge")["id"]  # noqa: E731
        steps: dict[tuple[float, bool], dict] = {}
        inner: dict[float, Any] = {}
        for *_rest, radius, _in, rims in inside:
            at = [(geom.dot(f["center"], axis), e) for e, f in rims]
            t, edge = max(at, key=lambda p: abs(p[0] - middle))
            key = round(2 * radius, 4), t >= middle
            steps.setdefault(key, {"diameter": key[0], "edge": ref(edge),
                                   "at": round(t - middle, 4)})  # fmt: skip
            for t, edge in at:
                if min(t - low, high - t) > SAME and not self._chamfered(edge):
                    inner.setdefault(round(t, 3), (t, edge))
        lengths = []
        for t, edge in inner.values():
            if mouths:
                away = [abs(m[0] - t) for m in mouths]
                start, mouth = mouths[away.index(min(away))]
                lengths.append({"first": ref(mouth), "second": ref(edge),
                                "from": round(start - middle, 4), "to": round(t - middle, 4)})  # fmt: skip
        rows = sorted(steps.values(), key=lambda s: s["diameter"])[:MAX_STEPS]
        center = inside[0][5][0][1]["center"]
        return {
            "kind": "bore",
            "diameter": round(2 * self.main[3], 4),
            "axis": [round(v, 6) for v in axis],
            "center": [round(float(v), 6) for v in center],
            "length": round(high - low, 4),
            "steps": rows,
            "lengths": sorted(lengths, key=lambda r: abs(r["to"] - r["from"])),
        }


def read(tx, turned: bool) -> list[dict[str, Any]]:
    """The sections the work part needs. ``turned``: one long round, drawn from the side
    only, so its bores show in no other view."""
    bore = _Rounds(tx, _threaded(tx)).bores() if turned else None
    return ([bore] if bore else []) + keyways(tx)


# ---- planning on the sheet (NX-free) -----------------------------------------------------------

Axes = Sequence[Sequence[float]]


def _on_sheet(way: Sequence[float], axes: Axes | None) -> list[float] | None:
    """A model direction on the sheet of a view (``axes``: its right and up) when it lies
    along the sheet's horizontal or vertical there, else None."""
    if not axes:
        return None
    x, y = (round(geom.dot(way, a), 5) + 0.0 for a in axes)
    if sorted((abs(x), abs(y))) != [0.0, 1.0]:
        return None
    return [x, y]


def cut_of(
    row: dict, views: Sequence[tuple[str, Axes | None]], first_angle: bool = True
) -> tuple[str, list[float]] | None:
    """``(parent view, arrow)`` of the section; ``views``: ``(id, sheet axes)`` of the flat
    views. None when none shows the shaft level or upright, or there is no point to cut
    through. Along a bore the arrows point so the section belongs under its view."""
    if "center" not in row:
        return None
    for ref, axes in views:
        if row["kind"] == "keyway":
            arrow = _on_sheet(row["toward"], axes)
            if arrow is not None:
                return ref, arrow
        elif (_on_sheet(row["axis"], axes) or (0, 1))[0]:  # level
            return ref, [0.0, -1.0 if first_angle else 1.0]
    return None


def clearest(
    row: dict, axes: Axes | None, edges: Sequence[dict], view: placing.ViewPlan, scale: float
) -> dict:
    """``row`` cut through the end of its keyway where the fewest extension lines of the
    ``view`` run through the letters and arrows of the cutting line. ``edges``: its
    nx_list_view_edges rows, with the shaft's rim among them."""
    rim = next((e for e in edges if e["id"] == row.get("rim") and "center" in e), None)
    if rim is None or "rim_at" not in row or "other_cut" not in row:
        return row

    def met(option: dict) -> int:
        arrow = _on_sheet(option["toward"], axes)
        along = _on_sheet(row["axis"], axes)
        if arrow is None or along is None:
            return 0
        k = 0 if arrow[0] else 1
        off = geom.dot(geom.sub(option["center"], row["rim_at"]), row["axis"])
        # Both lie on the shaft's axis line on the sheet: how far the cut is from the rim.
        cut = rim["center"][k] + view.moved[k] + off * along[k] * scale
        ends = {round(v, 3) for n in view.lines if n.side in gaps(arrow)
                for v in (n.low, n.high)}  # fmt: skip
        tail = [(cut - v) * arrow[k] for v in ends]  # from the line to the arrows' far end
        return sum(4 if LETTER_AT[0] <= v <= LETTER_AT[1] else 0 <= v <= ARROW_LONG for v in tail)

    return min((row, {**row, **row["other_cut"]}), key=met)


def lengthwise(
    row: dict, axes: Axes | None, edges: Sequence[dict], view: placing.ViewPlan, scale: float,
    wants: list[dict],
) -> int:  # fmt: skip
    """Add the length of each keyway the ``view`` looks into and its distance from the
    nearest shoulder to the ``view``'s dimensions; how many keyways it did."""
    rim = next((e for e in edges if e["id"] == row.get("rim") and "center" in e), None)
    along = _on_sheet(row["axis"], axes)
    if not axes or rim is None or along is None or "rim_at" not in row:
        return 0
    k = 0 if along[0] else 1
    done = 0

    def at(point) -> float:
        off = geom.dot(geom.sub(point, row["rim_at"]), row["axis"])
        return rim["center"][k] + view.moved[k] + off * along[k] * scale

    for place in row.get("places") or []:
        if geom.dot(place.get("opens", row["opens"]), geom.cross(*axes)) < 1 - SQUARE:
            continue
        call = {"view": view.view, "kind": "linear", "far_side": True,
                "orientation": ("horizontal", "vertical")[k]}  # fmt: skip
        side = ("bottom", "right")[k]
        near, far = place["at"]
        low, high = sorted((at(near), at(far)))
        ends = {"first": place["ends"][0], "second": place["ends"][1]}
        _line(view, {**call, **ends}, side, low, high, place["length"], wants,
                  feature="keyway")  # fmt: skip
        if place.get("distance", 0.0) > SAME:
            low, high = sorted((at(place["shoulder_at"]), at(near)))
            ends = {"first": place["shoulder"], "second": place["ends"][0]}
            _line(view, {**call, **ends}, side, low, high, place["distance"], wants,
                      feature="keyway")  # fmt: skip
        done += 1
    return done


def gaps(arrow: Sequence[float]) -> dict[str, float]:
    """How far out the dimensions of the cut view start: past the cutting line's ends."""
    return dict.fromkeys(("top", "bottom") if arrow[0] else ("left", "right"), CUT_LINE)


def room(row: dict, scale: float) -> tuple[float, float]:
    """Width and height a section with its dimensions and name takes on the sheet."""
    across = row["diameter"] * scale
    side = placing.FIRST + placing.TEXT_HEIGHT + 4.0
    if row["kind"] == "keyway":
        return across + 2 * side, across + 2 * side + LABEL
    wide = side + placing.TOLERANCE_STEP * (len(row["steps"]) - 1)
    high = side + placing.STEP * max(0, len(row["lengths"]) - 1)
    return row["length"] * scale + 2 * wide, across + high + placing.FIRST + LABEL


def rooms(rows: Sequence[dict], unit: float) -> Callable[[float], list[tuple[float, float]]]:
    """Per drawing scale the :func:`room` of each section (``unit``: mm per part unit)."""

    def needed(scale: float) -> list[tuple[float, float]]:
        out = []
        for row in (r for r in rows if "center" in r):
            w, h = room(row, scale * unit)
            out.append((w, h + (LENGTHWISE if row.get("places") else 0.0)))
        return out

    return needed


def spot(row: dict, area: Sequence[float], scale: float) -> list[float]:
    """The middle of a section view in the ``area`` (its :func:`room`) kept for it."""
    x = (area[0] + area[2]) / 2
    if row["kind"] == "keyway":
        return [x, (area[1] + area[3] - LABEL) / 2]
    return [x, area[3] - LABEL - placing.FIRST / 2 - row["diameter"] / 2 * scale]


def name_of(number: int) -> str:
    """``A-A`` for the first section of a part."""
    letter = LETTERS[number % len(LETTERS)]
    return f"{letter}-{letter}"


def letters(rows: Sequence[dict], arrow: Sequence[float]) -> list[list[float]]:
    """The boxes a cutting line's letters and arrows take. ``rows``: annotation rows."""
    out = []
    for row in rows:
        box = row["details"].get("bounds")
        if box and any("SX_SEG_" in str(t) for t in row["details"].get("text") or []):
            x, y = (a * (ARROW - 8.0) for a in arrow)
            out.append([min(box[0], box[0] + x), min(box[1], box[1] + y),
                        max(box[2], box[2] + x), max(box[3], box[3] + y)])  # fmt: skip
    return out


def plan(row: dict, view: str, axes: Axes | None, center: Sequence[float], scale: float,
         wants: list[dict]) -> placing.ViewPlan | None:  # fmt: skip
    """The dimensions of a section view whose border stands around ``center``; None when it
    does not show the sizes level or upright."""
    half = row["diameter"] / 2 * scale
    way = _on_sheet(row["opens" if row["kind"] == "keyway" else "axis"], axes)
    if way is None:
        return None
    if row["kind"] == "keyway":
        box = [center[0] - half, center[1] - half, center[0] + half, center[1] + half]
        out = placing.ViewPlan(view, box)
        _across(out, row, way, center, scale, wants)
        return out
    if not way[0]:
        return None
    long = row["length"] / 2 * scale
    out = placing.ViewPlan(
        view, [center[0] - long, center[1] - half, center[0] + long, center[1] + half]
    )
    for step in row["steps"]:
        at = step["diameter"] / 2 * scale
        after = step["at"] * way[0] >= 0
        call = {"view": view, "kind": "diameter", "first": step["edge"]}
        _line(out, call, "right" if after else "left", center[1] - at, center[1] + at,
              step["diameter"], wants, "⌀", "bore")  # fmt: skip
    for length in row["lengths"]:
        a, b = sorted(center[0] + length[k] * way[0] * scale for k in ("from", "to"))
        call = {"view": view, "kind": "linear", "orientation": "horizontal",
                "first": length["first"], "second": length["second"]}  # fmt: skip
        _line(out, call, "bottom", a, b, abs(length["to"] - length["from"]), wants)
    return out


def _across(out, row, way, center, scale, wants) -> None:
    """A keyway's width over its opening and the size from its floor to the far side."""
    k = 0 if way[1] else 1  # the sheet axis across the opening
    names = (("left", "right"), ("bottom", "top"))
    wide = row["width"] / 2 * scale
    first, second = row["edges"]
    turn = ("horizontal", "vertical")
    call = {"view": out.view, "kind": "linear", "orientation": turn[k],
            "first": first, "second": second}  # fmt: skip
    _line(out, call, names[1 - k][way[1 - k] > 0], center[k] - wide, center[k] + wide,
          row["width"], wants)  # fmt: skip
    if "rim" not in row:
        return
    floor = (row["diameter"] / 2 - row["depth"]) * scale * way[1 - k]
    far = -row["diameter"] / 2 * scale * way[1 - k]
    low, high = sorted(center[1 - k] + v for v in (floor, far))
    call = {"view": out.view, "kind": "linear", "orientation": turn[1 - k],
            "first": first, "second": row["rim"], "far_side": True}  # fmt: skip
    _line(out, call, names[k][1], low, high, row["diameter"] - row["depth"], wants)


def _line(out, call, side, low, high, value, wants, sign="", feature="") -> None:
    kind = "diameter" if sign else "length"
    want = placing._wanted(kind, value, feature, wants)
    length, two, display = placing._text(value, sign, want, high - low)
    out.lines.append(placing.Line(call, side, low, high, length, wide=two, feature=feature,
                                  display=display))  # fmt: skip
