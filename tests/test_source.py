from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from invoice_to_facturx import source
from invoice_to_facturx.models import Invoice


def test_pinned_release_loads(invoices: tuple[Invoice, ...]) -> None:
    assert len(invoices) == 99
    assert len({i.number for i in invoices}) == 99
    assert sum(1 for i in invoices if len(i.vat) > 1) == 39


def test_tampered_invoices_are_refused(tmp_path: Path) -> None:
    shutil.copytree(source.SOURCE_DIR, tmp_path, dirs_exist_ok=True)
    path = tmp_path / source.INVOICES
    path.write_bytes(path.read_bytes().replace(b"FA-2026-0001", b"FA-2026-9999"))
    with pytest.raises(source.SourceError, match="does not match"):
        source.load(tmp_path)


def test_other_release_is_refused(tmp_path: Path) -> None:
    shutil.copytree(source.SOURCE_DIR, tmp_path, dirs_exist_ok=True)
    path = tmp_path / source.MANIFEST
    path.write_bytes(path.read_bytes().replace(b'"1.0.0"', b'"1.0.1"'))
    with pytest.raises(source.SourceError, match="not release"):
        source.check(tmp_path)
