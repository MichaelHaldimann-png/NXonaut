"""Photo-like Studio renders: no edge lines, no view triad, fine facets, light from all sides.

    with studio.photo(tx, part, view, edges=False, lighting=None) as skipped:
        aspect = studio.window_aspect(tx, folder)
        studio.frame(tx, view, 1600, 1000, aspect)          # after display.fit
        studio.render(tx, path, 1600, 1000, aspect, background="transparent")

``photo`` changes view and part preferences and puts each one back; the lights come back
with the caller's scratch undo mark, which it needs. A preference this NX does not have (or
refuses) is left alone and named in ``skipped``: a picture with edges beats none.

NX 2512 (live, 2026-12-24): a Studio capture shows only what the graphics window shows,
letterboxed when the picture has another aspect. A close-up therefore ended in empty bands.
``render`` asks for a picture of the window's aspect that covers the wanted size and cuts
its middle out; ``frame`` zooms out first by what the cut takes away.
"""

from __future__ import annotations

import contextlib
import uuid
from pathlib import Path

from nx_mcp.core.errors import fail
from nx_mcp.kit import backdrop, capture, display, files

MARGIN = 1.01  # rendered beyond the cut, so rounding leaves no band
SAME_ASPECT = 0.002
FACETS = "AdvancedVisViewTolerance"
MAX_LIGHTS = 8


def _choice(owner, *names):
    """The first enum member ``owner`` has (Python NXOpen renames None to NotSet)."""
    for name in names:
        if hasattr(owner, name):
            return getattr(owner, name)
    raise AttributeError(names[0])


def _no_edges(tx, part, view):
    prefs = view.VisualizationVisualPreferences
    styles = tx.nx.Preferences.ViewVisualizationVisual.ShadedEdgeStyleType
    return prefs, "ShadedEdgeStyle", _choice(styles, "NotSet", "None", "None_")


def _no_triad(tx, part, view):
    holder = view
    if not hasattr(view, "TriadVisibility"):
        holder = tx.session.Preferences.ScreenVisualization
    return holder, "TriadVisibility", type(holder.TriadVisibility)(0)


def _fine_facets(tx, part, view):
    """The Studio style's own tolerance (NX 2512, live: with the shaded views' one
    alone round edges stay visibly faceted in close-ups)."""
    prefs = part.Preferences.ShadeVisualization
    grades = tx.nx.Preferences.PartVisualizationShade.AdvViewToleranceType
    return prefs, FACETS, _choice(grades, "Extrafine", "ExtraFine", "Fine")


def _refacet(part) -> None:
    """NX rebuilds the Studio facets after a tolerance change."""
    with contextlib.suppress(Exception):
        part.Preferences.ShadeVisualization.RegenerateStudioAnalysisViewsFromToleranceChange()


def _light_all_sides(part, view) -> None:
    """All scene lights, and the light at the observer's eye in place of the last one (a view
    takes eight). The scene lights stand still in the model, so faces seen from the other
    side stayed dark grey with them alone (NX 2512, live)."""
    view.UseSceneLights()
    lights = [(light, light.GetEnabledInView(view)) for light in part.Lights]
    eye = next(light for light, _on in lights if "eye" in str(light.Name).casefold())
    lit = [light for light, on in lights if on]
    if not eye.GetEnabledInView(view):  # switching a light on twice faults
        if len(lit) >= MAX_LIGHTS:
            lit[-1].SetEnabledInView(view, False)
        eye.SetEnabledInView(view, True)
    view.Regenerate()


@contextlib.contextmanager
def photo(tx, part, view, *, edges=False, lighting=None):
    """The Studio style without edge lines (unless ``edges``) and triad, with fine facets and
    all scene lights on (``lighting``: an NX preset 1-5 instead). Yields what NX refused."""
    wanted = {"view triad off": _no_triad, "fine facets": _fine_facets}
    if not edges:
        wanted["edges off"] = _no_edges
    kept: list = []
    skipped: list[str] = []
    try:
        with capture.studio_look(tx, lighting):
            for label, setting in wanted.items():
                try:
                    holder, name, value = setting(tx, part, view)
                    before = getattr(holder, name)
                    kept.append((holder, name, before))
                    setattr(holder, name, value)
                    if setting is _fine_facets:
                        _refacet(part)
                except Exception:  # noqa: BLE001 - named in the result, the picture still works
                    skipped.append(label)
            if lighting is None:
                try:
                    _light_all_sides(part, view)
                except Exception:  # noqa: BLE001 - the part's own lights stay on
                    skipped.append("light from all sides")
            view.UpdateDisplay()
            yield skipped
    finally:
        for holder, name, before in reversed(kept):
            with contextlib.suppress(Exception):
                setattr(holder, name, before)
            if name == FACETS:
                _refacet(part)


def window_aspect(tx, folder) -> float:
    """Width / height of the graphics window, measured on a viewport export."""
    probe = Path(folder) / f"window-{uuid.uuid4().hex[:8]}.png"
    probe.parent.mkdir(parents=True, exist_ok=True)
    try:
        width, height = capture.viewport_png(tx, probe, 1024, 768)  # NX: the window's own size
    finally:
        probe.unlink(missing_ok=True)
    return width / height


def _kept_share(width, height, aspect) -> float:
    """The part of the window (its longer side) a ``width`` x ``height`` cut keeps."""
    wanted = width / height
    return min(wanted / aspect, aspect / wanted)


def frame(tx, view, width, height, aspect) -> None:
    """Zoom a fitted view out so the cut ``render`` makes keeps all that was fitted."""
    share = _kept_share(width, height, aspect)
    if share < 1.0 - SAME_ASPECT:
        now = display.camera(tx, view)
        display.set_camera(tx, view, now["rotation"], now["origin"], now["scale"] * share)


def render(tx, path, width, height, aspect, *, background, color=None, rows=None) -> None:
    """The view as a ``width`` x ``height`` picture without bands; ``rows`` (``kit.backdrop``)
    go behind a transparent one."""
    if _kept_share(width, height, aspect) >= 1.0 - SAME_ASPECT:
        size = width, height
    elif aspect > width / height:
        size = round(height * MARGIN * aspect), round(height * MARGIN)
    else:
        size = round(width * MARGIN), round(width * MARGIN / aspect)
    capture.studio_png(tx, path, *size, style=None, background=background, color=color)
    try:
        if rows is not None:
            backdrop.behind(path, rows)
        elif size != (width, height):
            capture.crop_png(path, width, height)
    except ValueError as error:
        fail(
            "NX_CAPTURE_FAILED",
            f"NX's picture could not be cut or given its background: {error}",
            hint="Use background white, black or color, which NX paints itself",
        )
    if files.png_size(Path(path)) != (width, height):
        fail("NX_CAPTURE_FAILED", f"The picture is not {width}x{height}")
