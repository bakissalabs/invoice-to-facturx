"""Read-only HTTP access to the dataset: ground truth, photos and Factur-X files."""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse

from invoice_to_facturx import dataset

app = FastAPI(
    title="invoice-to-facturx",
    summary="Noisy photos of French invoices, their ground truth and validated Factur-X files.",
    version="0.1.0",
)


@cache
def _truth(directory: Path = dataset.DATA_DIR) -> dict[str, Any]:
    return dataset.load_truth(directory)


def _entry(invoice_id: str) -> dict[str, Any]:
    for entry in _truth()["invoices"]:
        if entry["id"] == invoice_id:
            return entry
    raise HTTPException(status_code=404, detail=f"no invoice {invoice_id}")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "dataset": _truth()["version"]}


@app.get("/invoices")
def invoices(
    noise: int | None = Query(default=None, ge=0, le=3),
    layout: str | None = None,
    trap: str | None = None,
) -> list[dict[str, Any]]:
    """Invoices with their difficulty, filtered by noise level, layout or trap."""
    found: list[dict[str, Any]] = []
    for entry in _truth()["invoices"]:
        difficulty = entry["difficulty"]
        if noise is not None and difficulty["noise"] != noise:
            continue
        if layout is not None and difficulty["layout"] != layout:
            continue
        if trap is not None and trap not in difficulty["traps"]:
            continue
        found.append({"id": entry["id"], "number": entry["fields"]["number"], **difficulty})
    return found


@app.get("/invoices/{invoice_id}")
def invoice(invoice_id: str) -> dict[str, Any]:
    """The ground truth of one invoice."""
    return _entry(invoice_id)


@app.get("/invoices/{invoice_id}/photo", response_class=FileResponse)
def invoice_photo(invoice_id: str) -> FileResponse:
    path = dataset.DATA_DIR / _entry(invoice_id)["files"]["photo"]
    return FileResponse(path, media_type="image/jpeg")


@app.get("/invoices/{invoice_id}/facturx", response_class=FileResponse)
def invoice_facturx(invoice_id: str) -> FileResponse:
    path = dataset.DATA_DIR / _entry(invoice_id)["files"]["facturx"]
    return FileResponse(path, media_type="application/pdf", filename=path.name)
