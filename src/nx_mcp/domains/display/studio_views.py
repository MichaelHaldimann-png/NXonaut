"""``nx_capture_studio_views``: Studio pictures from several directions in one call.

The Studio style is switched on once for the whole series, datums, sketches and constraint
symbols are hidden once, then each view is aimed, fitted (to all shown bodies, or to the
components or objects of a close-up) and rendered at the exact size. A colour background is
NX's own; a gradient or the engineer's image is put behind a transparent render
(``kit.backdrop``), which takes a few seconds more per picture.
Everything runs under one scratch undo mark: the style, the hidden objects and the part's
modified flag come back, and the camera the engineer had is restored. The pictures show
the visual materials set with ``nx_set_looks``; NX draws a floor shadow only in true
shading, which hides those materials (``visual``), so there is none here.
"""

from __future__ import annotations

import contextlib
import re
import time
import uuid
from pathlib import Path
from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import Doc, Items, PathTo, Range, RefTo, Text, Vec3, forbid_extra
from nx_mcp.domains.display.capture import Rgb, natural_background
from nx_mcp.domains.display.common import targets
from nx_mcp.domains.display.looks import HIDDEN_NOTE, component_bodies
from nx_mcp.kit import backdrop, capture, display, files, parts

Direction = Literal[
    "isometric", "isometric_back", "trimetric", "front", "back", "left", "right", "top", "bottom"
]
Pixels = Annotated[int, Range(ge=128, le=4096)]
DEFAULT: tuple[Direction, ...] = ("isometric", "isometric_back", "front", "top")
GRAY = (0.62, 0.66, 0.71)  # a neutral, slightly cool studio backdrop
FOCUS_KINDS = ("component", "body", "face", "feature")


class Shot(TypedDict, total=False):
    view: Direction
    view_from: Annotated[Vec3, Doc("Instead of view")]
    components: Annotated[
        list[Annotated[str, Text(132)]], Items(1, 20), Doc("Close-up on these names: 'COUPLING*'")
    ]
    objects: Annotated[list[Annotated[str, RefTo(*FOCUS_KINDS)]], Items(1, 50)]
    name: Annotated[str, Text(48)]


forbid_extra(Shot)


class ShotRow(TypedDict):
    name: str
    path: str
    seconds: float


class StudioData(TypedDict):
    folder: str
    pictures: list[ShotRow]
    resolution: list[int]


def _direction(shot, field) -> tuple[str, list[list[float]]]:
    """``(name, rotation)`` of a shot's camera."""
    if shot.get("view_from") is not None:
        if shot.get("view") is not None:
            fail("NX_INVALID_ARGUMENT", "Give view or view_from, not both", field=field)
        return "view", display.rotation_from(shot["view_from"], field=f"{field}/view_from")
    name = shot.get("view") or "isometric"
    if name == "isometric_back":  # the isometric view from the opposite corner
        x, y, z = display.ORIENTATION_FROM["isometric"][0]
        return name, display.rotation_from([-x, -y, z])
    return name, display.ORIENTATION_ROTATIONS[name]


def _backdrop(tx, background, color, image, size):
    """``(NX background, its colour, rows to put behind)``: NX paints plain colours itself;
    a gradient or an image needs a transparent render."""
    if image is not None:
        if background is not None or color is not None:
            fail(
                "NX_INVALID_ARGUMENT",
                "background_image is the whole background: leave background and color out",
                field="/background_image",
            )
        scratch = tx.files.folder / f"backdrop-{uuid.uuid4().hex[:8]}.png"
        scratch.parent.mkdir(parents=True, exist_ok=True)
        try:
            return "transparent", None, backdrop.image(image, *size, scratch=scratch)
        except (ValueError, OSError) as error:
            fail(
                "NX_UNSUPPORTED_FILE_TYPE",
                f"The background image cannot be read: {error}",
                field="/background_image",
                hint="Save it as an ordinary 8-bit RGB PNG",
            )
    if background == "gradient":
        _name, rgb = natural_background("color", color or GRAY)
        light = tuple(c + (1.0 - c) * 0.8 for c in rgb)
        return "transparent", None, backdrop.gradient(*size, light, rgb)
    name, rgb = natural_background(background, color)
    return name, rgb, None


def _behind(path, rows) -> None:
    try:
        backdrop.behind(path, rows)
    except ValueError as error:
        fail(
            "NX_CAPTURE_FAILED",
            f"The background could not be put behind the picture: {error}",
            hint="Use background white, black or color, which NX paints itself",
        )


def _file_part(text) -> str:
    return re.sub(r"[^A-Za-z0-9_-]+", "_", text).strip("_") or "view"


