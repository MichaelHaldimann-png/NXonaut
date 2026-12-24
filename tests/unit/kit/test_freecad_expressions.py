"""kit.freecad_expressions: NX formulas in FreeCAD's words, worked out before they are used.

The files were also changed in FreeCAD itself while this was written: with the spreadsheet's
width set from 60 to 72 the part had the volume FreeCAD gives the original."""

from __future__ import annotations

import pytest

from nx_mcp.core.types import Formula
from nx_mcp.kit.freecad_expressions import Book


def row(formula, value, units="mm"):
    return {"formula": formula, "value": value, "units": units}


def book(**more):
    return Book({
        "width": row("40", 40.0), "p7": row("width/2", 20.0), "p8": row("12", 12.0),
        "tilt": row("30", 30.0, "deg"), "half": row("width/2", 20.0), "m": row("3", 3.0),
        "count": row("3", 3.0, "unitless"), "mass": row("2", 2.0, "kg"), **more,
    })  # fmt: skip


@pytest.mark.parametrize(
    ("text", "value", "want"),
    [
        ("width", 40.0, "Expressions.width"),
        ("width+5", 45.0, "(Expressions.width + 5)"),
        ("-(width)", -40.0, "(0 - Expressions.width)"),
        ("width*sin(tilt)", 20.0, "(Expressions.width * sin(Expressions.value_tilt * 1 deg))"),
        ("max(width,p8)", 40.0, "max(Expressions.width; 12)"),
        ("(count)^2", 9.0, "(Expressions.value_count ^ 2)"),
        ("m", 3.0, "Expressions.value_m"),  # m alone would be a metre
        ("width // the plate", 40.0, "Expressions.width"),
    ],
)
def test_formulas_in_freecad_words(text, value, want):
    made = book()
    assert made.tie(Formula(value, text)) == want
    assert (made.made, made.kept) == (1, 0)


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("width", 41.0),  # not the value NX has
        ("mass*width", 80.0),
        ("if(width>3)(1)else(2)", 1.0),
        ("width.real", 40.0),
        ("__import__(width)", 40.0),
        ("width**2", 1600.0),
        ("width/0", 1.0),
        ("loop", 1.0),
        ("(" * 5000 + "width", 40.0),
    ],
)
def test_anything_else_stays_a_number(text, value):
    made = book(loop=row("loop2", 1.0), loop2=row("loop", 1.0))
    assert made.tie(Formula(value, text)) is None
    assert made.kept == 1 and not made.cells


def test_a_plain_number_of_nx_own_is_no_formula():
    made = Book({"p8": row("12", 12.0)})
    assert made.tie(Formula(12.0, "p8")) is None and made.tie(12.0) is None
    assert made.kept == 0


def test_the_sheet_never_follows_a_sketch():
    made = book()
    made.dims["width"] = ("Sketch", "mm")
    assert made.tie(Formula(20.0, "half")) == "((Sketch.Constraints.width / 1 mm) / 2)"
    assert made.dimension("half", 20.0, "Sketch") == "((.Constraints.width / 1 mm) / 2)"
    assert not made.cells
    made.dims.clear()
    made.pending = {"width"}  # its sketch comes later: a circle would be possible
    assert made.tie(Formula(20.0, "half")) is None


def test_cells_hold_formulas_of_their_own():
    made = book()
    assert made.tie(Formula(20.0, "p7")) == "(Expressions.width / 2)"  # NX's own name says nothing
    assert made.tie(Formula(20.0, "half")) == "Expressions.value_half"
    assert made.cells == [("width", "width", "40"), ("half", "value_half", "(width / 2)")]
