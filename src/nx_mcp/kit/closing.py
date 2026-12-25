"""Closing kinematic loops (NX-free): ``placing.place`` puts one component after the other,
so the last joint of a linkage whose parts tie back to the frame stays open.

``close_loops`` moves the components of such a group together until every link is met: damped
least squares (Levenberg-Marquardt) on the links' distances and directions, starting at the
placed poses. Each component may shift and turn; the damping keeps freedom the links leave
where it is, so a mechanism stays near its start. At a dead point (all bars in one line) no
small motion closes the loop, so it tries again from slightly turned poses.
"""

from __future__ import annotations

import math
import random
from collections.abc import Hashable, Mapping, Sequence

from nx_mcp.kit import geom
from nx_mcp.kit import pose as kpose
from nx_mcp.kit.placing import Link, Pose, gap, middle, sense

MOST = 20  # components of one group; NX closes larger ones itself
MET = 1e-6  # part units and radians
ROUNDS = 60
TRIES = 8
TURN = 25.0  # degrees a try turns the components by, at most
STEP = 1e-6


def _residual(link: Link, a: Pose, b: Pose, size: float) -> list[float]:
    """Smooth in the poses and zero when ``link`` is met; directions count ``size``."""
    (pa, _da), (pb, db) = middle(a, link.ga), middle(b, link.gb)
    delta = geom.sub(pb, pa)
    kinds = {link.ga[0].kind, link.gb[0].kind}
    out: list[float] = []
    if link.type == "concentric":
        out += delta
    elif link.type in ("touch", "align", "distance") and kinds == {"plane"}:
        offset = float(link.value or 0.0) if link.type == "distance" else 0.0
        out.append(geom.dot(delta, db) + offset)
    elif link.type in ("align", "align_lock", "fit") and "plane" not in kinds:
        out += geom.cross(delta, db)
    if sense(link) is not None:
        da = geom.matvec(a[1], link.ga[0].direction)
        out += geom.scale(geom.cross(da, geom.matvec(b[1], link.gb[0].direction)), size)
    return out


def _moved(pose: Pose, by: Sequence[float], size: float) -> Pose:
    """``pose`` shifted by ``by[:3]`` and turned in place by the vector ``by[3:] / size``."""
    turn = geom.norm(by[3:])
    r = pose[1]
    if turn > 1e-9 * size:  # below it nothing turns, and an axis has no direction
        r = geom.matmul(kpose.axis_rotation(list(by[3:]), math.degrees(turn / size)), r)
    return geom.add(pose[0], by[:3]), r


def _solve(rows: list[list[float]], right: list[float]) -> list[float] | None:
    """The solution of a symmetric positive definite system (Cholesky)."""
    n = len(rows)
    low = [[0.0] * n for _ in range(n)]
    for i in range(n):
        for j in range(i + 1):
            total = rows[i][j] - sum(p * q for p, q in zip(low[i][:j], low[j][:j], strict=True))
            if i == j:
                if total <= 0.0:
                    return None
                low[i][i] = math.sqrt(total)
            else:
                low[i][j] = total / low[j][j]
    y: list[float] = []
    for i in range(n):
        y.append((right[i] - sum(low[i][j] * y[j] for j in range(i))) / low[i][i])
    x = [0.0] * n
    for i in reversed(range(n)):
        x[i] = (y[i] - sum(low[j][i] * x[j] for j in range(i + 1, n))) / low[i][i]
    return x


