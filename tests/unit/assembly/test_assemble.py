"""nx_create_assembly on a fake assembly of plates with bores: the parts' faces and circular
edges exist on the prototype and, posed, on every occurrence."""

from __future__ import annotations

from pathlib import Path

import pytest

from nx_mcp.domains.assembly import assemble
from nx_mcp.kit import geom, select
from tests.kit import run as kit_run
from tests.kit.objects import Body, Edge, Face
from tests.kit.parts import FilePart
from tests.unit.assembly.fakes import ALIGN, STATUS, TYPE, assembly_nx, place

HOLES = [(20, 0, 4.5), (-20, 0, 4.5)]


class World:
    """``shapes``: file stem -> (half width, height, [(x, y, radius)]): a square plate."""

    def __init__(self, nx, monkeypatch):
        self.nx, self.shapes, self.bodies = nx, {}, {}
        self.data, self.reads = {}, []
        self.proto_faces = True  # False: NX knows no occurrence of a prototype face
        modeling = nx.uf.Modeling
        monkeypatch.setattr(modeling, "AskFaceData", self.face_data)
        monkeypatch.setattr(modeling, "AskFaceType", lambda tag: self.data[int(tag)]["code"])
        nx.uf.ModlGeneral = type("G", (), {"AskBoundingBox": staticmethod(self.box)})
        monkeypatch.setattr(assemble.facts, "edge", lambda tx, e: self.edge(e))
        monkeypatch.setattr(FilePart, "GetAllReferenceSets", lambda self: [], raising=False)
        self.add = nx.asm.ComponentAssembly.AddComponent
        self.by_part = []
        nx.asm.ComponentAssembly.AddComponent = self.add_component

    def add_component(self, part, *rest):
        if isinstance(part, str):
            made, status = self.add(part, *rest)
            self.wire(made)
            return made, status
        self.by_part.append(rest[1])
        made = self.add(part.FullPath, *rest)[0]
        self.wire(made)
        return made

    def file(self, name, half=30, height=10, holes=HOLES):
        path = Path(self.nx.root) / f"{name}.prt"
        path.write_bytes(b"prt")
        self.shapes[name] = (half, height, holes)
        return f"{name}.prt"

    def there(self, name, at=(0, 0, 0)):
        self.file(name)
        proto = self.nx.new_part(f"{name}.prt")
        parts = self.nx.session.Parts
        parts.Work = parts.Display = self.nx.asm
        component = place(self.nx, proto, name, at)
        self.wire(component)
        return component

    def solid(self, stem, owner=None):
        half, height, holes = self.shapes[stem]
        body = Body("SOLID")
        body.faces, body.edges = [], []

        def add(cls, **row):
            obj = cls("G")
            obj.IsOccurrence, obj.OwningComponent = owner is not None, owner
            obj.OwningPart = self.nx.asm if owner is not None else None
            self.data[int(obj.Tag)] = {"owner": owner, **row}
            return obj

        for i in range(3):
            for sign in (1, -1):
                n = [float(sign) if k == i else 0.0 for k in range(3)]
                p = [half * n[0], half * n[1], height if n[2] > 0 else 0.0]
                body.faces.append(add(Face, code=select.FACE_PLANE, p=p, d=n, r=0.0))
        for x, y, radius in holes:
            body.faces.append(add(Face, code=select.FACE_CYLINDER, p=[x, y, 0], d=[0, 0, 1],
                                  r=radius, h=height))  # fmt: skip
            for z in (0, height):
                e = add(Edge, code=0, p=[x, y, z], d=[0, 0, 1], r=radius)
                e.SolidEdgeType = 2
                body.edges.append(e)
        return body

    def wire(self, component):
        proto = component.Prototype
        stem = Path(proto.FullPath).stem
        if stem not in self.bodies:
            self.bodies[stem] = self.solid(stem)
        proto.Bodies[:] = [self.bodies[stem]]
        own, seen = self.bodies[stem], self.solid(stem, component)
        pairs = {int(own.Tag): seen}
        if self.proto_faces:
            pairs |= {int(a.Tag): b for a, b in zip(own.faces + own.edges, seen.faces + seen.edges,
                                                   strict=True)}  # fmt: skip
        component.FindOccurrence = lambda obj: pairs.get(int(obj.Tag))
        component.seen = seen

    def posed(self, tag):
        row = self.data[int(tag)]
        p, d, c = list(map(float, row["p"])), row["d"], row["owner"]
        if c is not None:
            p, d = geom.add(geom.matvec(c.r, p), c.t), geom.matvec(c.r, d)
        return row, p, d

    def face_data(self, tag):
        self.reads.append(self.data[int(tag)]["owner"])
        row, p, d = self.posed(tag)
        return row["code"], p, d, [], row["r"], 0, 1

    def box(self, tag):
        row, p, _d = self.posed(tag)
        r = row["r"] or 1.0
        return [v - r for v in p] + [v + r for v in p]

    def edge(self, e):
        row, p, d = self.posed(e.Tag)
        return {"kind": "arc", "center": p, "normal": d, "radius": row["r"], "start": p, "end": p}

    def names(self):
        return [c.Name for c in self.nx.assembly.components()]

    def at(self, name):
        c = next(c for c in self.nx.assembly.components() if c.Name == name)
        return [round(v, 6) + 0.0 for v in c.t]


