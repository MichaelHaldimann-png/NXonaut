"""NX units read the same in every NX language: ``JournalIdentifier`` is English,
``Name`` is localised (a German NX 2512: ``Kilogramm``, abbreviation ``Kg``)."""

from __future__ import annotations

from types import SimpleNamespace as NS

import pytest

from nx_mcp.core.errors import NXError
from nx_mcp.domains.optimization import common

KILOGRAM_DE = NS(Name="Kilogramm", Abbreviation="Kg", JournalIdentifier="Kilogram")
POUND = NS(Name="PoundMass", Abbreviation="lbm", JournalIdentifier="PoundMass")


def body(value, unit):
    return NS(GetMass=lambda: (value, unit))


def test_a_german_kilogram_is_a_kilogram_not_a_pound():
    assert common.unit_id(KILOGRAM_DE) == "Kilogram"
    assert common.mass_of(body(0.0783, KILOGRAM_DE)) == pytest.approx(0.0783)
    assert common.mass_of(body(1.0, POUND)) == pytest.approx(0.45359237)


def test_an_older_nx_without_journal_identifier_reads_the_name_or_abbreviation():
    assert common.unit_id(NS(Name="Kilogram")) == "Kilogram"
    assert common.mass_of(body(2.0, NS(Name="Kilogramm", Abbreviation="Kg"))) == 2.0


def test_an_unknown_mass_unit_is_an_error_never_pounds():
    with pytest.raises(NXError) as error:
        common.mass_of(body(1.0, NS(Name="Zentner", Abbreviation="Ztr")))
    assert error.value.code == "NX_INCOMPLETE_RESULT"


def test_study_expressions_and_strengths_read_german_units():
    expression = NS(RightHandSide="35.5", Units=KILOGRAM_DE)
    assert common.value_of(expression, "mass") == pytest.approx(35.5)
    millimetre = NS(Name="Millimeter", JournalIdentifier="MilliMeter")
    assert common.value_of(NS(RightHandSide="2", Units=millimetre), "length") == 2.0
    stress = NS(Name="Spannung N/mm²", JournalIdentifier="StressNewtonPerSquareMilliMeter")
    table = NS(GetBaseScalarWithDataPropertyValue=lambda name: (250.0, stress))
    assert common.yield_strength(None, NS(GetPropTable=lambda: table)) == 250.0
