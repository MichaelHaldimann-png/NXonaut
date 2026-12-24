"""kit.recognize: turned and prismatic bodies from face records, and their rebuild plans."""

from __future__ import annotations

import math

import pytest

from nx_mcp.kit import recognize as rz

Z = [0.0, 0.0, 1.0]


def ring(z, r, axis=Z, at=(0.0, 0.0, 0.0)):
    centre = [at[i] + axis[i] * z for i in range(3)]
    start = (
        [centre[0] + r, centre[1], centre[2]]
        if axis == Z
        else [centre[0], centre[1] + r, centre[2]]
    )  # noqa: E501
    return {"kind": "arc", "start": start, "end": start, "center": centre, "radius": r,
            "normal": list(axis), "closed": True}  # fmt: skip


def face(kind, point, direction, edges, radius=0.0, minor=0.0):
    return {"type": kind, "point": list(point), "dir": list(direction), "radius": radius,
            "minor": minor, "edges": edges}  # fmt: skip


def line(a, b):
    return {"kind": "line", "start": list(a), "end": list(b)}


def arc(a, b, centre, radius):
    return {"kind": "arc", "start": list(a), "end": list(b), "center": list(centre),
            "radius": radius, "normal": Z, "closed": False}  # fmt: skip


def stepped_shaft():
    """D20 x 30 long, then D12 x 20, chamfer-free: z 0..50."""
    return [
        face(rz.PLANE, (0, 0, 0), (0, 0, -1), [ring(0, 10)]),
        face(rz.CYLINDER, (0, 0, 0), Z, [ring(0, 10), ring(30, 10)], radius=10),
        face(rz.PLANE, (0, 0, 30), Z, [ring(30, 10), ring(30, 6)]),
        face(rz.CYLINDER, (0, 0, 5), Z, [ring(30, 6), ring(50, 6)], radius=6),
        face(rz.PLANE, (0, 0, 50), Z, [ring(50, 6)]),
    ]


def test_stepped_shaft_is_one_revolved_half_profile():
    shape = rz.recognise(stepped_shaft())
    assert shape["kind"] == "turned"
    (base,) = shape["features"]
    assert base["plane"] in ("xz", "yz")
    (pts,) = base["loops"]
    assert sorted(map(tuple, pts)) == sorted(
        [(0.0, 0.0), (0.0, 10.0), (30.0, 10.0), (30.0, 6.0), (50.0, 6.0), (50.0, 0.0)]
    )
    assert pts[0] == [0.0, 0.0]  # the fixed vertex is on the axis
    steps = rz.plan(shape)
    tools = [s["tool"] for s in steps]
    assert tools == ["nx_create_sketch", "nx_create_revolve"]  # one call makes the sketch
    sketch = steps[0]["arguments"]
    assert sketch["finish"] is True
    cons, dims = sketch["constraints"], sketch["dimensions"]
    assert cons[0]["points"][0]["curve"] == "$0"  # curves of the same call
    # 6 vertices = 12 DOF: fixed (2) + 6 horizontal/vertical lines + x at 30, 50 and
    # radius 10, 6 (4 dimensions)
    assert cons[0]["type"] == "fixed"
    assert sum(c["type"] in ("horizontal", "vertical") for c in cons) == 6
    assert sorted(d["value"] for d in dims) == [6.0, 10.0, 30.0, 50.0]
    assert steps[-1]["arguments"]["axis"]["direction"] == Z


def test_split_cylinder_halves_and_seams_give_one_segment():
    faces = stepped_shaft()
    half = dict(faces[1])
    seam = line((10, 0, 0), (10, 0, 30))
    faces[1] = {**half, "edges": [*half["edges"], seam]}
    faces.append({**half, "edges": [*half["edges"], seam]})
    shape = rz.recognise(faces)
    assert len(shape["features"][0]["loops"][0]) == 6


def test_torus_fillet_is_rebuilt_sharp_and_listed():
    faces = stepped_shaft()
    # a R2 fillet at the shoulder's outer corner: cylinder now ends at z=28, plane at r=8
    faces[1] = face(rz.CYLINDER, (0, 0, 0), Z, [ring(0, 10), ring(28, 10)], radius=10)
    faces[2] = face(rz.PLANE, (0, 0, 30), Z, [ring(30, 8), ring(30, 6)])
    faces.append(face(rz.TORUS, (0, 0, 28), Z, [ring(28, 10), ring(30, 8)], radius=8,
                      minor=2))  # fmt: skip
    shape = rz.recognise(faces)
    assert [b["radius"] for b in shape["blends"]] == [2]
    assert [abs(v) for v in shape["blends"][0]["around"]["direction"]] == [0, 0, 1]
    assert [30.0, 10.0] in [[round(v, 6) for v in p] for p in shape["features"][0]["loops"][0]]


