"""Deterministic checks on extracted fields: number, sums, VAT, SIREN, VAT number, IBAN,
country, dates.

Each failure names the top-level fields it involves, so a retry can ask the model to read
those fields again and only those. The sums mirror the EN 16931 business rules a validator
applies later (BR-CO-10 to BR-CO-17): an invoice that passes here produces a Factur-X whose
totals agree with its lines.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from invoice_to_facturx.agent.schema import ExtractedInvoice, PartyOut, decimal
from invoice_to_facturx.models import ZERO, money

TOLERANCE = Decimal("0.01")
"""One cent: a printed amount rounded once more than the computed one is not a misreading."""

FRENCH_RATES = {Decimal(r) for r in ("20", "10", "5.5", "2.1", "0")}


@dataclass(frozen=True, slots=True)
class Issue:
    """One failed check."""

    code: str
    fields: tuple[str, ...]
    message: str

    def as_dict(self) -> dict[str, object]:
        """As the API and the graph state carry it."""
        return {"code": self.code, "fields": list(self.fields), "message": self.message}


def siren_valid(siren: str) -> bool:
    """Nine digits whose Luhn sum is a multiple of ten."""
    if len(siren) != 9 or not siren.isdigit():
        return False
    total = 0
    for position, char in enumerate(reversed(siren)):
        value = int(char) * (2 if position % 2 else 1)
        total += value // 10 + value % 10
    return total % 10 == 0


def vat_id_for(siren: str) -> str:
    """The French VAT number of a SIREN: `FR`, a two-digit key, the SIREN."""
    return f"FR{(12 + 3 * (int(siren) % 97)) % 97:02d}{siren}"


def iban_valid(iban: str) -> bool:
    """ISO 13616: moved four characters, as a number, mod 97 is 1."""
    # ASCII first: `isalnum` also takes letters and digits `int(char, 36)` cannot read.
    if len(iban) < 15 or not iban.isascii() or not iban.isalnum() or not iban[:2].isalpha():
        return False
    moved = iban[4:] + iban[:4]
    return int("".join(str(int(char, 36)) for char in moved.upper())) % 97 == 1


COUNTRY = re.compile(r"[A-Z]{2}")

INVOICE_NUMBER = re.compile(r"[A-Za-z0-9+\-_/]{1,35}")
"""What the French rules let an invoice number hold (BR-FR-01, BR-FR-02): a PA rejects any
other, so a number read with a space or a dot is read again, not deposited."""


def _close(a: Decimal, b: Decimal) -> bool:
    return abs(a - b) <= TOLERANCE


def _party(party: PartyOut, role: str) -> Iterator[Issue]:
    # EN 16931 needs a country code (BR-09, BR-11): an address read without one makes a
    # Factur-X that every validator rejects.
    if not COUNTRY.fullmatch(party.country.strip().upper()):
        yield Issue("country", (role,), f"{role} country {party.country!r} is no ISO 3166 code")
    siren = party.siren.replace(" ", "")
    if not siren_valid(siren):
        yield Issue("siren", (role,), f"{role} SIREN {party.siren!r} fails its check digit")
        return
    vat_id = party.vat_id.replace(" ", "").upper()
    if vat_id != vat_id_for(siren):
        yield Issue(
            "vat_id",
            (role,),
            f"{role} VAT number {party.vat_id!r} does not match SIREN {siren} "
            f"(expected {vat_id_for(siren)})",
        )


def _dates(fields: ExtractedInvoice) -> Iterator[Issue]:
    try:
        issued = date.fromisoformat(fields.issue_date)
        due = date.fromisoformat(fields.due_date)
    except ValueError:
        yield Issue("date", ("issue_date", "due_date"), "dates must be YYYY-MM-DD")
        return
    if due < issued:
        yield Issue("date", ("issue_date", "due_date"), f"due date {due} is before {issued}")


def _sums(fields: ExtractedInvoice) -> Iterator[Issue]:  # noqa: PLR0912 - one rule per branch
    """BR-CO-10 to BR-CO-17 and the line arithmetic, on decimals."""
    line_nets: list[Decimal] = []
    rates_of_lines: dict[Decimal, Decimal] = {}
    for line in fields.lines:
        rate, net = decimal(line.vat_rate), decimal(line.net_amount)
        gross = money(decimal(line.quantity) * decimal(line.unit_price))
        discount = ZERO if line.allowance is None else decimal(line.allowance.amount)
        if not _close(gross - discount, net):
            yield Issue(
                "line_amount",
                ("lines",),
                f"line {line.number}: {line.quantity} x {line.unit_price} - {discount} = "
                f"{gross - discount}, not {line.net_amount}",
            )
        if rate not in FRENCH_RATES:
            yield Issue("vat_rate", ("lines",), f"line {line.number}: no French VAT rate {rate} %")
        line_nets.append(net)
        rates_of_lines[rate] = rates_of_lines.get(rate, ZERO) + net
    discounts: dict[Decimal, Decimal] = {}
    for allowance in fields.allowances:
        rate = decimal(allowance.vat_rate)
        discounts[rate] = discounts.get(rate, ZERO) + decimal(allowance.amount)

    totals = fields.totals
    line_total = decimal(totals.line_total)
    allowance_total = decimal(totals.allowance_total)
    tax_basis = decimal(totals.tax_basis)
    tax_total = decimal(totals.tax_total)
    grand_total = decimal(totals.grand_total)
    if not _close(sum(line_nets, ZERO), line_total):
        yield Issue(
            "line_total",
            ("lines", "totals"),
            f"lines add up to {sum(line_nets, ZERO)}, total excluding VAT of lines is {line_total}",
        )
    if not _close(sum(discounts.values(), ZERO), allowance_total):
        yield Issue(
            "allowance_total",
            ("allowances", "totals"),
            f"discounts add up to {sum(discounts.values(), ZERO)}, total says {allowance_total}",
        )
    if not _close(line_total - allowance_total, tax_basis):
        yield Issue(
            "tax_basis",
            ("totals",),
            f"{line_total} - {allowance_total} = {line_total - allowance_total}, not {tax_basis}",
        )

    groups = {decimal(g.rate): g for g in fields.vat}
    expected_rates = set(rates_of_lines) | set(discounts)
    if set(groups) != expected_rates:
        yield Issue(
            "vat_rates",
            ("vat", "lines"),
            f"VAT breakdown has rates {sorted(groups)}, lines and discounts use "
            f"{sorted(expected_rates)}",
        )
    for rate, group in groups.items():
        base, tax = decimal(group.taxable_amount), decimal(group.tax_amount)
        expected_base = rates_of_lines.get(rate, ZERO) - discounts.get(rate, ZERO)
        if not _close(base, expected_base):
            yield Issue(
                "vat_base",
                ("vat", "lines", "allowances"),
                f"VAT {rate} %: base {base}, lines minus discounts give {expected_base}",
            )
        if not _close(tax, money(base * rate / 100)):
            yield Issue(
                "vat_amount",
                ("vat",),
                f"VAT {rate} %: {base} x {rate} % = {money(base * rate / 100)}, not {tax}",
            )
    vat_sum = sum((decimal(g.tax_amount) for g in fields.vat), ZERO)
    if not _close(vat_sum, tax_total):
        yield Issue("tax_total", ("vat", "totals"), f"VAT adds up to {vat_sum}, not {tax_total}")
    if not _close(tax_basis + tax_total, grand_total):
        yield Issue(
            "grand_total",
            ("totals",),
            f"{tax_basis} + {tax_total} = {tax_basis + tax_total}, not {grand_total}",
        )
    if not _close(decimal(totals.amount_due), grand_total):
        yield Issue(
            "amount_due",
            ("totals",),
            f"amount due {totals.amount_due} differs from the total {grand_total}",
        )


def check(fields: ExtractedInvoice) -> list[Issue]:
    """Every failed check, empty when the invoice is consistent."""
    if not fields.lines:
        return [Issue("lines", ("lines",), "no invoice line was read")]
    issues: list[Issue] = []
    number = fields.number.strip()
    if not number:
        issues.append(Issue("number", ("number",), "no invoice number was read"))
    elif not INVOICE_NUMBER.fullmatch(number):
        message = f"invoice number {number!r} has characters or a length BR-FR-01/02 refuse"
        issues.append(Issue("number", ("number",), message))
    issues += _party(fields.seller, "seller")
    issues += _party(fields.buyer, "buyer")
    if not iban_valid(fields.iban.replace(" ", "")):
        issues.append(Issue("iban", ("iban",), f"IBAN {fields.iban!r} fails its check digits"))
    if fields.currency.strip().upper() != "EUR":
        issues.append(Issue("currency", ("currency",), f"currency {fields.currency!r}, not EUR"))
    issues += _dates(fields)
    issues += _sums(fields)
    return issues


REVIEW_MARKS = {"correction"}
"""Pen marks that send an invoice to review even when every check passes: a struck and
rewritten amount due is a dispute the issuer must settle, not a reading error."""


def review_reasons(fields: ExtractedInvoice, issues: list[Issue]) -> list[str]:
    """Why a person must look at this invoice; empty when it can go straight to the PA."""
    reasons = [issue.message for issue in issues]
    reasons += [
        f"handwritten correction on the paper: {mark.text!r}"
        for mark in fields.marks
        if mark.kind in REVIEW_MARKS
    ]
    return reasons
