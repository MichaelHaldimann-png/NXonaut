"""nx_create_fasteners on a fake assembly whose parts have real cylinders and planes.

The fake shows every part as a stack of coaxial round pieces and plates with holes; the
modelling steps of a new standard part are validated in ``test_fastener_plan`` and replaced
here by the finished shape (``SHAPES``), so these tests cover reading holes, the parts' reuse,
poses, constraints and rollback.
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from nx_mcp.core import catalogue
from nx_mcp.core.catalogue import tool
from nx_mcp.domains.assembly import fastener_library as library
from nx_mcp.domains.assembly import fastener_parts, fasteners
from nx_mcp.domains.assembly import standard_parts as std
from nx_mcp.kit import geom, records
from tests.kit import run
from tests.kit.kernel import services
from tests.kit.objects import Body, Edge, Face
from tests.kit.parts import FilePart
from tests.unit.assembly.fakes import STATUS, assembly_nx, place

Z = [0.0, 0.0, 1.0]
DOWN = [0.0, 0.0, -1.0]


class Shape:
    """``cylinders``: (x, y, z0, z1, radius, hole); ``planes``: (z, up) of flat ends;
    ``closed``: cylinders blind at their low end (a drilled bottom)."""

    def __init__(self, cylinders, planes, blind=()):
        self.cylinders, self.planes, self.blind = cylinders, planes, blind


def plate(z0, z1, holes, blind=()):
    return Shape([(*h, True) for h in holes], [(z0, -1), (z1, 1)], blind)


def standard_shape(stem):
    """The solid the steps of a standard part make, from its file name."""
    number, size, length = re.fullmatch(r"iso(\d+)_(m\d+)(?:x(\d+))?", stem).groups()
    standard, size = f"ISO {number}", size.upper()
    dims = std.dimensions(standard, size, float(length) if length else None)
    if standard in std.SCREWS:
        r = dims["d"] / 2
        return Shape([(0, 0, -float(length), 0, r, False)], [(0, -1), (dims["head_height"], 1)])
    if standard == "ISO 7089":
        t = dims["thickness"]
        return Shape([(0, 0, 0, t, dims["inner_diameter"] / 2, True)], [(0, -1), (t, 1)])
    m = dims["height"]
    return Shape([(0, 0, 0, m, dims["minor_diameter"] / 2, True)], [(0, -1), (m, 1)])


class World:
    def __init__(self, nx, monkeypatch):
        self.nx, self.shapes, self.faces, self.edges, self.cache = nx, {}, {}, {}, {}
        monkeypatch.setattr(nx.uf.Modeling, "AskFaceData", self.face_data)
        monkeypatch.setattr(fasteners.facts, "edge", lambda tx, e: self.edges[int(e.Tag)])
        monkeypatch.setattr(
            fasteners.kbodies, "of",
            lambda tx, c: [self.body(c)] if self.shape(c) is not None else [],
        )  # fmt: skip
        monkeypatch.setattr(fastener_parts, "steps", lambda *a: [])

    def face_data(self, tag):
        return self.faces[int(tag)]

    def shape(self, c):
        stem = Path(c.Prototype.FullPath).stem
        return standard_shape(stem) if stem.startswith("iso") else self.shapes.get(stem)

    def body(self, c):
        """The occurrence body, its faces and edges at the component's present pose."""
        shape = self.shape(c)
        if int(c.Tag) not in self.cache:
            body = Body("OCC")
            body.faces = [self.occurrence(c, Face("F")) for _ in shape.cylinders + shape.planes]
            for i, _cylinder in enumerate(shape.cylinders):
                body.faces[i].ends = [Edge("LO"), Edge("HI")]
            self.cache[int(c.Tag)] = body
        body = self.cache[int(c.Tag)]
        n = len(shape.cylinders)

        def at(p):
            return geom.add(geom.matvec(c.r, p), c.t)

        for i, (x, y, z0, z1, radius, is_hole) in enumerate(shape.cylinders):
            face = body.faces[i]
            sign = -1 if is_hole else 1
            self.faces[int(face.Tag)] = (
                16,
                at([x, y, z0]),
                geom.matvec(c.r, Z),
                [],
                radius,
                0,
                sign,
            )
            face.GetEdges = lambda face=face: face.ends
            for edge, z in zip(face.ends, (z0, z1), strict=True):
                around = [at([x + radius * math.cos(a), y + radius * math.sin(a), z])
                          for a in (0, 2, 4)]  # fmt: skip
                self.edges[int(edge.Tag)] = {"kind": "arc", "start": around[0], "end": around[0],
                                             "samples": around[1:]}  # fmt: skip
                flat = [body.faces[n + j] for j, (pz, _up) in enumerate(shape.planes)
                        if pz == z and not (i in shape.blind and z == z0)]  # fmt: skip
                edge.GetFaces = lambda face=face, flat=flat: [face, *flat]
        for j, (z, up) in enumerate(shape.planes):
            normal = geom.matvec(c.r, Z if up > 0 else DOWN)
            self.faces[int(body.faces[n + j].Tag)] = (22, at([0, 0, z]), normal, [], 0, 0, 1)
        return body

    @staticmethod
    def occurrence(c, face):
        face.IsOccurrence, face.OwningComponent, face.OwningPart = True, c, c.OwningPart
        return face

    def part(self, name, shape, at=(0, 0, 0), rotation=None):
        proto = self.nx.new_part(f"{name}.prt")
        self.back_to_assembly()
        self.shapes[name] = shape
        return place(self.nx, proto, name, at, rotation)

    def back_to_assembly(self):
        parts = self.nx.session.Parts
        parts.Work = parts.Display = self.nx.asm

    def standard(self, stem):
        return next(p for p in self.nx.session.Parts if Path(p.FullPath).stem == stem)

    def ref(self, component, i=0):
        return self.nx.ref_of(self.body(component).faces[i], "face")


