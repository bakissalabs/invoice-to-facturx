from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

import pytest

from invoice_to_facturx import dataset, derive, source
from invoice_to_facturx.derive import Sample
from invoice_to_facturx.llm.providers import Reply, Request, Spec, Usage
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


# The agent ---------------------------------------------------------------------------------


@pytest.fixture(scope="session")
def truth() -> dict[str, dict[str, Any]]:
    """Ground truth entries by id."""
    return {e["id"]: e for e in dataset.load_truth()["invoices"]}


def fields_of(entry: dict[str, Any], marks: list[dict[str, str]] | None = None) -> dict[str, Any]:
    """The ground truth of an invoice in the shape the extractor returns."""
    fields = {k: v for k, v in entry["fields"].items() if k != "type_code"}
    # A line discount has the line's rate: the extractor does not repeat it.
    lines = [
        line | {"allowance": {k: v for k, v in line["allowance"].items() if k != "vat_rate"}}
        if line["allowance"]
        else line
        for line in fields["lines"]
    ]
    return fields | {"lines": lines, "marks": marks or []}


class Scripted:
    """A model whose answers are given in advance, by step: `ocr`, `extract`, `retry`."""

    spec = Spec("scripted", "qwen4")

    def __init__(self, answers: Mapping[str, list[str]]) -> None:
        self.answers = {step: list(texts) for step, texts in answers.items()}
        self.asked: list[tuple[str, Request]] = []

    def complete(self, requests: Mapping[str, Request]) -> dict[str, Reply]:
        replies: dict[str, Reply] = {}
        for step, request in requests.items():
            self.asked.append((step, request))
            replies[step] = Reply(self.answers[step].pop(0), Usage(100, 50), 0.5)
        return replies


def scripted(extract: dict[str, Any], *retries: dict[str, Any]) -> Scripted:
    return Scripted(
        {
            "ocr": ["FACTURE ...\nMARKS: none"],
            "extract": [json.dumps(extract)],
            "retry": [json.dumps(r) for r in retries],
        }
    )


class FakePA:
    """Records deposits instead of sending them."""

    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.deposits: list[tuple[bytes, str, str, str]] = []

    def deposit(self, pdf: bytes, filename: str, invoice_number: str, tracking_id: str) -> str:
        from invoice_to_facturx.pa import PAError  # noqa: PLC0415

        if self.fail:
            raise PAError("POST /v1/flows: HTTP 503")
        self.deposits.append((pdf, filename, invoice_number, tracking_id))
        return f"flow-{len(self.deposits)}"


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    return tmp_path / "var"
