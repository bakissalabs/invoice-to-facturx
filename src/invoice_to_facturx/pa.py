"""A certified e-invoicing platform (PA) through the AFNOR XP Z12-013 Flow Service API.

Tested against reformock, which simulates one. The flow:

1. `POST /v1/flows` deposits the Factur-X (multipart `file` and `flowInfo`);
2. the PA issues lifecycle flows (`CustomerInvoiceLC`, CDAR syntax) as the invoice moves on:
   201 issued by the platform, 202 received, ... 212 cashed, or 210 refused, 213 rejected;
3. each new flow is POSTed to the webhook subscribed with `POST /v1/webhooks`, signed
   `base64(HMAC-SHA-256(body + "@" + timestamp))` with the key returned at subscription;
4. the receiver checks the signature and the timestamp, downloads the CDAR and reads which
   invoice it is about (`IssuerAssignedID`) and its status (`ProcessConditionCode`).

A webhook can arrive twice and out of order: a status only replaces an older one.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from zoneinfo import ZoneInfo

import httpx
from lxml import etree

STATUSES = {
    "200": "Deposited",
    "201": "Issued by the platform",
    "202": "Received by the platform",
    "203": "Made available",
    "204": "Taken over",
    "205": "Approved",
    "206": "Partly approved",
    "207": "Disputed",
    "208": "Suspended",
    "209": "Completed",
    "210": "Refused",
    "211": "Payment sent",
    "212": "Cashed",
    "213": "Rejected",
}
"""XP Z12-013 lifecycle statuses (BR-FR-CDV-CL-06), in English."""

FINAL = {"210", "212", "213"}
"""Nothing comes after these."""

TOLERANCE_SECONDS = 300
"""A signed webhook older or newer than this is refused: an intercepted one cannot be replayed."""

RAM = "urn:un:unece:uncefact:data:standard:ReusableAggregateBusinessInformationEntity:100"
UDT = "urn:un:unece:uncefact:data:standard:UnqualifiedDataType:100"
PARIS = ZoneInfo("Europe/Paris")


class PAError(RuntimeError):
    """The PA refused a request or could not be reached."""


@dataclass(frozen=True, slots=True)
class Subscription:
    """Our webhook on the PA, and the key it signs deliveries with."""

    webhook_id: str
    signing_key: str


@dataclass(frozen=True, slots=True)
class Lifecycle:
    """One status of one invoice, read from a CDAR."""

    invoice_number: str
    code: str
    at: datetime
    seller_siren: str | None = None
    """The SIREN of the invoice's seller, when the message names it."""

    @property
    def name(self) -> str:
        """The status in words."""
        return STATUSES.get(self.code, f"Status {self.code}")


def sign(payload: bytes, timestamp: int, signing_key: str) -> str:
    """The `Afnor-Signature` of a webhook body."""
    key = base64.b64decode(signing_key)
    digest = hmac.new(key, payload + b"@" + str(timestamp).encode(), hashlib.sha256).digest()
    return base64.b64encode(digest).decode()


def verify(
    payload: bytes, signature: str | None, timestamp: str | None, signing_key: str,
    now: float | None = None,
) -> bool:  # fmt: skip
    """The signature is the PA's and the timestamp within `TOLERANCE_SECONDS` of now."""
    if not signature or not timestamp or not timestamp.isdigit():
        return False
    moment = time.time() if now is None else now
    if abs(moment - int(timestamp)) > TOLERANCE_SECONDS:
        return False
    expected = sign(payload, int(timestamp), signing_key)
    return hmac.compare_digest(expected.encode(), signature.encode())


def parse_cdar(xml: bytes) -> Lifecycle:
    """The invoice and the status a CDAR lifecycle message carries."""
    root = etree.fromstring(xml, parser=etree.XMLParser(resolve_entities=False, no_network=True))
    ns = {"ram": RAM, "udt": UDT}
    reference = root.find(".//ram:ReferenceReferencedDocument", ns)
    stamp = root.findtext(".//{*}ExchangedDocument/ram:IssueDateTime/udt:DateTimeString", None, ns)
    if reference is None or stamp is None:
        raise PAError("not a lifecycle message: no referenced invoice or no date")
    number = reference.findtext("ram:IssuerAssignedID", None, ns)
    code = reference.findtext("ram:ProcessConditionCode", None, ns)
    if not number or not code:
        raise PAError("lifecycle message without invoice number or status")
    # Format 204: YYYYMMDDHHMMSS, local time in France.
    at = datetime.strptime(stamp.strip(), "%Y%m%d%H%M%S").replace(tzinfo=PARIS)
    seller = root.findtext(".//{*}ExchangedDocument/ram:RecipientTradeParty/ram:GlobalID", None, ns)
    return Lifecycle(number.strip(), code.strip(), at, (seller or "").strip() or None)