@pytest.fixture
def world(monkeypatch):
    return World(assembly_nx(), monkeypatch)


def run(nx, tool, **args):
    """The assembly is named: with the parts loaded the work part alone is ambiguous."""
    return kit_run(nx, tool, part="asm.prt", **args)


def touch(a, b, **more):
    return {"type": "touch", "a": f"{a}/-z", "b": f"{b}/+z", **more}


def bolt(a, b, x):
    return {"type": "align_lock", "a": f"{a}/d9@{x},0,0", "b": f"{b}/d9@{x},0,0"}


def test_a_stack_is_added_placed_and_solved_once(world):
    nx, plate = world.nx, world.file("plate")
    names = ["BASE", "MID", "TOP"]
    ok = run(
        nx, "nx_create_assembly",
        components=[{"path": plate, "name": n} for n in names],
        constraints=[c for a, b in (("TOP", "MID"), ("MID", "BASE"))
                     for c in (touch(a, b), bolt(a, b, 20), bolt(a, b, -20))],
    )  # fmt: skip
    assert ok.ok and ok.mutation_outcome == "committed", ok
    assert world.names() == names and world.by_part == ["MID", "TOP"]
    assert [world.at(n) for n in names] == [[0, 0, 0], [0, 0, 10], [0, 0, 20]]
    assert ok.data["fixed"] == "BASE" and len(ok.data["constraints"]) == 6
    assert ok.data["max_gap"] == 0 and "unconstrained" not in ok.data
    made = list(nx.assembly.positioner.Constraints)
    assert [c.ConstraintType for c in made] == [TYPE.Fix] + [
        TYPE.Touch, TYPE.AlignLock, TYPE.AlignLock] * 2  # fmt: skip
    assert made[1].ConstraintAlignment == ALIGN.ContraAlign
    assert [r.uses_axis for r in made[2].refs] == [True, True]
    assert nx.assembly.positioner.applied == 2  # the fix, then all the others together
    # Faces were ranked on the prototype only: once for three occurrences.
    planes = [r for r in world.reads if r is None]
    assert len(planes) == 8


def test_later_calls_add_to_what_is_there(world):
    nx = world.nx
    base = world.there("base", (5, 6, 7))
    plate = world.file("plate")
    ok = run(nx, "nx_create_assembly", components=[{"path": plate}, {"path": plate}],
             constraints=[touch("PLATE", base.ref), touch("plate_2", "Plate")])  # fmt: skip
    assert ok.ok, ok
    assert world.names() == ["BASE", "PLATE", "PLATE_2"] and "fixed" not in ok.data
    assert [world.at(n)[2] for n in world.names()] == [7, 17, 27] and "moved" not in ok.data
    world.there("loose", (90, 0, 0))
    more = run(nx, "nx_create_assembly", components=[], constraints=[
        {"type": "distance", "a": "LOOSE/-x", "b": "PLATE/+x", "value": 4}])  # fmt: skip
    assert more.ok and more.data["moved"] == ["LOOSE"], more
    assert world.at("LOOSE") == [64, 0, 0]  # half width, gap, half width


def test_a_distance_nx_measures_the_other_way_is_turned(world):
    nx, plate = world.nx, world.file("plate")

    def solve(added):
        for c in added:
            if c.ConstraintType == TYPE.Distance:
                top = c.refs[0].GetMovableObject()
                top.t[2] = 10.0 - c.Expression.Value  # NX's sign runs against the normal

    nx.assembly.on_solve = solve
    ok = run(nx, "nx_create_assembly",
             components=[{"path": plate, "name": "A"}, {"path": plate, "name": "B"}],
             constraints=[touch("B", "A", type="distance", value=5)])  # fmt: skip
    assert ok.ok, ok
    assert world.at("B") == [0, 0, 15]
    assert nx.assembly.positioner.Constraints[1].Expression.Value == -5


