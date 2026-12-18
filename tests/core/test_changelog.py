"""The per-part change log (core/changelog.py): one Markdown entry per model call that
changed a part, with the expression values before -> after; none for reads, refusals
and rolled-back calls."""

from __future__ import annotations

from nx_mcp.core import catalogue, changelog, kernel
from tests.kit import run
from tests.kit.kernel import Result, services
from tests.unit.modeling.fakes import modeling_nx


def _log(nx) -> str:
    folder = changelog.folder(services(nx).workspace.root)
    files = sorted(folder.glob("*.md"))
    assert len(files) == 1, files
    return files[0].read_text(encoding="utf-8")


def _edit(e, formula):
    e.RightHandSide, e.Value = formula, float(formula)


def test_an_edit_logs_the_value_before_and_after_with_the_agent_note():
    nx = modeling_nx()
    nx.expression("wall", "2.5", 2.5)
    nx.part.Expressions.EditExpression = _edit
    spec = catalogue.load()["nx_set_expression"]
    context = kernel.Context(services(nx), intent="Thicker wall for the bracket")
    done = Result(kernel.run(spec, {"name": "wall", "formula": "4"}, context))
    assert done.ok, done
    text = _log(nx)
    assert text.startswith("# Change log: ")
    entries = changelog.entries(text)
    assert len(entries) == 1
    entry = entries[0]
    assert "Set expression" in entry.splitlines()[0]
    assert "Agent's note: Thicker wall for the bracket" in entry
    assert '"formula": "4"' in entry
    assert "  - wall: 2.5 -> 4" in entry
    assert "Result: done" in entry and done.operation_id in entry


def test_refusals_and_rollbacks_are_not_logged_and_entries_append():
    nx = modeling_nx()
    run(nx, "nx_set_expression", name="wall", formula="2.5", units="mm")
    assert run(nx, "nx_set_expression", name="1bad", formula="3").mutation_outcome == "not_started"
    bad = run(nx, "nx_set_expression", name="wall", formula="invalid")
    assert bad.mutation_outcome == "rolled_back"
    assert run(nx, "nx_set_expression", name="wall", formula="3").ok
    entries = changelog.entries(_log(nx))
    assert len(entries) == 2, entries
    assert "wall: (new) -> 2.5" in entries[0]
    assert "wall: 2.5" in entries[1] and "-> 3" in entries[1]


def test_values_show_formula_and_number_and_long_requests_are_cut():
    class Spec:
        name, label = "nx_run_journal", "Run journal"

    before = {"h": ("2*w", 20.0, None), "gone": ("1", 1.0, None)}
    after = {"h": ("2*w", 30.0, None), "new": ("5", 5.0, None)}
    lines = changelog.value_changes(None, before, after)
    assert lines == ["gone: 1 -> (deleted)", "h: 2*w (= 20) -> 2*w (= 30)", "new: (new) -> 5"]
    envelope = {
        "mutation_outcome": "partial",
        "operation_id": "op_x",
        "error": {"message": "step 3 failed"},
        "changes": {"created": [{"name": f"Block({i})", "kind": "feature"} for i in range(20)]},
    }
    text = changelog.entry(Spec, envelope, arguments={"code": "x" * 9000}, values=lines)
    assert "PARTLY APPLIED" in text and "step 3 failed" in text
    assert "and 8 more" in text and "Block(0) (feature)" in text
    assert len(text) < 2000


def test_log_names_keep_folders_apart():
    assert changelog.log_name("smoke/agent/bracket.prt") == "smoke__agent__bracket.md"
    assert changelog.log_name("C:/parts/a b.prt") == "C__parts__a b.md"
