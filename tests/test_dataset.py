from __future__ import annotations

import hashlib
import json
from decimal import Decimal

from invoice_to_facturx import dataset, derive, source, truth, validation


def test_manifest_matches_the_files_on_disk() -> None:
    manifest = dataset.load_manifest()
    assert manifest["version"] == derive.VERSION
    assert manifest["source"]["manifest_sha256"] == source.MANIFEST_SHA256
    for path, digest in manifest["sha256"].items():
        assert hashlib.sha256((dataset.DATA_DIR / path).read_bytes()).hexdigest() == digest
    assert dataset.PUBLISHED[derive.VERSION] == dataset.digest_of()


def test_ground_truth_describes_every_invoice() -> None:
    data = dataset.load_truth()
    assert set(data["noise_levels"]) == {"0", "1", "2", "3"}
    assert len(data["invoices"]) == 99
    for entry in data["invoices"]:
        difficulty = entry["difficulty"]
        assert str(difficulty["noise"]) in data["noise_levels"]
        assert difficulty["layout"] in data["layouts"]
        assert set(difficulty["traps"]) <= set(truth.TRAPS)
        kinds = {a["kind"] for a in difficulty["annotations"]}
        assert entry["review_expected"] == ("correction" in kinds)
        totals = entry["fields"]["totals"]
        assert Decimal(totals["grand_total"]) == Decimal(totals["tax_basis"]) + Decimal(
            totals["tax_total"]
        )


def test_every_factur_x_was_validated() -> None:
    data = json.loads(validation.REPORT.read_text(encoding="utf-8"))
    manifest = dataset.load_manifest()
    pdfs = {p: d for p, d in manifest["sha256"].items() if p.startswith("facturx/")}
    assert {p: f["sha256"] for p, f in data["files"].items()} == pdfs
    assert data["valid"] == data["total"] == 99
    assert all(f["pdfa"] == "PDF/A-3b" and f["xml"] == "valid" for f in data["files"].values())
