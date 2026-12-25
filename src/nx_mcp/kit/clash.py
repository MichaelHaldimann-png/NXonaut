"""Whether bodies run into each other: overlap of two solids, and the collisions of a
moving assembly (:class:`Watch`).

``overlap`` runs NX's solid interference, whose temporary bodies give the overlap volume and
are always rolled back.
"""

from __future__ import annotations

import contextlib
import itertools
import math

from nx_mcp.core.errors import NXError, classify, fail, native
from nx_mcp.kit import bodies, geom, measure
from nx_mcp.kit import pose as kpose

CONTACT = 1e-7  # part units: at or below this minimum distance a pair touches
# Part units cubed: NX reports coincident faces as an interference whose bodies have no
# volume (or none at all); at or below this overlap volume the pair touches (contact).
CONTACT_VOLUME = 1e-6
MAX_CHECKS = 4000  # native pair checks of one sweep (about 20 ms each)


def box_gap(a, b) -> float:
    """Distance between the boxes ``[x0, y0, z0, x1, y1, z1]`` (0 when they touch or
    overlap), a lower bound of any distance; a point is the box ``p + p``."""
    return math.sqrt(sum(max(a[i] - b[i + 3], b[i] - a[i + 3], 0.0) ** 2 for i in range(3)))


@contextlib.contextmanager
def temporary(tx):
    """``tx.scratch()`` that keeps the body's own error when the rollback also fails."""
    original = None
    try:
        with tx.scratch():
            try:
                yield
            except BaseException as error:
                original = error
                raise
    except NXError as error:
        if original is None or error is original or error.code != "NX_ROLLBACK_FAILED":
            raise
        own = classify(original)
        error.details = {
            **(error.details or {}),
            "original_error": {"code": own.code, "message": own.message, "nx_code": own.nx_code},
        }
        raise error from original


def overlap(tx, a, b):
    """``(classification, overlap volume, overlap box)`` of a touching pair (solid
    interference); the box bounds the interference bodies. An interference without
    volume (faces lying on each other) is contact, not penetration."""
    part = tx.part
    outcome = tx.nx.GeometricAnalysis.SimpleInterference.Result
    with temporary(tx):
        with native():
            check = part.AnalysisManager.CreateSimpleInterferenceObject()
        try:
            with native():
                check.InterferenceType = (
                    tx.nx.GeometricAnalysis.SimpleInterference.InterferenceMethod.InterferenceSolid
                )
                check.FirstBody.Value = a
                check.SecondBody.Value = b
                found = check.PerformCheck()
            if found == outcome.InterferenceExists:
                # NX 2406: GetInterferenceResults raises "Cannot finish operation" (820022)
                # unless an interference exists.
                with native():
                    solids = [r for r in check.GetInterferenceResults() if r.IsSolidBody]
                if not solids:
                    return "contact", 0.0, None
                low, high = measure.bounds(tx, solids)
                volume = measure.volume(tx, solids)
                kind = "penetration" if volume > CONTACT_VOLUME else "contact"
                return kind, volume, {"min": low, "max": high}
            if found == outcome.OnlyEdgesOrFacesInterfere:
                return "contact", 0.0, None
            if found == outcome.NoInterference:
                return "clear", 0.0, None
            fail("NX_INCOMPLETE_RESULT", "NX could not classify this pair")
        finally:
            with contextlib.suppress(Exception):
                check.Reset()
            with contextlib.suppress(Exception):
                check.Destroy()


class Watch:
    """The overlaps of the components of a mechanism, pose by pose.

    Only component pairs whose relative pose changed since the design pose are looked at, and
    a pair that kept its relative pose since the last look keeps its answer."""

    def __init__(self, tx, components, poses):
        self.tx, self.design = tx, poses
        self.solids = {
            int(c.Tag): [b for b in bodies.of(tx, c) if getattr(b, "IsSolidBody", True)]
            for c in components
            if not bodies.suppressed(c)
        }
        self.checks = 0
        self.failed: set[tuple[int, int]] = set()
        self._last: dict[tuple[int, int], tuple] = {}
        self._boxes: dict[int, tuple] = {}

    @property
    def full(self) -> bool:
        return self.checks >= MAX_CHECKS

    def _box(self, tag, pose) -> list:
        known = self._boxes.get(tag)
        if known is None or not _same(known[0], pose):
            boxes = []
            for body in self.solids[tag]:
                low, high = measure.bounds(self.tx, [body])
                boxes.append([*low, *high])
            known = self._boxes[tag] = (pose, boxes)
        return known[1]

    def volume(self, pair, poses) -> float:
        """The overlap volume of a component pair at its present pose."""
        out = 0.0
        a, b = pair
        rows = itertools.product(
            zip(self.solids[a], self._box(a, poses[a]), strict=True),
            zip(self.solids[b], self._box(b, poses[b]), strict=True),
        )
        for (first, box), (second, other) in rows:
            if box_gap(box, other) > CONTACT:
                continue
            self.checks += 1
            try:
                with native(default="NX_ERROR"):
                    distance = self.tx.session.Measurement.GetMinimumDistance(first, second)[0]
                if float(distance) <= CONTACT:
                    out += overlap(self.tx, first, second)[1]
            except NXError as error:
                if error.code in ("NX_ROLLBACK_FAILED", "NX_CANCELLED"):
                    raise
                self.failed.add(pair)
        return out

    def look(self, poses) -> dict[tuple[int, int], float]:
        """``{(tag, tag): overlap volume}`` of the pairs that moved against each other and
        overlap at ``poses``, the present ones."""
        out = {}
        moved = {tag for tag in self.solids if not _same(poses[tag], self.design[tag])}
        for pair in itertools.combinations(self.solids, 2):
            if not moved.intersection(pair):
                continue
            now = _relative(poses, pair)
            if _same(now, _relative(self.design, pair)):
                continue
            last = self._last.get(pair)
            if last is None or not _same(last[0], now):
                if self.full:
                    break
                self.tx.checkpoint()
                last = self._last[pair] = (now, self.volume(pair, poses))
            if last[1] > CONTACT_VOLUME:
                out[pair] = last[1]
        return out


def _same(a, b) -> bool:
    return kpose.close(a, b, tol=max(1e-6, geom.tol(a[0])))


def _relative(poses, pair):
    return kpose.compose(kpose.inverse(poses[pair[0]]), poses[pair[1]])
