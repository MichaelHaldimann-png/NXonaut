"""nx_convert_files: files and folders to one format, on the fake NX with the real kernel."""

import shutil
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from nx_mcp.domains.parts_files import convert, freecad, neutral
from tests.kit import NXException, neutral_files
from tests.kit.kernel import services
from tests.kit.objects import Body
from tests.unit.parts_files.support import call
from tests.unit.parts_files.test_import_formats import BOX, fx, put, r12  # noqa: F401
from tests.unit.parts_files.test_import_freecad import tools  # noqa: F401


def run(nx, **args):
    return call(nx, convert.nx_convert_files, **args)


def names(nx):
    return sorted(p.Name for p in nx.session.Parts if p.Name != "work")  # the kit's own part


@pytest.fixture
def cad(fx, root, ugii):  # noqa: F811
    """A folder with one readable file per kind, a broken one and files NX cannot read."""
    box = root / "in"
    (box / "sub").mkdir(parents=True)
    put(box, "a.x_t", neutral_files.parasolid([BOX]))
    put(box, "b.igs", neutral_files.iges([BOX]))
    put(box, "bad.igs", b"not iges")
    put(box, "mesh.stl", neutral_files.stl([BOX]))
    put(box, "flat.dxf", r12())
    put(box, "other.sldprt", b"x")
    put(box, "readme.txt", b"x")
    put(box / "sub", "c.x_t", neutral_files.parasolid([BOX]))
    return fx


def test_a_folder_converts_what_it_can_and_reports_the_rest(cad, root):
    before = {f: f.read_bytes() for f in root.rglob("*") if f.is_file()}
    shown, work = cad.session.Parts.Display, cad.session.Parts.Work
    ok = run(cad, folder="in", to="step")
    assert ok.ok and ok.mutation_outcome == "committed", ok
    data = ok.data
    assert [r["output"] for r in data["converted"]] == ["in/a.step", "in/b.step"]
    assert all(r["bodies"] == 1 and r["size"] > 0 for r in data["converted"])
    (bad,) = data["failed"]
    assert bad["source"] == "in/bad.igs" and bad["error"]["code"] == "NX_INVALID_ARGUMENT"
    reasons = {r["source"]: r["reason"] for r in data["skipped"]}
    assert reasons == {"in/mesh.stl": "not_possible", "in/flat.dxf": "not_possible"}
    assert data["unreadable"] == {".sldprt": 1}
    assert data["counts"] == {"converted": 2, "failed": 1, "skipped": 2, "not_run": 0}
    facts = neutral.step_facts((root / "in" / "a.step").read_bytes())
    assert facts["solids"] == 1
    # The sources are untouched, NX is as before, and nothing temporary is left.
    assert all(f.read_bytes() == data for f, data in before.items() if ".nx-mcp" not in f.parts)
    assert names(cad) == ["w"]
    assert cad.session.Parts.Display is shown and cad.session.Parts.Work is work
    assert not list((root / "imports").glob("*"))
    assert not ok.warnings, ok.warnings


def test_a_repeat_converts_only_what_is_missing(cad, root):
    assert run(cad, folder="in", to="x_b", recursive=True).data["counts"]["converted"] == 3
    assert (root / "in" / "sub" / "c.x_b").is_file()
    written = (root / "in" / "a.x_b").read_bytes()
    (root / "in" / "bad.igs").unlink()
    (root / "in" / "b.x_b").unlink()
    again = run(cad, folder="in", to="x_b", recursive=True)
    assert [r["source"] for r in again.data["converted"]] == ["in/b.igs"]
    reasons = {r["source"]: r["reason"] for r in again.data["skipped"]}
    assert reasons["in/a.x_t"] == "already_exists" and reasons["in/a.x_b"] == "already_in_format"
    assert (root / "in" / "a.x_b").read_bytes() == written
    third = run(cad, folder="in", to="x_b")
    assert third.ok and third.mutation_outcome == "not_applicable"