def test_a_chamfer_on_a_shaft_is_refused_with_its_face():
    faces = stepped_shaft()
    faces.append(face(rz.PLANE, (9, 0, 15), (1, 0, 1), []))
    with pytest.raises(rz.Unsupported) as caught:
        rz.recognise(faces)
    assert 5 in caught.value.faces


def cross_hole(at, axis, radius, half, edges):
    """A concave full cylinder (a hole) along ``axis`` through ``at``, ``half`` long each way."""
    lo = [at[k] - (half if axis[k] else radius) for k in range(3)]
    hi = [at[k] + (half if axis[k] else radius) for k in range(3)]
    f = face(rz.CYLINDER, at, axis, edges, radius=radius)
    f.update(sense=-1, box=lo + hi)
    return f


def test_cross_hole_in_a_shaft_becomes_a_cut_across_it():
    faces = stepped_shaft()
    outline = [{"kind": "other", "start": [10, 0, 15], "end": [10, 0, 15], "tag": 901},
               {"kind": "other", "start": [-10, 0, 15], "end": [-10, 0, 15], "tag": 902}]  # fmt: skip
    faces[1]["edges"] = [*faces[1]["edges"], *outline]  # the hole cuts the D20 cylinder
    faces.append(cross_hole((0, 0, 15), (1, 0, 0), 2, 10, outline))
    shape = rz.recognise(faces)
    assert shape["kind"] == "turned"
    base, hole = shape["features"]
    assert hole["op"] == "cut" and hole["plane"] == "yz"
    assert hole["circles"] == [{"center": [0.0, 15.0], "radius": 2}]
    assert math.isclose(hole["length"], 20) and hole["origin"] == [-10.0, 0.0, 0.0]
    steps = rz.plan(shape, "SHAFT")
    cut = steps[-1]["arguments"]
    assert cut["combine"] == {"operation": "subtract", "targets": ["$1.data.bodies.0"]}
    assert steps[2]["arguments"]["name"] == "SHAFT_1"
    assert steps[2]["arguments"]["curves"] == [{"type": "circle", "center": [0.0, 15.0],
                                               "radius": 2.0}]  # fmt: skip


def plate(with_hole=True, rounded=False):
    """A 40 x 20 x 5 plate on z 0..5 with a D6 hole at (10, 10)."""
    corners = [(0, 0), (40, 0), (40, 20), (0, 20)]
    bottom = []
    for i, (x, y) in enumerate(corners):
        nx_, ny = corners[(i + 1) % 4]
        bottom.append(line((x, y, 0), (nx_, ny, 0)))
    faces = [face(rz.PLANE, (0, 0, 0), (0, 0, -1), bottom),
             face(rz.PLANE, (0, 0, 5), Z, [line((0, 0, 5), (40, 0, 5))])]  # fmt: skip
    for (x, y), (nx_, ny) in zip(corners, corners[1:] + corners[:1], strict=True):
        normal = [ny - y, -(nx_ - x), 0]
        walls = [line((x, y, 0), (nx_, ny, 0)), line((nx_, ny, 0), (nx_, ny, 5)),
                 line((nx_, ny, 5), (x, y, 5)), line((x, y, 5), (x, y, 0))]  # fmt: skip
        faces.append(face(rz.PLANE, (x, y, 0), normal, walls))
    if with_hole:
        hole = ring(0, 3, at=(10, 10, 0))
        faces[0]["edges"].append(hole)
        faces.append(face(rz.CYLINDER, (10, 10, 0), Z, [hole], radius=3))
    if rounded:  # round the (40, 20) corner with R4
        edges = faces[0]["edges"]
        edges[1] = line((40, 0, 0), (40, 16, 0))
        edges[2] = line((36, 20, 0), (0, 20, 0))
        edges.insert(2, arc((40, 16, 0), (36, 20, 0), (36, 16, 0), 4))
        faces.append(face(rz.CYLINDER, (36, 16, 0), Z, [], radius=4))
    return faces


