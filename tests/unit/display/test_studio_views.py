"""nx_capture_studio_views: several Studio pictures in one call."""

from __future__ import annotations

from nx_mcp.kit import backdrop, capture, display, files
from tests.kit import run
from tests.kit.kernel import services
from tests.unit.display.fakes import STYLES, show_sheet
from tests.unit.display.support import visual_nx


def test_the_default_series_restores_camera_and_style():
    nx = visual_nx()
    nx.block(10, 20, 30)
    nx.work_view.RenderingStyle = STYLES.Shaded
    plane = nx.datum_plane()
    out = run(nx, "nx_capture_studio_views")
    assert out.ok, out
    assert out.mutation_outcome == "not_applicable" and not out.warnings
    assert [p["name"] for p in out.data["pictures"]] == [
        "01-isometric",
        "02-isometric_back",
        "03-front",
        "04-top",
    ]
    for row in out.data["pictures"]:
        assert files.png_size(services(nx).root / row["path"]) == (1600, 1000)
    assert [c.kind for c in nx.captures] == ["studio"] * 4
    assert nx.work_view.RenderingStyle == STYLES.Shaded
    assert nx.camera["scale"] == 1.0  # the engineer's camera came back
    assert not plane.IsBlanked


def test_each_view_is_aimed_and_a_close_up_fits_its_objects(monkeypatch):
    nx = visual_nx()
    nx.block(10, 20, 30)
    small = nx.block(1, 1, 1)
    seen = []
    real = display.fit

    def fit(tx, view, objects=None):
        done = real(tx, view, objects)
        rotation = display.camera(tx, view)["rotation"]
        seen.append(([round(r[2], 3) for r in rotation], objects))
        return done

    monkeypatch.setattr(display, "fit", fit)
    views = [
        {"view": "front"},
        {"view_from": [1, 0, 0], "objects": [small.ref], "name": "close up!"},
        {"view": "isometric_back"},
    ]
    out = run(nx, "nx_capture_studio_views", views=views, folder="pics", width=400, height=300)
    assert out.ok, out
    assert out.data["pictures"][1]["path"] == "pics/02-close_up.png"
    assert seen[0] == ([0, -1, 0], None)
    assert seen[1][0] == [1, 0, 0] and [o.Tag for o in seen[1][1]] == [small.Tag]
    assert seen[2][0] == [-0.577, 0.577, 0.577]
    again = run(nx, "nx_capture_studio_views", views=views, folder="pics")
    assert again.error["code"] == "NX_ALREADY_EXISTS" and again.error["field"] == "/folder"


def test_true_shading_is_named_and_mistakes_are_refused():
    nx = visual_nx()
    nx.block(1, 1, 1)
    both = run(nx, "nx_capture_studio_views", views=[{"view": "top", "view_from": [1, 0, 0]}])
    assert both.error["field"] == "/views/0"
    none = run(nx, "nx_capture_studio_views", views=[{"components": ["X*"]}])
    assert none.error["field"] == "/views/0/components/0"
    nx.work_view.shed = True
    out = run(nx, "nx_capture_studio_views", views=[{}])
    assert out.ok and "nx_set_true_shading" in out.warnings[0]["message"]


def test_a_shown_sheet_is_refused():
    nx = visual_nx()
    nx.block(1, 1, 1)
    show_sheet(nx)
    out = run(nx, "nx_capture_studio_views")
    assert out.error["code"] == "NX_UNSUPPORTED_OPTION"


def png(path, width, height, pixel, channels=3):
    capture.write_png(path, width, height, channels, [bytes(pixel) * width] * height)


def transparent_studio(monkeypatch):
    """Studio renders a red model on the left half, a soft edge and a clear right half."""

    def render(tx, path, width, height, **options):
        half = width // 2
        row = b"\xff\0\0\xff" * half + b"\xff\0\0\x80" + b"\0\0\0\0" * (width - half - 1)
        capture.write_png(path, width, height, 4, [row] * height)
        render.options = options
        return width, height

    monkeypatch.setattr(capture, "studio_png", render)
    return render


def test_an_own_image_fills_the_background(monkeypatch):
    nx = visual_nx()
    nx.block(1, 1, 1)
    render = transparent_studio(monkeypatch)
    root = services(nx).root
    png(root / "sky.png", 900, 300, (0, 0, 255))
    size = {"width": 200, "height": 128}
    out = run(nx, "nx_capture_studio_views", views=[{}], background_image="sky.png", **size)
    assert out.ok, out
    assert render.options["background"] == "transparent"
    width, height, channels, rows = capture.read_png(root / out.data["pictures"][0]["path"])
    assert (width, height, channels) == (200, 128, 3)
    assert rows[0][:3] == b"\xff\0\0" and rows[0][-3:] == b"\0\0\xff"
    assert rows[0][300:303] == bytes([128, 0, 127])  # the soft edge is mixed


def test_a_gradient_gets_darker_downwards_and_a_colour_is_left_to_nx(monkeypatch):
    nx = visual_nx()
    nx.block(1, 1, 1)
    render = transparent_studio(monkeypatch)
    out = run(nx, "nx_capture_studio_views", views=[{}], background="gradient", color=[0, 0, 255])
    assert out.ok, out
    rows = capture.read_png(services(nx).root / out.data["pictures"][0]["path"])[3]
    assert rows[0][-3:] == bytes([204, 204, 255]) and rows[-1][-3:] == b"\0\0\xff"
    plain = run(nx, "nx_capture_studio_views", views=[{}], color=[255, 0, 0])
    assert plain.ok and render.options["background"] == "color"
    assert render.options["color"] == (1.0, 0.0, 0.0)


def test_background_mistakes_are_named():
    nx = visual_nx()
    nx.block(1, 1, 1)
    root = services(nx).root
    root.mkdir(parents=True, exist_ok=True)
    (root / "broken.png").write_bytes(b"no picture")
    bad = run(nx, "nx_capture_studio_views", background_image="broken.png")
    assert bad.error["code"] == "NX_UNSUPPORTED_FILE_TYPE"
    png(root / "ok.png", 4, 4, (1, 2, 3))
    both = run(nx, "nx_capture_studio_views", background_image="ok.png", background="white")
    assert both.error["field"] == "/background_image"


def test_an_image_is_cropped_to_the_aspect_and_scaled(tmp_path):
    row = b"\xff\0\0" * 100 + b"\0\xff\0" * 100 + b"\0\0\xff" * 100
    capture.write_png(tmp_path / "wide.png", 300, 100, 3, [row] * 100)
    for size in ((50, 50), (400, 400), (100, 100)):
        rows = backdrop.image(tmp_path / "wide.png", *size, scratch=tmp_path / "s.png")
        assert (len(rows[0]) // 3, len(rows)) == size
        assert set(rows) == {b"\0\xff\0" * size[0]}
    assert not (tmp_path / "s.png").exists()
