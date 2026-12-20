from __future__ import annotations

from collections import Counter
from decimal import Decimal

from invoice_to_facturx import derive, truth
from invoice_to_facturx.derive import Sample
from invoice_to_facturx.models import LAYOUTS, Invoice, money


def test_same_seed_same_choices(invoices: tuple[Invoice, ...], samples: tuple[Sample, ...]) -> None:
    assert derive.derive(invoices) == samples
    assert derive.derive(invoices, seed=1) != samples


def test_amounts_are_those_of_the_source(
    invoices: tuple[Invoice, ...], samples: tuple[Sample, ...]
) -> None:
    for original, sample in zip(invoices, samples, strict=True):
        changed = sample.invoice
        assert changed.number == original.number
        assert changed.vat == original.vat
        assert changed.tax_basis == original.tax_basis
        assert changed.grand_total == original.grand_total


def test_invoices_add_up(samples: tuple[Sample, ...]) -> None:
    for sample in samples:
        invoice = sample.invoice
        for line in invoice.lines:
            discount = line.allowance.amount if line.allowance else Decimal(0)
            assert line.net_amount == line.gross_amount - discount
            if line.allowance and line.allowance.percent is not None:
                assert line.allowance.base == line.gross_amount
                assert money(line.gross_amount * line.allowance.percent / 100) == discount
        for group in invoice.vat:
            lines = sum(
                (x.net_amount for x in invoice.lines if x.vat_rate == group.rate), Decimal(0)
            )
            off = sum(
                (a.amount for a in invoice.allowances if a.vat_rate == group.rate), Decimal(0)
            )
            assert group.taxable_amount == lines - off
            assert group.tax_amount == money(group.taxable_amount * group.rate / 100)
        assert invoice.tax_basis == invoice.line_total - invoice.allowance_total


def test_every_layout_meets_every_noise_level(samples: tuple[Sample, ...]) -> None:
    pairs = Counter((s.difficulty.layout, s.difficulty.noise) for s in samples)
    assert len(pairs) == len(LAYOUTS) * len(derive.NOISE_LEVELS)
    assert min(pairs.values()) >= 6


def test_every_trap_is_described_and_used(samples: tuple[Sample, ...]) -> None:
    used = Counter(trap for s in samples for trap in s.difficulty.traps)
    assert set(used) == set(truth.TRAPS)
    assert used["handwritten_correction"] >= 5
    assert used["line_allowance"] >= 20
    assert used["document_allowance"] >= 10
