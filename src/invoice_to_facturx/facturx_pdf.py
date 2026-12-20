"""Turns a printed invoice into a Factur-X: PDF/A-3 with its CII XML attached.

`factur-x` (akretion, BSD-3-Clause) attaches the XML and marks the PDF as PDF/A-3. Two things
are done here on top of it:

- an sRGB output intent, which PDF/A requires once a page uses colour and which neither
  ReportLab nor `factur-x` writes;
- the XMP metadata, the document information and the date of the attached XML, written
  again. The XMP of `factur-x` 7.10 declares every namespace on `x:xmpmeta` and leaves out
  `rdf:about`: veraPDF then cannot read it and checks the file as PDF/A-1b. Here each namespace
  is declared where it is used, as in the Factur-X sample XMP. All three also carry the current
  time, while the dataset must regenerate byte for byte; the time used is noon UTC on the
  issue date.
"""

from __future__ import annotations

import hashlib
import io
from datetime import UTC, datetime, time
from typing import cast

from facturx import generate_from_binary  # pyright: ignore[reportUnknownVariableType]
from lxml import etree
from PIL import ImageCms
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    DecodedStreamObject,
    DictionaryObject,
    NameObject,
    NumberObject,
    TextStringObject,
)

from invoice_to_facturx.models import Invoice

PRODUCER = "invoice-to-facturx"
XML_NAME = "factur-x.xml"

NS = {
    "x": "adobe:ns:meta/",
    "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
    "pdfaid": "http://www.aiim.org/pdfa/ns/id/",
    "dc": "http://purl.org/dc/elements/1.1/",
    "pdf": "http://ns.adobe.com/pdf/1.3/",
    "xmp": "http://ns.adobe.com/xap/1.0/",
    "pdfaExtension": "http://www.aiim.org/pdfa/ns/extension/",
    "pdfaSchema": "http://www.aiim.org/pdfa/ns/schema#",
    "pdfaProperty": "http://www.aiim.org/pdfa/ns/property#",
    "fx": "urn:factur-x:pdfa:CrossIndustryDocument:invoice:1p0#",
}
FX_PROPERTIES = {
    "DocumentFileName": "The name of the embedded XML document",
    "DocumentType": "The type of the hybrid document in capital letters, e.g. INVOICE or ORDER",
    "Version": "The actual version of the standard applying to the embedded XML document",
    "ConformanceLevel": "The conformance level of the embedded XML document",
}

type Element = etree._Element  # pyright: ignore[reportPrivateUsage]


PROFILE_DATE = (2026, 1, 1, 0, 0, 0)


def srgb_profile() -> bytes:
    """The sRGB ICC profile built into LittleCMS, so no profile file has to be shipped.

    LittleCMS stamps the profile with the current time (header bytes 24-35). The date is fixed
    here and the profile ID (bytes 84-99) computed again as ICC.1 says: the MD5 of the profile
    with the flags, the rendering intent and the ID itself set to zero.
    """
    built = ImageCms.createProfile("sRGB")  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType]
    profile = bytearray(ImageCms.ImageCmsProfile(built).tobytes())  # pyright: ignore[reportUnknownArgumentType]
    profile[24:36] = b"".join(part.to_bytes(2, "big") for part in PROFILE_DATE)
    if any(profile[84:100]):
        hashed = bytearray(profile)
        hashed[44:48] = bytes(4)
        hashed[64:68] = bytes(4)
        hashed[84:100] = bytes(16)
        profile[84:100] = hashlib.md5(hashed, usedforsecurity=False).digest()
    return bytes(profile)


def with_output_intent(pdf: bytes) -> bytes:
    """Add a PDF/A sRGB output intent to `pdf`."""
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf)))
    profile = DecodedStreamObject()
    profile.set_data(srgb_profile())
    profile[NameObject("/N")] = NumberObject(3)
    profile = profile.flate_encode()
    intent = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/OutputIntent"),
            NameObject("/S"): NameObject("/GTS_PDFA1"),
            NameObject("/OutputConditionIdentifier"): TextStringObject("sRGB"),
            NameObject("/Info"): TextStringObject("sRGB IEC61966-2.1"),
            NameObject("/DestOutputProfile"): writer._add_object(profile),  # pyright: ignore[reportPrivateUsage]
        }
    )
    writer._root_object[NameObject("/OutputIntents")] = ArrayObject([writer._add_object(intent)])  # pyright: ignore[reportPrivateUsage]
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def _el(parent: Element, tag: str, text: str | None = None) -> Element:
    prefix, name = tag.split(":")
    element = etree.SubElement(parent, f"{{{NS[prefix]}}}{name}")
    if text is not None:
        element.text = text
    return element


def _description(rdf: Element, *prefixes: str) -> Element:
    return etree.SubElement(
        rdf,
        f"{{{NS['rdf']}}}Description",
        {f"{{{NS['rdf']}}}about": ""},
        nsmap={prefix: NS[prefix] for prefix in prefixes},
    )


def _alt(parent: Element, tag: str, text: str) -> None:
    alt = _el(_el(parent, tag), "rdf:Alt")
    _el(alt, "rdf:li", text).set("{http://www.w3.org/XML/1998/namespace}lang", "x-default")


