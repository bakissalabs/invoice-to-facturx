from __future__ import annotations

from fastapi.testclient import TestClient

from invoice_to_facturx.api import app


def test_dataset_over_http() -> None:
    with TestClient(app) as client:
        assert client.get("/health").json() == {"status": "ok", "dataset": "1.0.0"}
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
