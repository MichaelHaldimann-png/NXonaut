"""nx_create_part_variants on a fake parametric block (length x width x height, 7.83 g/cm3)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from nx_mcp.core.errors import NXError
from nx_mcp.domains.parts_files import variants
from tests.kit import NXException
from tests.kit.objects import Body, Collection, Expression, Feature
from tests.unit.parts_files.support import call

DENSITY = 7.83e-6  # kg/mm3, NX's default
MM = NS(Name="MilliMeter", Abbreviation="mm")


def dress(nx, part, values):
    """Give a loaded part the block's expressions, feature and body."""
    part.Expressions = Collection()
    for name, value in values.items():
        e = Expression(name, str(value), None if name == "count" else MM)
        e.Value = float(value)
        if name == "count":
            e.Type, e.IntegerValue = "Integer", int(value)
        part.Expressions.append(e)

    def edit(exp, formula):
        assert nx.session.Parts.Work is part, "NX edits and updates in the work part"
        exp.RightHandSide, exp.Value = formula, float(formula)
        exp.IntegerValue = int(float(formula))
        part.IsModified = True

    part.Expressions.EditExpression = edit
    block = Feature("BLOCK")
    block.errors, block.warnings = [], []
    block.GetFeatureErrorMessages = lambda: block.errors
    block.GetFeatureWarningMessages = lambda: block.warnings
    block.GetFeatureInformationalMessages = list
    body = Body("BODY")
    body.IsSolidBody = True
    part.Features[:], part.Bodies[:] = [block], [body]
    part.block = block
    shape(part)

    def save(*_):  # the file holds the values, so a copy of it opens with them
        Path(part.FullPath).write_text(json.dumps({e.Name: e.Value for e in part.Expressions}))
        part.IsModified = False
        nx.session.marks.clear()
        return NS(Dispose=lambda: None, NumberUnsavedParts=0, NumberUnsavedObjects=0)

    part.Save = save


def shape(part):
    v = {e.Name: e.Value for e in part.Expressions}
    part.Bodies[0].box = [0, 0, 0, v["length"], v["width"], v["height"]]


@pytest.fixture
def block(nx, root):
    part = nx.new_part("bracket.prt")
    dress(nx, part, {"length": 40, "width": 20, "height": 10, "count": 2, "unused": 1})
    part.Save()
    nx.breaks = {}  # length -> ("count" | "error" | "warning", text)
    nx.uf.Modeling.AskBodyConsistency = lambda tag: (0, [], [])

    def mass_props(tags, *_):
        body = next(b for p in nx.session.Parts for b in p.Bodies if b.Tag == tags[0])
        x, y, z = body.box[3:]
        values = [0.0] * 47
        values[1], values[2] = x * y * z * 1e-9, x * y * z * DENSITY
        return values, [0.0] * 11

    nx.uf.Modeling.AskMassProps3d = mass_props
    opened = nx.session.Parts.OpenBase

    def open_copy(path):
        copy, status = opened(path)
        dress(nx, copy, json.loads(Path(path).read_text()))
        return copy, status

    nx.session.Parts.OpenBase = open_copy

    def update(_mark):
        work = nx.session.Parts.Work
        shape(work)
        length = next(e.Value for e in work.Expressions if e.Name == "length")
        kind, text = nx.breaks.get(length, (None, None))
        if kind == "raise":
            raise NXException(670024, text)
        if kind in ("error", "warning"):
            getattr(work.block, kind + "s").append(text)
        return 1 if kind == "count" else 0

    nx.session.UpdateManager.DoUpdate = update
    return part


ROWS = [{"name": "b_50", "values": [50, 4]}, {"name": "b_80", "values": ["8 in", "20 mm"]}]


def create(nx, **given):
    """The call with default rows; an argument given as None is left out."""
    defaults = {"part": "bracket"}
    if "table" not in given:
        defaults |= {"expressions": ["length", "width"], "variants": ROWS}
    given = {k: v for k, v in {**defaults, **given}.items() if v is not None}
    return call(nx, variants.nx_create_part_variants, **given)


