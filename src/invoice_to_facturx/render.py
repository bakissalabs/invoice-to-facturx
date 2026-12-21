"""Prints an invoice to a one-page A4 PDF, in one of four layouts.

The PDF is the visible half of the Factur-X: it shows exactly what the XML says. Fonts are
embedded (Bitstream Vera, shipped with ReportLab) and nothing is transparent, as PDF/A asks.
Each layout also returns where things are on the page, so pen marks can be put on the paper
where a person would write them.
"""

from __future__ import annotations

import io
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

import reportlab
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from invoice_to_facturx import formats
from invoice_to_facturx.formats import AmountStyle, DateStyle
from invoice_to_facturx.models import LATE_PAYMENT_RATE, RECOVERY_FEE, Invoice, Layout, Line

WIDTH, HEIGHT = A4
FONT_DIR = Path(reportlab.__file__).parent / "fonts"
REGULAR, BOLD, ITALIC = "Vera", "Vera-Bold", "Vera-Italic"

type Box = tuple[float, float, float, float]
"""x0, y0, x1, y1 in points, from the top-left corner of the page."""

LATE_PAYMENT = (
    f"En cas de retard de paiement : pénalités au taux de {LATE_PAYMENT_RATE} "
    f"et indemnité forfaitaire de {RECOVERY_FEE} pour frais de recouvrement."
)


def _register_fonts() -> None:
    for name, file in ((REGULAR, "Vera.ttf"), (BOLD, "VeraBd.ttf"), (ITALIC, "VeraIt.ttf")):
        if name not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont(name, str(FONT_DIR / file)))  # pyright: ignore[reportUnknownMemberType]


@dataclass
class Page:
    """A canvas addressed from the top-left corner, which keeps the layouts readable."""

    canvas: Canvas
    anchors: dict[str, Box] = field(default_factory=dict[str, Box])

    def text(  # noqa: PLR0913 - every option of a text run is a keyword
        self,
        x: float,
        y: float,
        value: str,
        *,
        font: str = REGULAR,
        size: float = 9,
        align: str = "left",
        color: tuple[float, float, float] = (0, 0, 0),
    ) -> Box:
        width = pdfmetrics.stringWidth(value, font, size)
        left = {"left": x, "right": x - width, "center": x - width / 2}[align]
        self.canvas.setFont(font, size)
        self.canvas.setFillColorRGB(*color)
        self.canvas.drawString(left, HEIGHT - y, value)
        return (left, y - size, left + width, y + size * 0.25)

    def line(self, x0: float, y0: float, x1: float, y1: float, width: float = 0.5) -> None:
        self.canvas.setLineWidth(width)
        self.canvas.setStrokeColorRGB(0, 0, 0)
        self.canvas.line(x0, HEIGHT - y0, x1, HEIGHT - y1)

    def rect(
        self,
        box: Box,
        *,
        fill: tuple[float, float, float] | None = None,
        stroke: bool = True,
    ) -> None:
        x0, y0, x1, y1 = box
        if fill is not None:
            self.canvas.setFillColorRGB(*fill)
        self.canvas.setStrokeColorRGB(0, 0, 0)
        self.canvas.setLineWidth(0.5)
        self.canvas.rect(
            x0, HEIGHT - y1, x1 - x0, y1 - y0, stroke=int(stroke), fill=int(bool(fill))
        )

    def wrap(self, x: float, y: float, value: str, width: float, size: float = 7) -> float:
        """Write `value` over as many lines as needed; return the y below it."""
        words, current = value.split(), ""
        for word in words:
            candidate = f"{current} {word}".strip()
            if pdfmetrics.stringWidth(candidate, REGULAR, size) > width:
                self.text(x, y, current, size=size)
                y += size * 1.3
                current = word
            else:
                current = candidate
        if current:
            self.text(x, y, current, size=size)
            y += size * 1.3
        return y


@dataclass(frozen=True)
class Style:
    amounts: AmountStyle
    dates: DateStyle
    currency: str

    def money(self, value: Decimal) -> str:
        text = formats.amount(value, self.amounts)
        return f"{text}{self.currency}"


STYLES: dict[Layout, Style] = {
    "classic": Style("space", "slash", " €"),
    "banded": Style("dot", "long", " EUR"),
    "compact": Style("plain", "iso", ""),
    "letter": Style("space", "dot", " €"),
}


def _discount(line: Line, style: Style) -> str:
    if line.allowance is None:
        return ""
    if line.allowance.percent is not None:
        return f"-{formats.rate(line.allowance.percent)}"
    return f"-{formats.amount(line.allowance.amount, style.amounts)}"