def test_out_folder_keeps_the_folder_structure(cad, root):
    ok = run(cad, folder="in", to="iges", recursive=True, out_folder="out/iges")
    assert ok.ok, ok
    assert (root / "out/iges/a.igs").is_file() and (root / "out/iges/sub/c.igs").is_file()
    assert not (root / "in/a.igs").exists()


def test_to_prt_saves_a_new_part_and_closes_it(cad, root):
    ok = run(cad, files=["in/a.x_t", "in/mesh.stl", "in/flat.dxf"], to="prt", out_folder="nx")
    assert ok.ok and ok.data["counts"]["converted"] == 3, ok
    assert all((root / "nx" / f"{n}.prt").is_file() for n in ("a", "mesh", "flat"))
    notes = {r["output"]: r.get("note") for r in ok.data["converted"]}
    assert notes["nx/a.prt"] is None and "mesh" in notes["nx/mesh.prt"]
    assert notes["nx/flat.prt"] == "4 curves, no solids"
    assert names(cad) == ["w"]


def test_a_failed_save_leaves_no_part_file(cad, root):
    cad.save_error = NXException(5, "disk full")
    bad = run(cad, files=["in/a.x_t"], to="prt")
    assert not bad.ok and bad.error["code"] == "NX_EXPORT_FAILED"
    assert bad.error["details"]["failed"][0]["source"] == "in/a.x_t"
    assert not (root / "in" / "a.prt").exists() and names(cad) == ["w"]


def saved_part(nx, name, modified=False):
    part = nx.new_part(name)
    body = Body("B", box=list(BOX))
    body.OwningPart = part
    part.Bodies.append(body)
    part.Save()
    part.IsModified = modified
    return part


def test_a_loaded_part_is_exported_as_it_is_and_stays_loaded(cad, root):
    part = saved_part(cad, "p.prt", modified=True)
    on_disk = (root / "p.prt").read_bytes()
    ok = run(cad, files=["p.prt"], to="stl")
    assert ok.ok and "unsaved" in ok.data["converted"][0]["note"], ok
    assert part.IsModified and (root / "p.prt").read_bytes() == on_disk
    assert names(cad) == ["p", "w"]


def test_a_part_file_is_opened_and_closed_again(cad, root, monkeypatch):
    saved_part(cad, "q.prt").Close()
    plain = cad.session.Parts.OpenBase

    def open_with_body(path):
        part, status = plain(path)
        body = Body("B", box=list(BOX))
        body.OwningPart = part
        part.Bodies.append(body)
        return part, status

    monkeypatch.setattr(cad.session.Parts, "OpenBase", open_with_body)
    ok = run(cad, files=["q.prt"], to="jt")
    assert ok.ok and ok.data["converted"][0]["output"] == "q.jt", ok
    assert names(cad) == ["w"]


def test_an_assembly_with_a_missing_component_is_not_exported(cad, root, monkeypatch):
    saved_part(cad, "asm.prt")
    monkeypatch.setattr(convert.parts, "components", lambda part: [(NS(), 1)])
    row = {"component": "x", "file": "x.prt"}
    monkeypatch.setattr(convert.parts, "load_all", lambda tx, part: (1, [row]))
    bad = run(cad, files=["asm.prt"], to="step")
    assert not bad.ok and not (root / "asm.step").exists()
    assert bad.error["details"]["failed"][0]["error"]["code"] == "NX_NOT_LOADED"


def test_jt_is_written_from_a_saved_temporary_part(cad, root):
    ok = run(cad, files=["in/a.x_t"], to="jt")
    assert ok.ok and (root / "in" / "a.jt").is_file(), ok
    assert not (root / "in" / "a.prt").exists() and not list((root / "imports").glob("*"))


def test_two_sources_of_one_name_get_two_outputs(cad, root):
    put(root, "in/a.igs", neutral_files.iges([BOX]))
    ok = run(cad, files=["in/a.igs", "in/a.x_t"], to="step")
    assert [r["output"] for r in ok.data["converted"]] == ["in/a.step", "in/a_x_t.step"]


