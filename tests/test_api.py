from __future__ import annotations

import io
import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from conftest import FakePA
from invoice_to_facturx import dataset, derive, pa
from invoice_to_facturx.agent import graph
from invoice_to_facturx.agent.extractor import ocr_request
from invoice_to_facturx.agent.platform import Platform
from invoice_to_facturx.agent.service import Service, Settings
from invoice_to_facturx.api import app
from invoice_to_facturx.cli import openapi_text
from invoice_to_facturx.llm.replay import recorded
from test_pa import KEY, Mock, cdar


@pytest.fixture(autouse=True)
def _own_data_dir(monkeypatch: pytest.MonkeyPatch, data_dir: Path) -> None:
    """The app's own service, when a test sets none, keeps its files in the test's folder."""
    monkeypatch.setenv("APP_DATA_DIR", str(data_dir))


def test_dataset_over_http() -> None:
    with TestClient(app) as client:
        assert client.get("/health").json() == {"status": "ok", "dataset": derive.VERSION}
        listed = client.get("/invoices").json()
        assert len(listed) == 99
        hard = client.get("/invoices", params={"noise": 3}).json()
        assert hard
        assert all(item["noise"] == 3 for item in hard)
        corrected = client.get("/invoices", params={"trap": "handwritten_correction"}).json()
        assert all("handwritten_correction" in item["traps"] for item in corrected)

        first = listed[0]["id"]
        entry = client.get(f"/invoices/{first}").json()
        assert entry["fields"]["number"] == listed[0]["number"]
        photo = client.get(f"/invoices/{first}/photo")
        assert photo.headers["content-type"] == "image/jpeg"
        assert photo.content[:2] == b"\xff\xd8"
        pdf = client.get(f"/invoices/{first}/facturx")
        assert pdf.content.startswith(b"%PDF-1.7")

        assert client.get("/invoices/INV-999").status_code == 404
        assert client.get("/invoices", params={"noise": 4}).status_code == 422


# Extractions, on the recorded answers of the local model -----------------------------------


@pytest.fixture
def service(data_dir: Path) -> Service:
    """Deposits go to a fake PA: the graph uses `context.pa`, the webhook `platform` (none)."""
    svc = Service(Settings(data_dir=data_dir), provider=recorded("local", "replay"))
    svc.context = graph.Context(svc.store, svc.provider, FakePA())
    app.state.service = svc
    return svc


def _until_settled(client: TestClient, extraction_id: str) -> dict[str, Any]:
    for _ in range(200):
        body = client.get(f"/extractions/{extraction_id}").json()
        if body["status"] not in {"queued", "extracting", "generating", "submitting"}:
            return body
        time.sleep(0.05)
    raise AssertionError(f"{extraction_id} never settled")


def test_a_clean_photo_reaches_the_pa(service: Service) -> None:
    photo = (dataset.DATA_DIR / "photos" / "INV-003.jpg").read_bytes()
    with TestClient(app) as client:
        created = client.post("/extractions", files={"photo": ("a.jpg", photo, "image/jpeg")})
        assert created.status_code == 202
        body = _until_settled(client, created.json()["id"])
        assert body["status"] == "submitted"
        assert (
            body["fields"]["number"] == client.get("/invoices/INV-003").json()["fields"]["number"]
        )
        assert body["issues"] == []
        assert body["flow_id"] == "flow-1"
        assert body["source"] == "upload"
        pdf = client.get(body["facturx_url"])
        assert pdf.content.startswith(b"%PDF-1.7")
        assert client.get(body["photo_url"]).content == photo
        listed = client.get("/extractions").json()
        assert [item["id"] for item in listed] == [body["id"]]


def test_a_handwritten_correction_waits_in_the_queue(service: Service) -> None:
    with TestClient(app) as client:
        created = client.post("/extractions", data={"dataset_id": "INV-010"})
        extraction_id = created.json()["id"]
        body = _until_settled(client, extraction_id)
        assert body["status"] == "review"
        assert any("handwritten correction" in r for r in body["review_reasons"])
        assert client.get(f"/extractions/{extraction_id}/facturx").status_code == 404
        queue = client.get("/extractions", params={"status": "review"}).json()
        assert [item["id"] for item in queue] == [extraction_id]

        wrong = body["fields"] | {"iban": "FR00"}
        refused = client.post(
            f"/extractions/{extraction_id}/review",
            json={"action": "correct", "reviewer": "Ana", "fields": wrong},
        )
        assert refused.status_code == 422
        assert "IBAN" in refused.json()["detail"]
        approved = client.post(
            f"/extractions/{extraction_id}/review", json={"action": "approve", "reviewer": "Ana"}
        )
        assert approved.status_code == 202
        assert _until_settled(client, extraction_id)["status"] == "submitted"
        again = client.post(
            f"/extractions/{extraction_id}/review", json={"action": "reject", "reviewer": "Ana"}
        )
        assert again.status_code == 409


def test_bad_requests(service: Service) -> None:
    with TestClient(app) as client:
        assert client.post("/extractions").status_code == 422
        text = client.post("/extractions", files={"photo": ("a.txt", b"hi", "text/plain")})
        assert text.status_code == 415
        assert client.post("/extractions", data={"dataset_id": "INV-999"}).status_code == 404
        assert client.get("/extractions/nope").status_code == 404
        assert client.get("/extractions", params={"status": "lost"}).status_code == 422
        assert client.post("/pa/webhook", content=b"{}").status_code == 404


def test_webhook_signature(data_dir: Path) -> None:
    mock = Mock()
    client_pa = pa.Client("http://pa", "test-client", "test-secret", httpx.MockTransport(mock))
    svc = Service(Settings(data_dir=data_dir), provider=recorded("local", "replay"))
    svc.platform = Platform(client_pa, svc.store, "http://app/pa/webhook")
    app.state.service = svc
    svc.store.create("e1", source="upload", photo=b"x", photo_sha256="x", provider="p", model="m")
    svc.store.update("e1", invoice_number="FA-1", flow_id="flow-1", status="submitted")
    mock.documents["lc-1"] = cdar("FA-1", "212", "20261220143000")
    with TestClient(app) as client:  # subscribes at start
        body = json.dumps({"flowId": "lc-1", "flowType": "CustomerInvoiceLC"}).encode()
        stamp = str(int(time.time()))
        headers = {"Afnor-Signature": pa.sign(body, int(stamp), KEY)}
        stale = client.post("/pa/webhook", content=body, headers=headers)
        assert stale.status_code == 401
        headers["Afnor-Signature-Timestamp"] = stamp
        assert client.post("/pa/webhook", content=body + b" ", headers=headers).status_code == 401
        assert client.post("/pa/webhook", content=body, headers=headers).status_code == 204
        status = client.get("/extractions/e1").json()["pa_status"]
        assert (status["code"], status["name"]) == ("212", "Cashed")


def test_the_published_contract_matches_the_code() -> None:
    published = json.loads(Path("openapi.json").read_text(encoding="utf-8"))
    assert published == json.loads(openapi_text()), "run `make openapi` if the change is meant"


def test_a_png_photo_keeps_its_media_type(service: Service) -> None:
    buffer = io.BytesIO()
    Image.new("RGB", (8, 8), "white").save(buffer, "PNG")
    png = buffer.getvalue()
    assert ocr_request(png).images[0].media_type == "image/png"
    with TestClient(app) as client:
        created = client.post("/extractions", files={"photo": ("a.png", png, "image/png")})
        photo = client.get(created.json()["photo_url"])
        assert photo.headers["content-type"] == "image/png"
        assert photo.content == png
        _until_settled(client, created.json()["id"])
