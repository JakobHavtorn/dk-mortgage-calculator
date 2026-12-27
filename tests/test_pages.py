"""Tests of the two pages and of the facts that Python gives their scripts."""

import pytest
from fastapi.testclient import TestClient

from boligregner.http_server import app
from boligregner.models import Ejendomstype, LoanSpec, LoanType
from boligregner.page_facts import page_facts

# A valid value for each field that the form can show.
_FIELD_VALUES = {
    "rate": "0.04",
    "reference_rate": "0.03",
    "margin": "0.0025",
    "kurs": "94.52",
    "fixed_monthly_ydelse": "9900",
    "rate_fixed_until": "2030-01-01",
    "interest_only_years": 5,
}


@pytest.mark.parametrize("path", ["/", "/resultater/alternativ/0"])
def test_page_contains_the_shared_code_and_the_facts(path):
    page = TestClient(app).get(path)

    assert page.status_code == 200
    assert "const FACTS = {" in page.text
    assert page.text.count("function escapeHtml(") == 1
    assert page.text.count(":root {") == 1


def test_form_has_the_belaaningsgraenser():
    page = TestClient(app).get("/").text

    assert '<option value="private">Ejerbolig (80%)</option>' in page
    assert '<option value="leisure">Fritidsbolig (75%)</option>' in page
    assert '<option value="business">Erhverv (70%)</option>' in page


def test_facts_name_every_loan_type_and_ejendomstype():
    facts = page_facts()

    assert {t["value"] for t in facts["loan_types"]} == {t.value for t in LoanType}
    assert {t["value"] for t in facts["ejendomstyper"]} == {
        t.value for t in Ejendomstype
    }


def test_only_obligationslaan_have_a_kurs_field():
    with_kurs = {
        t["value"] for t in page_facts()["loan_types"] if "kurs" in t["fields"]
    }

    assert with_kurs == {"fixed", "cita"}


@pytest.mark.parametrize("facts", page_facts()["loan_types"], ids=lambda t: t["value"])
def test_form_fields_make_a_valid_loan(facts):
    fields = {name: _FIELD_VALUES[name] for name in facts["fields"]}

    LoanSpec(
        component="realkredit", loan_type=facts["value"], maturity_years=30, **fields
    )