@pytest.fixture
def world(monkeypatch):
    nx = assembly_nx()
    attributes = {}
    monkeypatch.setattr(records, "set_text",
                        lambda tx, o, t, v: attributes.setdefault(int(o.Tag), {}).update({t: v}))  # fmt: skip
    monkeypatch.setattr(records, "get_text",
                        lambda tx, o, t, default=None: attributes.get(int(o.Tag), {}).get(t, default))  # fmt: skip
    monkeypatch.setattr(FilePart, "GetAllReferenceSets", lambda self: [], raising=False)
    monkeypatch.setattr(FilePart, "Expressions", [], raising=False)
    add = nx.asm.ComponentAssembly.AddComponent
    nx.added = []

    def add_component(part, *rest):
        """NX's two overloads: a path (component, load status) and a part (component)."""
        if isinstance(part, (str, Path)):
            return add(part, *rest)
        nx.added.append(part)
        return add(part.FullPath, *rest)[0]

    nx.asm.ComponentAssembly.AddComponent = add_component
    nx.attributes = attributes
    return World(nx, monkeypatch)


GRID = [(-20, -20), (20, -20), (20, 20), (-20, 20)]


def stack(world, holes=((0, 0),), lower=9):
    top = world.part("top", plate(0, 10, [(x, y, 0, 10, 4.5) for x, y in holes]), (0, 0, 10))
    base = world.part("base", plate(0, 10, [(x, y, 0, 10, lower / 2) for x, y in holes]))
    return top, base


def test_one_hole_through_two_plates_is_bolted(world):
    nx = world.nx
    top, base = stack(world)
    ok = run(nx, "nx_create_fasteners", holes=[world.ref(top)])
    assert ok.ok and ok.mutation_outcome == "committed", ok
    (row,) = ok.data["sets"]
    assert row["size"] == "M8" and row["screw"] == "ISO 4762 - M8 x 35 - 8.8"
    assert row["grip"] == 20 and not row["threaded"]
    names = [c.Name for c in nx.assembly.components()]
    assert names == ["TOP", "BASE", "ISO7089_M8", "ISO4762_M8X35", "ISO7089_M8_2", "ISO4032_M8"]
    heights = [round(c.t[2], 6) for c in nx.assembly.components()[2:]]
    assert heights == [20, 21.6, 0, -1.6]  # washer, under the head, washer, nut downwards
    assert [round(c.r[2][2]) for c in nx.assembly.components()[2:]] == [1, 1, -1, -1]
    made = {
        p["designation"]: (p["quantity"], p["created"], p["part_path"]) for p in ok.data["parts"]
    }
    assert made["ISO 7089 - 8 - 200 HV"] == (2, True, "iso7089_m8.prt")
    assert len(nx.added) == 1  # the second washer is an occurrence of the same part
    titles = [a for a in nx.attributes.values() if a["DESCRIPTION"] == "ISO 4032 - M8 - 8"]
    assert titles and any("nx_save_part" in w["message"] for w in ok.warnings)
    constraints = list(nx.assembly.positioner.Constraints)
    assert ok.data["constraints"] == len(constraints) == 8
    assert nx.assembly.positioner.applied == 4  # one solve per part
    pairs = [tuple(r.GetMovableObject().Name for r in c.refs) for c in constraints]
    assert pairs[:4] == [("ISO7089_M8", "TOP"), ("ISO7089_M8", "TOP"),
                         ("ISO4762_M8X35", "TOP"), ("ISO4762_M8X35", "ISO7089_M8")]  # fmt: skip
    assert pairs[4:] == [("ISO7089_M8_2", "BASE"), ("ISO7089_M8_2", "BASE"),
                         ("ISO4032_M8", "BASE"), ("ISO4032_M8", "ISO7089_M8_2")]  # fmt: skip
    assert [r.uses_axis for c in constraints[:2] for r in c.refs] == [True, True, False, False]


