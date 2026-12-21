"""Invoice types, in EN 16931 terms. Amounts are `Decimal` euros, rounded to the cent."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Literal

CENT = Decimal("0.01")
ZERO = Decimal("0.00")


def money(value: Decimal | int | str) -> Decimal:
    """Round to the cent, half up, as French invoices do."""
    return Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)


LATE_PAYMENT_RATE = "3 fois le taux d'intérêt légal"
"""The issuer's late payment penalty rate, printed on the invoice and written in its XML."""
RECOVERY_FEE = "40 €"
"""The fixed recovery fee French law sets for a late business payment."""


@dataclass(frozen=True, slots=True)
class Party:
    """Seller (BG-4) or buyer (BG-7)."""

    name: str
    siren: str
    vat_id: str
    street: str
    postcode: str
    city: str
    iban: str
    country: str = "FR"


@dataclass(frozen=True, slots=True)
class Allowance:
    """A discount (BG-20 on the document, BG-27 on a line). Charges are not used."""

    amount: Decimal
    reason: str
    vat_rate: Decimal
    percent: Decimal | None = None
    base: Decimal | None = None


@dataclass(frozen=True, slots=True)
class Line:
    """One invoice line (BG-25). `net_amount` = quantity x unit price - allowance."""

    number: int
    description: str
    quantity: Decimal
    unit_code: str
    unit_price: Decimal
    vat_rate: Decimal
    net_amount: Decimal
    allowance: Allowance | None = None

    @property
    def gross_amount(self) -> Decimal:
        """Quantity x unit price, before the line allowance."""
        return money(self.quantity * self.unit_price)


@dataclass(frozen=True, slots=True)
class VatGroup:
    """VAT for one rate (BG-23): taxable base and tax."""

    rate: Decimal
    taxable_amount: Decimal
    tax_amount: Decimal


@dataclass(frozen=True, slots=True)
class Invoice:
    """A commercial invoice (type 380) in euros, with its totals (BG-22)."""

    id: str
    number: str
    issue_date: date
    due_date: date
    seller: Party
    buyer: Party
    lines: tuple[Line, ...]
    vat: tuple[VatGroup, ...]
    payment_terms: str
    allowances: tuple[Allowance, ...] = ()
    currency: str = "EUR"

    @property
    def line_total(self) -> Decimal:
        """BT-106: sum of line net amounts."""
        return money(sum((line.net_amount for line in self.lines), ZERO))

    @property
    def allowance_total(self) -> Decimal:
        """BT-107: sum of document allowances."""
        return money(sum((a.amount for a in self.allowances), ZERO))

    @property
    def tax_basis(self) -> Decimal:
        """BT-109: line total minus document allowances."""
        return self.line_total - self.allowance_total

    @property
    def tax_total(self) -> Decimal:
        """BT-110."""
        return money(sum((g.tax_amount for g in self.vat), ZERO))

    @property
    def grand_total(self) -> Decimal:
        """BT-112, also the amount due (BT-115): nothing is prepaid."""
        return self.tax_basis + self.tax_total


type Layout = Literal["classic", "banded", "compact", "letter"]
LAYOUTS: tuple[Layout, ...] = ("classic", "banded", "compact", "letter")

type AnnotationKind = Literal["note", "amount", "correction", "stamp"]


@dataclass(frozen=True, slots=True)
class Annotation:
    """Something added on paper after printing: a pen note or a rubber stamp.

    None of it is part of the invoice. `amount` and `correction` write a figure an extractor
    can take for a total; `correction` also strikes the printed amount due.
    """

    kind: AnnotationKind
    text: str
    anchor: str


@dataclass(frozen=True, slots=True)
class Difficulty:
    """How hard the photo is to read, and why."""

    layout: Layout
    noise: int
    traps: tuple[str, ...]
    annotations: tuple[Annotation, ...] = field(default=())
