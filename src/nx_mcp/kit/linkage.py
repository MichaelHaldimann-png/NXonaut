"""Moving a linkage by computation: where the parts that constraints tie to a driven group
go when the group moves.

NX 2512 does not solve a closed loop (a four-bar linkage) in one network, not even from a
pose that meets every constraint, and one component after the other leaves the last joint
open. So the constraints are read once as geometry (``read``, ``links``) and the followers'
poses computed (``closing.settle``), in small steps from the last pose, so the linkage keeps
its way of assembly; NX only places the components.

    ties = linkage.ties(tx, constraints, poses, group)      # None: one NX has to solve itself
    chain = linkage.Chain(ties, group, followers, poses, target)
    missed = chain.go(value)                                # the constraints not met there
    chain.poses                                             # every component's pose
"""

from __future__ import annotations

import contextlib
import math
from collections.abc import Callable, Hashable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from nx_mcp.kit import closing, facts, geom, placing, positioning, select
from nx_mcp.kit import pose as kpose
from nx_mcp.kit.placing import Geo, Link, Pose

MISS = 1e-4  # part units and radians a constraint may be missed by
TURN = 5.0  # degrees the group turns in one step, at most
SHIFT = 0.05  # and how far it shifts, of the linkage's size


def local(pose: Pose, kind: str, point, direction) -> Geo:
    """Assembly-space geometry in the coordinates of the component at ``pose``."""
    t, r = kpose.inverse(pose)
    return Geo(
        kind, tuple(geom.add(geom.matvec(r, point), t)), tuple(geom.matvec(r, direction))
    )  # fmt: skip


def read(tx, obj, pose: Pose) -> Geo:
    """The face or edge ``obj`` of the component at ``pose``; kind ``other`` when it is no
    plane, axis or circle."""
    if tx.kind_of(obj) == "edge":
        row = facts.edge(tx, obj)
        if row["kind"] == "arc" and row["normal"] is not None:
            return local(pose, "circle", row["center"], geom.unit(row["normal"]))
        if row["kind"] == "line":
            return local(pose, "axis", row["start"],
                         geom.unit(geom.sub(row["end"], row["start"])))  # fmt: skip
        return local(pose, "other", row["start"], [0.0, 0.0, 1.0])
    code, point, direction = select.face_data(tx, obj)
    kinds = {select.FACE_PLANE: "plane", select.FACE_CYLINDER: "axis", select.FACE_CONE: "axis"}
    if code not in kinds:
        return local(pose, "other", point, [0.0, 0.0, 1.0])
    return local(pose, kinds[code], point, geom.unit(direction))


@dataclass
class Tie:
    """One constraint of the assembly and the links that say the same."""

    constraint: Any
    links: list[Link]


def ties(tx, constraints: Sequence, poses: Mapping[Any, Pose], group: Sequence[int]):
    """The ``Tie`` of each constraint, or None when one has no computed form (a tangent
    touch, a centre constraint, an angle between followers) or does not hold at ``poses``."""
    out = []
    for c in constraints:
        found = None
        with contextlib.suppress(Exception):  # geometry NX does not answer for
            found = _links(tx, c, poses, set(group))
        if found is None or _missed(found, poses):
            return None
        out.append(Tie(c, found))
    return out


def _links(tx, constraint, poses, group) -> list[Link] | None:
    kind = positioning.kind_name(tx, constraint)
    sides = []
    for ref in constraint.GetReferences():
        owner = ref.GetMovableObject()
        if owner is None or int(owner.Tag) not in poses:
            return None
        sides.append((int(owner.Tag), ref.GetGeometry()))
    if len(sides) != 2:
        return None
    (a, first), (b, second) = sides
    if kind == "bond":
        return _frozen(a, b, poses)
    if any(tx.kind_of(obj) not in ("face", "edge") for obj in (first, second)):
        return None
    ga, gb = read(tx, first, poses[a]), read(tx, second, poses[b])
    return from_geometry(kind, a, ga, b, gb, poses, driven=not {a, b}.isdisjoint(group))


def from_geometry(kind, a, ga: Geo, b, gb: Geo, poses, *, driven=False) -> list[Link] | None:
    """The links of a constraint NX calls ``kind`` that holds at ``poses``: signs and
    alignments NX inferred are taken from there. None when it has no computed form."""
    kinds = {ga.kind, gb.kind}
    (pa, da), (pb, db) = placing.world(poses[a], ga), placing.world(poses[b], gb)
    way = "same" if geom.dot(da, db) > 0 else "opposite"
    if "other" in kinds:
        return None
    if kind in ("touch", "align", "distance") and kinds == {"plane"}:
        value = -geom.dot(geom.sub(pb, pa), db) if kind == "distance" else None
        return [Link(a, b, "distance" if value is not None else "touch", (ga,), (gb,), way, value)]
    if kind == "concentric" and kinds == {"circle"}:
        return [Link(a, b, "concentric", (ga,), (gb,), way)]
    if kind in ("touch", "align", "fit", "align_lock") and "plane" not in kinds:
        joined = [Link(a, b, "align", (ga,), (gb,), way)]
        if kind == "align_lock":  # the turn about the axis is held too
            joined += _parallel(a, b, poses, geom.frame_from_normal(da)[0])
        return joined
    if kind == "parallel":
        return [Link(a, b, "parallel", (ga,), (gb,), way)]
    if kind in ("angle", "perpendicular") and driven:
        # It either stays as it is or stops the group; ``_missed`` compares the directions.
        return [Link(a, b, "angle", (ga,), (gb,), value=geom.dot(da, db))]
    return None