def _party_lines(invoice: Invoice, *, seller: bool) -> list[str]:
    party = invoice.seller if seller else invoice.buyer
    return [
        party.street,
        f"{party.postcode} {party.city}",
        f"SIREN {party.siren[:3]} {party.siren[3:6]} {party.siren[6:]}",
        f"TVA {party.vat_id}",
    ]


def _classic(page: Page, invoice: Invoice, style: Style) -> None:
    seller = invoice.seller
    page.text(50, 60, seller.name, font=BOLD, size=13)
    y = 76
    for value in _party_lines(invoice, seller=True):
        page.text(50, y, value)
        y += 12
    page.text(545, 60, "FACTURE", font=BOLD, size=20, align="right")
    page.text(545, 80, f"N° {invoice.number}", font=BOLD, size=10, align="right")
    page.text(545, 94, f"Date : {formats.day(invoice.issue_date, style.dates)}", align="right")
    due = formats.day(invoice.due_date, style.dates)
    page.text(545, 106, f"Échéance : {due}", align="right")

    page.rect((320, 135, 545, 215))
    page.text(328, 148, "Client", font=ITALIC, size=8)
    page.text(328, 162, invoice.buyer.name, font=BOLD, size=10)
    y = 175
    for value in _party_lines(invoice, seller=False):
        page.text(328, y, value, size=8)
        y += 10
    page.anchors["top"] = (50, 135, 300, 215)

    columns = (50, 230, 262, 300, 368, 420, 462, 545)
    headers = ("Désignation", "Qté", "Unité", "PU HT", "Remise", "TVA", "Total HT")
    top = 245
    page.rect((50, top, 545, top + 18), fill=(0.9, 0.9, 0.9))
    for x, header in zip(columns, headers, strict=False):
        page.text(x + 3, top + 12, header, font=BOLD, size=8)
    y = top + 18
    for line in invoice.lines:
        cells = (
            line.description,
            formats.quantity(line.quantity),
            formats.unit(line.unit_code, line.quantity),
            formats.amount(line.unit_price, style.amounts),
            _discount(line, style),
            formats.rate(line.vat_rate),
            formats.amount(line.net_amount, style.amounts),
        )
        for i, cell in enumerate(cells):
            if i in (0, 2):
                page.text(columns[i] + 3, y + 12, cell, size=8)
            else:
                page.text(columns[i + 1] - 3, y + 12, cell, size=8, align="right")
        y += 18
        page.line(50, y, 545, y, 0.3)
    page.rect((50, top, 545, y), stroke=True)
    for x in columns[1:-1]:
        page.line(x, top, x, y, 0.3)

    y += 25
    page.text(50, y, "Taux", font=BOLD, size=8)
    page.text(160, y, "Base HT", font=BOLD, size=8, align="right")
    page.text(230, y, "TVA", font=BOLD, size=8, align="right")
    for group in invoice.vat:
        y += 12
        page.text(50, y, formats.rate(group.rate), size=8)
        page.text(
            160, y, formats.amount(group.taxable_amount, style.amounts), size=8, align="right"
        )
        page.text(230, y, formats.amount(group.tax_amount, style.amounts), size=8, align="right")

    rows = [("Total HT", invoice.line_total)]
    rows += [(f"{a.reason} ({formats.rate(a.vat_rate)})", -a.amount) for a in invoice.allowances]
    if invoice.allowances:
        rows.append(("Net HT", invoice.tax_basis))
    rows += [("Total TVA", invoice.tax_total), ("Total TTC", invoice.grand_total)]
    ty = y - 12 * len(invoice.vat)
    for label, value in rows:
        page.text(400, ty, label, size=8.5, align="right")
        page.text(545, ty, style.money(value), size=8.5, align="right")
        ty += 13
    page.rect((330, ty - 8, 545, ty + 10), fill=(0.9, 0.9, 0.9))
    page.text(338, ty + 5, "Net à payer", font=BOLD, size=10)
    page.anchors["total_due"] = page.text(
        540, ty + 5, style.money(invoice.grand_total), font=BOLD, size=10, align="right"
    )
    page.anchors["totals"] = (50, ty + 20, 320, ty + 70)
    page.anchors["middle"] = (150, y + 10, 450, ty + 60)

    y = max(ty + 90, 700)
    page.text(50, y, f"Conditions : {invoice.payment_terms}", size=7.5)
    page.text(50, y + 11, f"Règlement par virement - IBAN {formats.iban(seller.iban)}", size=7.5)
    page.wrap(50, y + 22, LATE_PAYMENT, 495)
    page.anchors["bottom"] = (300, 770, 545, 815)
    page.anchors["margin"] = (50, y - 40, 300, y - 8)