def test_makes_independent_parts_and_compares_them(nx, root, block):
    before = Path(block.FullPath).read_bytes()
    ok = create(nx, report="cmp.csv")
    assert ok.ok and ok.mutation_outcome == "committed", ok
    data = ok.data
    assert (data["created"], data["failed"], data["directory"]) == (2, 0, "bracket_variants")
    assert data["source"]["size"] == [40, 20, 10] and data["source"]["volume"] == 8000
    assert nx.session.Parts.Display is block  # no copy is shown
    a, b = data["variants"]
    assert a["path"] == "bracket_variants/b_50.prt" and a["values"] == {"length": 50, "width": 4}
    assert a["size"] == [50, 4, 10] and a["volume"] == pytest.approx(2000)
    assert a["mass"] == pytest.approx(2000 * DENSITY) and a["mass_change_percent"] == -75
    assert b["values"] == pytest.approx({"length": 203.2, "width": 20})  # inches converted
    saved = json.loads((root / a["path"]).read_text())
    assert (saved["length"], saved["width"], saved["height"]) == (50, 4, 10)
    # the source part: same file, same values, still the work part; the copies are closed
    assert Path(block.FullPath).read_bytes() == before and not block.IsModified
    assert [e.Value for e in block.Expressions][:2] == [40, 20]
    assert (
        not [p for p in nx.session.Parts if p.Name.startswith("b_")]
        and nx.session.Parts.Work is block
    )
    report = (root / "cmp.csv").read_text(encoding="utf-8-sig").splitlines()
    assert report[0].startswith("name;status;length;width;size_x [mm]")
    assert len(report) == 4 and ";source;" in report[1] and report[2].startswith("b_50;ok;50")


def test_reads_an_excel_table(nx, root, block):
    (root / "sizes.csv").write_bytes(b"\xef\xbb\xbfsep=;\r\nname;length [cm];count\r\n")
    assert create(nx, table="sizes.csv").error["field"] == "/table"  # no variant line
    (root / "sizes.csv").write_bytes(
        b"\xef\xbb\xbfsep=;\r\nName;length [mm];width;count\r\ns1;50,5;;3\r\n;;;\r\ns2;60;8;\r\n"
    )
    ok = create(nx, table="sizes.csv", directory="out")
    assert ok.ok, ok
    s1, s2 = ok.data["variants"]
    assert s1["values"] == {"length": 50.5, "width": 20, "count": 3}  # empty: the source's
    assert s2["values"] == {"length": 60, "width": 8, "count": 2}


def test_table_forms_and_refusals():
    read = variants.read_table
    assert read(b"n,a,b\nx,1.5,2") == (["a", "b"], [("x", ["1.5", "2"])])
    assert read(b"n\ta (deg)\nx\t1,5") == (["a"], [("x", ["1.5 deg"])])
    assert read(b"n;a [mm]\nx;1 in") == (["a"], [("x", ["1 in"])])  # its own unit wins
    for bad, line in ((b"n;a b\nx;1", 1), (b"n;a\nx;1;2", 2), (b"n;a\n;1", 2), (b"n\nx", 1)):
        with pytest.raises(NXError) as error:
            read(bad)
        assert error.value.code == "NX_INVALID_ARGUMENT" and error.value.details["line"] == line
    with pytest.raises(NXError):
        read(b"")


@pytest.mark.parametrize("kind", ["raise", "count", "error"])
def test_a_variant_nx_cannot_build_leaves_no_file(nx, root, block, kind):
    nx.breaks = {50.0: (kind, "Blend radius too large")}
    ok = create(nx, report="cmp.csv")
    assert ok.ok, ok
    bad, good = ok.data["variants"]
    assert not bad["ok"] and bad["error"]["code"] == "NX_UPDATE_FAILED" and "path" not in bad
    assert good["ok"] and (ok.data["created"], ok.data["failed"]) == (1, 1)
    assert [p.name for p in (root / "bracket_variants").iterdir()] == ["b_80.prt"]
    assert any("b_50" in w["message"] for w in ok.warnings)
    assert "b_50;failed;" in (root / "cmp.csv").read_text(encoding="utf-8-sig")
    assert not [p for p in nx.session.Parts if p.Name.startswith("b_")]


