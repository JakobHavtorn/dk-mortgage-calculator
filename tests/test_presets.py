"""Tests of the preset builder. test_engine.py tests the results of the presets."""

from dataclasses import replace
from decimal import Decimal

import pytest

from boligregner.models import LoanType
from boligregner.presets import DEFAULT_TERMS, PRESETS, build_default_preset


def _build(loan_type: LoanType, **terms):
    """The default preset with other terms for one loan type."""
    return build_default_preset(
        DEFAULT_TERMS | {loan_type: replace(DEFAULT_TERMS[loan_type], **terms)}
    )


class TestBuildDefaultPreset:
    @pytest.mark.parametrize(
        ("index", "loan_type", "terms"),
        [
            (0, LoanType.DESTR, {"reference_rate": Decimal("0.02048")}),
            (1, LoanType.F1, {"rate": Decimal("0.0227")}),
            (1, LoanType.F1, {"bidragssats": Decimal("0.0045")}),
            (2, LoanType.FIXED, {"kurs": Decimal("93.48")}),
            (2, LoanType.FIXED, {"udstedelsesomkostninger_pct": Decimal("0.01")}),
        ],
    )
    def test_terms_change_only_their_loan(self, index, loan_type, terms):
        expected = PRESETS["default"].model_dump()
        expected["alternatives"][index]["components"][0].update(terms)
        assert _build(loan_type, **terms).model_dump() == expected

    @pytest.mark.parametrize(
        ("loan_type", "terms", "message"),
        [
            (LoanType.DESTR, {"rate": Decimal("0.03")}, "rate is not for DESTR"),
            (LoanType.F1, {"rate": None}, "F1 requires rate"),
            (LoanType.F1, {"rate": Decimal("-0.001")}, "rate must be >= 0"),
            (LoanType.FIXED, {"kurs": Decimal(0)}, "kurs must be in"),
        ],
    )
    def test_terms_that_do_not_fit_the_loan(self, loan_type, terms, message):
        with pytest.raises(ValueError, match=message):
            _build(loan_type, **terms)

    @pytest.mark.parametrize(
        ("rate", "label"),
        [
            ("0.04", "30 år 4% obligation"),
            ("0.0350", "30 år 3,5% obligation"),
            ("0.10", "30 år 10% obligation"),
        ],
    )
    def test_label_has_the_rate_of_the_obligation(self, rate, label):
        preset = _build(LoanType.FIXED, rate=Decimal(rate))
        assert preset.alternatives[2].label == label
