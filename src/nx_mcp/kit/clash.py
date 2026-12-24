"""Whether bodies run into each other: the gap of two boxes and the overlap of two solids.

``overlap`` runs NX's solid interference, whose temporary bodies give the overlap volume and
are always rolled back.
"""

from __future__ import annotations

import contextlib
import math

from nx_mcp.core.errors import NXError, classify, fail, native
from nx_mcp.kit import measure

CONTACT = 1e-7  # part units: at or below this minimum distance a pair touches
# Part units cubed: NX reports coincident faces as an interference whose bodies have no
# volume (or none at all); at or below this overlap volume the pair touches (contact).
CONTACT_VOLUME = 1e-6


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