def test_no_variant_at_all_fails_the_call(nx, root, block):
    nx.breaks = {50.0: ("error", "bad"), 203.2: ("error", "bad")}
    bad = create(nx, report="cmp.csv")
    assert bad.error["code"] == "NX_UPDATE_FAILED" and len(bad.error["details"]["variants"]) == 2
    assert not (root / "bracket_variants").exists() and not (root / "cmp.csv").exists()


def test_warnings_and_values_that_change_nothing_are_named(nx, root, block):
    nx.breaks = {50.0: ("warning", "tiny edge")}
    ok = create(nx, expressions=["length", "unused"],
                variants=[{"name": "w", "values": [50, 1]}, {"name": "same", "values": [40, 9]}])  # fmt: skip
    w, same = ok.data["variants"]
    assert "tiny edge" in w["warnings"][0]
    assert "drive the geometry" in same["warnings"][0]
    assert any("no material" in x["message"] for x in ok.warnings)


def test_refuses_before_any_file(nx, root, block):
    (root / "bracket_variants").mkdir()
    (root / "bracket_variants" / "b_80.prt").write_bytes(b"other")
    next(e for e in block.Expressions if e.Name == "height").IsNoEdit = True
    one = [{"name": "x", "values": [1]}]
    cases = [
        ({}, "NX_ALREADY_EXISTS", "/variants/1/name"),
        ({"expressions": ["length"]}, "NX_INVALID_ARGUMENT", "/variants/0/values"),
        ({"expressions": ["length", "Width"]}, "NX_NOT_FOUND", "/expressions/1"),
        ({"expressions": ["height"], "variants": one}, "NX_READ_ONLY", "/expressions/0"),
        ({"expressions": ["length"], "variants": [{"name": "x", "values": ["width*2"]}]},
         "NX_INVALID_ARGUMENT", "/variants/0/values/0"),
        ({"expressions": ["length"], "variants": [{"name": "x", "values": ["5 deg"]}]},
         "NX_INVALID_ARGUMENT", "/variants/0/values/0"),
        ({"expressions": ["count"], "variants": [{"name": "x", "values": [1.5]}]},
         "NX_INVALID_ARGUMENT", "/variants/0/values/0"),
        ({"expressions": ["length"], "variants": [*one, {"name": "X", "values": [2]}]},
         "NX_INVALID_ARGUMENT", "/variants/1/name"),
        ({"expressions": ["length"], "variants": [{"name": "bracket", "values": [2]}]},
         "NX_NAME_CONFLICT", "/variants/0/name"),
        ({"expressions": None}, "NX_INVALID_ARGUMENT", "/expressions"),
        ({"variants": None}, "NX_INVALID_ARGUMENT", "/variants"),
    ]  # fmt: skip
    for extra, code, field in cases:
        bad = create(nx, **extra)
        assert (bad.error["code"], bad.error["field"]) == (code, field), (extra, bad)
        assert bad.mutation_outcome == "not_started"
    assert len(list((root / "bracket_variants").iterdir())) == 1


def test_an_unsaved_or_broken_source_and_an_assembly_are_refused(nx, root, block):
    block.block.errors.append("Section lost")
    assert "Section lost" in create(nx).error["message"]
    block.block.errors.clear()
    block.IsModified = True
    assert create(nx).error["code"] == "NX_UNSAVED_PART"
    block.IsModified = False
    child = nx.new_part("child.prt")
    nx.attach(block, child)
    assert create(nx).error["code"] == "NX_UNSUPPORTED_OPTION"


def test_a_part_nx_does_not_close_fails_the_call(nx, root, block, monkeypatch):
    def stuck(*_args, **_kwargs):
        raise NXError("NX_ERROR", "still in use")

    monkeypatch.setattr(variants._saving, "close_part", stuck)
    bad = create(nx)
    assert bad.error["code"] == "NX_RESTORE_FAILED", bad
    assert not list((root).glob("**/b_*.prt"))
