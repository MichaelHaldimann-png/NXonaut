"""Which edges of a filleted or drafted shape get a dimension."""

from types import SimpleNamespace as NS

from nx_mcp.domains.drawing import layout, placing, view_edges, worth
from nx_mcp.kit import drawing


def line(ref, x, length=40.0, **more):
    return {"id": ref, "type": "line", "orientation": "vertical", "length": length,
            "start": [x, 0], "end": [x, length], "center": [x, length / 2], **more}  # fmt: skip


def level(ref, y, length=100.0, **more):
    return {"id": ref, "type": "line", "orientation": "horizontal", "length": length,
            "start": [0, y], "end": [length, y], "center": [length / 2, y], **more}  # fmt: skip


def bore(ref, x, y, radius, **more):
    end = [x + radius, y]
    return {"id": ref, "type": "circle", "center": [x, y], "radius": radius,
            "start": end, "end": end, **more}  # fmt: skip


def arc(ref, x, y, radius, **more):
    return {**bore(ref, x, y, radius), "end": [x, y + radius], **more}


def forged(extra=8):
    """A rod: two bores, an eye, many draft edges and fillet run-outs."""
    rows = [
        line("e:1", 0), line("e:2", 100, sloped=True), level("e:3", 0), level("e:4", 40),
        bore("e:5", 20, 20, 10), bore("e:6", 80, 20, 5), arc("e:7", 20, 20, 16, length=60),
        arc("e:8", 50, 60, 25.739, tangent=True), line("e:9", 34.115, tangent=True),
    ]  # fmt: skip
    rows += [line(f"e:{20 + i}", 30 + 4 * i, sloped=True) for i in range(extra)]
    rows += [arc(f"e:{40 + i}", 50, 5 * i, 3 + i) for i in range(extra)]
    return rows


def test_a_shape_with_many_fillets_keeps_bores_and_outer_sizes():
    chosen = worth.choose(forged())
    assert chosen.simplified
    assert {e["id"] for e in chosen.positions} == {"e:1", "e:2", "e:3", "e:4", "e:5", "e:6"}
    assert {e["id"] for e in chosen.sizes} == {"e:5", "e:6", "e:7"}  # the eye around a bore
    eye = next(e for e in chosen.sizes if e["id"] == "e:7")
    assert eye["eye"]  # its outer size is a diameter, drafted or not
    assert ("radius", 25.739) in chosen.left and ("radius", 16) not in chosen.left


def test_few_sizes_and_plain_parts_keep_all_but_the_tangent_edges():
    few = worth.choose(forged(extra=1))
    assert not few.simplified
    ids = {e["id"] for e in few.positions}
    assert "e:20" in ids and not ids & {"e:8", "e:9"}
    plain = [e for e in forged(extra=12) if not e.get("tangent")]
    assert not worth.choose(plain).simplified
    assert worth.choose(plain).left == set()


def test_an_eye_is_a_diameter_and_a_corner_around_its_hole_a_radius():
    rows = [level("e:1", 0), level("e:2", 40, tangent=True), bore("e:3", 20, 20, 7),
            arc("e:4", 20, 20, 15, length=30), arc("e:5", 20, 20, 15, length=30, start=[5, 20]),
            arc("e:6", 20, 20, 14.563, length=40), bore("e:7", 90, 30, 3),
            arc("e:8", 90, 30, 10, length=15.7)]  # fmt: skip
    chosen = worth.choose(rows)
    assert not chosen.simplified
    assert [(e["id"], bool(e.get("eye"))) for e in chosen.sizes] == [
        ("e:3", False), ("e:7", False), ("e:4", True), ("e:8", False)]  # fmt: skip
    assert ("radius", 14.563) in chosen.left  # a draft edge nobody needs


