"""Reverse engineering straight from a STEP file (``kit.step_faces``), without NX's import.

The files in ``data/`` are real STEP AP214 parts written by OpenCASCADE: a shaft with a
shoulder fillet, a plate with a countersunk hole, a block with a recess from below that a
cross hole runs through, and a pocket with round slot ends (not rebuilt yet).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from nx_mcp.kit import recognize as rz
from nx_mcp.kit import step_faces

DATA = Path(__file__).parent / "data"


def solid(name, units="mm"):
    (one,) = step_faces.read((DATA / f"{name}.step").read_bytes(), units)
    return one["faces"]


def test_a_turned_part_with_a_fillet_reads_without_seams():
    faces = solid("shaft_fillet")
    cylinders = [f for f in faces if f["type"] == rz.CYLINDER]
    assert sorted(round(f["radius"], 6) for f in cylinders) == [6.0, 10.0]
    assert all(e["kind"] == "arc" for f in cylinders for e in f["edges"])  # no seam line
    shape = rz.recognise(faces)
    assert shape["kind"] == "turned" and [f["op"] for f in shape["features"]] == ["revolve"]
    (blend,) = shape["blends"]
    assert blend["radius"] == pytest.approx(1.5)
    assert [abs(v) for v in blend["around"]["direction"]] == [1, 0, 0]


def test_a_countersunk_hole_is_one_revolved_cut():
    shape = rz.recognise(solid("countersink"))
    assert [f["op"] for f in shape["features"]] == ["extrude", "revolve_cut"]
    sink = shape["features"][1]
    pts = sorted((round(z, 6), round(r, 6)) for z, r in sink["loops"][0])
    assert (7.0, 3.0) in pts and (10.0, 6.0) in pts


def test_a_cross_hole_through_a_recess_leaves_one_recess_outline():
    shape = rz.recognise(solid("two_sided_cross"))
    base, recess, cross = shape["features"]
    assert base["length"] == pytest.approx(20)
    (loop,) = recess["loops"]  # the hole cut the recess ceiling in two: one outline again
    assert sorted(map(tuple, loop)) == [(10, 10), (10, 30), (25, 10), (25, 30)]
    assert recess["length"] == pytest.approx(5)
    assert cross["circles"] == [{"center": [20.0, 8.0], "radius": 4.0}]


def test_slot_ends_are_refused_with_their_faces():
    with pytest.raises(rz.Unsupported) as refused:
        rz.recognise(solid("slot"))
    assert refused.value.faces


def test_inches_and_the_surface_check():
    mm, inch = solid("countersink"), solid("countersink", "in")
    big = max(f["box"][3] for f in mm)
    assert max(f["box"][3] for f in inch) == pytest.approx(big / 25.4)
    assert step_faces.same_surfaces(mm, mm, 1e-6)
    moved = [dict(f, point=[f["point"][0], f["point"][1], f["point"][2] + 0.5]) for f in mm]
    assert not step_faces.same_surfaces(mm, moved, 1e-6)
    # a cylinder split in two halves (as some CAD systems write it) is the same surface
    split = mm + [f for f in mm if f["type"] == rz.CYLINDER]
    assert step_faces.same_surfaces(mm, split, 1e-6)


def test_not_a_step_file_or_an_assembly():
    with pytest.raises(ValueError, match="not a STEP file"):
        step_faces.read(b"solid x\nendsolid\n")
    text = (
        (DATA / "slot.step")
        .read_text()
        .replace("ENDSEC;\nEND-ISO", "#999999=MAPPED_ITEM('',#1,#2);\nENDSEC;\nEND-ISO")
    )
    with pytest.raises(ValueError, match="assembly"):
        step_faces.read(text.encode())


def test_tool_plans_straight_from_the_file():
    from tests.kit import run
    from tests.kit.kernel import services
    from tests.unit.modeling.fakes import modeling_nx

    nx = modeling_nx()
    root = services(nx).root
    (root / "in").mkdir()
    for name in ("two_sided_cross", "slot"):
        (root / "in" / f"{name}.step").write_bytes((DATA / f"{name}.step").read_bytes())
    ok = run(nx, "nx_create_features_from_body", path="in/two_sided_cross.step", build=False)
    assert ok.ok, ok
    (row,) = ok.data["results"]
    assert row["kind"] == "prismatic" and row["original"]["kind"] == "file_solid"
    assert [s["tool"] for s in row["steps"]].count("nx_create_extrude") == 3
    refused = run(nx, "nx_create_features_from_body", path="in/slot.step")
    assert refused.error["code"] == "NX_UNSUPPORTED_GEOMETRY"
    assert refused.error["field"] == "/path"
    body = nx.block(10, 10, 10)
    both = run(nx, "nx_create_features_from_body", path="in/slot.step", body=body.ref)
    assert both.error["code"] == "NX_INVALID_ARGUMENT" and both.error["field"] == "/path"
