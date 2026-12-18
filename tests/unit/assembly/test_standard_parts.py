"""nx_get_standard_part: ISO fastener sizes and holes, run in the sidecar."""

import pytest

from nx_mcp.domains.assembly import standard_parts as std
from tests.unit.parts_files.support import side


def test_socket_head_screw_m8x30(tmp_path):
    ok = side(tmp_path, std.nx_get_standard_part, standard="ISO 4762", size="M8", length=30)
    assert ok.ok, ok
    data = ok.data
    assert data["designation"] == "ISO 4762 - M8 x 30 - 8.8"
    assert data["part_name"] == "iso4762_m8x30"
    dims = data["dimensions"]
    assert (dims["head_diameter"], dims["head_height"], dims["socket_size"]) == (13, 8, 6)
    assert dims["thread_length"] == 28
    holes = data["holes"]
    assert holes["clearance"] == 9 and holes["tap_drill"] == pytest.approx(6.75)
    assert holes["counterbore_iso4762"] == {"diameter": 15, "depth": 8.6}
    assert "note" not in data


def test_nut_washer_and_hex_screw(tmp_path):
    nut = side(tmp_path, std.nx_get_standard_part, standard="ISO 4032", size="M10").data
    assert nut["dimensions"]["width_across_flats"] == 16 and nut["dimensions"]["height"] == 8.4
    assert nut["dimensions"]["width_across_corners"] == pytest.approx(18.475, abs=1e-3)
    washer = side(tmp_path, std.nx_get_standard_part, standard="ISO 7089", size="M6").data
    assert washer["designation"] == "ISO 7089 - 6 - 200 HV"
    assert washer["dimensions"] == {"inner_diameter": 6.4, "outer_diameter": 12, "thickness": 1.6}
    hex_screw = side(tmp_path, std.nx_get_standard_part, standard="ISO 4017", size="M12",
                     length=33).data  # fmt: skip
    assert hex_screw["dimensions"]["head_height"] == 7.5 and "35" in hex_screw["note"]


def test_lengths_are_checked(tmp_path):
    bad = side(tmp_path, std.nx_get_standard_part, standard="ISO 4762", size="M5")
    assert not bad.ok and bad.error["field"] == "/length"
    bad = side(tmp_path, std.nx_get_standard_part, standard="ISO 4032", size="M5", length=10)
    assert not bad.ok and bad.error["field"] == "/length"
