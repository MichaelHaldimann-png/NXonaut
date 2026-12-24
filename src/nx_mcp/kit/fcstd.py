"""A FreeCAD file (``.FCStd``) opened safely: its objects, their properties and shapes.

    doc = fcstd.read(path)
    pad = doc.objects["Pad"]
    pad.type, pad.label, pad.get("Length"), pad.links("Profile")
    model = doc.shape(pad)              # kit.brep.Model of its saved geometry, or None

An FCStd is a ZIP with ``Document.xml`` (the feature tree: every object with its typed
properties) and one BREP text file per shape. Such files come from strangers, so this
reader only ever reads numbers and names:

- nothing is unpacked to disk, and no member name is used as a path;
- sizes are checked before and while a member is unpacked (``MAX_*``);
- XML with a DOCTYPE or entities is refused (no entity expansion, no external files);
- Python objects, macros and expressions in the file are never run: a scripted object is
  only its type name here, a property of an unknown type is left out.

NX-free. ``FcstdError`` says what is wrong with a file.
"""

from __future__ import annotations

import math
import struct
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.etree import ElementTree
from xml.parsers import expat

from nx_mcp.kit import brep

MAX_MEMBERS = 50_000
MAX_XML = 200_000_000
MAX_SHAPE = 300_000_000
MAX_DEPTH = 100
MAX_ELEMENTS = 5_000_000


class FcstdError(ValueError):
    """The file is no readable FreeCAD document."""


@dataclass
class Obj:
    """One document object. ``props`` holds plain values: numbers, text, booleans, lists,
    links ``[(object name, sub name)]``, placements as 3x4 matrices, a sketch's
    ``Geometry`` and ``Constraints`` as dicts."""

    name: str
    type: str
    label: str = ""
    props: dict[str, Any] = field(default_factory=dict)
    enums: dict[str, list[str]] = field(default_factory=dict)
    shapes: dict[str, str] = field(default_factory=dict)  # property -> ZIP member
    types: dict[str, str] = field(default_factory=dict)  # property -> FreeCAD's type of it

    def get(self, name: str, default: Any = None) -> Any:
        value = self.props.get(name)
        return default if value is None else value

    def number(self, name: str, default: float = 0.0) -> float:
        value = self.props.get(name)
        return float(value) if isinstance(value, (int, float)) else default

    def links(self, name: str) -> list[tuple[str, str]]:
        value = self.props.get(name)
        return value if isinstance(value, list) and all(
            isinstance(v, tuple) for v in value) else []  # fmt: skip

    def link(self, name: str) -> str | None:
        found = self.links(name)
        return found[0][0] if found else None


@dataclass
class Document:
    objects: dict[str, Obj]
    version: str
    _zip_path: Path
    _sizes: dict[str, int]
    _models: dict[str, brep.Model | None] = field(default_factory=dict)

    def shape(self, obj: Obj, prop: str = "Shape") -> brep.Model | None:
        """The saved geometry of ``obj``, None when it has none. Raises
        :class:`kit.brep.BrepError` for geometry the reader does not cover."""
        member = obj.shapes.get(prop)
        if not member or not self._sizes.get(member):
            return None
        if member not in self._models:
            if not member.casefold().endswith((".brp", ".brep")):
                raise brep.BrepError("the shape is saved in FreeCAD's binary form")
            with zipfile.ZipFile(self._zip_path) as z:
                self._models[member] = brep.parse(_member(z, member, MAX_SHAPE))
        return self._models[member]

    def filleted_edges(self, obj: Obj) -> list[tuple[int, float, float]]:
        """``[(edge number, size, size)]`` of a Part fillet or chamfer (a small binary
        list in the file: a count, then a number and two sizes per edge)."""
        member = obj.shapes.get("Edges")
        if not member:
            return []
        with zipfile.ZipFile(self._zip_path) as z:
            data = _member(z, member, 10_000_000)
        if len(data) < 4 or len(data) != 4 + 20 * int.from_bytes(data[:4], "little"):
            return []
        rows = list(struct.iter_unpack("<idd", data[4:]))
        return rows if all(math.isfinite(v) for r in rows for v in r) else []


def _member(z: zipfile.ZipFile, name: str, limit: int) -> bytes:
    """The unpacked member, never more than ``limit`` bytes whatever its header says."""
    try:
        with z.open(name) as stream:
            data = stream.read(limit + 1)
    except KeyError:
        raise FcstdError(f"{name[:80]} is missing in the file") from None
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError, OSError) as error:
        raise FcstdError(f"{name[:80]} cannot be unpacked: {error}") from None
    except Exception as error:  # zlib.error has no common base
        raise FcstdError(f"{name[:80]} is damaged: {error}") from None
    if len(data) > limit:
        raise FcstdError(f"{name[:80]} is larger than {limit // 1_000_000} MB")
    return data


