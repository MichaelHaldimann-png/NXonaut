"""nx_measure_mesh: an STL in the workspace measured in the sidecar."""

import pytest

from nx_mcp.domains.inspection import mesh as tool
from tests.unit.kit.test_mesh import _binary, _plate
from tests.unit.parts_files.support import side


def test_planes_and_holes_with_translation(tmp_path):
    (tmp_path / "ref").mkdir()
    (tmp_path / "ref" / "plate.stl").write_bytes(_binary(_plate()))
    ok = side(tmp_path, tool.nx_measure_mesh, path="ref/plate.stl", tolerance=0.01)
    assert ok.ok and ok.mutation_outcome == "not_applicable", ok
    assert ok.data["path"] == "ref/plate.stl" and ok.data["hole_count"] == 1
    (hole,) = ok.data["holes"]
    assert hole["diameter"] == pytest.approx(6, rel=1e-5) and hole["depth"] == pytest.approx(3)
    moved = side(tmp_path, tool.nx_measure_mesh, path="ref/plate.stl", tolerance=0.01,
                 translate=[1, 0, -3])  # fmt: skip
    assert moved.data["holes"][0]["centre"] == pytest.approx([11, 8, 0], abs=1e-5)
    top = next(p for p in moved.data["planes"] if p["normal"] == [0, 0, 1])
    assert top["offset"] == pytest.approx(0, abs=1e-6)


def test_not_an_stl_is_refused(tmp_path):
    (tmp_path / "bad.stl").write_bytes(b"hello")
    bad = side(tmp_path, tool.nx_measure_mesh, path="bad.stl")
    assert bad.error["code"] == "NX_UNSUPPORTED_FILE_TYPE" and bad.error["field"] == "/path"