def test_a_failed_export_does_not_block_the_next_file(cad, root):
    cad.export_error = NXException(1, "translator failed")
    bad = run(cad, files=["in/a.x_t", "in/b.igs"], to="step")
    assert bad.error["code"] == "NX_EXPORT_FAILED" and len(bad.error["details"]["failed"]) == 2
    assert names(cad) == ["w"] and not list((root / "imports").glob("*"))
    calls = []

    def once(fn):
        def inner(*args):
            calls.append(1)
            cad.export_error = NXException(1, "translator failed") if len(calls) == 1 else None
            return fn(*args)

        return inner

    dex = cad.session.DexManager
    dex.CreateStepCreator = once(dex.CreateStepCreator)
    half = run(cad, files=["in/a.x_t", "in/b.igs"], to="step")
    assert half.ok and half.data["counts"]["failed"] == 1, half
    assert (root / "in" / "b.step").is_file()


def test_the_engineers_tab_stays_and_its_part_is_not_changed(cad, root):
    svc = services(cad)
    mine = cad.session.Parts.Display
    owns = svc.owns
    svc.owns = lambda part: part is not mine and owns(part)
    ok = run(cad, files=["in/a.x_t", "in/b.igs"], to="step")
    assert ok.ok and ok.data["counts"]["converted"] == 2, ok
    assert cad.session.Parts.Display is mine and names(cad) == ["w"]


def test_refusals_before_anything_runs(cad, root):
    for args, field in (
        ({"to": "step"}, "/files"),
        ({"to": "step", "files": ["in/a.x_t"], "folder": "in"}, "/folder"),
        ({"to": "step", "files": ["in/a.x_t"], "recursive": True}, "/recursive"),
        ({"to": "step", "folder": "nowhere"}, "/folder"),
        ({"to": "step", "files": ["in/none.igs"]}, "/files/0"),
        ({"to": "step", "files": ["in/mesh.stl"]}, "/to"),
    ):
        bad = run(cad, **args)
        assert not bad.ok and bad.error["field"] == field, bad
        assert bad.mutation_outcome == "not_started"
    assert not (root / "imports").exists()


def test_cancel_keeps_what_is_done_and_says_what_is_left(cad, root, monkeypatch):
    from nx_mcp.core.errors import NXError
    from nx_mcp.core.tx import Tx

    def checkpoint(self, done=None, total=None):
        if done == 1:
            raise NXError("NX_CANCELLED", "stop", details={"reason": "cancel"})

    monkeypatch.setattr(Tx, "checkpoint", checkpoint)
    ok = run(cad, files=["in/a.x_t", "in/b.igs"], to="step")
    assert ok.ok and ok.data["stopped"] == "cancel" and ok.data["counts"]["not_run"] == 1, ok
    assert (root / "in" / "a.step").is_file()


FREECAD = Path(__file__).parents[3] / "acceptance" / "fixtures"


@pytest.fixture
def bracket(cad, root):
    shutil.copyfile(FREECAD / "freecad_bracket.FCStd", root / "in" / "bracket.FCStd")
    return cad


def test_a_freecad_file_becomes_its_exact_geometry(bracket, root):
    ok = run(bracket, files=["in/bracket.FCStd"], to="step")
    assert ok.ok, ok
    (row,) = ok.data["converted"]
    assert (row["output"], row["bodies"]) == ("in/bracket.step", 1) and "note" not in row
    assert neutral.step_facts((root / "in/bracket.step").read_bytes())["solids"] == 1
    assert names(bracket) == ["w"] and not list((root / "imports").glob("*"))


def test_a_freecad_file_becomes_a_part_with_features(bracket, root, tools):  # noqa: F811
    ok = run(bracket, files=["in/bracket.FCStd"], to="prt")
    assert ok.ok, ok
    (row,) = ok.data["converted"]
    assert (row["output"], row["bodies"]) == ("in/bracket.prt", 1) and "note" not in row
    assert tools.args_of("nx_create_sketch") and not tools.imports
    assert names(bracket) == ["w"]