def test_positions_closer_than_a_millimetre_are_one():
    rows = [line("e:1", 0, 5), line("e:2", 0.4), line("e:3", 50, 10), line("e:4", 50.5, 30),
            line("e:5", 119.5), line("e:6", 120, 5)]  # fmt: skip
    points = [(e["id"], e["center"][0]) for e in rows]
    kept = [ref for ref, _ in worth.merged(points, rows, 1.0)]
    assert kept == ["e:1", "e:4", "e:6"]  # the ends, and the longer line inside
    small = [(r, v / 20) for r, v in points]  # a 6 mm part keeps its small steps
    assert len(worth.merged(small, rows, 1.0)) == 6 - 3
    assert len(worth.merged([("e:1", 0), ("e:3", 0.5), ("e:6", 6)], rows, 1.0)) == 3


def test_the_plan_of_a_view_names_what_it_left_out():
    plan = placing.plan_view("v:1", [0, 0, 100, 40], forged(), 1.0, near=1.0)
    assert plan.simplified and ("radius", 25.739) in plan.skipped
    kinds = [r.arguments["kind"] for r in plan.radials]
    assert kinds == ["diameter"] * 3  # the eye and both bores


def test_the_chamfer_of_a_bore_is_not_its_eye():
    rows = [*forged(), bore("e:80", 80, 20, 5.5, sloped=True), arc("e:81", 80, 20, 9, sloped=True)]
    ids = {e["id"] for e in worth.choose(rows).sizes}
    assert "e:81" in ids and "e:80" not in ids


def test_the_rest_of_a_pocket_end_between_its_radii_is_no_size():
    rest = [level("e:60", 15, 4), level("e:61", 24, 4)]
    corners = [{"id": f"e:{70 + i}", "type": "other", "center": [0, 0],
                "start": e["start"], "end": e["end"]} for i, e in enumerate(rest)]  # fmt: skip
    border = [-7, -7, 107, 47]
    few = worth.choose([*forged(extra=0), *rest, *corners], border)
    assert not few.simplified and not {"e:60", "e:61"} & {e["id"] for e in few.positions}
    # Alone they would be the outer horizontal lines of a view with round ends.
    lone = [e for e in forged() if e["id"] not in ("e:3", "e:4")]
    many = worth.choose([*lone, *rest], border)
    assert many.simplified and not {"e:60", "e:61"} & {e["id"] for e in many.positions}


def test_equal_deviations_are_one_plus_minus_value():
    want = {"length": 110, "upper": 0.02, "lower": -0.02}
    assert layout.tolerance_of(want) == {"type": "symmetric", "upper": 0.02}
    assert layout.tolerance_name(want) == "110 ±0.02"
    assert layout.tolerance_of({**want, "lower": 0})["type"] == "bilateral"


def ends(monkeypatch, faces, smooth):
    data = dict(enumerate(faces))
    monkeypatch.setattr(view_edges.select, "face_data", lambda tx, face: data[face.Tag])
    monkeypatch.setattr(drawing, "smooth", lambda tx, edge: smooth)
    edge = NS(GetFaces=lambda: [NS(Tag=i) for i in data])
    return view_edges.edge_ends(None, edge, (0, 0, 1), {})


def test_an_edge_without_a_wall_along_the_view_is_tangent_or_sloped(monkeypatch):
    plane, cylinder = view_edges.select.FACE_PLANE, view_edges.select.FACE_CYLINDER
    o = (0, 0, 0)
    top, side = (plane, o, (0, 0, 1)), (plane, o, (1, 0, 0))
    drafted = (plane, o, (0.996, 0, 0.087))
    assert ends(monkeypatch, [top, side], False) == ""
    assert ends(monkeypatch, [side, (cylinder, o, (0, 1, 0))], True) == ""
    assert ends(monkeypatch, [top, (cylinder, o, (0, 0, 1))], False) == ""  # a bore
    assert ends(monkeypatch, [top, (cylinder, o, (0, 1, 0))], True) == "tangent"
    assert ends(monkeypatch, [top, drafted], False) == "sloped"
    assert ends(monkeypatch, [top], False) == ""  # one face: nothing to compare
