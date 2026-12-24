"""A Simcenter FEM or SIM in front: NX 2512 refuses ``Parts.Display``/``Work`` (3520028),
NXonaut reads ``BaseDisplay``/``BaseWork`` instead and keeps working; tools that need a
real ``.prt`` refuse with a clear message (``host/cae_session.py``, ``Tx.part``)."""

from __future__ import annotations

from types import SimpleNamespace as NS

import pytest

from nx_mcp.core.tx import is_cae
from nx_mcp.host import cae_session
from tests.kit import NXException, fake_nx
from tests.kit.kernel import run, services
from tests.kit.parts import with_parts


@pytest.fixture
def nx():
    fake = fake_nx()
    with_parts(fake, services(fake).root)
    return fake


def _fem_in_front(nx):
    fem = nx.new_part("cae/beam_fem1.fem")
    fem.cae = True
    return fem


def test_the_fake_refuses_like_nx(nx):
    fem = _fem_in_front(nx)
    with pytest.raises(NXException) as raised:
        _ = nx.session.Parts.Display
    assert raised.value.ErrorCode == 3520028
    assert nx.session.Parts.BaseDisplay is fem and nx.session.Parts.BaseWork is fem


def test_wrapped_session_falls_back_to_the_base_parts(nx):
    fem = _fem_in_front(nx)
    session = cae_session.wrap(nx.session)
    assert cae_session.wrap(session) is session
    assert session.Parts.Display is fem and session.Parts.Work is fem
    assert fem in session.Parts and len(session.Parts) == len(nx.session.Parts)
    assert session.IsBatch is nx.session.IsBatch and session.raw is nx.session
    session.Parts.Display = None  # assignments reach NX's object
    assert nx.session.Parts.BaseDisplay is None


def test_an_error_without_a_base_part_is_nx_own():
    class Parts:
        BaseDisplay = None

        @property
        def Display(self):  # noqa: N802
            raise NXException(3520028, "Part file is not a .prt file.")

    with pytest.raises(NXException):
        _ = cae_session.wrap(NS(Parts=Parts())).Parts.Display


def test_is_cae_by_class_or_suffix():
    assert is_cae(NS(FullPath="C:\\work\\beam_sim1.SIM"))
    assert is_cae(NS(FullPath="/w/beam_fem1.fem"))
    assert not is_cae(NS(FullPath="/w/beam.prt")) and not is_cae(None)
    assert is_cae(type("FemPart", (), {"FullPath": ""})())


def test_nxonaut_works_with_a_fem_in_front(nx):
    _fem_in_front(nx)
    listed = run(nx, "nx_list_parts")
    assert listed.ok, listed
    status = run(nx, "nx_get_status")
    assert status.ok, status


def test_a_tool_that_needs_a_prt_says_so(nx):
    nx.session.Parts.remove(nx.part)  # the FEM alone: no ambiguous part
    _fem_in_front(nx)
    summary = run(nx, "nx_get_model_summary")
    assert not summary.ok
    assert summary.error["code"] == "NX_WRONG_PART_CONTEXT", summary
    assert "beam_fem1.fem" in summary.error["message"] and ".prt" in summary.error["message"]


def test_a_fem_beside_the_prt_is_no_candidate(nx):
    _fem_in_front(nx)
    summary = run(nx, "nx_get_model_summary")
    assert summary.ok, summary  # the .prt (work.prt), not NX_AMBIGUOUS_PART


def test_naming_the_fem_says_it_needs_a_prt(nx):
    _fem_in_front(nx)
    summary = run(nx, "nx_get_model_summary", part="beam_fem1.fem")
    assert summary.error["code"] == "NX_WRONG_PART_CONTEXT", summary
    assert summary.error["field"] == "/part" and "work.prt" in summary.error["hint"]