def newer(candidate: Lifecycle, current_code: str | None, current_at: str | None) -> bool:
    """Whether `candidate` replaces the status recorded: later, or as late and further on."""
    if current_code is None or current_at is None:
        return True
    known = datetime.fromisoformat(current_at)
    if candidate.at != known:
        return candidate.at > known
    return int(candidate.code) > int(current_code)


def _json(response: httpx.Response) -> dict[str, Any]:
    """A JSON object answer; anything else (a proxy's HTML page) is the PA failing."""
    try:
        body = response.json()
    except ValueError as error:
        raise PAError(f"{response.request.url}: answer is not JSON") from error
    if not isinstance(body, dict):
        raise PAError(f"{response.request.url}: answer is not a JSON object")
    return cast(dict[str, Any], body)


def _field(body: dict[str, Any], name: str) -> Any:
    if name not in body:
        raise PAError(f"answer without {name}")
    return body[name]


class Client:
    """OAuth2 client credentials, then the Flow Service routes."""

    def __init__(
        self, base_url: str, client_id: str, client_secret: str,
        transport: httpx.BaseTransport | None = None,
    ) -> None:  # fmt: skip
        self.http = httpx.Client(base_url=base_url, timeout=30, transport=transport)
        self.client_id = client_id
        self.client_secret = client_secret
        self._token: str | None = None
        self._expires = 0.0

    def _auth(self) -> dict[str, str]:
        if self._token is None or time.monotonic() > self._expires:
            response = self._send(
                "POST",
                "/oauth/token",
                json={
                    "grant_type": "client_credentials",
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                },
                auth=False,
            )
            body = _json(response)
            try:
                self._token = str(body["access_token"])
                self._expires = time.monotonic() + int(body.get("expires_in", 3600)) - 60
            except (KeyError, TypeError, ValueError) as error:
                raise PAError(f"token answer without a usable token: {error}") from error
        return {"Authorization": f"Bearer {self._token}"}

    def _send(self, method: str, url: str, *, auth: bool = True, **kwargs: Any) -> httpx.Response:
        headers = self._auth() if auth else {}
        try:
            response = self.http.request(method, url, headers=headers, **kwargs)
            if response.status_code == 401 and auth:
                # A PA that restarted forgot the token before it expired: get a new one, once.
                self._token = None
                response = self.http.request(method, url, headers=self._auth(), **kwargs)
        except httpx.HTTPError as error:
            raise PAError(f"{method} {url}: {error}") from error
        if response.status_code >= 400:
            raise PAError(f"{method} {url}: HTTP {response.status_code} {response.text[:300]}")
        return response

    def deposit(self, pdf: bytes, filename: str, invoice_number: str, tracking_id: str) -> str:
        """Deposit a Factur-X; return its flow id."""
        flow_info = {
            "name": filename,
            "flowSyntax": "Factur-X",
            "trackingId": tracking_id,
            "sha256": hashlib.sha256(pdf).hexdigest(),
        }
        response = self._send(
            "POST",
            "/v1/flows",
            files={"file": (filename, pdf, "application/pdf")},
            data={
                "flowInfo": json.dumps(flow_info),
                # Read by reformock, which does not open the PDF to find the invoice number; a
                # real PA reads it from the attached XML and ignores this field.
                "invoiceNumber": invoice_number,
            },
        )
        return str(_field(_json(response), "flowId"))

    def webhooks(self) -> list[dict[str, Any]]:
        """The webhooks this account has on the PA."""
        body = _json(self._send("GET", "/v1/webhooks"))
        return cast(list[dict[str, Any]], body.get("webhooks", []))

    def subscribe(self, callback_url: str) -> Subscription:
        """Lifecycle flows of the invoices this account issues, POSTed to `callback_url`."""
        body = _json(
            self._send(
                "POST",
                "/v1/webhooks",
                json={
                    "callbackUrl": callback_url,
                    "flowTypes": ["CustomerInvoiceLC"],
                    "flowDirection": "In",
                },
            )
        )
        return Subscription(str(_field(body, "webhookId")), str(_field(body, "signingKey")))

    def flow_document(self, flow_id: str) -> bytes:
        """The original document of a flow: the CDAR of a lifecycle flow."""
        return self._send("GET", f"/v1/flows/{flow_id}", params={"docType": "Original"}).content