def test_plate_with_hole_is_one_extrude():
    shape = rz.recognise(plate())
    assert shape["kind"] == "prismatic"
    (base,) = shape["features"]
    assert base["plane"] == "xy" and math.isclose(base["length"], 5)
    assert base["circles"] == [{"center": [10.0, 10.0], "radius": 3.0}]
    steps = rz.plan(shape)
    assert steps[-1]["tool"] == "nx_create_extrude"
    assert steps[-1]["arguments"]["end"] == 5.0
    dims = steps[0]["arguments"]["dimensions"]
    # diameter, centre x/y, width 40, height 20
    assert sorted((d["kind"], d["value"]) for d in dims) == [
        ("diameter", 6.0), ("horizontal", 10.0), ("horizontal", 40.0),
        ("vertical", 10.0), ("vertical", 20.0)]  # fmt: skip
    curves = steps[0]["arguments"]["curves"]
    assert [c["type"] for c in curves] == ["polyline", "circle"]


def test_rounded_corner_comes_back_sharp():
    shape = rz.recognise(plate(with_hole=False, rounded=True))
    assert shape["kind"] == "prismatic"
    assert len(shape["features"][0]["loops"][0]) == 4
    assert shape["blends"][0]["radius"] == 4
    assert shape["blends"][0]["corner"] == [40.0, 20.0, 0.0]
    assert [abs(v) for v in shape["blends"][0]["along"]] == [0, 0, 1]


def pocket(faces, floor=3.0, box=(10, 5, 30, 15), corner=None):
    """A pocket from the top down to ``floor`` (the plate is 5 thick)."""
    x0, y0, x1, y1 = box
    pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    edges = [line((*pts[i], floor), (*pts[(i + 1) % 4], floor)) for i in range(4)]
    if corner:  # round the (x1, y1) corner
        r = corner
        edges[1] = line((x1, y0, floor), (x1, y1 - r, floor))
        edges[2] = line((x1 - r, y1, floor), (x0, y1, floor))
        edges.insert(2, arc((x1, y1 - r, floor), (x1 - r, y1, floor), (x1 - r, y1 - r, floor), r))
    faces.append(face(rz.PLANE, (x0, y0, floor), Z, edges))
    for (ax, ay), (bx, by) in zip(pts, pts[1:] + pts[:1], strict=True):
        faces.append(face(rz.PLANE, (ax, ay, floor), [by - ay, -(bx - ax), 0], []))
    return faces


def test_a_pocket_becomes_a_cut_from_its_floor_to_the_top():
    shape = rz.recognise(pocket(plate(), corner=2))
    assert shape["kind"] == "prismatic"
    base, cut = shape["features"]
    assert base["op"] == "extrude" and math.isclose(base["length"], 5)
    assert cut["op"] == "cut" and math.isclose(cut["length"], 2)
    assert cut["origin"] == [0.0, 0.0, 3.0] and cut["direction"] == [0.0, 0.0, 1.0]
    assert sorted(map(tuple, cut["loops"][0])) == [(10, 5), (10, 15), (30, 5), (30, 15)]
    assert shape["blends"] == [
        {"radius": 2, "corner": [30.0, 15.0, 3.0], "face": 7, "along": [0, 0, 1]}
    ]
    steps = rz.plan(shape)
    assert [s["tool"] for s in steps].count("nx_create_extrude") == 2
    assert steps[-1]["arguments"]["combine"]["targets"] == ["$1.data.bodies.0"]


def test_a_part_machined_from_below_builds_downwards():
    faces = pocket(plate(), floor=3.0)
    for f in faces:  # mirror z: the pocket now opens downwards
        f["point"] = [f["point"][0], f["point"][1], 5 - f["point"][2]]
        f["dir"] = [f["dir"][0], f["dir"][1], -f["dir"][2]]
        for e in f["edges"]:
            for k in ("start", "end", "center"):
                if k in e:
                    e[k] = [e[k][0], e[k][1], 5 - e[k][2]]
    shape = rz.recognise(faces)
    base, cut = shape["features"]
    assert base["direction"] == [0.0, 0.0, -1.0] and base["origin"] == [0.0, 0.0, 5.0]
    assert math.isclose(cut["length"], 2) and cut["origin"] == [0.0, 0.0, 2.0]


def test_chamfers_on_corners_are_refused():
    faces = plate()
    faces.append(face(rz.PLANE, (0, 0, 5), (1, 1, 1), []))  # a corner chamfer
    with pytest.raises(rz.Unsupported) as caught:
        rz.recognise(faces)
    assert len(faces) - 1 in caught.value.faces


