"""nx_save_all on the fake NX with part files and the real kernel."""

from nx_mcp.domains.parts_files import save_all as tools
from tests.kit.kernel import services
from tests.unit.parts_files.support import call


def test_saves_every_modified_part_except_excluded_and_unowned(nx, root):
    a, b, c, d = (nx.new_part(n) for n in ("a.prt", "b.prt", "c.prt", "d.prt"))
    for part in (a, b, c):
        part.IsModified = True
    d._write()  # its file is on disk and it is unchanged: left alone, counted
    d.IsModified = False
    svc = services(nx)
    owns = svc.owns
    svc.owns = lambda part: part is not c and owns(part)  # c: only loaded with an assembly
    ok = call(nx, tools.nx_save_all, exclude=["b.prt"])
    assert ok.ok and ok.mutation_outcome == "committed", ok
    assert [r["id"] for r in ok.data["saved"]] == [nx.ref_of(a, "part")]
    assert ok.data["saved_files"] == ["a.prt"] and (root / "a.prt").is_file()
    reasons = {s["path"]: s["reason"] for s in ok.data["skipped"]}
    assert reasons["b.prt"] == "excluded" and reasons["c.prt"] == "not_owned"
    assert b.IsModified and c.IsModified and not a.IsModified
    assert ok.data["unchanged"] >= 1


def test_nothing_to_save_is_not_applicable(nx):
    part = nx.new_part("x.prt")
    part._write()
    part.IsModified = False
    ok = call(nx, tools.nx_save_all)
    assert ok.ok and ok.mutation_outcome == "not_applicable"
    assert ok.data["saved"] == []


def test_components_are_saved_before_assemblies(nx, root):
    asm, comp = nx.new_part("asm.prt"), nx.new_part("comp.prt")
    asm.ComponentAssembly.RootComponent = object()
    for part in (asm, comp):
        part.IsModified = True
    order = []
    for part in (asm, comp):
        save = part.Save
        part.Save = lambda *a, _p=part, _s=save: (order.append(_p.Name), _s(*a))[1]
    ok = call(nx, tools.nx_save_all)
    assert ok.ok, ok
    assert order == ["comp", "asm"]


def test_an_unknown_excluded_part_is_refused_before_saving(nx):
    part = nx.new_part("y.prt")
    part.IsModified = True
    bad = call(nx, tools.nx_save_all, exclude=["nothere.prt"])
    assert not bad.ok and bad.error["field"] == "/exclude/0"
    assert bad.mutation_outcome == "not_started" and part.IsModified


def test_a_part_only_modified_by_its_load_is_skipped_and_named_by_other_saves(nx, root):
    from nx_mcp.domains.parts_files import parts as part_tools

    old = nx.new_part("old_asm.prt")
    old.Save()
    old.Close()
    plain = nx.session.Parts.OpenBase

    def open_updated(path):  # NX updates the old assembly on load
        part, status = plain(path)
        part.IsModified = True
        return part, status

    nx.session.Parts.OpenBase = open_updated
    assert call(nx, part_tools.nx_open_part, path="old_asm.prt", display=False).ok
    nx.session.Parts.OpenBase = plain
    mine = nx.new_part("new.prt")
    mine.IsModified = True
    saved = call(nx, part_tools.nx_save_part, part="new.prt")
    assert saved.ok, saved
    assert saved.data["modified_by_load"] == ["old_asm.prt"]
    assert any("changed only when NX updated" in w["message"] for w in saved.warnings)
    mine.IsModified = True
    ok = call(nx, tools.nx_save_all)
    reasons = {s["path"]: s["reason"] for s in ok.data["skipped"]}
    assert reasons["old_asm.prt"] == "modified_by_load", ok
    assert ok.data["saved_files"] == ["new.prt"]