def test_a_pattern_is_filled_once_and_parts_are_shared(world):
    nx = world.nx
    top, _base = stack(world, GRID, lower=6.8)  # tapped base
    ok = run(nx, "nx_create_fasteners", holes=[world.ref(top)], equal_holes=True)
    assert ok.ok, ok
    assert len(ok.data["sets"]) == 4 and all(s["threaded"] for s in ok.data["sets"])
    assert {p["quantity"] for p in ok.data["parts"]} == {4} and len(ok.data["parts"]) == 2
    screws = [c for c in nx.assembly.components() if c.Name.startswith("ISO4762")]
    assert sorted((round(c.t[0]), round(c.t[1])) for c in screws) == sorted(GRID)
    again = run(nx, "nx_create_fasteners", holes=[world.ref(top)], equal_holes=True)
    assert again.error["code"] == "NX_ALREADY_EXISTS", again
    nx.assembly.remove_component(screws[2])
    washer = [c for c in nx.assembly.components() if c.Name.startswith("ISO7089")][2]
    nx.assembly.remove_component(washer)
    refill = run(nx, "nx_create_fasteners", holes=[world.ref(top)], equal_holes=True)
    assert refill.ok and refill.data["skipped"] == 3 and len(refill.data["sets"]) == 1, refill
    assert not any(p["created"] for p in refill.data["parts"])


def test_a_turned_stack_is_bolted_along_its_own_axis(world):
    nx = world.nx
    rx = [[0.0, 0.0, 1.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]]  # local z -> assembly x
    top = world.part("top", plate(0, 10, [(0, 0, 0, 10, 4.5)]), (10, 5, 7), rx)
    world.part("base", plate(0, 10, [(0, 0, 0, 10, 4.5)]), (0, 5, 7), rx)
    ok = run(nx, "nx_create_fasteners", holes=[world.ref(top)], standard="ISO 4017",
             washers="none")  # fmt: skip
    assert ok.ok, ok
    screw, nut = nx.assembly.components()[2:]
    assert screw.t == pytest.approx([20, 5, 7]) and nut.t == pytest.approx([0, 5, 7])
    assert [row[2] for row in screw.r] == pytest.approx([1, 0, 0])


def test_the_choice_alone_changes_nothing(world):
    nx = world.nx
    top, _base = stack(world)
    ok = run(nx, "nx_create_fasteners", holes=[world.ref(top)], insert=False)
    assert ok.ok and len(nx.assembly.components()) == 2
    assert [(p["designation"], p["quantity"]) for p in ok.data["parts"]] == [
        ("ISO 7089 - 8 - 200 HV", 2), ("ISO 4762 - M8 x 35 - 8.8", 1), ("ISO 4032 - M8 - 8", 1),
    ]  # fmt: skip


def test_refusals_change_nothing(world):
    nx = world.nx
    top, base = stack(world)
    plane = run(nx, "nx_create_fasteners", holes=[world.ref(top, 1)])
    assert plane.error["code"] == "NX_WRONG_GEOMETRY" and plane.error["field"] == "/holes/0"
    twice = run(nx, "nx_create_fasteners", holes=[world.ref(top), world.ref(base)])
    assert "share one axis" in twice.error["message"]
    short = run(nx, "nx_create_fasteners", holes=[world.ref(top)], length=20)
    assert short.error["field"] == "/length"
    other = nx.new_part("elsewhere/iso4032_m8.prt")  # someone else's part of that name
    world.back_to_assembly()
    clash = run(nx, "nx_create_fasteners", holes=[world.ref(top)])
    assert clash.error["code"] == "NX_NAME_CONFLICT", clash
    assert all(r.mutation_outcome == "not_started" for r in (plane, twice, short, clash))
    assert other in list(nx.session.Parts) and len(nx.assembly.components()) == 2


def test_an_unsolved_constraint_rolls_everything_back(world):
    nx = world.nx
    top, _base = stack(world)
    nx.assembly.solver_status = STATUS.CannotSolve
    bad = run(nx, "nx_create_fasteners", holes=[world.ref(top)])
    assert bad.error["code"] == "NX_CONSTRAINT_UNSATISFIED"
    assert bad.mutation_outcome == "rolled_back"
    assert [c.Name for c in nx.assembly.components()] == ["TOP", "BASE"]
    assert not nx.assembly.positioner.Constraints