def _xml(data: bytes) -> ElementTree.Element:
    """The element tree of ``data``; a DOCTYPE, an entity or a runaway tree is refused."""
    builder = ElementTree.TreeBuilder()
    depth = count = 0
    parser = expat.ParserCreate()

    def refuse(*_args):
        raise FcstdError("Document.xml declares a DOCTYPE or entities, which FreeCAD never writes")

    def start(tag, attributes):
        nonlocal depth, count
        depth, count = depth + 1, count + 1
        if depth > MAX_DEPTH or count > MAX_ELEMENTS:
            raise FcstdError("Document.xml is nested too deep or too large")
        builder.start(tag, attributes)

    def end(tag):
        nonlocal depth
        depth -= 1
        builder.end(tag)

    parser.StartDoctypeDeclHandler = refuse
    parser.EntityDeclHandler = refuse
    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = builder.data
    try:
        parser.Parse(data, True)
        return builder.close()
    except expat.ExpatError as error:
        raise FcstdError(f"Document.xml is damaged: {error}") from None


# ---------------------------------------------------------------------------
# Property values


def _float(e, name: str) -> float:
    try:
        value = float(e.get(name, ""))
    except ValueError:
        raise FcstdError(f"{e.tag}/{name} is not a number") from None
    if not math.isfinite(value):
        raise FcstdError(f"{e.tag}/{name} is not finite")
    return value


def _int(e, name: str, default: int = 0) -> int:
    try:
        return int(e.get(name, default))
    except ValueError:
        raise FcstdError(f"{e.tag}/{name} is not a whole number") from None


def placement(e) -> tuple:
    """The 3x4 matrix of a ``PropertyPlacement`` element (position and quaternion)."""
    x, y, z, w = (_float(e, f"Q{i}") for i in range(4))
    size = math.sqrt(x * x + y * y + z * z + w * w)
    if size < 1e-12:
        raise FcstdError("a placement has no rotation")
    x, y, z, w = x / size, y / size, z / size, w / size
    return (
        (1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w), _float(e, "Px")),
        (2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w), _float(e, "Py")),
        (2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y), _float(e, "Pz")),
    )


def _xy(e, prefix: str) -> list[float]:
    return [_float(e, prefix + "X"), _float(e, prefix + "Y")]


def _geometry(e) -> dict:
    """One sketch curve: ``{"kind", "construction", ...}`` in sketch coordinates."""
    kind = (e.get("type") or "").removeprefix("Part::Geom")
    out: dict[str, Any] = {"kind": "other", "type": kind, "construction": False}
    flag = e.find("Construction")
    if flag is not None:
        out["construction"] = flag.get("value") in ("1", "true")
    for extension in e.iter("GeoExtension"):
        if extension.get("type") == "Sketcher::SketchGeometryExtension":
            flags = extension.get("geometryModeFlags", "")
            if len(flags) > 1 and set(flags) <= {"0", "1"}:  # bit 1: construction
                out["construction"] = flags[-2] == "1"
            out["internal"] = extension.get("internalGeometryType", "0") != "0"
    if kind == "LineSegment" and (line := e.find("LineSegment")) is not None:
        out.update(kind="line", start=_xy(line, "Start"), end=_xy(line, "End"))
    elif kind == "Point" and (point := e.find("GeomPoint")) is not None:
        out.update(kind="point", center=[_float(point, "X"), _float(point, "Y")])
    elif kind in ("Circle", "ArcOfCircle") and (arc := e.find(kind)) is not None:
        turn = _float(arc, "AngleXU") if arc.get("AngleXU") else 0.0
        flipped = _float(arc, "NormalZ") < 0 if arc.get("NormalZ") else False
        out.update(center=_xy(arc, "Center"), radius=_float(arc, "Radius"))
        if kind == "Circle":
            out["kind"] = "circle"
        else:
            a, b = _float(arc, "StartAngle"), _float(arc, "EndAngle")
            if flipped:
                a, b = turn - b, turn - a
                out["reversed"] = True
            else:
                a, b = a + turn, b + turn
            out.update(kind="arc", start_angle=a, end_angle=b)
    elif kind == "Ellipse" and (ell := e.find("Ellipse")) is not None:
        out.update(kind="ellipse", center=_xy(ell, "Center"), major=_float(ell, "MajorRadius"),
                   minor=_float(ell, "MinorRadius"),
                   rotation=_float(ell, "AngleXU") if ell.get("AngleXU") else 0.0)  # fmt: skip
    return out


