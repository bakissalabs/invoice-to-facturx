"""The ground truth: every field an extractor should read, and what makes each photo hard."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from invoice_to_facturx import derive, source
from invoice_to_facturx.derive import Sample
from invoice_to_facturx.models import Allowance, Invoice, Party

FIELDS = {
    "number": "BT-1",
    "type_code": "BT-3",
    "issue_date": "BT-2",
    "due_date": "BT-9",
    "currency": "BT-5",
    "seller": "BG-4 (name BT-27, SIREN BT-30, VAT BT-31, address BG-5)",
    "buyer": "BG-7 (name BT-44, SIREN BT-47, VAT BT-48, address BG-8)",
    "iban": "BT-84",
    "payment_terms": "BT-20",
    "lines": "BG-25 (quantity BT-129, unit BT-130, net price BT-146, rate BT-152, net BT-131)",
    "lines[].allowance": "BG-27 (amount BT-136, base BT-137, percent BT-138, reason BT-139)",
    "allowances": "BG-20 (amount BT-92, rate BT-96, reason BT-97)",
    "vat": "BG-23 (base BT-116, tax BT-117, rate BT-119)",
    "totals.line_total": "BT-106",
    "totals.allowance_total": "BT-107",
    "totals.tax_basis": "BT-109",
    "totals.tax_total": "BT-110",
    "totals.grand_total": "BT-112",
    "totals.amount_due": "BT-115",
}

LEVELS = {
    "0": "scan: flat page, upright, sharp, light sensor noise, JPEG quality 92, 1754 px",
    "1": "careful photo: page on a desk, tilt up to 2 degrees, slight perspective, soft uneven "
    "light, light blur, JPEG quality 85, 1600 px",
    "2": "quick photo: tilt up to 4 degrees, stronger perspective, one fold across the page, "
    "shading, blur, JPEG quality 72, 1400 px",
    "3": "bad photo: tilt up to 7 degrees, steep perspective, two folds, a cast shadow, motion "
    "blur, low contrast, JPEG quality 55, 1200 px",
}

LAYOUTS = {
    "classic": "seller top left, buyer in a box, ruled table; amounts `1 234,56 €`, dates "
    "`31/07/2026`",
    "banded": "coloured header band, seller only in the footer; amounts `1.234,56 EUR`, dates "
    "`31 juillet 2026`",
    "compact": "small print, buyer box before seller box, totals in a row; amounts `1234,56`, "
    "dates `2026-07-31`",
    "letter": "a letter: no table, one sentence per line, VAT written out; amounts `1 234,56 €`, "
    "dates `31.07.2026`",
}

TRAPS = {
    "multi_vat": "more than one VAT rate on the invoice",
    "line_allowance": "a line shows a discount: net = quantity x unit price - discount",
    "document_allowance": "a discount at the foot of the invoice lowers one rate's taxable base",
    "handwritten_note": "a pen note with no amount: payment, approval, order, ledger account",
    "handwritten_amount": "a pen note with an amount that is not the amount due",
    "handwritten_correction": "the printed amount due struck through, another written by hand; "
    "the printed one stands, and the invoice should go to review",
    "stamp": "a rubber stamp over the page: PAYÉ, REÇU LE, COMPTABILISÉ",
    "seller_in_footer": "the seller is named only in small print at the bottom",
    "dotted_thousands": "thousands separated by dots, decimals by a comma",
    "buyer_first": "the buyer's box comes before the seller's",
    "no_table": "lines written as sentences, not in a table",
}


def _plain(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def _party(party: Party) -> dict[str, str]:
    return {
        "name": party.name,
        "siren": party.siren,
        "vat_id": party.vat_id,
        "street": party.street,
        "postcode": party.postcode,
        "city": party.city,
        "country": party.country,
    }


def _allowance(allowance: Allowance | None) -> dict[str, str | None] | None:
    if allowance is None:
        return None
    return {
        "amount": str(allowance.amount),
        "reason": allowance.reason,
        "vat_rate": str(allowance.vat_rate),
        "percent": _plain(allowance.percent),
        "base": _plain(allowance.base),
    }


def fields(invoice: Invoice) -> dict[str, Any]:
    """What the invoice says, field by field: the extractor's target."""
    return {
        "number": invoice.number,
        "type_code": "380",
        "issue_date": invoice.issue_date.isoformat(),
        "due_date": invoice.due_date.isoformat(),
        "currency": invoice.currency,
        "seller": _party(invoice.seller),
        "buyer": _party(invoice.buyer),
        "iban": invoice.seller.iban,
        "payment_terms": invoice.payment_terms,
        "lines": [
            {
                "number": line.number,
                "description": line.description,
                "quantity": str(line.quantity),
                "unit_code": line.unit_code,
                "unit_price": str(line.unit_price),
                "vat_rate": str(line.vat_rate),
                "net_amount": str(line.net_amount),
                "allowance": _allowance(line.allowance),
            }
            for line in invoice.lines
        ],
        "allowances": [_allowance(a) for a in invoice.allowances],
        "vat": [
            {
                "rate": str(g.rate),
                "taxable_amount": str(g.taxable_amount),
                "tax_amount": str(g.tax_amount),
            }
            for g in invoice.vat
        ],
        "totals": {
            "line_total": str(invoice.line_total),
            "allowance_total": str(invoice.allowance_total),
            "tax_basis": str(invoice.tax_basis),
            "tax_total": str(invoice.tax_total),
            "grand_total": str(invoice.grand_total),
            "amount_due": str(invoice.grand_total),
        },
    }


def entry(sample: Sample, files: dict[str, str]) -> dict[str, Any]:
    difficulty = sample.difficulty
    return {
        "id": sample.invoice.id,
        "files": files,
        "difficulty": {
            "layout": difficulty.layout,
            "noise": difficulty.noise,
            "traps": list(difficulty.traps),
            "annotations": [
                {"kind": a.kind, "text": a.text, "anchor": a.anchor} for a in difficulty.annotations
            ],
        },
        "review_expected": any(a.kind == "correction" for a in difficulty.annotations),
        "fields": fields(sample.invoice),
    }


def document(entries: list[dict[str, Any]], seed: int) -> dict[str, Any]:
    return {
        "version": derive.VERSION,
        "seed": seed,
        "source": {
            "repository": source.REPOSITORY,
            "commit": source.COMMIT,
            "version": source.VERSION,
            "manifest_sha256": source.MANIFEST_SHA256,
        },
        "fields": FIELDS,
        "noise_levels": LEVELS,
        "layouts": LAYOUTS,
        "traps": TRAPS,
        "invoices": entries,
    }