# ---------------------------------------------------------------------------
# The tool through the real kernel (face reading stubbed: the fake has no face data)


def test_tool_returns_the_plan_without_building(monkeypatch):
    from tests.kit import run
    from tests.unit.modeling.fakes import modeling_nx

    nx = modeling_nx()
    body = nx.block(40, 20, 5)
    monkeypatch.setattr(rz, "read_faces", lambda tx, b: plate())
    ok = run(nx, "nx_create_features_from_body", body=body.ref, build=False, name="PLATE")
    assert ok.ok, ok
    (row,) = ok.data["results"]
    assert row["kind"] == "prismatic" and ok.data["skipped"] == []
    steps = row["steps"]
    assert steps[0]["arguments"]["name"] == "PLATE"
    assert steps[-1]["tool"] == "nx_create_extrude"


def test_tool_refuses_other_shapes_and_names_the_faces(monkeypatch):
    from tests.kit import run
    from tests.unit.modeling.fakes import modeling_nx

    nx = modeling_nx()
    body = nx.block(40, 20, 5)
    faces = stepped_shaft()
    faces.append(face(rz.PLANE, (9, 0, 15), (1, 0, 1), []))  # a chamfer
    monkeypatch.setattr(rz, "read_faces", lambda tx, b: faces)
    bad = run(nx, "nx_create_features_from_body", body=body.ref)
    assert bad.error["code"] == "NX_UNSUPPORTED_GEOMETRY"
    assert bad.mutation_outcome == "not_started"


def test_tool_lists_bodies_it_cannot_rebuild_and_rebuilds_the_rest(monkeypatch):
    from tests.kit import run
    from tests.unit.modeling.fakes import modeling_nx

    nx = modeling_nx()
    good, bad = nx.block(40, 20, 5), nx.block(10, 10, 10, origin=(100, 0, 0))
    cross = stepped_shaft()
    cross.append(face(rz.PLANE, (9, 0, 15), (1, 0, 1), []))  # a chamfer
    by_body = {int(good.Tag): plate(), int(bad.Tag): cross}
    monkeypatch.setattr(rz, "read_faces", lambda tx, b: by_body[int(b.Tag)])
    ok = run(nx, "nx_create_features_from_body", bodies=[good.ref, bad.ref], build=False,
             name="PART")  # fmt: skip
    assert ok.ok, ok
    assert [r["kind"] for r in ok.data["results"]] == ["prismatic"]
    assert ok.data["results"][0]["steps"][0]["arguments"]["name"] == "PART"  # one plan: no suffix
    (skip,) = ok.data["skipped"]
    assert "turned" in skip["reason"] or "Not" in skip["reason"]


def test_tool_without_bodies_takes_the_bodies_without_history(monkeypatch):
    from types import SimpleNamespace as NS

    from tests.kit import run
    from tests.unit.modeling.fakes import modeling_nx

    nx = modeling_nx()
    imported, modelled = nx.block(40, 20, 5), nx.block(10, 10, 10, origin=(100, 0, 0))
    imported.GetFeatures = lambda: [NS(FeatureType="BREP")]
    modelled.GetFeatures = lambda: [NS(FeatureType="EXTRUDE")]
    seen = []

    def read(tx, b):
        seen.append(int(b.Tag))
        return plate()

    monkeypatch.setattr(rz, "read_faces", read)
    ok = run(nx, "nx_create_features_from_body", build=False)
    assert ok.ok, ok
    assert seen == [int(imported.Tag)]


def test_fillet_corner_finds_the_line_and_the_circle_through_it(monkeypatch):
    from nx_mcp.domains.modeling import rebuild

    edges = {
        "wall": {"kind": "line", "start": [40, 20, 0], "end": [40, 20, 5]},
        "other": {"kind": "line", "start": [0, 0, 0], "end": [0, 0, 5]},
        "outline": {"kind": "line", "start": [0, 20, 0], "end": [60, 20, 0]},
        "ring": {
            "kind": "arc",
            "start": [30, 10, 0],
            "end": [30, 10, 0],
            "center": [30, 0, 0],
            "radius": 10,
            "normal": [1, 0, 0],
            "closed": True,
        },  # fmt: skip
    }
    monkeypatch.setattr(rebuild.facts, "edge", lambda tx, e: edges[e])
    assert rebuild._near(None, "wall", [40, 20, 0], 1e-3)
    assert not rebuild._near(None, "other", [40, 20, 0], 1e-3)
    assert rebuild._near(None, "ring", [30, 0, 10], 1e-3)  # on the circle, elsewhere
    assert not rebuild._near(None, "ring", [30, 0, 8], 1e-3)
    # the sketch outline also runs through the corner: only the edge along the extrude counts
    assert rebuild._near(None, "outline", [40, 20, 0], 1e-3)
    assert not rebuild._near(None, "outline", [40, 20, 0], 1e-3, along=[0, 0, 1])
    assert rebuild._near(None, "wall", [40, 20, 0], 1e-3, along=[0, 0, 1])
    assert not rebuild._near(
        None, "wall", [40, 20, 0], 1e-3, around={"origin": [0, 0, 0], "direction": [1, 0, 0]}
    )
    axis = {"origin": [0, 0, 0], "direction": [1, 0, 0]}
    assert rebuild._near(None, "ring", [30, 0, 10], 1e-3, around=axis)
    assert not rebuild._near(
        None, "ring", [30, 0, 10], 1e-3, around={"origin": [0, 5, 0], "direction": [1, 0, 0]}
    )


