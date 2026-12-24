"""What the FEM button asks the engineer: the fixed faces, the loaded faces and the force.

Runs inside the button's journal (an NX command of the engineer's), so NX's own selection
dialog may open; the host's ticks do nothing meanwhile (``button_asking``). The force comes
from a small Windows dialog of our own: NX's input box is not documented for Python.
"""

from __future__ import annotations

import contextlib
import ctypes
import re
import struct
from typing import Any

from nx_mcp.core.errors import NXError, fail

TITLE = "NXonaut FEM"
FORCE = re.compile(
    r"^\s*(?P<value>\d+(?:[.,]\d+)?)\s*(?P<unit>k?n)?\s*(?P<axis>[+-]?[xyz])?\s*$", re.IGNORECASE
)
PLANAR = 22  # UF face type of a plane


def ask_fem(host, part, assembly: bool) -> dict[str, Any] | None:
    """``{fixed, loaded, force, direction}`` (face refs, N, axis or vector), None when the
    engineer cancelled. Refuses before asking what cannot run anyway."""
    _ready(host, part, assembly)
    host.button_asking = True
    try:
        fixed = pick_faces(host, "Select the fixed faces")
        if not fixed:
            return None
        loaded = pick_faces(host, "Select the faces the force acts on")
        if not loaded:
            return None
        if {int(f.Tag) for f in fixed} & {int(f.Tag) for f in loaded}:
            fail("NX_INVALID_ARGUMENT", "a face cannot be both fixed and loaded")
        against = face_direction(host, loaded[0])
        hint = "against the face" if against else "along -Z"
        text = ask_text(
            host.main_hwnd, TITLE, f"Force in N, {hint}. For another direction add an axis: 500 -Z",
            "1000",
        )  # fmt: skip
        if text is None:
            return None
        force, axis = read_force(text)
    finally:
        host.button_asking = False
    services = host.services

    def refs(faces):
        return [services.register(f, "face", part, "face")["id"] for f in faces]

    return {
        "fixed": refs(fixed),
        "loaded": refs(loaded),
        "force": force,
        "direction": axis or against or "-z",
    }


def _ready(host, part, assembly: bool) -> None:
    from nx_mcp.core import catalogue, evidence

    if assembly:
        fail("NX_WRONG_PART_CONTEXT", "open a single part, not an assembly")
    services = host.services
    spec = catalogue.get("nx_run_fem_analysis")
    refusal = evidence.check(spec, evidence.build_key(services.build), {}, dev=bool(services.dev))
    if refusal is not None:
        raise NXError(refusal.code, "not released yet, it still has to pass its first test in NX")


def pick_faces(host, prompt: str) -> list:
    """The faces picked in NX's selection dialog, [] when cancelled."""
    selection = host.nx.Selection
    mask = selection.MaskTriple(
        host.nx.UF.UFConstants.UF_solid_type, 0, host.nx.UF.UFConstants.UF_UI_SEL_FEATURE_ANY_FACE
    )
    answer, objects = host.ui.SelectionManager.SelectTaggedObjects(
        prompt,
        TITLE,
        selection.SelectionScope.WorkPart,
        selection.SelectionAction.ClearAndEnableSpecific,
        False,
        False,
        [mask],
    )
    if answer in (selection.Response.Cancel, selection.Response.Back):
        return []
    return list(objects or [])


def face_direction(host, face) -> list[float] | None:
    """The direction pressing on a planar face (into the body), None for another face."""
    with contextlib.suppress(Exception):
        data = host._uf_session().Modeling.AskFaceData(face.Tag)
        if int(data[0]) == PLANAR:  # data[2]: the outward normal (kit/select.py)
            return [round(-float(v), 9) + 0.0 for v in data[2]]
    return None


