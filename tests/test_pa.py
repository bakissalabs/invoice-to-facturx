from __future__ import annotations

import base64
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from invoice_to_facturx import pa
from invoice_to_facturx.agent.platform import Platform
from invoice_to_facturx.agent.store import Store

KEY = base64.b64encode(b"k" * 32).decode()
NOW = 1_800_000_000


def cdar(number: str, code: str, stamp: str, seller: str = "551280472") -> bytes:
    """A lifecycle message as reformock writes it, cut to what is read."""
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<rsm:CrossDomainAcknowledgementAndResponse
    xmlns:rsm="urn:un:unece:uncefact:data:standard:CrossDomainAcknowledgementAndResponse:100"
    xmlns:ram="urn:un:unece:uncefact:data:standard:ReusableAggregateBusinessInformationEntity:100"
    xmlns:qdt="urn:un:unece:uncefact:data:standard:QualifiedDataType:100"
    xmlns:udt="urn:un:unece:uncefact:data:standard:UnqualifiedDataType:100">
  <rsm:ExchangedDocument>
    <ram:ID>LC-{number}-{code}</ram:ID>
    <ram:IssueDateTime>
      <udt:DateTimeString format="204">{stamp}</udt:DateTimeString>
    </ram:IssueDateTime>
    <ram:RecipientTradeParty>
      <ram:GlobalID schemeID="0002">{seller}</ram:GlobalID>
      <ram:RoleCode>SE</ram:RoleCode>
    </ram:RecipientTradeParty>
  </rsm:ExchangedDocument>
  <rsm:AcknowledgementDocument>
    <ram:ReferenceReferencedDocument>
      <ram:IssuerAssignedID>{number}</ram:IssuerAssignedID>
      <ram:TypeCode>380</ram:TypeCode>
      <ram:ProcessConditionCode>{code}</ram:ProcessConditionCode>
    </ram:ReferenceReferencedDocument>
  </rsm:AcknowledgementDocument>
</rsm:CrossDomainAcknowledgementAndResponse>
""".encode()


def test_signature_matches_reformock() -> None:
    body = b'{"flowId":"abc"}'
    # base64(HMAC-SHA-256(body + "@" + timestamp)), as reformock's signWebhook computes it.
    signature = pa.sign(body, NOW, KEY)
    assert pa.verify(body, signature, str(NOW), KEY, now=NOW)
    assert pa.verify(body, signature, str(NOW), KEY, now=NOW + 300)
    assert not pa.verify(body, signature, str(NOW), KEY, now=NOW + 301)
    assert not pa.verify(body + b" ", signature, str(NOW), KEY, now=NOW)
    assert not pa.verify(body, signature, str(NOW + 1), KEY, now=NOW)
    assert not pa.verify(body, None, str(NOW), KEY, now=NOW)
    assert not pa.verify(body, signature, "12a", KEY, now=NOW)
    other = base64.b64encode(b"o" * 32).decode()
    assert not pa.verify(body, signature, str(NOW), other, now=NOW)


def test_cdar_is_read() -> None:
    lifecycle = pa.parse_cdar(cdar("FA-1", "205", "20261220143000"))
    assert (lifecycle.invoice_number, lifecycle.code, lifecycle.name) == ("FA-1", "205", "Approved")
    assert lifecycle.at.isoformat() == "2026-12-20T14:30:00+01:00"
    with pytest.raises(pa.PAError):
        pa.parse_cdar(b"<x/>")


def test_only_a_later_status_replaces_one() -> None:
    later = pa.parse_cdar(cdar("FA-1", "203", "20261220143005"))
    same_time = pa.parse_cdar(cdar("FA-1", "204", "20261220143000"))
    known = "2026-12-20T14:30:00+01:00"
    assert pa.newer(later, None, None)
    assert pa.newer(later, "205", known)
    assert pa.newer(same_time, "203", known)
    assert not pa.newer(same_time, "205", known)


class Mock:
    """reformock's routes, as far as the client uses them."""

    def __init__(self) -> None:
        self.webhooks: list[dict[str, Any]] = []
        self.documents: dict[str, bytes] = {}
        self.deposits: list[httpx.Request] = []
        self.token = "t"
        """Changes when the PA restarts: tokens it gave before are refused."""
        self.answer: httpx.Response | None = None
        """Replaces the deposit's answer, for a PA that misbehaves."""

    def __call__(self, request: httpx.Request) -> httpx.Response:  # noqa: PLR0911 - a router
        path = request.url.path
        if path == "/oauth/token":
            assert json.loads(request.content)["client_id"] == "test-client"
            return httpx.Response(200, json={"access_token": self.token, "expires_in": 3600})
        if request.headers["authorization"] != f"Bearer {self.token}":
            return httpx.Response(401, json={"errorCode": "UNAUTHORIZED"})
        if path == "/v1/flows" and request.method == "POST":
            if self.answer is not None:
                return self.answer
            self.deposits.append(request)
            return httpx.Response(202, json={"flowId": f"flow-{len(self.deposits)}"})
        if path == "/v1/webhooks" and request.method == "GET":
            return httpx.Response(
                200, json={"count": len(self.webhooks), "webhooks": self.webhooks}
            )
        if path == "/v1/webhooks":
            hook = {"webhookId": f"w{len(self.webhooks)}", "signingKey": KEY}
            self.webhooks.append(hook | json.loads(request.content))
            return httpx.Response(201, json=hook)
        if path.startswith("/v1/flows/"):
            flow_id = path.rsplit("/", 1)[1]
            assert request.url.params["docType"] == "Original"
            return httpx.Response(200, content=self.documents[flow_id])
        return httpx.Response(404, json={"errorCode": "NOT_FOUND"})