def test_a_part_the_solver_moves_is_refused(world):
    nx = world.nx
    top, _base = stack(world)
    nx.assembly.on_solve = lambda added: top.t.__setitem__(0, 3.0)
    bad = run(nx, "nx_create_fasteners", holes=[world.ref(top)])
    assert not bad.ok and "moved TOP" in bad.error["message"]
    assert bad.mutation_outcome == "rolled_back" and top.t[0] == 0


def test_new_parts_are_the_agents_while_the_call_still_runs(world, monkeypatch):
    """The modelling steps run in the part the first step created; production NX counts it as
    the agent's only once it is tracked (gate 6)."""
    from tests.kit.kernel import KitServices

    nx = world.nx
    top, _base = stack(world)
    owned = {int(p.Tag) for p in nx.session.Parts}

    def loaded(self):
        return {int(p.Tag): str(p.FullPath) for p in self.parts()}

    monkeypatch.setattr(KitServices, "loaded", loaded, raising=False)
    monkeypatch.setattr(KitServices, "track", raising=False,
                        value=lambda self, before: owned.update(set(self.loaded()) - set(before)))  # fmt: skip
    monkeypatch.setattr(KitServices, "owns", lambda self, part: int(part.Tag) in owned)
    seen = []

    @tool(effect="model", domain="modeling", requires=("work_part",), batchable=True,
          label="Fastener test step", summary="Step", keywords=("step", "probe", "fastener"))  # fmt: skip
    def nx_create_fastener_step(tx) -> fasteners.FastenerPart:
        """Record the part a modelling step runs in."""
        seen.append(Path(tx.part.FullPath).stem)
        return {}

    step = {"tool": "nx_create_fastener_step", "arguments": {}}
    monkeypatch.setattr(fastener_parts, "steps", lambda *a: [step])
    try:
        ok = run(nx, "nx_create_fasteners", holes=[world.ref(top)])
    finally:
        catalogue.unregister("nx_create_fastener_step")
    assert ok.ok, ok
    assert seen == ["iso7089_m8", "iso4762_m8x35", "iso4032_m8"]
    assert nx.session.Parts.Work is nx.asm


def test_a_pattern_costs_one_update_and_one_switch_per_new_part(world, monkeypatch):
    """What made four sets take 52 s in live NX 2512 was repeated per part or per step."""
    from tests.kit.kernel import KitServices

    nx = world.nx
    top, _base = stack(world, holes=[(0, 0), (40, 0), (0, 40), (40, 40)])
    other = nx.assembly.components()
    switched, updates, moving = [], [], []
    real_switch, real_update = KitServices.switch, fasteners.model.update

    def switch(self, part, mode, **more):
        switched.append(Path(part.FullPath).stem)
        return real_switch(self, part, mode, **more)

    monkeypatch.setattr(KitServices, "switch", switch)
    monkeypatch.setattr(fasteners.model, "update", lambda *a: (updates.append(1), real_update(*a)))
    nx.assembly.on_solve = lambda added: moving.append(
        {r.GetMovableObject().Name for c in added for r in c.refs[:1]})  # fmt: skip

    @tool(effect="model", domain="modeling", requires=("work_part",), batchable=True,
          label="Fastener test step", summary="Step", keywords=("step", "probe", "fastener"))  # fmt: skip
    def nx_create_fastener_step(tx) -> fasteners.FastenerPart:
        """Do nothing in the new part."""
        return {}

    step = {"tool": "nx_create_fastener_step", "arguments": {}}
    monkeypatch.setattr(fastener_parts, "steps", lambda *a: [step] * 5)
    try:
        ok = run(nx, "nx_create_fasteners", holes=[world.ref(top)], equal_holes=True)
    finally:
        catalogue.unregister("nx_create_fastener_step")
    assert ok.ok, ok
    assert ok.data["constraints"] == 32
    assert switched == ["iso7089_m8", "iso4762_m8x35", "iso4032_m8"]
    # three new parts, one for all occurrences, one after each of the 16 solves
    assert len(updates) == 20, len(updates)
    # one network per new part: NX moves a group as one rigid body (live NX 2512)
    assert len(moving) == 16 and all(len(names) == 1 for names in moving)
    assert not set().union(*moving) & {c.Name for c in other}


