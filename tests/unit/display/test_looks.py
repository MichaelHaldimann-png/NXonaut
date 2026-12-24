"""nx_set_looks: everyday material words on parts and assemblies in one call."""

from __future__ import annotations

import pytest

from nx_mcp.domains.display import look_names
from tests.kit import NXException, run
from tests.unit.display import support, test_visibility
from tests.unit.display.support import make_library, visual_nx

METALS = ["Chrome", "Chrome Brushed", "Chrome Scratched", "Steel", "Iron Cast Gray", "Brass"]


@pytest.fixture(autouse=True)
def installed(tmp_path, monkeypatch):
    root = make_library(tmp_path / "nx")
    metals = root / "UGPHOTO" / "SVM" / "Materials" / "Metals"
    metals.mkdir()
    for name in METALS:
        (metals / f"{name}.svm").write_text("svm", encoding="utf-8")
    monkeypatch.setenv("UGII_BASE_DIR", str(root))


def looks_nx():
    nx = visual_nx()
    nx.part.VisualMaterialCollection.known.update(METALS)
    return nx


def assembly(monkeypatch):
    """An assembly of components C1 and C2 whose part has a material collection."""
    monkeypatch.setattr(test_visibility, "display_nx", looks_nx)
    return test_visibility.assembly_nx()


@pytest.mark.parametrize(
    ("text", "name"),
    [
        ("chrome", "Chrome"),
        ("Brushed Chrome", "Chrome Brushed"),
        ("cast iron", "Iron Cast Gray"),
        ("steel", "Steel"),
        ("paint black", "Car Paint Black"),
        ("white plastic", "ABS High Gloss White"),
        ("glass", "Clear Glass"),
        ("bronze", "Brass"),
    ],
)
def test_everyday_words_find_the_library_material(text, name):
    entries = [(c, n) for c, names in support.LIBRARY.items() for n in names]
    entries += [("Metals", n) for n in METALS]
    found = look_names.find(text, entries)
    assert found is not None and found[0] == name


def test_the_names_of_nx_2512_are_chosen_as_meant():
    """The names an NX 2512 lists for these words (live, 2026-12-24)."""
    metals = ["Chrome", "Iron", "Iron Cast G25", "Steel", "Steel Annealed", "Steel Mesh"]
    metals += ["Steel Buff Polished", "Aluminum", "Aluminum A356", "Brass", "Brass Cartridge"]
    brushed = ["Steel Aged", "Steel Brushed", "Steel Brushed 90", "Aluminum Sandblasted"]
    paints = ["Paint Glossy Black", "Paint Satin Black", "Paint Glossy Green", "Car Paint Green"]
    plastics = ["Plastic Black", "Plastic Molded Black", "Rubber Black", "Rubber Vulcanized Black"]
    entries = [("Metals", n) for n in metals] + [("Metals-Brushed", n) for n in brushed]
    entries += [("Paints", n) for n in paints] + [("Plastics", n) for n in plastics]
    entries += [("Coatings-Platings", "Chrome Plating")]
    meant = {
        "chrome": "Chrome",
        "black steel": "Paint Satin Black",
        "polished steel": "Steel Buff Polished",
        "brushed steel": "Steel Brushed",
        "steel": "Steel",
        "cast iron": "Iron Cast G25",
        "cast aluminum": "Aluminum Sandblasted",
        "aluminum": "Aluminum",
        "brass": "Brass",
        "green paint": "Paint Glossy Green",
        "black plastic": "Plastic Black",
        "rubber": "Rubber Black",
    }
    assert {look: look_names.find(look, entries)[0] for look in meant} == meant


def test_a_look_the_library_lacks_is_not_guessed():
    entries = [("Metals", "Chrome Scratched"), ("Paints", "Copper Paint")]
    assert look_names.find("chrome", entries) is None
    assert look_names.find("copper", entries) is None
    assert look_names.find("shiny thing", entries) is None


def test_bodies_faces_and_the_rest_in_one_call():
    nx = looks_nx()
    a, b, c = nx.block(1, 1, 1), nx.block(2, 2, 2), nx.block(3, 3, 3)
    out = run(
        nx,
        "nx_set_looks",
        looks=[
            {"look": "chrome", "objects": [a.ref]},
            {"look": "brass", "objects": [a.faces[0].ref, b.ref]},
        ],
        rest="cast iron",
    )
    assert out.ok, out
    assert out.mutation_outcome == "committed" and out.data["count"] == 4
    assert [(r["material"], r["objects"]) for r in out.data["looks"]] == [
        ("Chrome", 1),
        ("Brass", 2),
        ("Iron Cast Gray", 1),
    ]
    worn = {t: m.Name for t, m in nx.part.VisualMaterialCollection.assigned.items()}
    assert worn == {
        a.Tag: "Chrome",
        a.faces[0].Tag: "Brass",
        b.Tag: "Brass",
        c.Tag: "Iron Cast Gray",
    }


