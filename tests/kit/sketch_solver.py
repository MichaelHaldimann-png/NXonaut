"""A small 2D sketch solver for one-call sketches (``nx_create_sketch`` arguments).

It answers what the fake NX cannot: whether the constraints and dimensions fix the sketch
completely without one too many (a square system of full rank), and where the curves go when
the expressions behind the dimensions change. As NX does (live, 2026-12-25), it makes an arc
tangent to the curve it is drawn tangent to at a shared end, without a constraint for it.
"""

from __future__ import annotations

import math


def _curves(items):
    out = []
    for c in items:
        if c["type"] == "polyline":
            points = c["points"]
            out += [["line", *p, *q] for p, q in zip(points, [*points[1:], points[0]], strict=True)]
        elif c["type"] == "line":
            out.append(["line", *c["start"], *c["end"]])
        else:
            r = c.get("radius") or c["diameter"] / 2
            row = [c["type"], *c["center"], r]
            if c["type"] == "arc":
                assert 0 < c["end_angle"] - c["start_angle"] < 360, c
                row += [math.radians(c["start_angle"]), math.radians(c["end_angle"])]
            out.append(row)
    return out


class Sketch:
    def __init__(self, step: dict):
        self.step = step
        rows = _curves(step["curves"])
        self.kinds = [r[0] for r in rows]
        self.at, self.x = [], []
        for r in rows:
            self.at.append(len(self.x))
            self.x += [float(v) for v in r[1:]]
        ends = [(i, w) for i, k in enumerate(self.kinds) if k != "circle" for w in ("start", "end")]
        # Where three ends meet, two joints hold them.
        self.joints = []
        for n, b in enumerate(ends):
            for a in ends[:n]:
                if a[0] != b[0] and math.dist(self.point(*a), self.point(*b)) < 1e-6:
                    self.joints.append((a, b))
                    break
        self.drawn = list(self.x)
        self.smooth = [(a, b) for a, b in self.joints
                       if "arc" in (self.kinds[a[0]], self.kinds[b[0]])
                       and abs(self._bend(a, b, self.x)) < 1e-6]  # fmt: skip

    def _bend(self, a, b, x):
        """The sine of the angle between two curves at the end they share."""
        ways = []
        for i, which in (a, b):
            (u, v), (p, q) = self.point(i, "start", x), self.point(i, "end", x)
            du, dv = p - u, q - v
            if self.kinds[i] == "arc":
                (p, q), (u, v) = self.point(i, which, x), self.point(i, "center", x)
                du, dv = v - q, p - u
            size = math.hypot(du, dv)
            ways.append((du / size, dv / size))
        (a1, a2), (b1, b2) = ways
        return a1 * b2 - a2 * b1

    def point(self, i, which, x=None):
        x, k = self.x if x is None else x, self.at[i]
        if self.kinds[i] == "line":
            return (x[k], x[k + 1]) if which == "start" else (x[k + 2], x[k + 3])
        if which == "center":
            return x[k], x[k + 1]
        a = x[k + (3 if which == "start" else 4)]
        return x[k] + x[k + 2] * math.cos(a), x[k + 1] + x[k + 2] * math.sin(a)

    def residuals(self, x, values):
        def pick(p):
            return int(p["curve"][1:]), p["point"]

        out = []
        for a, b in self.joints:
            out += [p - q for p, q in zip(self.point(*a, x), self.point(*b, x), strict=True)]
        out += [self._bend(a, b, x) for a, b in self.smooth]
        for c in self.step["constraints"]:
            if c["type"] == "fixed":
                spot = pick(c["points"][0])
                out += [p - q for p, q in zip(self.point(*spot, x), self.point(*spot, self.drawn),
                                              strict=True)]  # fmt: skip
                continue
            i = int(c["curves"][0][1:])
            way = {"vertical": 0, "horizontal": 1}[c["type"]]
            out.append(self.point(i, "start", x)[way] - self.point(i, "end", x)[way])
        for d in self.step["dimensions"]:
            want = values[d["value"]]
            assert want > 0, d
            if d["kind"] in ("radius", "diameter"):
                r = x[self.at[int(d["first"][1:])] + 2]
                out.append((r if d["kind"] == "radius" else 2 * r) - want)
                continue
            way = {"horizontal": 0, "vertical": 1}[d["kind"]]
            a, b = pick(d["first"]), pick(d["second"])
            side = self.point(*b, self.drawn)[way] - self.point(*a, self.drawn)[way]
            assert abs(side) > 1e-9, d
            gap = self.point(*b, x)[way] - self.point(*a, x)[way]
            out.append(gap - math.copysign(want, side))
        return out

    def solve(self, values) -> float:
        """Newton steps to the given expression values; returns the largest move."""
        before = list(self.x)
        for _ in range(30):
            f = self.residuals(self.x, values)
            assert len(f) == len(self.x), f"{len(f)} equations for {len(self.x)} unknowns"
            columns = []
            for j, v in enumerate(self.x):
                moved = list(self.x)
                moved[j] = v + 1e-6
                columns.append([(p - q) / 1e-6 for p, q in zip(self.residuals(moved, values), f,
                                                               strict=True)])  # fmt: skip
            step = _linear([list(row) for row in zip(*columns, strict=True)], f)
            self.x = [v - s for v, s in zip(self.x, step, strict=True)]
            if max(map(abs, step)) < 1e-8:
                break
        else:
            raise AssertionError("no convergence")
        return max(abs(a - b) for a, b in zip(self.x, before, strict=True))


def _linear(rows, right):
    n = len(rows)
    m = [[*row, r] for row, r in zip(rows, right, strict=True)]
    for k in range(n):
        best = max(range(k, n), key=lambda i: abs(m[i][k]))
        assert abs(m[best][k]) > 1e-7, "a constraint repeats another one: over-constrained"
        m[k], m[best] = m[best], m[k]
        for i in range(k + 1, n):
            f = m[i][k] / m[k][k]
            if f:
                m[i] = [a - f * b for a, b in zip(m[i], m[k], strict=True)]
    x = [0.0] * n
    for k in reversed(range(n)):
        x[k] = (m[k][n] - sum(m[k][j] * x[j] for j in range(k + 1, n))) / m[k][k]
    return x