def _parallel(a, b, poses, direction) -> list[Link]:
    """The direction stays the same for both components."""
    ga, gb = (local(poses[key], "plane", poses[key][0], direction) for key in (a, b))
    return [Link(a, b, "parallel", (ga,), (gb,), "same")]


def _frozen(a, b, poses) -> list[Link]:
    x, _y, z = geom.frame_from_normal([0.0, 0.0, 1.0])
    ga, gb = (local(poses[key], "circle", poses[a][0], z) for key in (a, b))
    return [Link(a, b, "concentric", (ga,), (gb,), "same"), *_parallel(a, b, poses, x)]


def _missed(links: Sequence[Link], poses) -> bool:
    for link in links:
        a, b = poses[link.a], poses[link.b]
        if link.type == "angle":
            da, db = placing.world(a, link.ga[0])[1], placing.world(b, link.gb[0])[1]
            if abs(geom.dot(da, db) - float(link.value or 0.0)) > MISS:
                return True
        elif max(placing.gap(link, a, b)) > MISS:
            return True
    return False


class Chain:
    """The linkage behind a driven group. ``target(key, value)`` is a group member's pose at
    ``value``; ``poses`` those at the start, value 0."""

    def __init__(self, ties: Sequence[Tie], group: Sequence[Hashable],
                 followers: Sequence[Hashable], poses: Mapping[Any, Pose],
                 target: Callable[[Any, float], Pose]):  # fmt: skip
        self.ties = ties
        self.group = group
        self.followers = followers
        self.poses = dict(poses)
        self.value = 0.0
        self.target = target
        self.links = [k for tie in ties for k in tie.links if k.type != "angle"]
        self.size = closing.extent(self.links) if self.links else 1.0
        self._before: tuple[float, dict] | None = None

    @staticmethod
    def fits(ties: Sequence[Tie], followers: Sequence[Hashable]) -> bool:
        """Whether the computation is quick enough for the linkage."""
        links = [k for tie in ties for k in tie.links]
        return all(len(g) <= closing.MOST for g in closing.groups(followers, links))

    def restart(self, value: float, poses: Mapping[Any, Pose]) -> None:
        """Go on from ``poses``, known to hold at ``value``."""
        self.value, self.poses, self._before = value, dict(poses), None

    def go(self, value: float) -> list:
        """Move to ``value``: the constraints not met there (then nothing moved)."""
        steps = self._steps(value)
        start, by = self.value, (value - self.value) / steps
        poses, before = self.poses, self._before
        for i in range(1, steps + 1):
            tried = dict(poses)
            if before is not None and abs(before[0] - by) <= 1e-6 * abs(by):
                # Going on as before keeps the way of assembly through a dead point.
                for key in self.followers:
                    tried[key] = _onward(before[1][key], poses[key])
            for key in self.group:
                tried[key] = self.target(key, start + by * i)
            now = closing.settle(tried, self.followers, self.links)
            missed = [tie.constraint for tie in self.ties if _missed(tie.links, now)]
            if missed:
                return missed
            before, poses = (by, poses), now
        self.value, self.poses, self._before = value, poses, before
        return []

    def _steps(self, value: float) -> int:
        most = 0.0
        for key in self.group:
            (t0, r0), (t1, r1) = self.target(key, self.value), self.target(key, value)
            most = max(most, geom.dist(t0, t1) / (SHIFT * self.size))
            if r0 != r1:  # a turn: the value is its angle
                most = max(most, abs(value - self.value) / TURN)
        return max(1, math.ceil(most - 1e-9))


def _onward(before: Pose, now: Pose) -> Pose:
    """``now`` moved on by the motion from ``before``."""
    r = geom.matmul(geom.matmul(now[1], geom.transpose(before[1])), now[1])
    # Squared up again: the rounding of this product would double at every step.
    x = geom.unit(r[0])
    z = geom.unit(geom.cross(x, r[1]))
    return geom.add(now[0], geom.sub(now[0], before[0])), [x, geom.cross(z, x), z]


__all__ = ["Chain", "Tie", "from_geometry", "local", "read", "ties"]
