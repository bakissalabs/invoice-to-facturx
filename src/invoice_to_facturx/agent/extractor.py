"""The three model calls of the graph: transcribe the photo, extract the fields, read again.

Each builds a `Request` and parses the answer; the graph decides when to call which.
"""

from __future__ import annotations

import json
from typing import Any

from pydantic import ValidationError

from invoice_to_facturx.agent.checks import Issue
from invoice_to_facturx.agent.schema import ExtractedInvoice, json_schema
from invoice_to_facturx.llm.providers import Image, Request

OCR_SYSTEM = """You transcribe photos of French invoices into plain text.

Write what is printed, top to bottom, left to right. Keep each table row on one line, cells
separated by " | ". Copy every number, date, identifier and IBAN exactly as printed, with its
spaces, dots and commas. Do not translate, summarise or correct anything.

Pen marks and rubber stamps are not part of the printed invoice. Do not mix them into the
transcription. After the transcription, write a line "MARKS:" and list each of them on its own
line, starting with one of:
[note] a handwritten note without an amount
[amount] a handwritten note with an amount
[correction] a printed amount struck through, with another amount written by hand
[stamp] a rubber stamp
Write "MARKS: none" if there is no mark."""

EXTRACT_SYSTEM = """You extract the fields of a French invoice into JSON.

You get a photo of the invoice and a transcription of it. The photo is the reference: use the
transcription to read faster, and the photo when they disagree.

Rules:
- Amounts, quantities and rates: decimal strings with a dot, no thousands separator, no
  currency sign. "1 234,56 €" and "1.234,56 EUR" are "1234.56"; "5,5 %" is "5.5".
- Dates: YYYY-MM-DD. "31 juillet 2026", "31/07/2026" and "31.07.2026" are "2026-07-31".
- Identifiers without spaces: SIREN (9 digits), VAT number (FR + 11 characters), IBAN.
- The seller issues the invoice (it may be named only in the footer); the buyer is the
  client ("Client", "Facturé à", "Destinataire").
- unit_code: MON for "mois", DAY for "jour" or "jours", C62 for "u." and anything else.
- A line discount is printed on the line itself (a "Remise" or "Rem." column, or "remise"
  under the line). Put it in that line's allowance: amount, and reason ("Remise" if none is
  printed). If it is printed as a percent, put the percent, base = quantity x unit_price, and
  amount = base x percent / 100 rounded to the cent. unit_price is the price before the
  discount, net_amount after it. A line discount never goes in allowances.
- allowances holds only discounts printed at the foot of the invoice, below the lines, each
  with the VAT rate of the base it lowers. totals.allowance_total is their sum: 0.00 when the
  foot shows none, even if lines have discounts.
- vat: one entry per rate, with its taxable base and its VAT amount, as printed.
- totals: as printed. amount_due is the printed amount due, even when it is struck through
  and another amount is written by hand next to it.
- Pen notes and stamps are never invoice data: list them in marks only."""


def ocr_request(photo: bytes) -> Request:
    """Transcribe the photo, pen marks apart."""
    return Request(
        system=OCR_SYSTEM,
        text="Transcribe this invoice.",
        images=(Image.of(photo),),
        max_tokens=3000,
    )


def extract_request(photo: bytes, transcript: str) -> Request:
    """Every field, as `ExtractedInvoice`."""
    return Request(
        system=EXTRACT_SYSTEM,
        text=f"Transcription:\n\n{transcript}\n\nExtract the invoice.",
        images=(Image.of(photo),),
        schema=json_schema(),
    )


def fields_to_read(issues: list[Issue]) -> tuple[str, ...]:
    """The top-level fields the failed checks involve, in schema order."""
    named = {field for issue in issues for field in issue.fields}
    return tuple(name for name in ExtractedInvoice.model_fields if name in named)


def retry_schema(fields: tuple[str, ...]) -> dict[str, Any]:
    """The extraction schema cut down to `fields`: the model reads only those again."""
    schema = json_schema()
    schema["properties"] = {name: schema["properties"][name] for name in fields}
    schema["required"] = list(fields)
    schema["title"] = "Correction"
    return schema


def retry_request(
    photo: bytes, transcript: str, previous: ExtractedInvoice, issues: list[Issue]
) -> Request:
    """Read again the fields the checks found wrong, and nothing else."""
    fields = fields_to_read(issues)
    current = {name: previous.model_dump()[name] for name in fields}
    failures = "\n".join(f"- {issue.message}" for issue in issues)
    text = (
        f"Transcription:\n\n{transcript}\n\n"
        f"You extracted these fields:\n{json.dumps(current, ensure_ascii=False, indent=1)}\n\n"
        f"These checks failed:\n{failures}\n\n"
        f"Look at the photo again and give {', '.join(fields)} as printed. A check can fail "
        "because a figure was misread, because a line discount was missed, or because the "
        "invoice itself is wrong: copy what is printed, never a figure you computed."
    )
    return Request(
        system=EXTRACT_SYSTEM, text=text, images=(Image.of(photo),), schema=retry_schema(fields)
    )


class ExtractionError(ValueError):
    """The model's answer is not an invoice."""


def parse_fields(text: str) -> ExtractedInvoice:
    """The answer to `extract_request`."""
    if not text.strip():
        raise ExtractionError("the model gave no answer (cut short or refused)")
    try:
        return ExtractedInvoice.model_validate_json(text)
    except ValidationError as error:
        raise ExtractionError(
            f"the answer is not an invoice: {error.error_count()} errors"
        ) from error


def merge_retry(previous: ExtractedInvoice, text: str, fields: tuple[str, ...]) -> ExtractedInvoice:
    """`previous` with the fields read again; the others are kept as they were."""
    if not text.strip():
        raise ExtractionError("the model gave no answer to the retry")
    try:
        data = json.loads(text)
        merged = previous.model_dump() | {name: data[name] for name in fields}
        return ExtractedInvoice.model_validate(merged)
    except (ValueError, KeyError, TypeError) as error:
        raise ExtractionError(f"the retry answer is not usable: {error}") from error
