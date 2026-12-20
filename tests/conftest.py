from __future__ import annotations

from collections.abc import Callable

import pytest

from invoice_to_facturx import derive, source
from invoice_to_facturx.derive import Sample
from invoice_to_facturx.models import Invoice


@pytest.fixture(scope="session")
def invoices() -> tuple[Invoice, ...]:
    return source.load()


@pytest.fixture(scope="session")
def samples(invoices: tuple[Invoice, ...]) -> tuple[Sample, ...]:
    return derive.derive(invoices)


@pytest.fixture(scope="session")
def pick(samples: tuple[Sample, ...]) -> Callable[[str], Sample]:
    """The first sample with a given trap."""

    def first_with(trap: str) -> Sample:
        return next(s for s in samples if trap in s.difficulty.traps)

    return first_with