TEAL = (0.11, 0.30, 0.36)
PALE_TEAL = (0.87, 0.93, 0.94)
STRIPE = (0.95, 0.95, 0.95)
WHITE = (1, 1, 1)


def _banded(page: Page, invoice: Invoice, style: Style) -> None:
    page.rect((0, 0, WIDTH, 90), fill=TEAL, stroke=False)
    page.text(50, 52, "FACTURE", font=BOLD, size=24, color=WHITE)
    page.text(545, 45, invoice.number, font=BOLD, size=12, align="right", color=WHITE)
    issued = formats.day(invoice.issue_date, style.dates)
    page.text(545, 62, f"émise le {issued}", size=9, align="right", color=WHITE)

    page.text(50, 125, "FACTURÉ À", font=BOLD, size=8, color=TEAL)
    page.text(50, 140, invoice.buyer.name, font=BOLD, size=11)
    y = 154
    for value in _party_lines(invoice, seller=False):
        page.text(50, y, value, size=8.5)
        y += 11
    page.text(330, 125, "DÉTAILS", font=BOLD, size=8, color=TEAL)
    page.text(330, 140, f"Date d'émission : {issued}", size=8.5)
    page.text(330, 152, f"Échéance : {formats.day(invoice.due_date, style.dates)}", size=8.5)
    page.text(330, 164, f"Référence : {invoice.number}", size=8.5)
    page.anchors["top"] = (330, 175, 545, 215)

    columns = (50, 245, 300, 375, 430, 470, 545)
    headers = ("Description", "Quantité", "Prix unitaire", "Remise", "TVA", "Montant HT")
    top = 235
    page.rect((50, top, 545, top + 20), fill=TEAL, stroke=False)
    for i, header in enumerate(headers):
        if i == 0:
            page.text(56, top + 13, header, font=BOLD, size=8, color=WHITE)
        else:
            page.text(
                columns[i + 1] - 4, top + 13, header, font=BOLD, size=8, align="right", color=WHITE
            )
    y = top + 20
    for n, line in enumerate(invoice.lines):
        if n % 2:
            page.rect((50, y, 545, y + 20), fill=STRIPE, stroke=False)
        quantity = (
            f"{formats.quantity(line.quantity)} {formats.unit(line.unit_code, line.quantity)}"
        )
        cells = (
            line.description,
            quantity,
            formats.amount(line.unit_price, style.amounts),
            _discount(line, style),
            formats.rate(line.vat_rate),
            formats.amount(line.net_amount, style.amounts),
        )
        for i, cell in enumerate(cells):
            if i == 0:
                page.text(56, y + 13, cell, size=8.5)
            else:
                page.text(columns[i + 1] - 4, y + 13, cell, size=8.5, align="right")
        y += 20
    page.line(50, y, 545, y, 1)

    rows = [("Sous-total HT", invoice.line_total)]
    rows += [(a.reason, -a.amount) for a in invoice.allowances]
    rows += [("Total HT", invoice.tax_basis)]
    rows += [(f"TVA {formats.rate(g.rate)}", g.tax_amount) for g in invoice.vat]
    box_top = y + 20
    box_bottom = box_top + 14 * len(rows) + 34
    page.rect((320, box_top, 545, box_bottom), fill=PALE_TEAL, stroke=False)
    ty = box_top + 15
    for label, value in rows:
        page.text(330, ty, label, size=8.5)
        page.text(537, ty, style.money(value), size=8.5, align="right")
        ty += 14
    page.line(330, ty - 6, 537, ty - 6, 0.8)
    page.text(330, ty + 10, "TOTAL TTC", font=BOLD, size=11, color=TEAL)
    page.anchors["total_due"] = page.text(
        537,
        ty + 10,
        style.money(invoice.grand_total),
        font=BOLD,
        size=11,
        align="right",
        color=TEAL,
    )
    page.anchors["totals"] = (50, box_top + 5, 300, box_top + 60)
    page.anchors["middle"] = (100, box_top, 400, box_bottom + 40)

    y = box_bottom + 30
    for group in invoice.vat:
        base = style.money(group.taxable_amount)
        page.text(50, y, f"Base TVA {formats.rate(group.rate)} : {base}", size=7.5)
        y += 10
    page.anchors["margin"] = (50, y + 10, 300, y + 50)

    seller = invoice.seller
    page.line(50, 735, 545, 735, 0.5)
    page.text(297, 750, seller.name, font=BOLD, size=8, align="center")
    address = f"{seller.street}, {seller.postcode} {seller.city}"
    page.text(297, 761, address, size=7, align="center")
    ids = f"SIREN {seller.siren} - TVA {seller.vat_id} - IBAN {formats.iban(seller.iban)}"
    page.text(297, 771, ids, size=7, align="center")
    page.text(297, 781, invoice.payment_terms, size=7, align="center")
    page.wrap(70, 793, LATE_PAYMENT, 455, size=6.5)
    page.anchors["bottom"] = (330, 690, 545, 728)