def _save_and_forget(world, monkeypatch, names, root):
    """Save the standard parts, then leave a workspace without them: closed, their files and
    occurrences gone. A part opened from a copy has the attributes of the saved one."""
    nx = world.nx
    kept = {}
    for part in [p for p in nx.session.Parts if Path(p.FullPath).stem in names]:
        saved = run(nx, "nx_save_part", part=nx.ref_of(part, "part"))
        assert saved.ok, saved
        kept[Path(part.FullPath).stem] = dict(nx.attributes[int(part.Tag)])
        Path(part.FullPath).unlink()
        nx.assembly.root.children[:] = [
            c for c in nx.assembly.root.children if c.Prototype is not part]  # fmt: skip
        nx.session.Parts.remove(part)
    world.back_to_assembly()

    def get_text(tx, o, title, default=None):
        own = nx.attributes.get(int(o.Tag), {})
        stem = Path(str(getattr(o, "FullPath", ""))).stem
        return own.get(title, kept.get(stem, {}).get(title, default))

    monkeypatch.setattr(records, "get_text", get_text)
    return Path(root) / ".nx-mcp" / "standard-parts" / "v2406"


NAMES = ["iso7089_m8", "iso4762_m8x35", "iso4032_m8"]


def _nut_height(world, monkeypatch, value):
    """Only the nut has a named expression here; its nominal value is 6.8."""
    monkeypatch.setattr(fastener_parts, "values",
                        lambda kind, *_: {"nut_height": 6.8} if kind == "ISO 4032" else {})  # fmt: skip
    monkeypatch.setattr(library.expr, "value_or_none", lambda tx, e: e.value)
    world.standard("iso4032_m8").Expressions = [NS(Name="nut_height", value=value)]


def test_a_part_made_once_is_copied_not_modelled_again(world, monkeypatch):
    nx = world.nx
    root = services(nx).root
    top, _base = stack(world)
    first = run(nx, "nx_create_fasteners", holes=[world.ref(top)])
    assert first.ok and all(p["created"] for p in first.data["parts"]), first
    _nut_height(world, monkeypatch, 6.8)
    shelf = _save_and_forget(world, monkeypatch, NAMES, root)
    assert sorted(p.stem for p in shelf.iterdir()) == sorted(NAMES)
    monkeypatch.setattr(fastener_parts, "steps", lambda *a: pytest.fail("modelled again"))
    again = run(nx, "nx_create_fasteners", holes=[world.ref(top)])
    assert again.ok, again
    assert [p["created"] for p in again.data["parts"]] == [False] * 3
    beside = Path(nx.asm.FullPath).parent
    for name in NAMES:  # copies beside the assembly, which never points into the library
        assert (beside / f"{name}.prt").read_bytes() == (shelf / f"{name}.prt").read_bytes()
    paths = [Path(p.FullPath) for p in nx.session.Parts]
    assert not any(".nx-mcp" in p.parts for p in paths)
    assert not any("not on disk" in w["message"] for w in again.warnings)


def test_an_edited_standard_part_never_enters_the_library(world, monkeypatch):
    nx = world.nx
    top, _base = stack(world)
    assert run(nx, "nx_create_fasteners", holes=[world.ref(top)]).ok
    # a feature came or went since, another length, another height
    nx.attributes[int(world.standard("iso7089_m8").Tag)][library.FEATURES] = "7"
    nx.attributes[int(world.standard("iso4762_m8x35").Tag)][library.MARK] = "ISO 4762 - M8 x 30"
    _nut_height(world, monkeypatch, 5.0)
    shelf = _save_and_forget(world, monkeypatch, NAMES, services(nx).root)
    assert not shelf.exists()


def test_nx_may_turn_a_part_about_its_axis_but_not_tilt_it(world):
    """Live NX 2512: align/lock turned washers by 90 degrees about the hole axis."""
    nx = world.nx
    top, _base = stack(world)
    turn = [[0.0, -1.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]]
    tilt = [[1.0, 0.0, 0.0], [0.0, 0.8, -0.6], [0.0, 0.6, 0.8]]

    def rotate(by):
        def on_solve(_added):
            for c in nx.assembly.components():
                if c.Name.startswith("ISO7089"):
                    c.r = [[sum(c.r[i][k] * by[k][j] for k in range(3)) for j in range(3)]
                           for i in range(3)]  # fmt: skip

        return on_solve

    nx.assembly.on_solve = rotate(tilt)
    bad = run(nx, "nx_create_fasteners", holes=[world.ref(top)])
    assert not bad.ok and bad.mutation_outcome == "rolled_back"
    nx.assembly.on_solve = rotate(turn)
    ok = run(nx, "nx_create_fasteners", holes=[world.ref(top)])
    assert ok.ok, ok
