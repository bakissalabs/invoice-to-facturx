"""How amounts and dates are printed. Each layout uses its own style, as real issuers do."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Literal

type AmountStyle = Literal["space", "dot", "plain"]
type DateStyle = Literal["slash", "long", "iso", "dot"]

MONTHS = (
    "janvier", "février", "mars", "avril", "mai", "juin",
    "juillet", "août", "septembre", "octobre", "novembre", "décembre",
)  # fmt: skip

UNITS = {"C62": "u.", "DAY": "jour", "MON": "mois"}


def amount(value: Decimal, style: AmountStyle = "space") -> str:
    """`1 234,56` (space), `1.234,56` (dot) or `1234,56` (plain)."""
    sign = "-" if value < 0 else ""
    units, cents = f"{abs(value):.2f}".split(".")
    if style == "plain":
        return f"{sign}{units},{cents}"
    groups: list[str] = []
    while len(units) > 3:
        groups.insert(0, units[-3:])
        units = units[:-3]
    groups.insert(0, units)
    separator = " " if style == "space" else "."
    return f"{sign}{separator.join(groups)},{cents}"


def rate(value: Decimal) -> str:
    """`20 %`, `5,5 %`."""
    text = format(value.normalize(), "f").replace(".", ",")
    return f"{text} %"


def quantity(value: Decimal) -> str:
    """Quantities are whole in this dataset; keep any decimals with a comma."""
    return format(value.normalize(), "f").replace(".", ",")


def day(value: date, style: DateStyle = "slash") -> str:
    """`31/07/2026`, `31 juillet 2026`, `2026-07-31` or `31.07.2026`."""
    match style:
        case "slash":
            return value.strftime("%d/%m/%Y")
        case "long":
            return f"{value.day} {MONTHS[value.month - 1]} {value.year}"
        case "iso":
            return value.isoformat()
        case "dot":
            return value.strftime("%d.%m.%Y")


def unit(code: str, value: Decimal) -> str:
    """French label of a UN/ECE unit code, plural when needed."""
    label = UNITS.get(code, code)
    return f"{label}s" if label == "jour" and value > 1 else label


def iban(value: str) -> str:
    """Grouped by four, as printed on a RIB."""
    return " ".join(value[i : i + 4] for i in range(0, len(value), 4))