def _compact(page: Page, invoice: Invoice, style: Style) -> None:
    issued, due = (
        formats.day(invoice.issue_date, style.dates),
        formats.day(invoice.due_date, style.dates),
    )
    page.text(40, 45, f"FACTURE N° {invoice.number} du {issued}", font=BOLD, size=11)
    page.text(555, 45, f"échéance {due}", size=8, align="right")
    page.line(40, 52, 555, 52, 1)
    for x, title, seller in ((40, "CLIENT", False), (300, "FOURNISSEUR", True)):
        party = invoice.seller if seller else invoice.buyer
        page.rect((x, 62, x + 255, 132))
        page.text(x + 6, 74, title, font=BOLD, size=7)
        page.text(x + 6, 87, party.name, font=BOLD, size=8.5)
        y = 98
        for value in _party_lines(invoice, seller=seller):
            page.text(x + 6, y, value, size=7.5)
            y += 9
    page.text(40, 148, "Montants en euros.", font=ITALIC, size=7)

    columns = (40, 62, 250, 285, 315, 375, 425, 465, 555)
    headers = ("Réf", "Libellé", "Qté", "U", "PU", "Rem.", "Taux", "HT")
    top = 158
    for i, header in enumerate(headers):
        if i in (0, 1, 3):
            page.text(columns[i] + 2, top + 9, header, font=BOLD, size=7)
        else:
            page.text(columns[i + 1] - 2, top + 9, header, font=BOLD, size=7, align="right")
    page.line(40, top + 13, 555, top + 13, 0.5)
    y = top + 13
    for line in invoice.lines:
        cells = (
            f"{line.number:02d}",
            line.description,
            formats.quantity(line.quantity),
            formats.unit(line.unit_code, line.quantity),
            formats.amount(line.unit_price, style.amounts),
            _discount(line, style),
            formats.rate(line.vat_rate),
            formats.amount(line.net_amount, style.amounts),
        )
        for i, cell in enumerate(cells):
            if i in (0, 1, 3):
                page.text(columns[i] + 2, y + 10, cell, size=7.5)
            else:
                page.text(columns[i + 1] - 2, y + 10, cell, size=7.5, align="right")
        y += 13
        page.line(40, y, 555, y, 0.2)

    y += 18
    recap_top = y
    page.text(40, y, "Récapitulatif TVA", font=BOLD, size=7.5)
    for group in invoice.vat:
        y += 10
        base = formats.amount(group.taxable_amount, style.amounts)
        tax = formats.amount(group.tax_amount, style.amounts)
        page.text(40, y, f"{formats.rate(group.rate)}   base {base}   TVA {tax}", size=7.5)

    y += 22
    cells = [("Total HT", invoice.line_total)]
    cells += [("Remise", -a.amount) for a in invoice.allowances]
    cells += [("Base HT", invoice.tax_basis)] if invoice.allowances else []
    cells += [("TVA", invoice.tax_total), ("TTC", invoice.grand_total)]
    width = 515 / len(cells)
    for i, (label, value) in enumerate(cells):
        x0 = 40 + i * width
        page.rect((x0, y, x0 + width, y + 30))
        page.text(x0 + width / 2, y + 11, label, font=BOLD, size=7, align="center")
        box = page.text(x0 + width / 2, y + 24, style.money(value), size=8.5, align="center")
        if label == "TTC":
            page.anchors["total_due"] = box
    page.anchors["totals"] = (300, recap_top - 12, 555, y - 4)
    page.anchors["middle"] = (120, y - 40, 470, y + 80)
    page.anchors["top"] = (300, 140, 555, 158)

    y += 55
    page.text(40, y, f"Paiement : {invoice.payment_terms}", size=7)
    page.text(40, y + 9, f"IBAN {invoice.seller.iban}", size=7)
    page.wrap(40, y + 18, LATE_PAYMENT, 515, size=6.5)
    page.anchors["margin"] = (40, y + 45, 280, y + 85)
    page.anchors["bottom"] = (300, 760, 555, 810)