CONSTRAINTS = {
    1: "coincident", 2: "horizontal", 3: "vertical", 4: "parallel", 5: "tangent", 6: "distance",
    7: "distance_x", 8: "distance_y", 9: "angle", 10: "perpendicular", 11: "radius", 12: "equal",
    13: "point_on", 14: "symmetric", 15: "internal", 16: "snell", 17: "block", 18: "diameter",
    19: "weight",
}  # fmt: skip
NOTHING = -2000  # FreeCAD's "no geometry" index


def _constraint(e) -> dict:
    refs = []
    for key in ("First", "Second", "Third"):
        index = _int(e, key, NOTHING)
        refs.append(None if index == NOTHING else (index, _int(e, key + "Pos")))
    return {
        "type": CONSTRAINTS.get(_int(e, "Type"), "other"),
        "refs": refs,
        "value": _float(e, "Value") if e.get("Value") else 0.0,
        "name": e.get("Name") or "",
        "driving": e.get("IsDriving", "1") == "1",
        "active": e.get("IsActive", "1") == "1",
    }


def _link_value(e) -> list[tuple[str, str]]:
    """Links of any FreeCAD link property as ``[(object, sub)]``; empty links left out."""
    out = []
    for item in e.iter():
        if item.tag in ("Link", "XLink"):
            name = item.get("value") or item.get("obj") or item.get("name") or ""
            if item.get("file"):
                name = ""  # another file's object
            if name:
                out.append((name, item.get("sub") or ""))
        elif item.tag == "LinkSub":
            name = item.get("value") or ""
            subs = [s.get("value") or "" for s in item.findall("Sub")]
            out.extend((name, s) for s in (subs or [""]) if name)
    return out


def _value(e, kind: str) -> Any:
    """The plain value of a ``<Property>`` element, None when its type is not needed."""
    if "Link" in kind:
        return _link_value(e)
    if kind == "Part::PropertyGeometryList":
        return [_geometry(g) for g in e.iter("Geometry")]
    if kind == "Sketcher::PropertyConstraintList":
        return [_constraint(c) for c in e.iter("Constrain")]
    if kind == "Spreadsheet::PropertySheet":
        return [(c.get("address") or "", c.get("content") or "", c.get("alias") or "")
                for c in e.iter("Cell")]  # fmt: skip
    if kind == "App::PropertyExpressionEngine":
        return [(x.get("path") or "", x.get("expression") or "") for x in e.iter("Expression")]
    for child in e:
        if child.tag == "Float":
            return _float(child, "value")
        if child.tag == "Integer":
            return _int(child, "value")
        if child.tag == "Bool":
            return child.get("value") == "true"
        if child.tag == "String":
            return child.get("value") or ""
        if child.tag == "PropertyVector":
            return [_float(child, "value" + k) for k in "XYZ"]
        if child.tag == "PropertyPlacement":
            return placement(child)
    return None


def _object(e, kind: str) -> Obj:
    obj = Obj(name=e.get("name") or "", type=kind)
    for prop in e.iter("Property"):
        name, type_ = prop.get("name") or "", prop.get("type") or ""
        obj.types[name] = type_
        part = prop.find("Part")
        if part is None:
            part = prop.find("FilletEdges")
        if part is not None:
            if part.get("file"):
                obj.shapes[name] = part.get("file") or ""
            continue
        if prop.find("CustomEnumList") is not None:
            obj.enums[name] = [x.get("value") or "" for x in prop.iter("Enum")]
        try:
            value = _value(prop, type_)
        except FcstdError as error:
            raise FcstdError(f"{obj.name}.{name}: {error}") from None
        if value is not None:
            obj.props[name] = value
    obj.label = str(obj.get("Label", obj.name))
    return obj


def read(path: str | Path) -> Document:
    """The document of an ``.FCStd`` file. Raises :class:`FcstdError`."""
    path = Path(path)
    try:
        z = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError, ValueError) as error:
        raise FcstdError(f"not a ZIP archive, so not an FCStd file: {error}") from None
    with z:
        infos = z.infolist()
        if len(infos) > MAX_MEMBERS:
            raise FcstdError("the archive has too many members")
        root = _xml(_member(z, "Document.xml", MAX_XML))
    if root.tag != "Document":
        raise FcstdError("Document.xml holds no FreeCAD document")
    types = {}
    for listed in root.findall("Objects"):
        for o in listed.findall("Object"):
            types[o.get("name") or ""] = o.get("type") or ""
    objects = {}
    for data in root.findall("ObjectData"):
        for o in data.findall("Object"):
            name = o.get("name") or ""
            objects[name] = _object(o, types.get(name, ""))
    if not objects:
        raise FcstdError("the FreeCAD document is empty")
    sizes = {i.filename: i.file_size for i in infos}
    return Document(objects, root.get("ProgramVersion") or "", path, sizes)
