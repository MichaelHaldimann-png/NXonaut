"""The bearing table, the choice, the seat recommendations and the modelling steps."""

import math

import pytest

from nx_mcp.core import catalogue
from nx_mcp.domains.assembly import bearing_parts
from nx_mcp.domains.assembly import bearing_sizes as sizes
from tests.unit.assembly.test_fastener_plan import _refs


@pytest.mark.parametrize(("code", "size", "corner"), [  # spot checks of public tables
    ("608", (8, 22, 7), 0.3), ("6000", (10, 26, 8), 0.3), ("6006", (30, 55, 13), 1),
    ("6204", (20, 47, 14), 1), ("6210", (50, 90, 20), 1.1), ("6220", (100, 180, 34), 2.1),
    ("6305", (25, 62, 17), 1.1), ("6320", (100, 215, 47), 3), ("61806", (30, 42, 7), 0.3),
    ("61910", (50, 72, 12), 0.6), ("NA4905", (25, 42, 17), 0.3), ("NA4910", (50, 72, 22), 0.6),
    ("HK0408", (4, 8, 8), None), ("HK2016", (20, 26, 16), None), ("HK1212", (12, 18, 12), None),
])  # fmt: skip
def test_sizes_are_those_of_the_standards(code, size, corner):
    row = sizes.TABLE[code]
    assert (row.bore, row.outer, row.width) == size and row.corner == corner


@pytest.mark.parametrize("series", ["60", "62", "63", "618", "619", "NA49"])
def test_a_series_only_grows(series):
    """A slip of a digit would break the order."""
    rows = [r for c, r in sizes.TABLE.items()
            if c[:-2] == series and (r.type == sizes.NEEDLE or r.bore >= 10)]  # fmt: skip
    assert len(rows) >= 11
    for a, b in zip(rows, rows[1:], strict=False):
        assert a.bore < b.bore and a.outer < b.outer and a.width <= b.width
        assert a.corner <= b.corner


def test_designations_are_read_as_written():
    def read(text):
        row, seals = sizes.parse(text)
        return sizes.full_code(row, seals)

    assert read("6204") == "6204" and read("na 4904") == "NA4904" and read("HK 20 16") == "HK2016"
    assert {read(t) for t in ("6204-2RS", "6204-2RS1", "6204 2RSH", "62042RS")} == {"6204-2RS"}
    assert read("608ZZ") == "608-2Z"
    for text, message in [("6299", "not in the bearing table"), ("6204-C3", "suffix -C3"),
                          ("NA4904-2RS", "without seals")]:  # fmt: skip
        with pytest.raises(sizes.Refused, match=message):
            sizes.parse(text)


def test_the_choice_prefers_series_62_and_what_the_seat_holds():
    def codes(kind="deep_groove", **where):
        return [r.code for r in sizes.choose(kind, **where)]

    assert codes(shaft=20) == ["6204", "6004", "6304", "61904", "61804"]
    assert codes(shaft=20, width=10)[:2] == ["61904", "61804"]
    assert codes(shaft=20, bore=42) == ["6004"]
    assert codes(bore=47) == ["6204", "6005", "6303", "61906", "61807"]
    assert codes("drawn_cup", shaft=25) == ["HK2512", "HK2516", "HK2520"]
    with pytest.raises(sizes.Refused, match="21 mm shaft") as error:
        codes(shaft=21)
    assert "20" in error.value.hint


def test_shoulders_stay_within_the_rings():
    for row in sizes.TABLE.values():
        got = sizes.shoulder(row)
        if row.type == sizes.CUP:
            assert got == {}
            continue
        assert row.bore + 2 * row.corner <= got["shaft_shoulder_min"] < (row.bore + row.outer) / 2
        assert (row.bore + row.outer) / 2 < got["housing_shoulder_max"] < row.outer
        assert got["fillet_max"] <= row.corner
    assert sizes.shoulder(sizes.TABLE["6206"])["shaft_shoulder_min"] == 35.6
    assert sizes.shoulder(sizes.TABLE["6210"])["housing_shoulder_max"] == 83


def test_the_turning_ring_gets_the_tight_fit():
    row = sizes.TABLE["6206"]
    assert [sizes.fits(row, "normal", "shaft")[k] for k in ("shaft", "housing")] == ["k5", "H7"]
    assert [sizes.fits(row, "normal", "housing")[k] for k in ("shaft", "housing")] == ["g6", "N7"]
    assert sizes.fits(sizes.TABLE["HK2016"], "normal", "shaft")["shaft"] == "h6"


CASES = [(row, seals) for row in sizes.TABLE.values()
         for seals in ((None, "2RS") if row.type == sizes.BALL else (None,))]  # fmt: skip


def test_every_size_is_modelled_by_valid_batchable_calls():
    for row, seals in CASES:
        steps = bearing_parts.steps(row, seals)
        for n, step in enumerate(steps):
            spec = catalogue.get(step["tool"])
            assert spec is not None and spec.batchable, step["tool"]
            more = {"edges": ["e:1"]} if "circles" in step else {}
            spec.check(_refs({**step["arguments"], **more}, n))
        assert steps[-1]["tool"] == "nx_create_reference_set"
        assert all(math.isfinite(v) and v > 0 for v in bearing_parts.values(row, seals).values())


def test_the_inside_fits_between_the_rings():
    for row, _seals in CASES:
        got = bearing_parts.inside(row)
        gap = got["pitch"] * math.sin(math.pi / got["count"]) - got["diameter"]
        assert gap > 0, row  # neighbours do not touch
        low, high = got["pitch"] - got["diameter"], got["pitch"] + got["diameter"]
        assert row.bore - 1e-9 <= low and high <= row.outer, row
        if row.type == sizes.BALL:
            assert got["diameter"] < row.width
            assert row.bore + 2 * row.corner < got["inner_ring"] < got["outer_ring"]
            assert got["outer_ring"] < row.outer - 2 * row.corner
        else:
            assert 2 * got["lip"] < row.width


def test_a_file_name_gives_the_part_back():
    for row, seals in CASES:
        item = bearing_parts.item(row, seals)
        again = bearing_parts.identify(item.stem)
        assert again is not None and again.name == item.name
    assert bearing_parts.identify("bearing_block") is None
    assert bearing_parts.identify("shaft") is None
