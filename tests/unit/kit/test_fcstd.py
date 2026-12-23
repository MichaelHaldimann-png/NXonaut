"""kit.fcstd, kit.brep and kit.brep_step: a FreeCAD file read without FreeCAD, and safely."""

from __future__ import annotations

import io
import math
import zipfile
from pathlib import Path

import pytest

from nx_mcp.kit import brep, brep_step, fcstd

FIXTURES = Path(__file__).parents[3] / "acceptance" / "fixtures"


def archive(tmp_path, members, name="t.FCStd"):
    path = tmp_path / name
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for member, data in members.items():
            z.writestr(member, data)
    return path


EMPTY = """<?xml version='1.0' encoding='utf-8'?>
<Document SchemaVersion="4" ProgramVersion="1.0" FileVersion="1">
<Objects Count="1"><Object type="App::Part" name="P"/></Objects>
<ObjectData Count="1"><Object name="P"/></ObjectData></Document>"""


def test_objects_links_and_shapes_of_a_real_file():
    doc = fcstd.read(FIXTURES / "freecad_bracket.FCStd")
    pad = doc.objects["Pad"]
    assert pad.type == "PartDesign::Pad" and pad.number("Length") == 10
    assert pad.link("Profile") == "Base"
    sketch = doc.objects["Base"]
    assert {g["kind"] for g in sketch.get("Geometry")} == {"line"}
    assert any(c["type"] == "distance_x" for c in sketch.get("Constraints"))
    body = doc.shape(doc.objects["Body"])
    assert body.volume() == pytest.approx(22842.5074, abs=1e-3)
    assert len(body.solids()) == 1


def test_volumes_of_round_shapes_are_exact():
    doc = fcstd.read(FIXTURES / "freecad_parts.FCStd")
    cone = doc.shape(doc.objects["Cn"])
    assert cone.volume() == pytest.approx(math.pi * 100 * 20 / 3, rel=1e-9)


def test_step_text_has_one_solid_per_body_in_mm():
    doc = fcstd.read(FIXTURES / "freecad_parts.FCStd")
    model = doc.shape(doc.objects["Fil"])
    text = brep_step.write([("a 'quoted' name", model), ("two", model)])
    assert text.startswith("ISO-10303-21;") and text.rstrip().endswith("END-ISO-10303-21;")
    assert text.count("MANIFOLD_SOLID_BREP(") == 2
    assert ".MILLI." in text
    assert "a ''quoted'' name" in text


def test_a_placed_model_moves_its_points():
    doc = fcstd.read(FIXTURES / "freecad_parts.FCStd")
    model = doc.shape(doc.objects["Fil"])
    moved = model.placed(((1, 0, 0, 100), (0, 1, 0, 0), (0, 0, 1, 0)))
    a, b = (min(p[0] for p in m.vertices()) for m in (model, moved))
    assert b - a == pytest.approx(100)
    assert moved.volume() == pytest.approx(model.volume())


@pytest.mark.parametrize(
    "xml",
    [
        '<!DOCTYPE d [<!ENTITY a SYSTEM "file:///etc/passwd">]><Document>&a;</Document>',
        '<!DOCTYPE d [<!ENTITY a "aaaa"><!ENTITY b "&a;&a;">]><Document>&b;</Document>',
        "<Document><Objects></Document>",
        "not xml",
    ],
)
def test_hostile_or_broken_xml_is_refused(tmp_path, xml):
    with pytest.raises(fcstd.FcstdError):
        fcstd.read(archive(tmp_path, {"Document.xml": xml}))


def test_files_that_are_no_freecad_document_are_refused(tmp_path):
    plain = tmp_path / "x.FCStd"
    plain.write_bytes(b"no zip at all")
    with pytest.raises(fcstd.FcstdError):
        fcstd.read(plain)
    with pytest.raises(fcstd.FcstdError):
        fcstd.read(archive(tmp_path, {"other.txt": "x"}))


def test_an_oversized_document_is_refused_before_it_is_unpacked(tmp_path, monkeypatch):
    monkeypatch.setattr(fcstd, "MAX_XML", 1000)
    with pytest.raises(fcstd.FcstdError):
        fcstd.read(archive(tmp_path, {"Document.xml": EMPTY + " " * 5000}))


def test_nothing_is_written_for_members_with_odd_paths(tmp_path):
    folder = tmp_path / "in"
    folder.mkdir()
    path = archive(folder, {"Document.xml": EMPTY, "../../evil.py": "raise SystemExit"})
    assert list(fcstd.read(path).objects) == ["P"]
    assert sorted(p.name for p in tmp_path.rglob("*")) == ["in", "t.FCStd"]


@pytest.mark.parametrize("cut", [0.2, 0.5, 0.9])
def test_a_truncated_shape_is_a_brep_error(cut):
    with zipfile.ZipFile(FIXTURES / "freecad_parts.FCStd") as z:
        name = next(n for n in z.namelist() if n.endswith(".brp") and z.getinfo(n).file_size > 999)
        data = z.read(name)
    with pytest.raises(brep.BrepError):
        brep.parse(data[: int(len(data) * cut)])
    with pytest.raises(brep.BrepError):
        brep.parse(io.BytesIO(b"\x00\xff" * 50).getvalue())
