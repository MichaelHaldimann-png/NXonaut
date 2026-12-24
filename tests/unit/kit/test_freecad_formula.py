"""kit.freecad_formula: FreeCAD's formulas read, checked against the saved value, in NX's words."""

from __future__ import annotations

import pytest

from nx_mcp.kit.fcstd import Document, Obj
from nx_mcp.kit.freecad_formula import Book, fill, join


def book(cells=(), text="", **values):
    """A document with one sheet ``S`` (label ``Sizes``) and a pad whose Length is ``text``."""
    sheet = Obj("S", "Spreadsheet::Sheet", label="Sizes")
    sheet.props["cells"] = [(a, c, n) for a, c, n in cells]
    pad = Obj("Pad", "PartDesign::Pad", label="Pad")
    pad.props["ExpressionEngine"] = [("Length", text)]
    doc = Document.__new__(Document)
    doc.objects = {"S": sheet, "Pad": pad}
    return Book(doc), pad


CELLS = [("A1", "=60 mm", "w"), ("A2", "=w / 4 + 1 cm", "h"), ("A3", "3", "n"),
         ("A4", "=30 deg", "a"), ("A5", "=A6", ""), ("A6", "=A5", ""), ("A7", "text", "t")]  # fmt: skip


@pytest.mark.parametrize(
    ("text", "value", "dim", "nx"),
    [
        ("S.w * 2", 120.0, "length", "{0}*2"),
        ("<<Sizes>>.w - S.h", 35.0, "length", "{0}-{1}"),
        ("2 * (S.w + 5 mm)", 130.0, "length", "2*({0}+5)"),
        ("S.n + 1", 4.0, "count", "{0}+1"),
        ("S.w * sin(S.a)", 30.0, "length", "{0}*sin({1})"),
        ("max(S.w; S.h)", 60.0, "length", "max({0}, {1})"),
        ("-S.w + 100 mm", 40.0, "length", "-{0}+100"),
        ("S.w ^ 2 / S.w", 60.0, "length", "{0}^2/{0}"),
        ("S.n * 5", 15.0, "length", "{0}*5"),  # a plain cell serves as a length
    ],
)
def test_formulas_in_nx_words(text, value, dim, nx):
    made, pad = book(CELLS, text)
    found = made.of(pad, "Length", value, dim)
    assert found is not None and found.text == nx


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("S.w * 2", 121.0),  # not the saved value
        ("60 mm", 60.0),  # nothing to follow
        ("S.w * S.w", 3600.0),  # an area
        ("S.w + S.a", 90.0),  # a length and an angle
        ("S.A5", 1.0),  # a circle
        ("S.t", 1.0),
        ("S.gone", 1.0),
        ("Gone.w", 60.0),
        ("S.w / 0", 1.0),
        ("S.w; import os", 60.0),
        ("__import__(S.w)", 60.0),
        ("(" * 500 + "S.w" + ")" * 500, 60.0),
        ("S.w ^ 999999", 1.0),
        ("S.w ? 1 : 2", 1.0),
    ],
)
def test_anything_else_stays_a_number(text, value):
    made, pad = book(CELLS, text)
    assert made.of(pad, "Length", value, "length") is None
    assert not made.cells  # and leaves no expression behind


def test_cells_come_after_the_ones_they_need():
    made, pad = book(CELLS, "S.h")
    assert made.of(pad, "Length", 25.0, "length")
    assert [(c.name, c.formula.text, c.units) for c in made.cells] == [
        ("w", "60", "mm"), ("h", "{0}/4+10", "mm")]  # fmt: skip


def test_a_value_that_is_half_or_the_other_way_round():
    made, pad = book(CELLS, "S.w")
    texts = {v: made.tie(pad, "Length", 60.0, v, "length") for v in (60.0, -60.0, 30.0, -30.0, 7.0)}
    assert {v: f and f.text for v, f in texts.items()} == {
        60.0: "{0}", -60.0: "-({0})", 30.0: "({0})/2.0", -30.0: "-(({0})/2.0)", 7.0: None}  # fmt: skip
    assert texts[-30.0].value == -30.0


def test_join_numbers_the_names_anew():
    made, pad = book(CELLS, "S.w - S.h")
    one = made.of(pad, "Length", 35.0, "length")
    pad.props["ExpressionEngine"] = [("Length", "S.h")]
    two = made.of(pad, "Length", 25.0, "length")
    both = join("({0})/({1})", two, one)
    assert (both.text, both.refs) == ("({0})/({1}-{0})", ["S.h", "S.w"])
    assert fill(both.text, ["h", "w"]) == "(h)/(w-h)"
