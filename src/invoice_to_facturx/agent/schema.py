"""What the extractor returns, as Pydantic models, and how it becomes an `Invoice`.

Amounts, rates and quantities are decimal strings with a dot (`"1234.56"`, `"5.5"`): a model
reading `1 234,56 €` writes `"1234.56"`, and nothing goes through a float. Normalising what a
model writes anyway (`"1 234,56"`) is done by `decimal()`, never by the model's good will.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from invoice_to_facturx.models import (
    Allowance,
    Invoice,
    Line,
    Party,
    VatGroup,
    money,
)

NUMBER = r"^-?[0-9]+(\.[0-9]+)?$"
"""What the grammar lets a model write for a number: digits and one dot. Without it, a model
that read `2806,42` in a transcription can loop on `", "` instead of writing the figure."""

type Num = Annotated[str, Field(pattern=NUMBER)]


class Strict(BaseModel):
    """Unknown keys are refused: a model inventing a field is a bug to see, not to drop."""

    model_config = ConfigDict(extra="forbid")


# The models below are documented by their name and field descriptions only: a class docstring
# goes into the JSON schema the model is given, and so into the key of every recorded answer.


class PartyOut(Strict):
    name: str
    siren: str = Field(description="9 digits, no spaces")
    vat_id: str = Field(description="intra-community VAT number, e.g. FR12345678901, no spaces")
    street: str
    postcode: str
    city: str
    country: str = Field(description="ISO 3166-1 alpha-2, FR for France")


class LineAllowanceOut(Strict):
    amount: Num
    reason: str
    percent: Num | None
    base: Num | None


class LineOut(Strict):
    number: int
    description: str
    quantity: Num
    # UN/ECE Rec 20 codes the invoices use: unit, day, month.
    unit_code: Literal["C62", "DAY", "MON"] = Field(
        description="C62 for units (u., pièce, forfait), DAY for days (jour), MON for months"
    )
    unit_price: Num = Field(description="price of one unit before any line discount")
    vat_rate: Num = Field(description="percent, e.g. 20, 10, 5.5")
    net_amount: Num = Field(description="line total excluding VAT, after its discount")
    allowance: LineAllowanceOut | None = Field(description="the line's discount, if printed")


class DocumentAllowanceOut(Strict):
    amount: Num
    reason: str
    vat_rate: Num = Field(description="VAT rate of the base the discount lowers")
    percent: Num | None
    base: Num | None


class VatOut(Strict):
    rate: Num
    taxable_amount: Num
    tax_amount: Num


class TotalsOut(Strict):
    line_total: Num = Field(description="sum of line net amounts")
    allowance_total: Num = Field(description="sum of document discounts, 0.00 if none")
    tax_basis: Num = Field(description="total excluding VAT")
    tax_total: Num
    grand_total: Num = Field(description="total including VAT")
    amount_due: Num = Field(description="the PRINTED amount due, never a handwritten one")


class MarkOut(Strict):
    """Something written or stamped on the paper after printing."""

    kind: Literal["note", "amount", "correction", "stamp"] = Field(
        description="note: pen note without amount; amount: pen note with an amount; "
        "correction: a printed amount struck through and rewritten by hand; stamp: rubber stamp"
    )
    text: str


class ExtractedInvoice(Strict):
    """Every field of a French invoice the extractor reads, in EN 16931 terms."""

    number: str
    issue_date: str = Field(description="YYYY-MM-DD")
    due_date: str = Field(description="YYYY-MM-DD")
    currency: str = Field(description="ISO 4217, EUR")
    seller: PartyOut
    buyer: PartyOut
    iban: str = Field(description="seller IBAN, no spaces")
    payment_terms: str
    lines: list[LineOut]
    allowances: list[DocumentAllowanceOut] = Field(description="discounts at the foot")
    vat: list[VatOut] = Field(description="one entry per VAT rate")
    totals: TotalsOut
    marks: list[MarkOut] = Field(description="pen notes and stamps, empty if none")


def json_schema() -> dict[str, Any]:
    """The JSON schema given to the model, which llama-server turns into its output grammar."""
    return ExtractedInvoice.model_json_schema()


_SPACES = re.compile(r"[\s\u00a0\u202f€%]|EUR")


def decimal(text: str) -> Decimal:
    """`"1234.56"`, and what a model may write instead: `"1 234,56 €"`, `"1.234,56"`, `"5,5 %"`."""
    raw = _SPACES.sub("", text)
    if "," in raw:
        raw = raw.replace(".", "").replace(",", ".")
    try:
        return Decimal(raw)
    except InvalidOperation as error:
        raise ValueError(f"not a number: {text!r}") from error


def _party(party: PartyOut, iban: str = "") -> Party:
    return Party(
        name=party.name.strip(),
        siren=party.siren.replace(" ", ""),
        vat_id=party.vat_id.replace(" ", "").upper(),
        street=party.street.strip(),
        postcode=party.postcode.strip(),
        city=party.city.strip(),
        iban=iban,
        country=party.country.strip().upper(),
    )


def _optional(text: str | None) -> Decimal | None:
    return None if text in (None, "") else decimal(text)


def to_invoice(extracted: ExtractedInvoice, invoice_id: str) -> Invoice:
    """The `Invoice` the extracted fields describe. Raises `ValueError` on an unreadable field.

    Totals are not copied: `Invoice` computes them from the lines, the discounts and the VAT,
    which is what the Factur-X carries. The checks compare them with the printed ones first.
    """
    lines = tuple(
        Line(
            number=line.number,
            description=line.description.strip(),
            quantity=decimal(line.quantity),
            unit_code=line.unit_code,
            unit_price=money(decimal(line.unit_price)),
            vat_rate=decimal(line.vat_rate),
            net_amount=money(decimal(line.net_amount)),
            allowance=None
            if line.allowance is None
            else Allowance(
                amount=money(decimal(line.allowance.amount)),
                reason=line.allowance.reason.strip(),
                vat_rate=decimal(line.vat_rate),
                percent=_optional(line.allowance.percent),
                base=None if line.allowance.base is None else money(decimal(line.allowance.base)),
            ),
        )
        for line in extracted.lines
    )
    return Invoice(
        id=invoice_id,
        number=extracted.number.strip(),
        issue_date=date.fromisoformat(extracted.issue_date),
        due_date=date.fromisoformat(extracted.due_date),
        seller=_party(extracted.seller, extracted.iban.replace(" ", "").upper()),
        buyer=_party(extracted.buyer),
        lines=lines,
        vat=tuple(
            VatGroup(
                rate=decimal(g.rate),
                taxable_amount=money(decimal(g.taxable_amount)),
                tax_amount=money(decimal(g.tax_amount)),
            )
            for g in extracted.vat
        ),
        payment_terms=extracted.payment_terms.strip(),
        allowances=tuple(
            Allowance(
                amount=money(decimal(a.amount)),
                reason=a.reason.strip(),
                vat_rate=decimal(a.vat_rate),
                percent=_optional(a.percent),
                base=None if a.base is None else money(decimal(a.base)),
            )
            for a in extracted.allowances
        ),
        currency=extracted.currency.strip().upper(),
    )