def _descend(poses: dict, keys: list, links: list[Link], size: float) -> dict:
    """The poses after the least squares descent from ``poses``."""
    column = {key: 6 * i for i, key in enumerate(keys)}
    n = 6 * len(keys)

    def misses(at) -> list[list[float]]:
        return [_residual(k, at[k.a], at[k.b], size) for k in links]

    now = misses(poses)
    cost = sum(v * v for row in now for v in row)
    damping = 1e-3
    for _ in range(ROUNDS):
        if cost < (1e-3 * MET) ** 2:
            break
        normal = [[0.0] * n for _ in range(n)]
        slope = [0.0] * n
        for link, row in zip(links, now, strict=True):
            found: list[tuple[int, list[float]]] = []
            for key in {link.a, link.b} & column.keys():
                for d in range(6):
                    by = [STEP * size if i == d else 0.0 for i in range(6)]
                    near = {link.a: poses[link.a], link.b: poses[link.b]}
                    near[key] = _moved(poses[key], by, size)
                    other = _residual(link, near[link.a], near[link.b], size)
                    found.append((column[key] + d, [(v - w) / (STEP * size)
                                                    for v, w in zip(other, row, strict=True)]))  # fmt: skip
            for i, p in found:
                slope[i] -= _product(p, row)
                for j, q in found:
                    normal[i][j] += _product(p, q)
        better = False
        for _attempt in range(8):
            damped = [
                [v + (damping if i == j else 0.0) for j, v in enumerate(line)]
                for i, line in enumerate(normal)
            ]
            step = _solve(damped, slope)
            if step is not None:
                tried = dict(poses)
                for key, at in column.items():
                    tried[key] = _moved(poses[key], step[at : at + 6], size)
                then = misses(tried)
                total = sum(v * v for row in then for v in row)
                if total < cost:
                    better = total < cost * (1 - 1e-4)
                    poses, now, cost = tried, then, total
                    damping = max(damping / 10, 1e-9)
                    break
            damping *= 10
        if not better:
            break
    return poses


def _product(p: Sequence[float], q: Sequence[float]) -> float:
    return sum(a * b for a, b in zip(p, q, strict=True))


def groups(movable: Sequence[Hashable], links: Sequence[Link]) -> list[set]:
    """The movable components that links tie together."""
    out = [{key} for key in movable]
    for link in links:
        tied = [g for g in out if link.a in g or link.b in g]
        if len(tied) == 2:
            out.remove(tied[1])
            tied[0] |= tied[1]
    return out


def settle(poses: Mapping[Hashable, Pose], movable: Sequence[Hashable], links: Sequence[Link]):
    """``poses`` with ``movable`` at the nearest poses that meet ``links``, or, where they
    cannot be met, as near to that as they get (``gap`` tells). For small motions: unlike
    ``close_loops`` it never tries another way to assemble the linkage."""
    out = dict(poses)
    for group in groups(movable, links):
        mine = [k for k in links if (k.a in group or k.b in group) and k.ga and k.gb]
        if mine:
            out = _descend(out, [key for key in movable if key in group], mine, extent(mine))
    return out


def extent(links: Sequence[Link]) -> float:
    """The size of the parts ``links`` join: what one radian moves."""
    return max(1e-6, *(geom.norm(g.point) for k in links for g in (*k.ga, *k.gb)))


def close_loops(poses: Mapping[Hashable, Pose], movable: Sequence[Hashable], links: Sequence[Link]):
    """``poses`` with the open loops of ``links`` closed by moving ``movable`` components.
    A group that does not close (its links contradict each other) keeps its poses."""
    out = dict(poses)

    def met(at, mine) -> bool:
        return all(max(gap(k, at[k.a], at[k.b])) <= MET for k in mine)

    for group in groups(movable, [k for k in links if k.ga and k.gb]):
        mine = [k for k in links if (k.a in group or k.b in group) and k.ga and k.gb]
        if not mine or len(group) > MOST or met(out, mine):
            continue
        size = extent(mine)
        keys = [key for key in movable if key in group]
        rng = random.Random(1)
        for attempt in range(TRIES if len(keys) <= MOST // 2 else 2):
            start = dict(out)
            for key in keys if attempt else ():
                axis = _hinge(key, mine) or [rng.uniform(-1, 1) for _ in range(3)]
                angle = rng.uniform(-1, 1) * TURN * (1 + attempt / 2)
                t, r = start[key]
                turn = kpose.axis_rotation(geom.matvec(r, axis), angle)
                start[key] = (t, geom.matmul(turn, r))
            found = _descend(start, keys, mine, size)
            if met(found, mine):
                out = found
                break
    return out


def _hinge(key, links) -> list[float] | None:
    """An own axis the component may turn about: that of its first axial joint."""
    for link in links:
        for owner, geos in ((link.a, link.ga), (link.b, link.gb)):
            if owner == key and geos[0].kind in ("axis", "circle"):
                return list(geos[0].direction)
    return None
