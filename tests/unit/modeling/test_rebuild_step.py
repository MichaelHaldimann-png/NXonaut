"""Reverse engineering straight from a STEP file (``kit.step_faces``), without NX's import.

The files in ``data/`` are real STEP AP214 parts written by OpenCASCADE: a shaft with a
shoulder fillet, a plate with a countersunk hole, a block with a recess from below that a
cross hole runs through, and a pocket with round slot ends.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from nx_mcp.kit import geom, step_faces
from nx_mcp.kit import recognize as rz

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


def test_slot_ends_stay_arcs_in_a_fully_constrained_sketch():
    shape = rz.recognise(solid("slot"))
    base, slot = shape["features"]
    assert slot["op"] == "cut" and slot["length"] == pytest.approx(5)
    assert sorted(map(tuple, slot["loops"][0])) == [(20, 15), (20, 25), (40, 15), (40, 25)]
    assert sorted(a["center"][0] for a in slot["arcs"]) == [20, 40]
    curves, cons, dims = rz._constrain(slot, shape["tol"])
    assert sorted(c["type"] for c in curves) == ["arc", "arc", "line", "line"]
    assert all(c["end_angle"] - c["start_angle"] == pytest.approx(180)
               for c in curves if c["type"] == "arc")  # fmt: skip
    kinds = [c["type"] for c in cons]
    # no tangent: on NX 2512 one opens a modal dialog and the sketch is defined without
    assert kinds.count("coincident") == 4 and "tangent" not in kinds
    steps = rz.plan(shape)
    assert [s["tool"] for s in steps].count("nx_create_extrude") == 2


def test_rounded_top_edges_come_back_sharp_and_blended():
    shape = rz.recognise(solid("top_edge_fillets"))
    (base,) = shape["features"]
    corners = sorted((round(x, 6) + 0.0, round(y, 6) + 0.0) for x, y in base["loops"][0])
    assert corners == [(0, 0), (0, 40), (60, 0), (60, 40)]  # sharp again
    assert base["length"] == pytest.approx(20)
    assert len(shape["blends"]) == 4 and {b["radius"] for b in shape["blends"]} == {2.0}
    for b in shape["blends"]:  # along the top edge, at the sharp corner's height
        assert b["corner"][2] == pytest.approx(20) and b["along"][2] == pytest.approx(0)


@pytest.mark.parametrize(("name", "cuts"), [("shaft_keyway", 1), ("shaft_flats", 2)])
def test_keyways_and_flats_are_cut_into_the_turned_part(name, cuts):
    shape = rz.recognise(solid(name))
    assert shape["kind"] == "turned"
    base, *rest = shape["features"]
    assert base["op"] == "revolve" and [f["op"] for f in rest] == ["cut"] * cuts
    for cut in rest:  # from the floor out past the shaft, along the floor's normal
        assert cut["length"] > 0 and len(cut["loops"]) == 1
    assert rz.plan(shape)[-1]["tool"] == "nx_create_extrude"


def test_chained_fillets_round_the_corners_first_then_the_top_edges():
    shape = rz.recognise(solid("chained_fillets"))
    corners = [b for b in shape["blends"] if not b.get("order")]
    top = [b for b in shape["blends"] if b.get("order") == 1]
    assert len(corners) == 4 and {b["radius"] for b in corners} == {5.0}
    assert len(top) == 8 and {b["radius"] for b in top} == {2.0}
    around = [b for b in top if "around" in b]  # the top edge around each corner round
    assert len(around) == 4 and all(b["around"]["origin"][2] == pytest.approx(20) for b in around)


def test_box_chamfered_on_every_edge():
    shape = rz.recognise(solid("all_edge_chamfers"))
    (base,) = shape["features"]
    assert len(base["loops"][0]) == 4  # the sharp rectangle
    assert len(shape["chamfers"]) == 12
    assert {round(c["offset"], 6) for c in shape["chamfers"]} == {1.0}


def test_an_nx_blend_face_matches_the_files_torus_by_its_radius():
    faces = solid("chained_fillets")
    torus = next(f for f in faces if f["type"] == step_faces.TORUS)
    blend = {**torus, "type": step_faces.BLEND, "radius": torus["minor"], "minor": 0.0}
    made = [blend if f is torus else f for f in faces]
    assert step_faces.same_surfaces(faces, made, 1e-6)
    wrong = [{**blend, "radius": 3.5} if f is blend else f for f in made]
    assert step_faces.differing_surfaces(faces, wrong, 1e-6)[0][0] == step_faces.TORUS


def test_a_torus_is_compared_by_its_axis_and_extent_not_the_point_nx_gives():
    faces = solid("chained_fillets")
    torus = next(f for f in faces if f["type"] == step_faces.TORUS)
    up = {**torus, "point": [torus["point"][0], torus["point"][1], torus["point"][2] + 1]}
    assert step_faces.same_surfaces(faces, [up if f is torus else f for f in faces], 1e-6)
    lifted = [{**e, "center": [*e["center"][:2], e["center"][2] + 1]} if e["kind"] == "arc" else e
              for e in torus["edges"]]  # fmt: skip
    moved = {**up, "edges": lifted}  # 1 mm too high: its edge circles give it away
    assert not step_faces.same_surfaces(faces, [moved if f is torus else f for f in faces], 1e-6)
    box = torus["box"]
    boxed = {**up, "edges": [], "box": [box[0], box[1], box[2] + 30, box[3], box[4], box[5] + 30]}
    assert not step_faces.same_surfaces(faces, [boxed if f is torus else f for f in faces], 1e-6)


def test_pocket_with_rounded_corners_and_floor_fillets():
    shape = rz.recognise(solid("pocket_all_fillets"))
    assert [f["op"] for f in shape["features"]] == ["extrude", "cut"]
    corners = [b for b in shape["blends"] if not b.get("order")]
    floor = [b for b in shape["blends"] if b.get("order") == 1]
    assert {b["radius"] for b in corners} == {4.0} and len(corners) == 4
    assert {b["radius"] for b in floor} == {1.5} and len(floor) == 8  # 4 edges, 4 around


@pytest.mark.parametrize(("name", "ops"), [
    ("bent_bracket", ["extrude", "cut", "cut"]),
    ("cbores_two_sides", ["extrude", *["cut"] * 6]),
])  # fmt: skip
def test_brackets_and_counterbores_from_two_sides(name, ops):
    assert [f["op"] for f in rz.recognise(solid(name))["features"]] == ops


@pytest.mark.parametrize(("name", "kind"), [("rot_shaft_keyway", "turned"),
                                            ("rot_plate_pocket", "prismatic")])  # fmt: skip
def test_parts_turned_away_from_the_main_axes_sketch_on_datum_planes(name, kind):
    shape = rz.recognise(solid(name))
    assert shape["kind"] == kind and len(shape["frame"]) == 3
    steps = rz.plan(shape)
    datums = [i for i, s in enumerate(steps) if s["tool"] == "nx_create_datum_plane"]
    assert len(datums) == len(shape["features"])
    for i in datums:  # each sketch goes on the datum plane made just before it
        assert steps[i]["arguments"]["method"] == "point_normal"
        assert steps[i + 1]["arguments"]["placement"]["on"] == f"${i}.data.datum_plane"
        n = geom.unit(steps[i]["arguments"]["normal"])
        x = steps[i + 1]["arguments"]["placement"]["x_direction"]
        assert abs(geom.dot(geom.unit(x), n)) < 1e-12
        axis = steps[i + 2]["arguments"].get("axis")
        if axis:  # NX revolves only about an axis exactly in the sketch plane
            assert abs(geom.dot(geom.unit(axis["direction"]), n)) < 1e-12


def test_a_slanted_hole_is_cut_from_a_datum_plane_across_its_axis():
    shape = rz.recognise(solid("slanted_hole_pocket"))
    assert "frame" not in shape  # the block itself is on the main axes
    hole = next(f for f in shape["features"] if f.get("normal"))
    axis = geom.unit([0.3, 0.4, 1.0])
    assert abs(geom.dot(geom.unit(hole["normal"]), axis)) == pytest.approx(1.0)
    assert hole["circles"][0]["radius"] == pytest.approx(2.5)
    assert sum(s["tool"] == "nx_create_datum_plane" for s in rz.plan(shape)) == 1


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
    for name in ("two_sided_cross", "slot", "not_a_part"):
        source = DATA / f"{name}.step"
        (root / "in" / f"{name}.step").write_bytes(source.read_bytes() if source.exists() else b"")
    ok = run(nx, "nx_create_features_from_body", path="in/two_sided_cross.step", build=False)
    assert ok.ok, ok
    (row,) = ok.data["results"]
    assert row["kind"] == "prismatic" and row["original"]["kind"] == "file_solid"
    assert [s["tool"] for s in row["steps"]].count("nx_create_extrude") == 3
    refused = run(nx, "nx_create_features_from_body", path="in/not_a_part.step")
    assert refused.error["code"] == "NX_INVALID_ARGUMENT" and refused.error["field"] == "/path"
    body = nx.block(10, 10, 10)
    both = run(nx, "nx_create_features_from_body", path="in/slot.step", body=body.ref)
    assert both.error["code"] == "NX_INVALID_ARGUMENT" and both.error["field"] == "/path"
