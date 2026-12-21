"""Factur-X XML: UN/CEFACT CII D16B, profile EN 16931 (Factur-X 1.0, "COMFORT"), with the
fields the French e-invoicing rules (CTC-FR, BR-FR Schematron of the FNFE-MPE) require.

Element order follows the Factur-X XSD, which the generator checks on every file.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from lxml import etree

from invoice_to_facturx.models import Allowance, Invoice, Line, Party

RSM = "urn:un:unece:uncefact:data:standard:CrossIndustryInvoice:100"
RAM = "urn:un:unece:uncefact:data:standard:ReusableAggregateBusinessInformationEntity:100"
UDT = "urn:un:unece:uncefact:data:standard:UnqualifiedDataType:100"
QDT = "urn:un:unece:uncefact:data:standard:QualifiedDataType:100"
NSMAP = {"rsm": RSM, "ram": RAM, "udt": UDT, "qdt": QDT}

PROFILE = "urn:cen.eu:en16931:2017"
INVOICE_TYPE = "380"
SEPA_CREDIT_TRANSFER = "58"
SIREN_SCHEME = "0002"
ELECTRONIC_ADDRESS_SCHEME = "0225"
"""The French directory's scheme: an electronic address is the SIREN (BR-FR-21)."""
STANDARD_RATE = "S"

GOODS = ("fournitures", "ouvrages")
"""Line descriptions that sell goods; every other line of the dataset is a service."""

NOTES = (
    # The printed invoice carries the first two. It mentions no early payment discount, and
    # none is offered: the third note says so.
    ("PMD", "Pénalités de retard : 3 fois le taux d'intérêt légal."),
    ("PMT", "Indemnité forfaitaire pour frais de recouvrement : 40 €."),
    ("AAB", "Pas d'escompte pour paiement anticipé."),
    # Domestic business-to-business: an invoice the PA must forward, not report (BR-FR-20).
    ("BAR", "B2B"),
)
"""BT-21 subject code and BT-22 text of the notes the BR-FR rules require (BR-FR-05)."""

type Element = etree._Element  # pyright: ignore[reportPrivateUsage]


def _ram(parent: Element, tag: str, text: str | None = None, **attrs: str) -> Element:
    element = etree.SubElement(parent, f"{{{RAM}}}{tag}", attrs)
    if text is not None:
        element.text = text
    return element


def _date(parent: Element, tag: str, value: date) -> None:
    holder = _ram(parent, tag)
    stamp = etree.SubElement(holder, f"{{{UDT}}}DateTimeString", format="102")
    stamp.text = value.strftime("%Y%m%d")


def _amount(value: Decimal) -> str:
    return f"{value:.2f}"


def _rate(value: Decimal) -> str:
    return f"{value:.2f}"


def business_process(lines: tuple[Line, ...]) -> str:
    """BT-23, the French invoicing framework: B1 goods, S1 services, M1 both (BR-FR-08)."""
    goods = {line.description.casefold().startswith(GOODS) for line in lines}
    return "M1" if len(goods) == 2 else "B1" if goods == {True} else "S1"


def _party(parent: Element, tag: str, party: Party) -> None:
    node = _ram(parent, tag)
    _ram(node, "Name", party.name)
    legal = _ram(node, "SpecifiedLegalOrganization")
    _ram(legal, "ID", party.siren, schemeID=SIREN_SCHEME)
    address = _ram(node, "PostalTradeAddress")
    _ram(address, "PostcodeCode", party.postcode)
    _ram(address, "LineOne", party.street)
    _ram(address, "CityName", party.city)
    _ram(address, "CountryID", party.country)
    # BT-34 and BT-49, mandatory in France (BR-FR-12, BR-FR-13).
    uri = _ram(node, "URIUniversalCommunication")
    _ram(uri, "URIID", party.siren, schemeID=ELECTRONIC_ADDRESS_SCHEME)
    tax = _ram(node, "SpecifiedTaxRegistration")
    _ram(tax, "ID", party.vat_id, schemeID="VA")


def _allowance(parent: Element, allowance: Allowance, *, document: bool) -> None:
    node = _ram(parent, "SpecifiedTradeAllowanceCharge")
    indicator = _ram(node, "ChargeIndicator")
    etree.SubElement(indicator, f"{{{UDT}}}Indicator").text = "false"
    if allowance.percent is not None and allowance.base is not None:
        _ram(node, "CalculationPercent", _rate(allowance.percent))
        _ram(node, "BasisAmount", _amount(allowance.base))
    _ram(node, "ActualAmount", _amount(allowance.amount))
    _ram(node, "Reason", allowance.reason)
    if document:
        tax = _ram(node, "CategoryTradeTax")
        _ram(tax, "TypeCode", "VAT")
        _ram(tax, "CategoryCode", STANDARD_RATE)
        _ram(tax, "RateApplicablePercent", _rate(allowance.vat_rate))


