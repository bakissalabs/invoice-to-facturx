from __future__ import annotations

import asyncio
import base64
from typing import Any

import pytest

from conftest import fields_of
from invoice_to_facturx.mcp_server import server

Truth = dict[str, dict[str, Any]]


def _call(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    result: Any = asyncio.run(server.call_tool(name, arguments))
    content: dict[str, Any] | None = result.structured_content
    assert content is not None
    return content


def test_tools_are_listed() -> None:
    tools = asyncio.run(server.list_tools())
    assert sorted(t.name for t in tools) == [
        "generate_facturx",
        "submit_facturx",
        "validate_invoice",
    ]


def test_validate_then_generate(truth: Truth) -> None:
    fields = fields_of(truth["INV-009"])
    assert _call("validate_invoice", {"fields": fields}) == {"valid": True, "issues": []}
    generated = _call("generate_facturx", {"fields": fields, "invoice_id": "INV-009"})
    assert generated["generated"] is True
    assert base64.b64decode(generated["pdf_base64"]).startswith(b"%PDF-1.7")

    wrong = fields | {"iban": "FR00"}
    assert _call("validate_invoice", {"fields": wrong})["valid"] is False
    assert _call("generate_facturx", {"fields": wrong})["generated"] is False


def test_submit_refuses_what_is_not_a_pdf() -> None:
    answer = _call(
        "submit_facturx",
        {
            "pdf_base64": base64.b64encode(b"hello").decode(),
            "invoice_number": "1",
            "tracking_id": "t",
        },
    )
    assert answer == {"submitted": False, "error": "not a PDF"}


def test_submit_answers_every_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    args = {"invoice_number": "1", "tracking_id": "t"}
    answer = _call("submit_facturx", {"pdf_base64": "not base64!", **args})
    assert answer == {"submitted": False, "error": "pdf_base64 is not base64"}
    monkeypatch.delenv("PA_URL", raising=False)
    pdf = base64.b64encode(b"%PDF-1.7 x").decode()
    answer = _call("submit_facturx", {"pdf_base64": pdf, **args})
    assert answer["submitted"] is False
    assert "PA_URL" in answer["error"]
