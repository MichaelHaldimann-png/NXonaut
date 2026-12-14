"""nx_create_hole on several faces and with depth until_next, on the shared fake."""

from tests.kit import run
from tests.kit.objects import point
from tests.unit.modeling.test_holes_threads import committed, hole_nx


def _per_point_directions(nx):
    """Let the fake hole report each point's direction: into the face it lies on."""
    original = nx.hooks["HolePackageBuilder"]

    def commit(b):
        f = original(b)
        points = [p.Coordinates for p in b.HolePosition.AddToSection.calls[0][0][0][0][1]]

        def direction(p):
            if abs(p.Z - 20) < 1e-9:
                return point(0, 0, -1)
            return point(-1, 0, 0)

        f.GetDirections = lambda: [direction(p) for p in points]
        return f

    nx.on_commit("HolePackageBuilder", commit)


def test_until_next_drills_one_wall_without_a_break_through_warning():
    nx, block, top, B = hole_nx()
    ok = run(nx, "nx_create_hole", face=top.ref, positions=[[10, 10]], diameter=5,
             depth="through_thickness")  # fmt: skip
    assert ok.ok, ok
    b = committed(nx, "HolePackageBuilder")
    assert b.HoleDepthLimitOption is B.HoleDepthLimitOptions.UntilNext
    assert "RightHandSide" not in b.GeneralSimpleHoleDepth.__dict__  # no blind depth set
    assert ok.data["depth"] is None and ok.data["nominal"] is None
    assert not [w for w in ok.warnings or [] if "breaks through" in w.get("message", "")]


def test_until_next_also_as_its_own_name():
    nx, block, top, B = hole_nx()
    ok = run(nx, "nx_create_hole", face=top.ref, positions=[[30, 20, 20]], diameter=4,
             depth="until_next")  # fmt: skip
    assert ok.ok, ok
    assert committed(nx, "HolePackageBuilder").HoleDepthLimitOption is (
        B.HoleDepthLimitOptions.UntilNext
    )


def test_positions_on_two_faces_make_one_hole_feature_with_their_own_directions():
    nx, block, top, B = hole_nx()
    side = block.face((1, 0, 0))
    _per_point_directions(nx)
    ok = run(nx, "nx_create_hole", faces=[top.ref, side.ref],
             positions=[[10, 10, 20], [60, 20, 10]], diameter=4, depth="until_next")  # fmt: skip
    assert ok.ok, ok
    holes = [x for x in nx.builders if x.kind == "HolePackageBuilder" and x.commits]
    assert len(holes) == 1  # one Hole feature
    assert ok.data["directions"] == [[0, 0, -1], [-1, 0, 0]]
    assert ok.data["positions"] == [[10, 10, 20], [60, 20, 10]]


def test_a_position_on_none_of_the_faces_is_refused_before_nx():
    nx, block, top, B = hole_nx()
    side = block.face((1, 0, 0))
    bad = run(nx, "nx_create_hole", faces=[top.ref, side.ref],
              positions=[[10, 10, 20], [30, 0, 10]], diameter=4, depth=5)  # fmt: skip
    assert not bad.ok and bad.error["field"] == "/positions/1"
    assert bad.mutation_outcome == "not_started"
    assert not [x for x in nx.builders if x.kind == "HolePackageBuilder"]


def test_face_and_faces_are_exclusive():
    nx, block, top, B = hole_nx()
    side = block.face((1, 0, 0))
    both = run(nx, "nx_create_hole", face=top.ref, faces=[top.ref, side.ref],
               positions=[[10, 10, 20]], diameter=4, depth=5)  # fmt: skip
    assert not both.ok and both.error["code"] == "NX_INVALID_ARGUMENT"
    neither = run(nx, "nx_create_hole", positions=[[10, 10, 20]], diameter=4, depth=5)
    assert not neither.ok and neither.error["field"] == "/face"


def test_face_normal_finds_the_faces_of_the_positions():
    nx, block, top, B = hole_nx()
    _per_point_directions(nx)
    ok = run(nx, "nx_create_hole", face_normal="z", positions=[[10, 10, 20], [30, 20, 20]],
             diameter=4, depth="until_next")  # fmt: skip
    assert ok.ok, ok
    assert ok.data["positions"] == [[10, 10, 20], [30, 20, 20]]
    two = run(nx, "nx_create_hole", face_normal=[0, 0, 1], positions=[[10, 10, 20]],
              diameter=4, depth="until_next")  # fmt: skip
    assert two.ok, two


def test_face_normal_refusals():
    nx, block, top, B = hole_nx()
    off = run(nx, "nx_create_hole", face_normal="z", positions=[[10, 10, 5]], diameter=4,
              depth="until_next")  # fmt: skip
    assert off.error["code"] == "NX_INVALID_ARGUMENT" and off.error["field"] == "/positions/0"
    assert off.mutation_outcome == "not_started"
    flat = run(nx, "nx_create_hole", face_normal="z", positions=[[10, 10]], diameter=4,
               depth="until_next")  # fmt: skip
    assert flat.error["field"] == "/positions/0"
    both = run(nx, "nx_create_hole", face=top.ref, face_normal="z", positions=[[10, 10, 20]],
               diameter=4, depth="until_next")  # fmt: skip
    assert both.error["field"] == "/face_normal"