def concave(kind, at, edges, radius, box):
    f = face(kind, at, Z, edges, radius=radius)
    f.update(sense=-1, box=box)
    return f


def test_countersunk_hole_is_one_revolved_cut():
    faces = plate(with_hole=False)
    faces[0]["edges"].append(ring(0, 3, at=(10, 10, 0)))
    r3, r3b, r5 = ring(0, 3, at=(10, 10, 0)), ring(3, 3, at=(10, 10, 0)), ring(5, 5, at=(10, 10, 0))
    faces[1]["edges"].append(r5)
    faces.append(concave(rz.CYLINDER, (10, 10, 0), [r3, r3b], 3, [7, 7, 0, 13, 13, 3]))
    faces.append(concave(rz.CONE, (10, 10, 3), [r3b, r5], 3, [5, 5, 3, 15, 15, 5]))
    shape = rz.recognise(faces)
    base, sink = shape["features"]
    assert base["circles"] == []  # the hole's circle is left to the revolved cut
    assert sink["op"] == "revolve_cut" and sink["axis"]["direction"] == [0.0, 0.0, 1.0]
    assert sorted(map(tuple, sink["loops"][0])) == [(0, 0), (0, 3), (3, 3), (5, 0), (5, 5)]
    assert sink["loops"][0][0] == [0, 0] or abs(sink["loops"][0][0][1]) < 1e-9
    steps = rz.plan(shape)
    assert steps[-1]["tool"] == "nx_create_revolve"
    assert steps[-1]["arguments"]["combine"]["operation"] == "subtract"


def test_drilled_blind_hole_runs_to_its_point():
    faces = plate(with_hole=False)
    tip = 2 - 3 / math.tan(math.radians(59))
    r2, r5 = ring(2, 3, at=(10, 10, 0)), ring(5, 3, at=(10, 10, 0))
    faces[1]["edges"].append(r5)
    faces.append(concave(rz.CYLINDER, (10, 10, 2), [r2, r5], 3, [7, 7, 2, 13, 13, 5]))
    faces.append(concave(rz.CONE, (10, 10, 2), [r2], 3, [7, 7, tip, 13, 13, 2]))
    (base, drill) = rz.recognise(faces)["features"]
    pts = sorted((round(z, 6), round(r, 6)) for z, r in drill["loops"][0])
    assert pts == [(round(tip, 6), 0.0), (2.0, 3.0), (5.0, 0.0), (5.0, 3.0)]


def test_part_machined_from_both_sides():
    faces = pocket(plate(with_hole=False))  # a pocket from the top down to z=3
    x0, y0, x1, y1 = 32, 5, 38, 15  # a recess from below up to z=2
    pts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    faces[0]["edges"] += [line((*pts[i], 0), (*pts[(i + 1) % 4], 0)) for i in range(4)]
    ceiling = [line((*pts[i], 2), (*pts[(i + 1) % 4], 2)) for i in range(4)]
    faces.append(face(rz.PLANE, (x0, y0, 2), (0, 0, -1), ceiling))
    shape = rz.recognise(faces)
    base, floor, ceil = shape["features"]
    assert len(base["loops"]) == 1  # the recess opening is left to the ceiling cut
    assert floor["origin"] == [0.0, 0.0, 3.0] and math.isclose(floor["length"], 2)
    assert ceil["origin"] == [0.0, 0.0, 0.0] and math.isclose(ceil["length"], 2)
    assert sorted(map(tuple, ceil["loops"][0])) == [(32, 5), (32, 15), (38, 5), (38, 15)]