def test_freecad_steps_run_in_the_new_part_beside_other_agent_parts(bracket, root, monkeypatch):
    reasons, plain = [], freecad._attempt

    def attempt(tx, item):
        reasons.append(plain(tx, item))
        return reasons[-1]

    monkeypatch.setattr(freecad, "_attempt", attempt)
    ok = run(bracket, files=["in/bracket.FCStd"], to="prt")
    # The fake has no sketch support: the first step got through every gate and stopped there.
    assert len(reasons) == 2 and all("no attribute" in r for r in reasons), reasons
    (row,) = ok.data["converted"]
    assert row["bodies"] == 1 and row["note"] == "not (all) native features: Body"


def test_a_broken_freecad_file_does_not_stop_the_others(bracket, root):
    put(root, "in/broken.FCStd", b"not a zip")
    ok = run(bracket, files=["in/broken.FCStd", "in/bracket.FCStd"], to="x_t")
    assert ok.ok and ok.data["counts"]["converted"] == 1, ok
    assert ok.data["failed"][0]["error"]["code"] == "NX_INVALID_ARGUMENT"
    assert names(bracket) == ["w"]


@pytest.fixture
def exporter(monkeypatch):
    """Stands in for nx_export_freecad (its own tests hold it): writes a file, returns data."""
    data = {"checked": True, "features": 2, "not_carried": [], "bodies": [{"body": "B", "matches": True}]}  # fmt: skip

    def export(tx, *, path):
        tx.files.stage(path).write_bytes(b"fcstd")
        tx.files.publish()
        return data

    export.spec = convert.nx_export_freecad.spec
    monkeypatch.setattr(convert, "nx_export_freecad", export)
    return data


def test_a_part_becomes_a_freecad_file(cad, root, exporter):
    saved_part(cad, "p.prt")
    ok = run(cad, files=["p.prt"], to="fcstd")
    assert ok.ok, ok
    (row,) = ok.data["converted"]
    assert (row["output"], row["bodies"]) == ("p.FCStd", 1) and "note" not in row
    exporter.update(checked=False, not_carried=[{"feature": "Blend (4)", "came_as": "left_out"}])
    (root / "p.FCStd").unlink()
    (row,) = run(cad, files=["p.prt"], to="fcstd").data["converted"]
    assert "left out: Blend (4)" in row["note"] and "not checked by FreeCAD" in row["note"]


def test_a_freecad_file_without_any_body_is_a_failure(cad, root, exporter, monkeypatch):
    monkeypatch.setattr(convert.freecad_app, "find", lambda: None)
    saved_part(cad, "p.prt")
    exporter.update(checked=False, features=0)
    bad = run(cad, files=["p.prt", "in/a.x_t"], to="fcstd")
    assert not bad.ok and bad.mutation_outcome == "rolled_back", bad
    errors = [f["error"] for f in bad.error["details"]["failed"]]
    assert all("FreeCAD" in e["message"] and "step" in e["hint"] for e in errors)
    assert len(errors) == 2 and not list(root.rglob("*.FCStd"))


def test_an_assembly_and_an_engineers_loaded_part_do_not_become_freecad_files(
    cad, root, exporter, monkeypatch
):
    part = saved_part(cad, "p.prt")
    svc = services(cad)
    owns = svc.owns
    svc.owns = lambda p: p is not part and owns(p)
    bad = run(cad, files=["p.prt"], to="fcstd")
    assert bad.error["details"]["failed"][0]["error"]["code"] == "NX_PART_NOT_GRANTED"
    svc.owns = owns
    monkeypatch.setattr(convert.parts, "components", lambda part: [(NS(), 1)])
    monkeypatch.setattr(convert.parts, "load_all", lambda tx, part: (1, []))
    bad = run(cad, files=["p.prt"], to="fcstd")
    assert "assembly" in bad.error["details"]["failed"][0]["error"]["message"]
    assert not (root / "p.FCStd").exists()
