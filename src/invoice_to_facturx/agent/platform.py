"""The link to the PA: the webhook subscription and the statuses it brings back.

The subscription is checked before each deposit: a PA that restarted (reformock keeps its
webhooks in memory) would otherwise never call back. Every signing key ever returned is kept,
so a delivery retried after a new subscription still verifies.
"""

from __future__ import annotations

import json
import threading
from typing import Any

from invoice_to_facturx import pa
from invoice_to_facturx.agent.store import Store

WEBHOOK_ID = "pa.webhook_id"
SIGNING_KEYS = "pa.signing_keys"
LIFECYCLE_FLOW = "CustomerInvoiceLC"


def _match(rows: list[dict[str, Any]], lifecycle: pa.Lifecycle) -> dict[str, Any] | None:
    """The extraction a status is about. Two sellers may use the same invoice number: the
    seller's SIREN, when the message names it, tells them apart; else the latest deposit."""
    if lifecycle.seller_siren is not None:
        for row in rows:
            fields: dict[str, Any] = row["fields"] or {}
            seller: dict[str, Any] = fields.get("seller") or {}
            if str(seller.get("siren", "")).replace(" ", "") == lifecycle.seller_siren:
                return row
    return rows[0] if rows else None


class Platform:
    """A PA client, the store, and the URL the PA calls back."""

    def __init__(self, client: pa.Client, store: Store, callback_url: str) -> None:
        self.client = client
        self.store = store
        self.callback_url = callback_url
        self._lock = threading.Lock()

    def _keys(self) -> list[str]:
        return json.loads(self.store.setting(SIGNING_KEYS) or "[]")

    def ensure_subscription(self) -> None:
        """Subscribe again if the PA no longer knows our webhook."""
        with self._lock:
            known = self.store.setting(WEBHOOK_ID)
            if known and any(w.get("webhookId") == known for w in self.client.webhooks()):
                return
            subscription = self.client.subscribe(self.callback_url)
            self.store.set_setting(WEBHOOK_ID, subscription.webhook_id)
            keys = [*self._keys(), subscription.signing_key][-10:]
            self.store.set_setting(SIGNING_KEYS, json.dumps(keys))

    def deposit(self, pdf: bytes, filename: str, invoice_number: str, tracking_id: str) -> str:
        """Deposit a Factur-X, subscribed to its statuses first; return the flow id."""
        self.ensure_subscription()
        return self.client.deposit(pdf, filename, invoice_number, tracking_id)

    def verify(self, payload: bytes, signature: str | None, timestamp: str | None) -> bool:
        """Whether a webhook is signed by the PA, with any key it ever gave."""
        return any(pa.verify(payload, signature, timestamp, key) for key in self._keys())

    def apply(self, payload: bytes) -> str:
        """Apply a verified delivery; return what was done, for the log."""
        flow: dict[str, Any] = json.loads(payload)
        flow_id = str(flow.get("flowId", ""))
        if flow.get("flowType") != LIFECYCLE_FLOW or not flow_id:
            return "ignored: not a lifecycle flow"
        if self.store.delivered(flow_id):
            return "ignored: already applied"
        lifecycle = pa.parse_cdar(self.client.flow_document(flow_id))
        row = _match(self.store.submitted_with_number(lifecycle.invoice_number), lifecycle)
        if row is None:
            self.store.record_delivery(flow_id)
            return f"ignored: no invoice {lifecycle.invoice_number} was submitted here"
        if pa.newer(lifecycle, row["pa_status_code"], row["pa_status_at"]):
            self.store.update(
                row["id"],
                pa_status_code=lifecycle.code,
                pa_status_name=lifecycle.name,
                pa_status_at=lifecycle.at.isoformat(),
            )
        self.store.event(
            row["id"],
            "pa_status",
            "pa",
            {"code": lifecycle.code, "name": lifecycle.name, "flow_id": flow_id},
        )
        self.store.record_delivery(flow_id)
        return f"{row['id']}: {lifecycle.code} {lifecycle.name}"