def test_chamfer_on_a_bottom_edge_comes_back_sharp_and_listed():
    faces = plate(with_hole=False)  # chamfer 1 x 1 along the bottom front edge (y = 0)
    bottom = faces[0]["edges"]
    bottom[0] = {**line((0, 1, 0), (40, 1, 0)), "tag": 1}
    bottom[1] = line((40, 1, 0), (40, 20, 0))
    bottom[3] = line((0, 20, 0), (0, 1, 0))
    front = faces[2]
    assert front["dir"][1] < 0
    front["edges"] = [{**line((0, 0, 1), (40, 0, 1)), "tag": 2}]
    bevel = [{**line((0, 1, 0), (40, 1, 0)), "tag": 1}, {**line((0, 0, 1), (40, 0, 1)), "tag": 2}]
    faces.append(face(rz.PLANE, (0, 0, 1), (0, -1, -1), bevel))
    shape = rz.recognise(faces)
    (base,) = shape["features"]
    assert sorted(map(tuple, base["loops"][0])) == [(0, 0), (0, 20), (40, 0), (40, 20)]
    (bevel_row,) = shape["chamfers"]
    assert bevel_row["corner"] == [20.0, 0.0, 0.0]
    assert math.isclose(bevel_row["offset"], 1) and math.isclose(bevel_row["offset2"], 1)


def test_rebuild_hands_the_blend_direction_to_the_edge_search(monkeypatch):
    """Live NX 2512: without "along" every edge through the corner was blended (3 not 1)."""
    from types import SimpleNamespace as NS

    from nx_mcp.domains.modeling import rebuild

    got = {}

    def fake_blends(tx, made, blends, tol):
        got["blends"] = blends
        return 1, None

    monkeypatch.setattr(rebuild, "_add_blends", fake_blends)
    monkeypatch.setattr(rebuild.measure, "volume", lambda tx, body: 10.0)
    sketch = {"tool": "nx_create_sketch", "data": {"sketch": {"id": "s"}}}
    feature = {"tool": "nx_create_extrude",
               "data": {"feature": {"id": "f"}, "bodies": [{"id": "b"}], "volume": 10.0}}  # fmt: skip
    tx = NS(children=[], ref=lambda obj, kind=None: {"id": "o"})
    shape = {"kind": "prismatic", "tol": 1e-6, "features": [],
             "blends": [{"radius": 4, "corner": [40, 60, 0], "along": [0, 0, 1], "face": 3}]}  # fmt: skip
    monkeypatch.setattr(
        rebuild.recognize, "plan", lambda s, n=None: [{"tool": "x", "arguments": {}}]
    )

    def run(tool, args, mode=None, prior=None):
        tx.children.extend([sketch, feature])

    tx.run = run
    rebuild._rebuild(tx, object(), shape, None, "add")
    assert got["blends"][0]["along"] == [0, 0, 1]


def test_a_sketch_too_large_for_one_call_takes_four():
    big = {"plane": "xy", "origin": [0, 0, 0], "x_axis": [1, 0, 0], "op": "extrude",
           "direction": [0, 0, 1], "length": 1.0, "loops": [], "arcs": [],
           "circles": [{"center": [3.0 * i, 1.0 * i], "radius": 1.0} for i in range(rz.INLINE + 1)]}  # fmt: skip
    steps = rz.plan({"features": [big], "tol": 1e-6, "blends": []})
    assert [s["tool"] for s in steps][:2] == ["nx_create_sketch", "nx_create_sketch_constraints"]
    assert steps[1]["arguments"]["constraints"][0]["points"][0]["curve"] == "$0.data.curves.0"


def test_blends_along_the_extrusion_go_before_the_end_face_rounds(monkeypatch):
    from nx_mcp.domains.modeling import rebuild

    made = []

    class Body:
        def GetEdges(self):
            return ["e"]

    class Tx:
        def resolve(self, ref, kind):
            return Body()

        def ref(self, e, kind):
            return {"id": "r"}

        def run(self, tool, args, mode):
            made.append(args["radius"])
            return {}

    rows = [{"radius": 2.0, "corner": [0, 0, 0], "order": 1}, {"radius": 1.0, "corner": [0, 0, 0]}]
    monkeypatch.setattr(rebuild, "_near", lambda *a, **k: True)
    rebuild._add_blends(Tx(), "m", rows, 0.01)
    assert made == [1.0, 2.0]
