"""nx_get_change_log (domains/session/changelog.py): lists the logged parts and returns a
part's newest entries, in the sidecar."""

from __future__ import annotations

from nx_mcp.core import changelog
from nx_mcp.domains.session.changelog import nx_get_change_log
from tests.unit.parts_files.support import side


def _entry(n: int) -> str:
    return f"## 2026-12-18 09:0{n}:00  Set expression\n\n- Tool: nx_set_expression\n\n"


def test_lists_logs_and_returns_the_newest_entries(tmp_path):
    empty = side(tmp_path, nx_get_change_log)
    assert empty.ok and empty.data["logs"] == [], empty
    for n in range(4):
        changelog.write(tmp_path, "smoke/me/bracket.prt", _entry(n))
    changelog.write(tmp_path, "cover.prt", _entry(9))
    listed = side(tmp_path, nx_get_change_log)
    assert {r["file"] for r in listed.data["logs"]} == {"smoke__me__bracket.md", "cover.md"}
    got = side(tmp_path, nx_get_change_log, name="bracket.prt", last=2)
    assert got.ok and got.data["total"] == 4, got
    assert [e.splitlines()[0][14:22] for e in got.data["entries"]] == ["09:02:00", "09:03:00"]
    same = side(tmp_path, nx_get_change_log, name="smoke/me/bracket.prt", last=1)
    assert same.data["entries"][0].startswith("## 2026-12-18 09:03")


def test_unknown_and_ambiguous_names(tmp_path):
    missing = side(tmp_path, nx_get_change_log, name="nothing.prt")
    assert missing.error["code"] == "NX_NOT_FOUND" and missing.error["field"] == "/name"
    changelog.write(tmp_path, "a/shaft.prt", _entry(1))
    changelog.write(tmp_path, "b/shaft.prt", _entry(2))
    both = side(tmp_path, nx_get_change_log, name="shaft.prt")
    assert both.error["code"] == "NX_AMBIGUOUS_PART", both
    one = side(tmp_path, nx_get_change_log, name="b/shaft.prt")
    assert one.ok and one.data["total"] == 1
