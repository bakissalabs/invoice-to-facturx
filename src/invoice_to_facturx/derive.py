"""Makes the source invoices hard to read, without changing what they are worth.

Every invoice keeps its number, parties, VAT and amount due, so it still matches the bank
statement it was generated with. What changes is how it is written and photographed:

- a layout among four, each with its own way of printing amounts and dates;
- line allowances: a line shows a higher unit price and a discount that brings it back to the
  same net amount;
- document allowances: one line is priced higher and a discount at the foot of the invoice
  brings the rate's taxable base back to the same amount;
- pen notes and rubber stamps on the paper, some of them amounts that are not the total;
- a noise level for the photo, from a flat scan (0) to a bad phone shot (3).

The same seed always gives the same choices.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, replace
from datetime import timedelta
from decimal import Decimal

from invoice_to_facturx import formats
from invoice_to_facturx.models import (
    LAYOUTS,
    Allowance,
    Annotation,
    Difficulty,
    Invoice,
    Layout,
    money,
)

VERSION = "1.1.0"
"""Bump on any change to the output: downstream benchmarks pin this version."""

DEFAULT_SEED = 16931
NOISE_LEVELS = (0, 1, 2, 3)

LINE_DISCOUNTS = (5, 10, 15, 20)
DOCUMENT_DISCOUNTS = (Decimal("0.03"), Decimal("0.05"), Decimal("0.08"))
STAMP_MONTHS = (
    "JANV.", "FÉVR.", "MARS", "AVR.", "MAI", "JUIN",
    "JUIL.", "AOÛT", "SEPT.", "OCT.", "NOV.", "DÉC.",
)  # fmt: skip
DOCUMENT_REASONS = ("Remise fidélité", "Remise exceptionnelle", "Geste commercial")

# What each layout does that an extractor can trip on.
LAYOUT_TRAPS: dict[Layout, tuple[str, ...]] = {
    "classic": (),
    "banded": ("seller_in_footer", "dotted_thousands"),
    "compact": ("buyer_first",),
    "letter": ("no_table",),
}


@dataclass(frozen=True, slots=True)
class Sample:
    """One invoice of the dataset and what makes it hard."""

    invoice: Invoice
    difficulty: Difficulty


def _with_line_discount(invoice: Invoice, rng: random.Random) -> Invoice | None:
    """Rewrite one line as a higher unit price minus a discount, same net amount."""
    eligible = [line for line in invoice.lines if line.net_amount >= 50]
    if not eligible:
        return None
    target = rng.choice(eligible)
    percent = rng.choice(LINE_DISCOUNTS)
    quantity, net = target.quantity, target.net_amount
    unit_price = money(net / (quantity * (1 - Decimal(percent) / 100)))
    gross = money(quantity * unit_price)
    discount = gross - net
    if discount <= 0:
        return None
    exact = money(gross * percent / 100) == discount
    allowance = Allowance(
        amount=discount,
        reason=f"Remise {percent} %" if exact else "Remise commerciale",
        vat_rate=target.vat_rate,
        percent=Decimal(percent) if exact else None,
        base=gross if exact else None,
    )
    line = replace(target, unit_price=unit_price, allowance=allowance)
    lines = tuple(line if item is target else item for item in invoice.lines)
    return replace(invoice, lines=lines)


def _with_document_discount(invoice: Invoice, rng: random.Random) -> Invoice | None:
    """Price one line higher and give the difference back at the foot of the invoice."""
    eligible = [line for line in invoice.lines if line.allowance is None]
    if not eligible:
        return None
    target = rng.choice(eligible)
    step = money(target.unit_price * rng.choice(DOCUMENT_DISCOUNTS))
    if step <= 0:
        return None
    discount = money(target.quantity * step)
    line = replace(
        target,
        unit_price=target.unit_price + step,
        net_amount=target.net_amount + discount,
    )
    lines = tuple(line if item is target else item for item in invoice.lines)
    allowance = Allowance(
        amount=discount, reason=rng.choice(DOCUMENT_REASONS), vat_rate=target.vat_rate
    )
    return replace(invoice, lines=lines, allowances=(allowance,))


def _initials(rng: random.Random) -> str:
    return "".join(rng.choice("ABCDEFGHJKLMNPRSTV") for _ in range(2))


def _notes(invoice: Invoice, rng: random.Random) -> list[Annotation]:
    """Pen notes that carry no amount: payment, approval, order, ledger account."""
    paid = invoice.due_date - timedelta(days=rng.randint(0, 9))
    options = [
        f"Payé le {paid:%d/%m} - vir.",
        f"Bon pour accord {_initials(rng)}",
        f"Cde n° {rng.randint(1000, 99999)}",
        f"Compte {rng.choice(('6064', '6226', '6135', '6156', '6228'))}",
        f"Saisi le {invoice.issue_date + timedelta(days=rng.randint(2, 12)):%d/%m}",
    ]
    picked = rng.sample(options, rng.choice((1, 1, 2)))
    anchors = rng.sample(("top", "bottom", "margin"), len(picked))
    return [Annotation("note", text, anchor) for text, anchor in zip(picked, anchors, strict=True)]


def _amount_note(invoice: Invoice, rng: random.Random) -> Annotation:
    """A figure near the totals that is not the amount due."""
    total = invoice.grand_total
    share = money(total * Decimal(rng.choice((25, 30, 40, 50))) / 100)
    text = rng.choice(
        (
            f"Acompte versé {formats.amount(share)} €",
            f"Reste dû : {formats.amount(total - share)}",
            f"Réglé {formats.amount(share)} le {invoice.due_date:%d/%m}",
        )
    )
    return Annotation("amount", text, "totals")


def _correction(invoice: Invoice, rng: random.Random) -> Annotation:
    """The amount due struck through by hand and another one written next to it."""
    other = invoice.grand_total - money(rng.choice((10, 20, 50, 100, 150)))
    if other <= 0:
        other = money(invoice.grand_total / 2)
    return Annotation("correction", formats.amount(other), "total_due")


def _stamp(invoice: Invoice, rng: random.Random) -> Annotation:
    received = invoice.issue_date + timedelta(days=rng.randint(1, 6))
    month = STAMP_MONTHS[received.month - 1]
    text = rng.choice(
        ("PAYÉ", f"REÇU LE {received.day:02d} {month} {received.year}", "COMPTABILISÉ")
    )
    return Annotation("stamp", text, rng.choice(("top", "middle")))


def _annotations(invoice: Invoice, rng: random.Random) -> tuple[Annotation, ...]:
    found: list[Annotation] = []
    if rng.random() < 0.5:
        found += _notes(invoice, rng)
    if rng.random() < 0.22:
        found.append(_amount_note(invoice, rng))
    elif rng.random() < 0.1:
        found.append(_correction(invoice, rng))
    if rng.random() < 0.3:
        found.append(_stamp(invoice, rng))
    return tuple(found)


TRAP_OF_KIND = {
    "note": "handwritten_note",
    "amount": "handwritten_amount",
    "correction": "handwritten_correction",
    "stamp": "stamp",
}


def derive(invoices: tuple[Invoice, ...], seed: int = DEFAULT_SEED) -> tuple[Sample, ...]:
    """Pick a layout, a noise level, discounts and paper marks for each invoice."""
    rng = random.Random(seed)
    # Every layout meets every noise level about as often.
    pairs: list[tuple[Layout, int]] = [
        (LAYOUTS[i % len(LAYOUTS)], NOISE_LEVELS[i // len(LAYOUTS) % len(NOISE_LEVELS)])
        for i in range(len(invoices))
    ]
    rng.shuffle(pairs)
    samples: list[Sample] = []
    for invoice, (layout, noise) in zip(invoices, pairs, strict=True):
        current = invoice
        traps: set[str] = set(LAYOUT_TRAPS[layout])
        if len(current.vat) > 1:
            traps.add("multi_vat")
        if rng.random() < 0.35 and (changed := _with_line_discount(current, rng)):
            current = changed
            traps.add("line_allowance")
        if rng.random() < 0.25 and (changed := _with_document_discount(current, rng)):
            current = changed
            traps.add("document_allowance")
        annotations = _annotations(current, rng)
        traps.update(TRAP_OF_KIND[a.kind] for a in annotations)
        if (current.tax_basis, current.grand_total) != (invoice.tax_basis, invoice.grand_total):
            raise AssertionError(f"{invoice.id}: a discount changed the totals")
        samples.append(
            Sample(current, Difficulty(layout, noise, tuple(sorted(traps)), annotations))
        )
    return tuple(samples)
