"""nx_open_part load options: update failures answered ahead (no NX dialog), search
folders for moved assemblies, and clear errors for same-named parts from another folder."""

from __future__ import annotations

from types import SimpleNamespace as NS

from nx_mcp.domains.parts_files import parts as tools
from tests.kit import NXException
from tests.unit.parts_files.support import call


def _asm(nx, root, folder: str):
    blk = nx.new_part(f"{folder}/sub/blk.prt")
    blk.Save()
    asm = nx.new_part(f"{folder}/asm.prt")
    nx.attach(asm, blk)
    asm.Save()
    asm.Close()
    key = str((root / f"{folder}/asm.prt").resolve()).casefold()
    nx.structure[key] = [str(root / f"{folder}/sub/blk.prt")]


def _update_option(nx, value=0):
    """A UF update fail option that records what the open set and put back."""
    state = {"value": value, "seen": []}

    def put(v):
        state["value"] = v
        state["seen"].append(v)

    nx.uf.Modeling = NS(AskUpdateFailOption=lambda: state["value"], SetUpdateFailOption=put)
    return state


def test_open_accepts_update_failures_by_default_and_puts_the_option_back(nx, root):
    _asm(nx, root, "u01")
    state = _update_option(nx)
    seen_while_open = []
    opened = nx.session.Parts.OpenBase

    def open_base(path):
        seen_while_open.append(state["value"])
        return opened(path)

    nx.session.Parts.OpenBase = open_base
    ok = call(nx, tools.nx_open_part, path="u01/asm.prt", display=False)
    assert ok.ok, ok
    assert seen_while_open == [5] and state["value"] == 0  # accept all, then NX's own again


def test_open_with_ask_leaves_the_update_option_alone(nx, root):
    _asm(nx, root, "u02")
    state = _update_option(nx)
    ok = call(nx, tools.nx_open_part, path="u02/asm.prt", on_update_error="ask", display=False)
    assert ok.ok and state["seen"] == [], ok


def test_open_suppress_uses_suppress_all(nx, root):
    _asm(nx, root, "u03")
    state = _update_option(nx, value=1)
    ok = call(nx, tools.nx_open_part, path="u03/asm.prt", on_update_error="suppress", display=False)
    assert ok.ok and state["seen"] == [3, 1], ok


def test_search_folders_are_set_while_opening_and_put_back(nx, root):
    _asm(nx, root, "u04")
    (root / "lib").mkdir()
    options = nx.session.Parts.LoadOptions
    searched = {"dirs": (["C:/old"], [False])}
    options.GetSearchDirectories = lambda: searched["dirs"]
    options.SetSearchDirectories = lambda d, s: searched.__setitem__("dirs", (list(d), list(s)))
    nx.nx.LoadOptions.LoadMethod.SearchDirectories = "dirs"
    during = []
    opened = nx.session.Parts.OpenBase

    def open_base(path):
        during.append((options.ComponentLoadMethod, searched["dirs"]))
        return opened(path)

    nx.session.Parts.OpenBase = open_base
    ok = call(nx, tools.nx_open_part, path="u04/asm.prt", search_folders=["lib"], display=False)
    assert ok.ok, ok
    method, (dirs, subs) = during[0]
    assert method == "dirs" and [d.replace("\\", "/").endswith("/lib") for d in dirs] == [True]
    assert subs == [True] and searched["dirs"] == (["C:/old"], [False])


def test_search_folder_outside_the_workspace_or_missing_is_refused(nx, root):
    _asm(nx, root, "u05")
    outside = call(nx, tools.nx_open_part, path="u05/asm.prt", search_folders=["../x"])
    assert outside.error["code"] == "NX_PATH_OUTSIDE_WORKSPACE", outside
    missing = call(nx, tools.nx_open_part, path="u05/asm.prt", search_folders=["nope"])
    assert missing.error["code"] == "NX_FILE_NOT_FOUND"
    assert missing.error["field"] == "/search_folders/0"


def test_unloaded_component_named_like_a_loaded_part_says_where_that_one_is(nx, root):
    _asm(nx, root, "u06")
    other = nx.new_part("v45/blk.prt")
    other.Save()
    opened = nx.session.Parts.OpenBase

    def open_base(path):
        part, _ = opened(path)
        status = NS(NumberUnloadedParts=1, GetPartName=lambda i: "blk.prt",
                    GetStatus=lambda i: 640006, Dispose=lambda: None)  # fmt: skip
        return part, status

    nx.session.Parts.OpenBase = open_base
    ok = call(nx, tools.nx_open_part, path="u06/asm.prt", display=False)
    assert ok.ok, ok
    (row,) = ok.data["unloaded_components"]
    assert row["loaded_from"] == "v45/blk.prt" and "one part per file name" in row["reason"]


def test_vague_native_open_refusal_becomes_a_clear_name_conflict(nx, root):
    _asm(nx, root, "u07")
    nx.new_part("v46/other.prt").Save()

    def open_base(path):
        raise NXException(3520001, "First parameter is invalid")

    nx.session.Parts.OpenBase = open_base
    bad = call(nx, tools.nx_open_part, path="u07/asm.prt")
    assert bad.error["code"] == "NX_NAME_CONFLICT", bad
    assert bad.error["nx_code"] == 3520001 and "search_folders" in bad.error["hint"]
    assert "v46/other.prt" in bad.error["details"]["loaded_elsewhere"]
