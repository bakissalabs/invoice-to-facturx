"""The invoices this dataset starts from, pinned to one release of their generator.

They come from the synthetic dataset of `bakissalabs/bank-reconciliation-agent` (MIT), version
1.0.0. Its files are copied into `data/source/` unchanged and checked against the SHA-256 of
its manifest, so the same invoices can be followed from the bank statement to the Factur-X.

That repository's release `v0.1.0` carries this same manifest, byte for byte: fetch the source
from the tag. `COMMIT` stays the one the dataset was first built from, because the manifest of
the published dataset records it.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from invoice_to_facturx.models import Invoice, Line, Party, VatGroup, money

SOURCE_DIR = Path("data/source")
REPOSITORY = "https://github.com/bakissalabs/bank-reconciliation-agent"
COMMIT = "85402433d09aa6b9554c60cbc05a974f9908a736"
VERSION = "1.0.0"
MANIFEST_SHA256 = "426f495c10fbc086262eae837835cf4222954ab5bac219fa9f0f4c9c4ba4ad68"
INVOICES = "invoices.json"
MANIFEST = "manifest.json"


class SourceError(Exception):
    """The source files are not the pinned release."""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def check(directory: Path = SOURCE_DIR) -> None:
    """Fail unless `directory` holds the pinned manifest and the invoices it lists."""
    manifest_bytes = (directory / MANIFEST).read_bytes()
    if _sha256(manifest_bytes) != MANIFEST_SHA256:
        raise SourceError(f"{directory / MANIFEST} is not release {VERSION} of the source")
    manifest = json.loads(manifest_bytes)
    expected = manifest["sha256"][INVOICES]
    if _sha256((directory / INVOICES).read_bytes()) != expected:
        raise SourceError(f"{directory / INVOICES} does not match its manifest")


def descriptor() -> dict[str, str]:
    """Where the invoices come from, as written in the dataset's manifest and ground truth."""
    return {
        "repository": REPOSITORY,
        "commit": COMMIT,
        "version": VERSION,
        "manifest_sha256": MANIFEST_SHA256,
    }


def _party(data: dict[str, str]) -> Party:
    return Party(
        name=data["name"],
        siren=data["siren"],
        vat_id=data["vat_id"],
        street=data["street"],
        postcode=data["postcode"],
        city=data["city"],
        iban=data["iban"],
        country=data["country"],
    )


def _invoice(data: dict[str, Any]) -> Invoice:
    lines = tuple(
        Line(
            number=line["number"],
            description=line["description"],
            quantity=Decimal(line["quantity"]),
            unit_code=line["unit_code"],
            unit_price=money(line["unit_price"]),
            vat_rate=Decimal(line["vat_rate"]),
            net_amount=money(line["net_amount"]),
        )
        for line in data["lines"]
    )
    vat = tuple(
        VatGroup(
            rate=Decimal(group["rate"]),
            taxable_amount=money(group["taxable_amount"]),
            tax_amount=money(group["tax_amount"]),
        )
        for group in data["vat"]
    )
    invoice = Invoice(
        id=data["id"],
        number=data["number"],
        issue_date=date.fromisoformat(data["issue_date"]),
        due_date=date.fromisoformat(data["due_date"]),
        seller=_party(data["seller"]),
        buyer=_party(data["buyer"]),
        lines=lines,
        vat=vat,
        payment_terms=data["payment_terms"],
        currency=data["currency"],
    )
    totals = (invoice.tax_basis, invoice.tax_total, invoice.grand_total)
    stated = (money(data["total_net"]), money(data["total_vat"]), money(data["total_gross"]))
    if totals != stated:
        raise SourceError(f"{invoice.id}: totals {totals} differ from the source {stated}")
    return invoice


def load(directory: Path = SOURCE_DIR) -> tuple[Invoice, ...]:
    """The pinned invoices, checked first."""
    check(directory)
    data = json.loads((directory / INVOICES).read_bytes())
    return tuple(_invoice(item) for item in data["invoices"])