@pytest.fixture
def mock() -> Mock:
    return Mock()


@pytest.fixture
def platform(mock: Mock, tmp_path: Path) -> Iterator[Platform]:
    client = pa.Client("http://pa", "test-client", "test-secret", httpx.MockTransport(mock))
    store = Store(tmp_path)
    yield Platform(client, store, "http://app/pa/webhook")
    store.close()


def test_deposit_subscribes_first(platform: Platform, mock: Mock) -> None:
    flow_id = platform.deposit(b"%PDF-1.7 x", "FA-1.pdf", "FA-1", "ext-1")
    assert flow_id == "flow-1"
    assert mock.webhooks[0]["callbackUrl"] == "http://app/pa/webhook"
    assert mock.webhooks[0]["flowTypes"] == ["CustomerInvoiceLC"]
    body = mock.deposits[0].content
    assert b'"flowSyntax": "Factur-X"' in body
    assert b"%PDF-1.7 x" in body
    platform.deposit(b"%PDF-1.7 y", "FA-2.pdf", "FA-2", "ext-2")
    assert len(mock.webhooks) == 1
    mock.webhooks.clear()  # the PA restarted
    platform.deposit(b"%PDF-1.7 z", "FA-3.pdf", "FA-3", "ext-3")
    assert len(mock.webhooks) == 1


def test_statuses_arrive_twice_and_out_of_order(platform: Platform, mock: Mock) -> None:
    store = platform.store
    store.create(
        "ext-1", source="upload", photo=b"\xff\xd8", photo_sha256="x", provider="p", model="m"
    )
    store.update("ext-1", invoice_number="FA-1", flow_id="flow-1", status="submitted")
    mock.documents["lc-1"] = cdar("FA-1", "202", "20261220143000")
    mock.documents["lc-2"] = cdar("FA-1", "203", "20261220143003")
    mock.documents["lc-3"] = cdar("FA-9", "202", "20261220143000")

    def deliver(flow_id: str, flow_type: str = "CustomerInvoiceLC") -> str:
        return platform.apply(json.dumps({"flowId": flow_id, "flowType": flow_type}).encode())

    assert deliver("lc-2") == "ext-1: 203 Made available"
    assert deliver("lc-1") == "ext-1: 202 Received by the platform"
    assert deliver("lc-1") == "ignored: already applied"
    assert deliver("lc-3").startswith("ignored: no invoice FA-9")
    assert deliver("x", "SupplierInvoice") == "ignored: not a lifecycle flow"
    row = store.get("ext-1")
    assert (row["pa_status_code"], row["pa_status_name"]) == ("203", "Made available")
    codes = [e.detail["code"] for e in store.events("ext-1") if e.kind == "pa_status"]
    assert codes == ["203", "202"]


def test_a_refusal_is_an_error() -> None:
    client = pa.Client(
        "http://pa", "wrong", "x", httpx.MockTransport(lambda r: httpx.Response(401))
    )
    with pytest.raises(pa.PAError, match="HTTP 401"):
        client.deposit(b"%PDF", "a.pdf", "1", "t")


def test_a_restarted_pa_gets_a_new_token(platform: Platform, mock: Mock) -> None:
    platform.deposit(b"%PDF-1.7 x", "FA-1.pdf", "FA-1", "ext-1")
    mock.token = "after-restart"
    assert platform.deposit(b"%PDF-1.7 y", "FA-2.pdf", "FA-2", "ext-2") == "flow-2"


def test_a_garbled_answer_is_a_pa_error(platform: Platform, mock: Mock) -> None:
    mock.answer = httpx.Response(200, text="<html>proxy error</html>")
    with pytest.raises(pa.PAError, match="not JSON"):
        platform.deposit(b"%PDF-1.7 x", "FA-1.pdf", "FA-1", "ext-1")
    mock.answer = httpx.Response(202, json={"status": "ok"})
    with pytest.raises(pa.PAError, match="without flowId"):
        platform.deposit(b"%PDF-1.7 x", "FA-1.pdf", "FA-1", "ext-1")


def test_two_sellers_with_one_invoice_number(platform: Platform, mock: Mock) -> None:
    store = platform.store
    for extraction_id, siren in (("ext-a", "551280472"), ("ext-b", "795239490")):
        store.create(
            extraction_id, source="upload", photo=b"", photo_sha256="", provider="p", model="m"
        )
        store.update(
            extraction_id,
            invoice_number="FA-1",
            flow_id=f"flow-{extraction_id}",
            status="submitted",
            fields={"seller": {"siren": siren}},
        )
    mock.documents["lc-a"] = cdar("FA-1", "205", "20261220143000", seller="551280472")
    flow = json.dumps({"flowId": "lc-a", "flowType": "CustomerInvoiceLC"}).encode()
    assert platform.apply(flow) == "ext-a: 205 Approved"
    assert store.get("ext-b")["pa_status_code"] is None
