"""The three actions of the agent with an effect outside the model: validate, generate, deposit.

The graph calls them directly; `mcp_server` exposes the same functions as MCP tools.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from invoice_to_facturx import cii, facturx_pdf, render
from invoice_to_facturx.agent.checks import Issue, check
from invoice_to_facturx.agent.schema import ExtractedInvoice, to_invoice

LAYOUT = "classic"
"""How the Factur-X's own page prints the invoice: plainly, from the validated fields."""


def validate(fields: ExtractedInvoice) -> list[Issue]:
    """Every failed check; empty when the fields make a consistent invoice."""
    return check(fields)


class InvalidInvoiceError(ValueError):
    """Fields that fail a check cannot become a Factur-X."""

    def __init__(self, issues: list[Issue]) -> None:
        super().__init__("; ".join(issue.message for issue in issues))
        self.issues = issues


@dataclass(frozen=True, slots=True)
class Generated:
    """A Factur-X, its XML, and the invoice number it carries."""

    pdf: bytes
    xml: bytes
    invoice_number: str


def generate(fields: ExtractedInvoice, invoice_id: str) -> Generated:
    """The Factur-X (PDF/A-3 with its EN 16931 XML, checked on the XSD) of valid fields."""
    issues = check(fields)
    if issues:
        raise InvalidInvoiceError(issues)
    invoice = to_invoice(fields, invoice_id)
    xml = cii.build(invoice)
    printed = render.render(invoice, LAYOUT)
    return Generated(facturx_pdf.build(invoice, printed.pdf, xml), xml, invoice.number)


class Depositor(Protocol):
    """Anything that deposits a Factur-X on a PA: `pa.Client`, or `Platform` with its webhook."""

    def deposit(self, pdf: bytes, filename: str, invoice_number: str, tracking_id: str) -> str:
        """Deposit a Factur-X; return the PA's flow id."""
        ...


def submit(client: Depositor, pdf: bytes, invoice_number: str, tracking_id: str) -> str:
    """Deposit a Factur-X on the PA; return the flow id the PA gave it."""
    filename = f"{invoice_number}.pdf".replace("/", "-")
    return client.deposit(pdf, filename, invoice_number, tracking_id)