def test_ambiguous_and_missing_geometry_names_the_choices_and_keeps_nothing(world):
    plate = world.file("plate")
    parts = [{"path": plate, "name": "A"}, {"path": plate, "name": "B"}]
    many = run(world.nx, "nx_create_assembly", components=parts, constraints=[
        touch("B", "A"), {**bolt("B", "A", 0), "a": "B/d9"}])  # fmt: skip
    assert many.error["code"] == "NX_AMBIGUOUS_REFERENCE", many
    assert many.error["field"] == "/constraints/1/a"
    assert many.error["details"]["candidates"] == ["d9@20,0,0", "d9@-20,0,0"]
    none = run(world.nx, "nx_create_assembly", components=parts, constraints=[
        {**bolt("B", "A", 0), "a": "B/d8"}])  # fmt: skip
    assert none.error["code"] == "NX_NOT_FOUND" and none.error["details"]["diameters"] == [9]
    assert many.mutation_outcome == "rolled_back"
    assert world.names() == []


def test_wrong_names_and_arguments_are_refused_before_anything_is_added(world):
    plate = world.file("plate")
    parts = [{"path": plate, "name": "A"}, {"path": plate, "name": "B"}]

    def refused(constraints, components=parts):
        out = run(world.nx, "nx_create_assembly", components=components, constraints=constraints)
        assert not out.ok and out.mutation_outcome == "not_started", out
        return out.error

    assert refused([touch("C", "A")])["field"] == "/constraints/0/a"
    assert refused([touch("B", "A"), touch("B", "A", value=3)])["field"] == "/constraints/1/value"
    assert refused([{"type": "touch", "a": "B/-z", "b": "A"}])["field"] == "/constraints/0/b"
    assert "names no geometry" in refused([{**touch("B", "A"), "a": "B/top"}])["message"]
    assert refused([{"type": "fix", "a": "A/+z"}])["field"] == "/constraints/0/a"
    twice = refused([], [parts[0], {"path": plate, "name": "a"}])
    assert twice["field"] == "/components/1/name"
    assert refused([], [])["code"] == "NX_INVALID_ARGUMENT"


def test_what_does_not_solve_together_is_solved_one_component_at_a_time(world):
    nx, plate = world.nx, world.file("plate")
    calls = []

    def solve(added):
        calls.append(len(added))
        status = STATUS.CannotSolve if len(added) > 1 else STATUS.Solved
        for c in added:
            c.status = status

    nx.assembly.on_solve = solve
    names = "ABC"
    ok = run(nx, "nx_create_assembly", components=[{"path": plate, "name": n} for n in names],
             constraints=[touch("C", "B"), touch("B", "A")])  # fmt: skip
    assert ok.ok, ok
    assert calls == [1, 2, 1, 1] and any("component by component" in w["message"]
                                         for w in ok.warnings)  # fmt: skip


def test_a_contradiction_is_named_and_rolled_back(world):
    nx, plate = world.nx, world.file("plate")
    nx.assembly.solver_status = STATUS.OverConstrained
    bad = run(nx, "nx_create_assembly",
              components=[{"path": plate, "name": "A"}, {"path": plate, "name": "B"}],
              constraints=[touch("B", "A"), touch("B", "A", type="distance", value=5)])  # fmt: skip
    assert bad.error["code"] == "NX_CONSTRAINT_UNSATISFIED", bad
    assert bad.mutation_outcome == "rolled_back" and world.names() == []
    (row,) = bad.error["details"]["contradicting"]
    assert row == {"constraint": 1, "distance": 5, "angle": 0}


def test_a_solved_constraint_whose_faces_do_not_meet_is_refused(world):
    nx, plate = world.nx, world.file("plate")

    def drift(added):
        if added[0].ConstraintType != TYPE.Fix:
            added[0].refs[0].GetMovableObject().t[2] += 2.0

    nx.assembly.on_solve = drift
    bad = run(nx, "nx_create_assembly",
              components=[{"path": plate, "name": "A"}, {"path": plate, "name": "B"}],
              constraints=[touch("B", "A")])  # fmt: skip
    assert bad.error["code"] == "NX_VERIFICATION_FAILED" and world.names() == []


def test_concentric_takes_the_rim_and_faces_come_from_occurrences_when_needed(world):
    nx, world.proto_faces = world.nx, False
    base = world.there("base", (100, 0, 0))
    plate, ring = world.file("plate"), world.file("ring", holes=[(0, 0, 15)])
    ok = run(nx, "nx_create_assembly",
             components=[{"path": plate}, {"path": ring}],
             constraints=[
                 {"type": "concentric", "a": "PLATE/d9@20,0,0", "b": "BASE/d9@-20,0,10"},
                 {"type": "align_lock", "a": "RING/axis", "b": "PLATE/d9@20,0,0"},
             ])  # fmt: skip
    assert ok.ok, ok
    assert world.at("PLATE") == [60, 0, 10] and world.at("RING")[:2] == [80, 0]
    assert base.t == [100, 0, 0]
    faces = run(nx, "nx_create_assembly", components=[], constraints=[
        {"type": "concentric", "a": "RING/" + nx.ref_of(base.seen.faces[6], "face"),
         "b": "BASE/d9@20,0,0"}])  # fmt: skip
    assert faces.error["field"] == "/constraints/0/a"


