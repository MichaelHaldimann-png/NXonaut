"""``nx_measure_mesh``: planes and circular holes of an STL in the workspace (no NX).

A reference mesh, e.g. the STL of a 3D-printed housing whose holes a native model must
match: its planes (normal and offset, the plane equation ``n . p = offset``, area) and
its round holes (centre, axis, diameter, depth between the planes it passes) come from
``kit.mesh``. Positions and normals go straight into ``nx_create_hole`` (``face_normal``
with the hole centres). ``translate`` moves every reported point (where the mesh origin
differs from the model's). To see the mesh in NX, import it with ``nx_import_model``.

Runs in the sidecar (``runs="sidecar"``): pure Python, so it also works with NX busy.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, PathTo, Range, Vec3
from nx_mcp.kit import mesh

MAX_BYTES = 120 * 1024 * 1024


class MeshPlane(TypedDict):
    normal: list[float]
    offset: Annotated[float, Doc("n . p on the plane")]
    area: float
    centroid: list[float]
    triangles: int


class _MeshHole(TypedDict):
    centre: Annotated[list[float], Doc("On the first plane listed in planes")]
    axis: list[float]
    diameter: float
    planes: Annotated[list[int], Doc("Indexes into planes where the circle shows")]
    segments: int


class MeshHole(_MeshHole, total=False):
    depth: Annotated[float, Doc("Between its first and last plane (a wall: the thickness)")]


class MeshData(TypedDict):
    path: str
    triangles: int
    min: list[float] | None
    max: list[float] | None
    planes: list[MeshPlane]
    plane_count: int
    holes: list[MeshHole]
    hole_count: int


@tool(
    effect="read",
    label="Measure mesh",
    summary="Measure {path}",
    keywords=(
        "stl",
        "mesh",
        "3d print",
        "hole positions",
        "reference mesh",
        "planes",
        "point cloud",
        "scan",
    ),
    cost="light",
    runs="sidecar",
    example={"path": "reference/housing.stl", "tolerance": 0.05},
)
def nx_measure_mesh(
    tx: Tx,
    *,
    path: Annotated[str, PathTo("read", ".stl")],
    tolerance: Annotated[
        float, Range(gt=0, le=10), Doc("Plane and roundness tolerance, file units (mm)")
    ] = 0.05,
    min_area: Annotated[float, Range(ge=0), Doc("Leave out smaller planes")] = 0.0,
    limit: Annotated[int, Range(ge=1, le=200), Doc("Planes to list, largest first")] = 30,
    translate: Annotated[Vec3, Doc("Added to every reported point")] | None = None,
) -> MeshData:
    """Measure an STL in the workspace without NX: its planes and round holes.
    Planes: normal, offset, area; holes: centre, axis, diameter, depth, e.g. to copy hole
    positions from a 3D-print mesh. Bosses show as holes too. Import the mesh with
    nx_import_model."""
    file = Path(path)
    if file.stat().st_size > MAX_BYTES:
        fail("NX_INVALID_ARGUMENT", f"The STL is over {MAX_BYTES // 2**20} MB", field="/path")
    try:
        triangles = mesh.read_stl(file.read_bytes())
    except ValueError as error:
        fail("NX_UNSUPPORTED_FILE_TYPE", f"/path: {error}", field="/path")
    found = mesh.analyse(triangles, tol=tolerance, min_area=min_area, limit=limit)
    if translate is not None:
        shift = [float(c) for c in translate]
        _move(found, shift)
    root = Path(tx.workspace.root)
    try:
        shown = file.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        shown = file.name
    return {"path": shown, **found}  # type: ignore[typeddict-item]


def _move(found: dict, shift: list[float]) -> None:
    """Translate points and plane offsets by ``shift`` (normals and sizes stay)."""
    for key in ("min", "max"):
        if found[key] is not None:
            found[key] = [a + b for a, b in zip(found[key], shift, strict=True)]
    for plane in found["planes"]:
        plane["centroid"] = [a + b for a, b in zip(plane["centroid"], shift, strict=True)]
        plane["offset"] += sum(n * s for n, s in zip(plane["normal"], shift, strict=True))
    for hole in found["holes"]:
        hole["centre"] = [a + b for a, b in zip(hole["centre"], shift, strict=True)]