def _line(parent: Element, line: Line) -> None:
    item = _ram(parent, "IncludedSupplyChainTradeLineItem")
    document = _ram(item, "AssociatedDocumentLineDocument")
    _ram(document, "LineID", str(line.number))
    product = _ram(item, "SpecifiedTradeProduct")
    _ram(product, "Name", line.description)
    agreement = _ram(item, "SpecifiedLineTradeAgreement")
    price = _ram(agreement, "NetPriceProductTradePrice")
    _ram(price, "ChargeAmount", _amount(line.unit_price))
    delivery = _ram(item, "SpecifiedLineTradeDelivery")
    _ram(delivery, "BilledQuantity", format(line.quantity, "f"), unitCode=line.unit_code)
    settlement = _ram(item, "SpecifiedLineTradeSettlement")
    tax = _ram(settlement, "ApplicableTradeTax")
    _ram(tax, "TypeCode", "VAT")
    _ram(tax, "CategoryCode", STANDARD_RATE)
    _ram(tax, "RateApplicablePercent", _rate(line.vat_rate))
    if line.allowance is not None:
        _allowance(settlement, line.allowance, document=False)
    summation = _ram(settlement, "SpecifiedTradeSettlementLineMonetarySummation")
    _ram(summation, "LineTotalAmount", _amount(line.net_amount))


def build(invoice: Invoice) -> bytes:
    """The Factur-X XML of `invoice`, UTF-8 with its declaration."""
    root = etree.Element(f"{{{RSM}}}CrossIndustryInvoice", nsmap=NSMAP)
    context = etree.SubElement(root, f"{{{RSM}}}ExchangedDocumentContext")
    process = _ram(context, "BusinessProcessSpecifiedDocumentContextParameter")
    _ram(process, "ID", business_process(invoice.lines))
    guideline = _ram(context, "GuidelineSpecifiedDocumentContextParameter")
    _ram(guideline, "ID", PROFILE)

    document = etree.SubElement(root, f"{{{RSM}}}ExchangedDocument")
    _ram(document, "ID", invoice.number)
    _ram(document, "TypeCode", INVOICE_TYPE)
    _date(document, "IssueDateTime", invoice.issue_date)
    for code, text in NOTES:
        note = _ram(document, "IncludedNote")
        _ram(note, "Content", text)
        _ram(note, "SubjectCode", code)

    transaction = etree.SubElement(root, f"{{{RSM}}}SupplyChainTradeTransaction")
    for line in invoice.lines:
        _line(transaction, line)

    agreement = _ram(transaction, "ApplicableHeaderTradeAgreement")
    _party(agreement, "SellerTradeParty", invoice.seller)
    _party(agreement, "BuyerTradeParty", invoice.buyer)
    _ram(transaction, "ApplicableHeaderTradeDelivery")

    settlement = _ram(transaction, "ApplicableHeaderTradeSettlement")
    _ram(settlement, "InvoiceCurrencyCode", invoice.currency)
    means = _ram(settlement, "SpecifiedTradeSettlementPaymentMeans")
    _ram(means, "TypeCode", SEPA_CREDIT_TRANSFER)
    account = _ram(means, "PayeePartyCreditorFinancialAccount")
    _ram(account, "IBANID", invoice.seller.iban)
    for group in invoice.vat:
        tax = _ram(settlement, "ApplicableTradeTax")
        _ram(tax, "CalculatedAmount", _amount(group.tax_amount))
        _ram(tax, "TypeCode", "VAT")
        _ram(tax, "BasisAmount", _amount(group.taxable_amount))
        _ram(tax, "CategoryCode", STANDARD_RATE)
        _ram(tax, "RateApplicablePercent", _rate(group.rate))
    for allowance in invoice.allowances:
        _allowance(settlement, allowance, document=True)
    terms = _ram(settlement, "SpecifiedTradePaymentTerms")
    _ram(terms, "Description", invoice.payment_terms)
    _date(terms, "DueDateDateTime", invoice.due_date)

    totals = _ram(settlement, "SpecifiedTradeSettlementHeaderMonetarySummation")
    _ram(totals, "LineTotalAmount", _amount(invoice.line_total))
    if invoice.allowances:
        _ram(totals, "AllowanceTotalAmount", _amount(invoice.allowance_total))
    _ram(totals, "TaxBasisTotalAmount", _amount(invoice.tax_basis))
    _ram(totals, "TaxTotalAmount", _amount(invoice.tax_total), currencyID=invoice.currency)
    _ram(totals, "GrandTotalAmount", _amount(invoice.grand_total))
    _ram(totals, "DuePayableAmount", _amount(invoice.grand_total))

    return etree.tostring(root, xml_declaration=True, encoding="UTF-8", pretty_print=True)
