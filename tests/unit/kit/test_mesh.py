"""kit.mesh: planes and holes of an STL mesh, pure Python."""

import math
import struct

import pytest

from nx_mcp.kit import mesh

N = 32  # segments of the hole


def _plate(cx=10.0, cy=8.0, r=3.0, half=6.0, t=3.0):
    """A square plate 2*half wide, t thick, with a round hole of radius r at (cx, cy):
    top and bottom rings of quads from the hole to the square edge, the hole's wall and
    the plate's four sides."""
    tris = []
    ring = [(math.cos(2 * math.pi * k / N), math.sin(2 * math.pi * k / N)) for k in range(N)]
    hole = [(cx + r * c, cy + r * s) for c, s in ring]
    edge = [(cx + half * c / max(abs(c), abs(s)), cy + half * s / max(abs(c), abs(s)))
            for c, s in ring]  # fmt: skip
    for k in range(N):
        j = (k + 1) % N
        for z, up in ((t, True), (0.0, False)):
            a, b, c, d = (*hole[k], z), (*edge[k], z), (*edge[j], z), (*hole[j], z)
            tris += [(a, b, c), (a, c, d)] if up else [(a, c, b), (a, d, c)]
        # hole wall (normals into the hole) and outer side
        tris += [((*hole[k], 0.0), (*hole[j], 0.0), (*hole[j], t)),
                 ((*hole[k], 0.0), (*hole[j], t), (*hole[k], t))]  # fmt: skip
        tris += [((*edge[k], 0.0), (*edge[j], t), (*edge[j], 0.0)),
                 ((*edge[k], 0.0), (*edge[k], t), (*edge[j], t))]  # fmt: skip
    return tris


def _binary(tris):
    out = bytearray(80) + struct.pack("<I", len(tris))
    for a, b, c in tris:
        out += struct.pack("<12fH", 0, 0, 0, *a, *b, *c, 0)
    return bytes(out)


def test_planes_and_a_through_hole_of_a_plate():
    tris = mesh.read_stl(_binary(_plate()))
    found = mesh.analyse(tris, tol=0.01)
    top, bottom = found["planes"][:2]
    assert {tuple(top["normal"]), tuple(bottom["normal"])} == {(0, 0, 1), (0, 0, -1)}
    assert top["area"] == pytest.approx(12 * 12 - N / 2 * 9 * math.sin(2 * math.pi / N), rel=1e-4)
    (hole,) = found["holes"]
    assert hole["diameter"] == pytest.approx(6, rel=1e-5)
    assert hole["centre"][:2] == pytest.approx([10, 8], abs=1e-5)
    assert hole["depth"] == pytest.approx(3, abs=1e-5) and len(hole["planes"]) == 2
    assert found["min"] == pytest.approx([4, 2, 0]) and found["max"] == pytest.approx([16, 14, 3])


def test_ascii_stl_and_errors():
    tris = _plate()[:4]
    text = (
        "solid t\n"
        + "".join(
            "facet normal 0 0 0\nouter loop\n"
            + "".join(f"vertex {x} {y} {z}\n" for x, y, z in t)
            + "endloop\nendfacet\n"
            for t in tris
        )
        + "endsolid t\n"
    )
    assert len(mesh.read_stl(text.encode())) == 4
    with pytest.raises(ValueError):
        mesh.read_stl(b"not a mesh at all")
