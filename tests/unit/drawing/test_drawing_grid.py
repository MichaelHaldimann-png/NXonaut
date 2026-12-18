"""The drawing grid: spots NXonaut chooses itself snap to NX's grid like a manual placement."""

from types import SimpleNamespace as NS

import pytest

from nx_mcp.kit import drawing
from tests.unit.drawing.fakes import drawing_nx


def with_grid(nx, major=10.0, minor=2, snaps=1, on=True):
    size = NS(MajorGridSpacing=major, MinorLinesPerMajor=minor, SnapPointsPerMinor=snaps)
    nx.part.Preferences = NS(
        Workplane=NS(SnapToGrid=on, GetRectangularUniformGridSize=lambda: size)
    )


def test_snap_goes_to_the_nearest_grid_point_or_onward_along_a_direction():
    assert drawing.snap([12.4, 17.6], 5.0) == [10.0, 20.0]
    assert drawing.snap([11.0, 19.0], 5.0, (1, -1)) == [15.0, 15.0]
    assert drawing.snap([15.0, 15.0], 5.0, (1, 1)) == [15.0, 15.0]  # already on the grid
    assert drawing.snap([12.4, 17.6], None) == [12.4, 17.6]


def test_the_grid_step_is_nx_snap_spacing_when_snap_to_grid_is_on(monkeypatch):
    monkeypatch.delenv(drawing.GRID_ENV, raising=False)
    nx = drawing_nx()
    sheet = nx.make_sheet()
    assert drawing.grid(nx.tx, sheet) is None  # no grid preferences: placed as computed
    with_grid(nx, major=10.0, minor=2, snaps=1)
    assert drawing.grid(nx.tx, sheet) == pytest.approx(5.0)
    with_grid(nx, on=False)
    assert drawing.grid(nx.tx, sheet) is None
    with_grid(nx)
    monkeypatch.setenv(drawing.GRID_ENV, "off")
    assert drawing.grid(nx.tx, sheet) is None
    monkeypatch.setenv(drawing.GRID_ENV, "2,5")
    assert drawing.grid(nx.tx, sheet) == pytest.approx(2.5)


def test_views_and_free_spots_land_on_the_grid(monkeypatch):
    monkeypatch.setenv(drawing.GRID_ENV, "5")
    nx = drawing_nx()
    sheet = nx.make_sheet()
    view = nx.make_view(sheet, pos=(50, 50))
    assert drawing.place(nx.tx, view, [121.3, 78.9]) == [120.0, 80.0]
    view.locked = 1  # aligned: only the free axis snaps, NX keeps y
    assert drawing.place(nx.tx, view, [133.0, 80.0], axes=(0,)) == [135.0, 80.0]
    taken = [[100.0, 0.0, 112.0, 10.0]]
    assert drawing.free_spot([101.0, 5.0], [1.0, 0.0], 4.0, taken, grid_step=5.0) == [115.0, 5.0]