def xmp(info: dict[str, str], stamp: str) -> bytes:
    """PDF/A-3B identification, document metadata and the Factur-X extension schema."""
    root = etree.Element(f"{{{NS['x']}}}xmpmeta", nsmap={"x": NS["x"]})
    rdf = etree.SubElement(root, f"{{{NS['rdf']}}}RDF", nsmap={"rdf": NS["rdf"]})
    ident = _description(rdf, "pdfaid")
    _el(ident, "pdfaid:part", "3")
    _el(ident, "pdfaid:conformance", "B")
    dc = _description(rdf, "dc")
    _alt(dc, "dc:title", info["title"])
    _el(_el(_el(dc, "dc:creator"), "rdf:Seq"), "rdf:li", info["author"])
    _alt(dc, "dc:description", info["subject"])
    pdf = _description(rdf, "pdf")
    _el(pdf, "pdf:Producer", PRODUCER)
    _el(pdf, "pdf:Keywords", info["keywords"])
    tool = _description(rdf, "xmp")
    _el(tool, "xmp:CreatorTool", PRODUCER)
    _el(tool, "xmp:CreateDate", stamp)
    _el(tool, "xmp:ModifyDate", stamp)
    extension = _description(rdf, "pdfaExtension", "pdfaSchema", "pdfaProperty")
    schema = _el(_el(_el(extension, "pdfaExtension:schemas"), "rdf:Bag"), "rdf:li")
    schema.set(f"{{{NS['rdf']}}}parseType", "Resource")
    _el(schema, "pdfaSchema:schema", "Factur-X PDFA Extension Schema")
    _el(schema, "pdfaSchema:namespaceURI", NS["fx"])
    _el(schema, "pdfaSchema:prefix", "fx")
    properties = _el(_el(schema, "pdfaSchema:property"), "rdf:Seq")
    for name, text in FX_PROPERTIES.items():
        item = _el(properties, "rdf:li")
        item.set(f"{{{NS['rdf']}}}parseType", "Resource")
        _el(item, "pdfaProperty:name", name)
        _el(item, "pdfaProperty:valueType", "Text")
        _el(item, "pdfaProperty:category", "external")
        _el(item, "pdfaProperty:description", text)
    fx = _description(rdf, "fx")
    _el(fx, "fx:DocumentType", "INVOICE")
    _el(fx, "fx:DocumentFileName", XML_NAME)
    _el(fx, "fx:Version", "1.0")
    _el(fx, "fx:ConformanceLevel", "EN 16931")
    body = etree.tostring(root, encoding="unicode", pretty_print=True)
    packet = f'<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>\n{body}<?xpacket end="w"?>'
    return packet.encode()


def _with_metadata(pdf: bytes, info: dict[str, str], moment: datetime) -> bytes:
    """Replace the XMP stream and the document information of `pdf`, in step with each other."""
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf)))
    stream = DecodedStreamObject()
    stream.set_data(xmp(info, moment.strftime("%Y-%m-%dT%H:%M:%S+00:00")))
    stream[NameObject("/Type")] = NameObject("/Metadata")
    stream[NameObject("/Subtype")] = NameObject("/XML")
    # Replaced in place: a second stream would leave the old, time-stamped XMP in the file.
    old = writer._root_object.raw_get("/Metadata")  # pyright: ignore[reportPrivateUsage]
    writer._replace_object(old, stream)  # pyright: ignore[reportPrivateUsage]
    pdf_date = moment.strftime("D:%Y%m%d%H%M%S+00'00'")
    specs = cast(ArrayObject, writer._root_object["/AF"])  # pyright: ignore[reportPrivateUsage]
    for spec in specs:
        files = cast(DictionaryObject, cast(DictionaryObject, spec.get_object())["/EF"])
        attached = cast(DictionaryObject, files["/F"].get_object())
        params = cast(DictionaryObject, attached["/Params"])
        params[NameObject("/ModDate")] = TextStringObject(pdf_date)
    writer._header = b"%PDF-1.7"  # pyright: ignore[reportPrivateUsage]
    writer.metadata = None
    writer.add_metadata(
        {
            "/Title": info["title"],
            "/Author": info["author"],
            "/Subject": info["subject"],
            "/Keywords": info["keywords"],
            "/Creator": PRODUCER,
            "/Producer": PRODUCER,
            "/CreationDate": pdf_date,
            "/ModDate": pdf_date,
        }
    )
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def build(invoice: Invoice, pdf: bytes, xml: bytes) -> bytes:
    """The Factur-X PDF of `invoice`, from its printed page and its XML (checked on the XSD)."""
    info = {
        "author": invoice.seller.name,
        "keywords": "Factur-X, Invoice",
        "title": f"{invoice.seller.name}: Facture {invoice.number}",
        "subject": f"Facture {invoice.number} du {invoice.issue_date.isoformat()}",
    }
    attached = generate_from_binary(
        with_output_intent(pdf),
        xml,
        flavor="factur-x",
        level="en16931",
        check_xsd=True,
        pdf_metadata=info,
        lang="fr-FR",
    )
    moment = datetime.combine(invoice.issue_date, time(12), tzinfo=UTC)
    return _with_metadata(bytes(attached), info, moment)
