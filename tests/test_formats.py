from __future__ import annotations

from datetime import date
from decimal import Decimal

from invoice_to_facturx import formats


def test_amount_styles() -> None:
    value = Decimal("1234567.5")
    assert formats.amount(value) == "1 234 567,50"
    assert formats.amount(value, "dot") == "1.234.567,50"
    assert formats.amount(value, "plain") == "1234567,50"
    assert formats.amount(Decimal("-12.3")) == "-12,30"
    assert formats.amount(Decimal("999")) == "999,00"


def test_dates_rates_units() -> None:
    day = date(2026, 8, 1)
    assert formats.day(day) == "01/08/2026"
    assert formats.day(day, "long") == "1 août 2026"
    assert formats.day(day, "iso") == "2026-08-01"
    assert formats.day(day, "dot") == "01.08.2026"
    assert formats.rate(Decimal("5.5")) == "5,5 %"
    assert formats.rate(Decimal("20")) == "20 %"
    assert formats.unit("DAY", Decimal(3)) == "jours"
    assert formats.unit("MON", Decimal(3)) == "mois"
    assert formats.iban("FR7699999") == "FR76 9999 9"
