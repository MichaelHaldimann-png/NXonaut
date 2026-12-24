"""A fake assembly whose parts are stacks of coaxial round pieces and plates with holes, with
real cylinders, planes and circular edges: for the tools that insert standard parts.

The modelling steps of a new standard part are replaced by the finished shape."""

from __future__ import annotations

import math
import re
from pathlib import Path

import pytest

from nx_mcp.domains.assembly import bearing_parts, fastener_parts, seating
from nx_mcp.domains.assembly import bearing_sizes as sizes
from nx_mcp.domains.assembly import standard_parts as std
from nx_mcp.kit import geom, records
from tests.kit.objects import Body, Edge, Face
from tests.kit.parts import FilePart
from tests.unit.assembly.fakes import assembly_nx, place

Z = [0.0, 0.0, 1.0]
DOWN = [0.0, 0.0, -1.0]


class Shape:
    """``cylinders``: (x, y, z0, z1, radius, hole); ``planes``: (z, up) of flat ends,
    optionally with their inner and outer radius;
    ``closed``: cylinders blind at their low end (a drilled bottom)."""

    def __init__(self, cylinders, planes, blind=()):
        self.cylinders, self.planes, self.blind = cylinders, planes, blind


def plate(z0, z1, holes, blind=()):
    return Shape([(*h, True) for h in holes], [(z0, -1), (z1, 1)], blind)


def bearing_shape(stem):
    """Bore and outside of a bearing with its two side faces."""
    row, _seals = sizes.parse(stem.removeprefix("bearing_"))
    ring = (row.bore / 2, row.outer / 2)
    return Shape([(0, 0, 0, row.width, ring[0], True), (0, 0, 0, row.width, ring[1], False)],
                 [(0, -1, *ring), (row.width, 1, *ring)])  # fmt: skip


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
        self.rims = {}
        monkeypatch.setattr(nx.uf.Modeling, "AskFaceData", self.face_data)
        monkeypatch.setattr(seating.facts, "edge", lambda tx, e: self.edges[int(e.Tag)])
        monkeypatch.setattr(
            seating.kbodies, "of",
            lambda tx, c: [self.body(c)] if self.shape(c) is not None else [],
        )  # fmt: skip
        monkeypatch.setattr(fastener_parts, "steps", lambda *a: [])
        monkeypatch.setattr(bearing_parts, "steps", lambda *a: [])

    def face_data(self, tag):
        return self.faces[int(tag)]

    def shape(self, c):
        stem = Path(c.Prototype.FullPath).stem
        if stem.startswith("bearing_"):
            return bearing_shape(stem)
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
                flat = [body.faces[n + j] for j, (pz, *_) in enumerate(shape.planes)
                        if pz == z and not (i in shape.blind and z == z0)]  # fmt: skip
                edge.GetFaces = lambda face=face, flat=flat: [face, *flat]
        for j, (z, up, *radii) in enumerate(shape.planes):
            rims = self.rims.setdefault(int(body.faces[n + j].Tag), [Edge("RIM") for _ in radii])
            for edge, radius in zip(rims, radii, strict=True):
                at_rim = [at([radius * math.cos(a), radius * math.sin(a), z]) for a in (0, 2, 4)]
                self.edges[int(edge.Tag)] = {"kind": "arc", "start": at_rim[0],
                                             "end": at_rim[0], "samples": at_rim[1:]}  # fmt: skip
            body.faces[n + j].GetEdges = lambda rims=rims: rims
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
