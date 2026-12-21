from __future__ import annotations

import dataclasses
import io
from collections.abc import Callable

from facturx import get_xml_from_pdf, xml_check_xsd  # pyright: ignore[reportUnknownVariableType]
from lxml import etree
from pypdf import PdfReader

from invoice_to_facturx import cii, facturx_pdf, render
from invoice_to_facturx.derive import Sample
from invoice_to_facturx.models import Invoice, Line

RSM = {"rsm": cii.RSM, "ram": cii.RAM}


def test_every_xml_passes_the_factur_x_xsd(samples: tuple[Sample, ...]) -> None:
    for sample in samples:
        assert xml_check_xsd(cii.build(sample.invoice), flavor="factur-x", level="en16931")


def test_xml_carries_allowances_and_totals(pick: Callable[[str], Sample]) -> None:
    sample = pick("document_allowance")
    root = etree.fromstring(cii.build(sample.invoice))
    totals = "//ram:SpecifiedTradeSettlementHeaderMonetarySummation"
    found = root.xpath(f"{totals}/ram:AllowanceTotalAmount/text()", namespaces=RSM)
    assert found == [str(sample.invoice.allowance_total)]
    due = root.xpath(f"{totals}/ram:DuePayableAmount/text()", namespaces=RSM)
    assert due == [str(sample.invoice.grand_total)]


def test_factur_x_pdf_is_reproducible_and_embeds_the_xml(pick: Callable[[str], Sample]) -> None:
    sample = pick("line_allowance")
    printed = render.render(sample.invoice, sample.difficulty.layout)
    xml = cii.build(sample.invoice)
    pdf = facturx_pdf.build(sample.invoice, printed.pdf, xml)
    assert pdf == facturx_pdf.build(sample.invoice, printed.pdf, xml)
    name, embedded = get_xml_from_pdf(pdf, check_xsd=False)
    assert (name, embedded) == ("factur-x.xml", xml)
    reader = PdfReader(io.BytesIO(pdf))
    assert reader.pdf_header == "%PDF-1.7"
    assert "/OutputIntents" in reader.root_object
    day = sample.invoice.issue_date.strftime("%Y%m%d")
    assert reader.metadata is not None
    assert str(reader.metadata["/ModDate"]).startswith(f"D:{day}12")


def test_xmp_declares_namespaces_where_used() -> None:
    info = {"title": "T", "author": "A", "subject": "S", "keywords": "K"}
    packet = facturx_pdf.xmp(info, "2026-08-01T12:00:00+00:00")
    root = etree.fromstring(packet.split(b"?>", 1)[1].rsplit(b"<?xpacket", 1)[0])
    assert root.nsmap == {"x": "adobe:ns:meta/"}
    descriptions = root[0]
    assert all(d.get(f"{{{facturx_pdf.NS['rdf']}}}about") == "" for d in descriptions)
    assert b"<pdfaid:part>3</pdfaid:part>" in packet


def test_srgb_profile_is_stable() -> None:
    profile = facturx_pdf.srgb_profile()
    assert profile[36:40] == b"acsp"
    assert profile[24:36] == bytes.fromhex("07ea00010001000000000000")


def test_the_invoicing_framework_follows_what_the_lines_sell(invoices: tuple[Invoice, ...]) -> None:
    def lines(*descriptions: str) -> tuple[Line, ...]:
        line = invoices[0].lines[0]
        return tuple(dataclasses.replace(line, description=d) for d in descriptions)

    assert cii.business_process(lines("Audit de sécurité")) == "S1"
    assert cii.business_process(lines("Fournitures de bureau", "Ouvrages techniques")) == "B1"
    assert cii.business_process(lines("Fournitures de bureau", "Formation")) == "M1"
    assert cii.business_process(lines("Fourniture d'un serveur")) == "B1"


def test_a_foreign_buyer_makes_an_international_invoice(invoices: tuple[Invoice, ...]) -> None:
    buyer = invoices[0].buyer
    assert cii.treatment(buyer) == "B2B"
    assert cii.treatment(dataclasses.replace(buyer, country="BE")) == "B2BINT"