@contextlib.contextmanager
def _clutter_hidden(tx, part, view):
    """Sketches, datums and constraint symbols blanked for the block, under a scratch mark
    whose undo also restores the part's modified flag."""
    hide = display.capture_clutter(tx, part)
    with tx.scratch():
        try:
            for obj in hide:
                obj.Blank()
            display.hide_component_datums(tx, part)
            view.UpdateDisplay()
            yield
        finally:
            for obj in hide:
                with contextlib.suppress(Exception):
                    obj.Unblank()
    view.UpdateDisplay()


@tool(
    target="display",
    effect="view",
    label="Studio views",
    summary=lambda a, say: f"Studio pictures from {len(a.get('views') or DEFAULT)} directions",
    keywords=(
        "studio view",
        "studio pictures",
        "render views",
        "product pictures",
        "close-up",
        "several views",
        "Studioansicht",
    ),
    requires=("interactive",),
    cost="heavy",
    example={"views": [{"view": "isometric"}, {"view": "front", "components": ["COUPLING*"]}]},
)
def nx_capture_studio_views(
    tx: Tx,
    *,
    views: Annotated[list[Shot], Items(1, 12), Doc("Default: 4 directions")] | None = None,
    folder: Annotated[str, PathTo("dir")] | None = None,
    width: Pixels = 1600,
    height: Pixels = 1000,
    background: Annotated[
        Literal["white", "black", "transparent", "original", "color", "gradient"],
        Doc("gradient: of color, else gray"),
    ]
    | None = None,
    color: Rgb | None = None,
    background_image: Annotated[str, PathTo("read", ".png"), Doc("Own picture, cropped to fill")]
    | None = None,
    lighting: Annotated[int, Range(ge=1, le=5)] | None = None,
) -> StudioData:
    """Studio pictures of the shown model from several directions in one call, with the
    materials of nx_set_looks. The camera and style come back. One picture: nx_capture_view."""
    shots: list[Shot] = views or [{"view": name} for name in DEFAULT]
    aims = [_direction(shot, f"/views/{i}") for i, shot in enumerate(shots)]
    native_background, rgb, rows = _backdrop(
        tx, background, color, background_image, (width, height)
    )
    root = Path(tx.workspace.root)
    target = Path(folder) if folder else root / "captures" / f"studio-{uuid.uuid4().hex[:8]}"
    names = [
        f"{i:02d}-{_file_part(shot.get('name') or aim[0])}"
        for i, (shot, aim) in enumerate(zip(shots, aims, strict=True), 1)
    ]
    for name in names:
        if (target / f"{name}.png").exists():
            fail(
                "NX_ALREADY_EXISTS",
                f"{name}.png already exists in the folder",
                field="/folder",
                hint="Give a new folder, or leave folder out",
            )
    with tx.checks():
        part = display.shown_part(tx, work=True)
        if display.sheet_shown(part):
            fail(
                "NX_UNSUPPORTED_OPTION",
                "A drawing sheet is shown; Studio pictures show the model",
                hint="Show the model view first, or capture the sheet with nx_capture_view",
            )
        view = display.model_view(tx, part)
        focus = [_focus(tx, part, shot, f"/views/{i}") for i, shot in enumerate(shots)]
        with native(default="NX_ERROR"):
            if bool(part.SHEDObjs.IsTrueShadeEnabled()):
                tx.warn("NX_NOTE", HIDDEN_NOTE)
    temps = [tx.files.stage(target / f"{name}.png") for name in names]
    seconds: list[float] = []
    tx.display.keep_camera()
    with _clutter_hidden(tx, part, view), capture.studio_look(tx, lighting):
        for (_name, rotation), objects, temp in zip(aims, focus, temps, strict=True):
            tx.checkpoint()
            start = time.perf_counter()
            now = display.camera(tx, view)
            display.set_camera(tx, view, rotation, now["origin"], now["scale"])
            display.fit(tx, view, objects)
            capture.studio_png(tx, temp, width, height, style=None,
                               background=native_background, color=rgb)  # fmt: skip
            if rows is not None:
                _behind(temp, rows)
            seconds.append(round(time.perf_counter() - start, 2))
    tx.display.restore()
    published = tx.files.publish()
    tx.outcome = "not_applicable"  # nothing in NX changed: reported like a read
    return {
        "folder": target.relative_to(root).as_posix(),
        "pictures": [
            {"name": name, "path": files.metadata(path, root)["path"], "seconds": spent}
            for name, path, spent in zip(names, published, seconds, strict=True)
        ],
        "resolution": [width, height],
    }


def _focus(tx, part, shot, field) -> list | None:
    """What a close-up frames; None: every shown body."""
    found: list = []
    if shot.get("objects"):
        found = targets(tx, shot["objects"], field=f"{field}/objects", expand=True,
                        kinds=FOCUS_KINDS)  # fmt: skip
        found = display.in_assembly(part, found)
    if shot.get("components"):
        tree = parts.components(part)
        found += component_bodies(tx, tree, shot["components"], f"{field}/components")
    return list({int(o.Tag): o for o in found}.values()) or None