def test_components_by_name_take_their_look_in_the_assembly_only(monkeypatch):
    nx, asm, comp, comps = assembly(monkeypatch)
    out = run(
        nx,
        "nx_set_looks",
        part="work",
        looks=[{"look": "steel", "components": ["c*"]}, {"look": "chrome", "components": ["C2"]}],
    )
    assert out.ok, out
    assert [r["objects"] for r in out.data["looks"]] == [1, 1]
    first, second = (c.occurrences[comp.Bodies[0].Tag] for c in comps)
    worn = asm.VisualMaterialCollection.assigned
    assert worn[first.Tag].Name == "Steel" and worn[second.Tag].Name == "Chrome"
    assert comp.Bodies[0].Tag not in worn
    by_ref = run(nx, "nx_set_looks", looks=[{"look": "brass", "objects": [comps[0].ref]}])
    assert by_ref.ok and worn[first.Tag].Name == "Brass"


def test_mistakes_are_named_before_nx_changes(monkeypatch):
    nx, asm, _comp, _comps = assembly(monkeypatch)
    name = run(nx, "nx_set_looks", looks=[{"look": "steel", "components": ["BOLT*"]}], part="work")
    assert name.error["code"] == "NX_NOT_FOUND"
    assert name.error["field"] == "/looks/0/components/0"
    assert name.error["details"]["components"] == ["C1", "C2"]
    look = run(
        nx, "nx_set_looks", looks=[{"look": "kryptonite", "components": ["C1"]}], part="work"
    )
    assert look.error["code"] == "NX_NOT_FOUND" and look.error["field"] == "/looks/0/look"
    bare = run(nx, "nx_set_looks", looks=[{"look": "steel"}], part="work")
    assert bare.error["code"] == "NX_INVALID_ARGUMENT" and bare.error["field"] == "/looks/0"
    for out in (name, look, bare):
        assert out.mutation_outcome == "not_started"
    assert asm.VisualMaterialCollection.assigned == {}


def test_a_native_failure_rolls_back():
    nx = looks_nx()
    block = nx.block(1, 1, 1)
    nx.part.VisualMaterialCollection.fail_assign = NXException(3, "boom")
    out = run(nx, "nx_set_looks", looks=[{"look": "steel", "objects": [block.ref]}])
    assert out.error["code"] == "NX_BUILD_FAILED" and out.mutation_outcome == "rolled_back"


def test_true_shading_that_hides_the_looks_is_named():
    nx = looks_nx()
    block = nx.block(1, 1, 1)
    nx.work_view.shed = True
    out = run(nx, "nx_set_looks", looks=[{"look": "steel", "objects": [block.ref]}])
    assert out.ok and "nx_set_true_shading" in out.warnings[0]["message"]


def test_true_shading_over_looks_is_named():
    nx = looks_nx()
    block = nx.block(1, 1, 1)
    assert not run(nx, "nx_set_true_shading").warnings
    assert run(nx, "nx_set_true_shading", enabled=False).ok
    run(nx, "nx_set_looks", looks=[{"look": "steel", "objects": [block.ref]}])
    out = run(nx, "nx_set_true_shading")
    assert out.ok and "hides the part's materials (Steel)" in out.warnings[0]["message"]


def test_undo_puts_the_previous_looks_back():
    nx = looks_nx()
    a, b = nx.block(1, 1, 1), nx.block(2, 2, 2)
    run(nx, "nx_set_visual_material", objects=[a.ref], material="Teak")
    assert run(nx, "nx_set_looks", looks=[{"look": "chrome", "objects": [a.ref]}], rest="brass").ok
    undo = run(nx, "nx_undo_operation", mode="compensate")
    assert undo.ok and undo.data["compensated"], undo
    worn = nx.part.VisualMaterialCollection.assigned
    assert worn[a.Tag].Name == "Teak" and b.Tag not in worn


def test_set_visual_material_takes_everyday_words_too():
    nx = looks_nx()
    block = nx.block(1, 1, 1)
    out = run(nx, "nx_set_visual_material", objects=[block.ref], material="chrome brushed")
    assert out.ok and out.data["material"] == "Chrome Brushed"