def test_centering_takes_a_pair_in_one_text(world):
    base = world.there("base", (3, 0, 0))
    small = world.file("small", half=5, holes=[])
    ok = run(world.nx, "nx_create_assembly", components=[{"path": small, "translation": [50, 9, 0]}],
             constraints=[{"type": "center_2_2", "a": "SMALL/-x|+x", "b": "BASE/-x|+x"}])  # fmt: skip
    assert ok.ok, ok
    assert world.at("SMALL") == [3, 9, 0] and base.t == [3, 0, 0]
    refs = world.nx.assembly.positioner.Constraints[0].refs
    assert [r.GetMovableObject().Name for r in refs] == ["SMALL", "SMALL", "BASE", "BASE"]
    one = run(world.nx, "nx_create_assembly", components=[],
              constraints=[{"type": "center_2_2", "a": "SMALL/-x", "b": "BASE/-x|+x"}])  # fmt: skip
    assert "second geometry in a" in one.error["message"]


def test_an_explosion_by_itself_uses_the_occurrences_faces(world, monkeypatch):
    from nx_mcp.domains.assembly import taking_apart

    nx = world.nx
    low, top = world.there("BASE"), world.there("LID", (0, 0, 10))
    sizes = {}

    def box(tag):
        row, p, d = world.posed(tag)
        half, height, _holes = world.shapes[row["owner"].Name]
        at = row["owner"].t
        whole = [at[0] - half, at[1] - half, at[2], at[0] + half, at[1] + half, at[2] + height]
        if row["r"]:
            r = row["r"]
            return [p[0] - r, p[1] - r, at[2], p[0] + r, p[1] + r, at[2] + height]
        i = max(range(3), key=lambda k: abs(d[k]))
        whole[i] = whole[i + 3] = p[i]
        return whole

    def face_data(tag):
        row, p, d = world.posed(tag)
        return row["code"], p, d, box(tag), row["r"], 0, -1 if row["r"] else 1

    def bounds(tx, bodies, exact=False):
        boxes = [box(f.Tag) for b in bodies for f in b.GetFaces()]
        return ([min(b[i] for b in boxes) for i in range(3)],
                [max(b[i + 3] for b in boxes) for i in range(3)])  # fmt: skip

    monkeypatch.setattr(nx.uf.Modeling, "AskFaceData", face_data)
    monkeypatch.setattr(taking_apart.measure, "bounds", bounds)
    shots = []
    monkeypatch.setattr(taking_apart, "frame", lambda tx, part, points: sizes.update(n=len(points)))
    monkeypatch.setattr(taking_apart, "picture", lambda tx, part, path: shots.append(path) or path)
    ok = run(nx, "nx_create_explosion", name="AUTO", auto="components", picture="out/a.png")
    assert ok.ok and not ok.warnings, ok
    assert [s["name"] for s in ok.data["order"]] == ["BASE", "LID"]
    assert ok.data["order"][1]["offset"][:2] == [0, 0] and ok.data["order"][1]["offset"][2] > 0
    assert ok.data["moved_count"] == 1 and ok.data["components"] == []
    assert len(shots) == 1 and Path(shots[0]).parts[-2:] == ("out", "a.png")
    assert sizes["n"] == 16
    ex = nx.assembly.explosions[0]
    lift = ok.data["order"][1]["offset"][2]
    assert ex.pose(top)[0] == pytest.approx([0, 0, 10 + lift], abs=1e-3)
    assert ex.pose(low)[0] == [0, 0, 0] and top.t == [0, 0, 10]
    # The fixed component stays; a placement moves on top of the automatic offsets.
    fix = run(
        nx, "nx_create_assembly_constraint", type="fix", component=nx.ref_of(top, "component")
    )
    assert fix.ok, fix
    held = run(nx, "nx_create_explosion", name="HELD", auto="parts", placements=[
        {"component": nx.ref_of(low, "component"), "offset": [0, 0, -99]}])  # fmt: skip
    assert held.ok and held.data["order"][0]["name"] == "LID", held
    assert nx.assembly.explosions[1].pose(low)[0] == [0, 0, -99]
    bad = run(nx, "nx_create_explosion", name="X", auto="parts", picture="x.png", display=False)
    assert bad.error["field"] == "/picture" and bad.mutation_outcome == "not_started"
