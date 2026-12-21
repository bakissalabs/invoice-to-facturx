from __future__ import annotations

import copy
from typing import Any

import pytest
from facturx import get_xml_from_pdf  # pyright: ignore[reportUnknownVariableType]

from conftest import fields_of
from invoice_to_facturx import dataset
from invoice_to_facturx.agent import tools
from invoice_to_facturx.agent.checks import (
    check,
    iban_valid,
    review_reasons,
    siren_valid,
    vat_id_for,
)
from invoice_to_facturx.agent.schema import ExtractedInvoice, decimal

Truth = dict[str, dict[str, Any]]


def _read(entry: dict[str, Any], **changes: Any) -> ExtractedInvoice:
    fields = copy.deepcopy(fields_of(entry))
    for path, value in changes.items():
        target: Any = fields
        *parents, last = path.split("__")
        for part in parents:
            target = target[int(part)] if part.isdigit() else target[part]
        target[last] = value
    return ExtractedInvoice.model_validate(fields)


def test_every_true_invoice_passes(truth: Truth) -> None:
    failing = {
        invoice_id: [issue.message for issue in check(_read(entry))]
        for invoice_id, entry in truth.items()
        if check(_read(entry))
    }
    assert failing == {}


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"lines__0__net_amount": "1.00"}, "line_amount"),
        ({"totals__line_total": "1.00"}, "line_total"),
        ({"totals__grand_total": "1.00"}, "grand_total"),
        ({"totals__amount_due": "1.00"}, "amount_due"),
        ({"vat__0__tax_amount": "1.00"}, "vat_amount"),
        ({"seller__siren": "123456789"}, "siren"),
        ({"buyer__vat_id": "FR00863303665"}, "vat_id"),
        ({"iban": "FR7699999967645796514310028"}, "iban"),
        ({"due_date": "2026-01-01"}, "date"),
        ({"lines__0__vat_rate": "19.6"}, "vat_rate"),
        ({"number": " "}, "number"),
        ({"number": "FA 2026-0042"}, "number"),
        ({"number": "FA.2026.0042"}, "number"),
        ({"number": "F" * 36}, "number"),
        ({"seller__country": ""}, "country"),
        ({"buyer__country": "France"}, "country"),
        ({"iban": "FR76999999676457965143100²9"}, "iban"),
    ],
)
def test_a_misread_field_fails_its_check(truth: Truth, change: dict[str, str], code: str) -> None:
    issues = check(_read(truth["INV-004"], **change))
    assert code in {issue.code for issue in issues}
    assert all(issue.fields for issue in issues)


def test_a_missed_line_discount_names_the_lines(truth: Truth) -> None:
    entry = truth["INV-002"]
    issues = check(_read(entry, lines__2__allowance=None))
    assert [(i.code, i.fields) for i in issues] == [("line_amount", ("lines",))]


def test_identifiers() -> None:
    assert siren_valid("551280472")
    assert not siren_valid("551280473")
    assert not siren_valid("55128047")
    assert vat_id_for("551280472") == "FR61551280472"
    assert iban_valid("FR7699999967645796514310029")
    assert not iban_valid("FR769999967645796514310029")
    assert not iban_valid("not an iban")
    assert not iban_valid("FR76999999676457965143100é9")


def test_decimals_as_models_write_them() -> None:
    assert decimal("1234.56") == decimal("1 234,56 €") == decimal("1.234,56 EUR")
    assert decimal("5,5 %") == decimal("5.5")
    with pytest.raises(ValueError, match="not a number"):
        decimal(", ")


def test_a_handwritten_correction_goes_to_review(truth: Truth) -> None:
    fields = ExtractedInvoice.model_validate(
        fields_of(truth["INV-010"], [{"kind": "correction", "text": "1 200,00"}])
    )
    assert check(fields) == []
    assert review_reasons(fields, []) == ["handwritten correction on the paper: '1 200,00'"]
    plain = ExtractedInvoice.model_validate(
        fields_of(truth["INV-010"], [{"kind": "stamp", "text": "PAYÉ"}])
    )
    assert review_reasons(plain, []) == []


@pytest.mark.parametrize("invoice_id", ["INV-001", "INV-002", "INV-009", "INV-044", "INV-090"])
def test_true_fields_give_the_reference_xml(truth: Truth, invoice_id: str) -> None:
    """The fields of the ground truth rebuild exactly the XML of the dataset's Factur-X."""
    entry = truth[invoice_id]
    generated = tools.generate(ExtractedInvoice.model_validate(fields_of(entry)), invoice_id)
    reference = (dataset.DATA_DIR / entry["files"]["facturx"]).read_bytes()
    _, expected = get_xml_from_pdf(reference, check_xsd=False)
    assert generated.xml == expected
    assert generated.pdf.startswith(b"%PDF-1.7")


def test_invalid_fields_make_no_facturx(truth: Truth) -> None:
    with pytest.raises(tools.InvalidInvoiceError, match="fails its check digit"):
        tools.generate(_read(truth["INV-004"], seller__siren="123456789"), "x")