def _letter(page: Page, invoice: Invoice, style: Style) -> None:
    seller = invoice.seller
    page.text(297, 55, seller.name, font=BOLD, size=16, align="center")
    page.text(
        297, 70, f"{seller.street} - {seller.postcode} {seller.city}", size=8.5, align="center"
    )
    page.text(
        297,
        81,
        f"SIREN {seller.siren} · TVA intracommunautaire {seller.vat_id}",
        size=8.5,
        align="center",
    )
    page.line(120, 90, 475, 90, 0.8)

    page.text(330, 120, "À l'attention de", font=ITALIC, size=8.5)
    page.text(330, 134, invoice.buyer.name, font=BOLD, size=10)
    y = 147
    for value in _party_lines(invoice, seller=False):
        page.text(330, y, value, size=8.5)
        y += 11

    page.text(60, 120, f"{seller.city}, le {formats.day(invoice.issue_date, style.dates)}", size=9)
    page.text(60, 205, f"Facture n° : {invoice.number}", font=BOLD, size=10)
    page.text(60, 219, f"Date : {formats.day(invoice.issue_date, style.dates)}", size=9)
    page.text(60, 231, f"Échéance : {formats.day(invoice.due_date, style.dates)}", size=9)
    page.anchors["top"] = (60, 140, 300, 190)

    y = 262
    page.text(60, y, "Désignation des prestations :", font=ITALIC, size=9)
    for line in invoice.lines:
        y += 16
        quantity = (
            f"{formats.quantity(line.quantity)} {formats.unit(line.unit_code, line.quantity)}"
        )
        price = style.money(line.unit_price)
        vat = formats.rate(line.vat_rate)
        detail = f"{line.number}. {line.description}, {quantity} x {price} HT, TVA {vat}"
        page.text(70, y, detail, size=9)
        if line.allowance is not None:
            y += 12
            page.text(
                85,
                y,
                f"{line.allowance.reason.lower()} : -{style.money(line.allowance.amount)}",
                font=ITALIC,
                size=8.5,
            )
        page.text(535, y, style.money(line.net_amount), size=9, align="right")

    y += 30
    rows = [("Total hors taxes", invoice.line_total)]
    for allowance in invoice.allowances:
        rows.append(
            (f"{allowance.reason} (TVA {formats.rate(allowance.vat_rate)})", -allowance.amount)
        )
        rows.append(("Total HT après remise", invoice.tax_basis))
    rows += [
        (f"TVA {formats.rate(g.rate)} sur {style.money(g.taxable_amount)}", g.tax_amount)
        for g in invoice.vat
    ]
    for label, value in rows:
        page.text(300, y, label, size=9, align="left")
        page.text(535, y, style.money(value), size=9, align="right")
        y += 13
    page.line(300, y - 5, 535, y - 5, 0.6)
    page.text(300, y + 9, "Net à payer", font=BOLD, size=11)
    page.anchors["total_due"] = page.text(
        535, y + 9, style.money(invoice.grand_total), font=BOLD, size=11, align="right"
    )
    page.anchors["totals"] = (60, y - 40, 280, y + 10)
    page.anchors["middle"] = (150, y - 60, 450, y + 40)

    y += 45
    page.text(60, y, f"Règlement par virement sur le compte {formats.iban(seller.iban)}.", size=8.5)
    page.text(60, y + 12, invoice.payment_terms, size=8.5)
    end = page.wrap(60, y + 24, LATE_PAYMENT, 475, size=7.5)
    page.text(400, end + 30, "La direction", font=ITALIC, size=9)
    page.anchors["margin"] = (60, end + 20, 330, end + 60)
    page.anchors["bottom"] = (330, 770, 545, 815)


LAYOUT_FUNCTIONS = {
    "classic": _classic,
    "banded": _banded,
    "compact": _compact,
    "letter": _letter,
}


@dataclass(frozen=True)
class Rendered:
    """The PDF bytes and where things are on its page."""

    pdf: bytes
    anchors: dict[str, Box]


def render(invoice: Invoice, layout: Layout) -> Rendered:
    """Print `invoice` with `layout`. The same input always gives the same bytes."""
    _register_fonts()
    buffer = io.BytesIO()
    canvas = Canvas(buffer, pagesize=A4, invariant=True, pageCompression=True)
    canvas.setTitle(f"Facture {invoice.number}")
    canvas.setAuthor(invoice.seller.name)
    page = Page(canvas)
    LAYOUT_FUNCTIONS[layout](page, invoice, STYLES[layout])
    canvas.showPage()
    canvas.save()
    return Rendered(buffer.getvalue(), page.anchors)