def read_force(text: str) -> tuple[float, str | None]:
    """``(newton, axis or None)`` of ``500``, ``1,5 kN`` or ``500 -Z``."""
    match = FORCE.match(text)
    value = float(match["value"].replace(",", ".")) if match else 0.0
    if match is None or value <= 0:
        fail(
            "NX_INVALID_ARGUMENT", f"{text!r} is no force: enter for example 500, 1.5 kN or 500 -Z"
        )
    if (match["unit"] or "").casefold() == "kn":
        value *= 1000
    axis = (match["axis"] or "").casefold().lstrip("+")
    return value, axis or None


# ---- a one-line Windows input dialog -----------------------------------------------------------

_BUTTON, _EDIT, _STATIC = 0x80, 0x81, 0x82  # predefined window classes
_CHILD = 0x50000000  # WS_CHILD | WS_VISIBLE
_TABSTOP = 0x00010000
_ID_TEXT = 100


def _wide(text: str) -> bytes:
    return text.encode("utf-16-le") + b"\0\0"


def dialog_template(title: str, prompt: str, initial: str) -> bytes:
    """The in-memory DLGTEMPLATE: prompt, edit field, OK and Cancel."""
    items = (
        (_STATIC, 0, (7, 7, 226, 20), 0xFFFF, prompt),
        (_EDIT, _TABSTOP | 0x00800000 | 0x80, (7, 30, 226, 13), _ID_TEXT, initial),
        (_BUTTON, _TABSTOP | 0x1, (128, 50, 50, 14), 1, "OK"),
        (_BUTTON, _TABSTOP, (183, 50, 50, 14), 2, "Cancel"),
    )
    # WS_POPUP | WS_CAPTION | WS_SYSMENU | DS_MODALFRAME | DS_SETFONT | DS_CENTER
    out = struct.pack("<IIHhhhh", 0x80C808C0, 0, len(items), 0, 0, 240, 71)
    out += b"\0\0\0\0" + _wide(title) + struct.pack("<H", 9) + _wide("Segoe UI")
    for kind, style, box, ident, text in items:
        out += b"\0" * (-len(out) % 4)
        out += struct.pack("<IIhhhhH", _CHILD | style, 0, *box, ident)
        out += struct.pack("<HH", 0xFFFF, kind) + _wide(text) + b"\0\0"
    return out


def ask_text(owner, title: str, prompt: str, initial: str = "") -> str | None:
    """The text typed in a small modal dialog over NX, None when cancelled."""
    from ctypes import wintypes as w

    user = ctypes.WinDLL("user32", use_last_error=True)
    proc_type = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, w.HWND, w.UINT, w.WPARAM, w.LPARAM)
    user.DialogBoxIndirectParamW.argtypes = [
        w.HINSTANCE, ctypes.c_void_p, w.HWND, proc_type, w.LPARAM,
    ]  # fmt: skip
    user.DialogBoxIndirectParamW.restype = ctypes.c_ssize_t
    user.EndDialog.argtypes = [w.HWND, ctypes.c_ssize_t]
    user.GetDlgItemTextW.argtypes = [w.HWND, ctypes.c_int, w.LPWSTR, ctypes.c_int]
    typed: list[str] = []

    def proc(hwnd, message, wparam, lparam):
        if message == 0x0110:  # WM_INITDIALOG: Windows focuses the edit field
            return 1
        if message == 0x0111 and (wparam & 0xFFFF) in (1, 2):  # WM_COMMAND OK, Cancel
            if (wparam & 0xFFFF) == 1:
                buffer = ctypes.create_unicode_buffer(256)
                user.GetDlgItemTextW(hwnd, _ID_TEXT, buffer, 256)
                typed.append(buffer.value)
            user.EndDialog(hwnd, 1)
            return 1
        return 0

    callback = proc_type(proc)
    data = dialog_template(title, prompt, initial)
    template = (ctypes.c_uint32 * ((len(data) + 3) // 4))()  # DWORD aligned
    ctypes.memmove(template, data, len(data))
    if user.DialogBoxIndirectParamW(None, template, owner, callback, 0) == -1:
        fail("NX_BUILD_FAILED", "Windows could not open the input dialog")
    return typed[0] if typed else None
