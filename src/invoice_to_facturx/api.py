"""HTTP API: send a photo, follow its extraction, review the doubtful ones, get the Factur-X
and its status on the PA. Also serves the dataset and the review front.

The contract is `openapi.json` at the root of the repository; a test fails when the code no
longer matches it, so a client generated from it keeps working.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import asdict
from functools import cache
from importlib.metadata import version
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from invoice_to_facturx import dataset, pa
from invoice_to_facturx.agent.platform import Platform
from invoice_to_facturx.agent.schema import ExtractedInvoice
from invoice_to_facturx.agent.service import ConflictError, ReviewError, Service, Settings
from invoice_to_facturx.agent.store import STATUSES, NotFoundError, Status
from invoice_to_facturx.llm.providers import PNG_SIGNATURE, photo_media_type

log = logging.getLogger(__name__)

MAX_PHOTO_BYTES = 15 * 1024 * 1024
PHOTO_TYPES = {"image/jpeg", "image/png"}
WEB_DIR = Path("web/dist")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    # A test sets its own service before starting the app.
    """Open the service and subscribe to the PA at start; close the service at the end."""
    service: Service = getattr(app.state, "service", None) or Service(Settings.from_env())
    app.state.service = service
    if service.platform is not None:
        try:
            service.platform.ensure_subscription()
        except pa.PAError as error:  # the PA may start later: deposits subscribe again
            log.warning("PA webhook not subscribed yet: %s", error)
    yield
    service.close()
    del app.state.service


app = FastAPI(
    title="invoice-to-facturx",
    summary="Photos of French invoices in, validated Factur-X deposited on a PA out.",
    version=version("invoice-to-facturx"),
    lifespan=lifespan,
)


def service(request: Request) -> Service:
    """The shared service, for dependency injection."""
    return request.app.state.service


Svc = Annotated[Service, Depends(service)]


# Contract ------------------------------------------------------------------------------------


class IssueOut(BaseModel):
    """A failed check: what is wrong, and the fields it involves."""

    code: str
    fields: list[str]
    message: str


class PAStatus(BaseModel):
    """The last lifecycle status the PA sent for the invoice (XP Z12-013, BR-FR-CDV-CL-06)."""

    code: str = Field(examples=["205"])
    name: str = Field(examples=["Approved"])
    at: str


class EventOut(BaseModel):
    """One step of an extraction's journal, and who took it: system, agent, pa or a reviewer."""

    at: str
    kind: str
    actor: str
    detail: dict[str, Any]


class ExtractionSummary(BaseModel):
    """One extraction, as listed."""

    id: str
    created_at: str
    updated_at: str
    source: str
    status: Status
    invoice_number: str | None
    seller_name: str | None
    grand_total: str | None
    review_reasons: list[str]
    pa_status: PAStatus | None


class Extraction(ExtractionSummary):
    """One extraction in full: what was read, what failed, what happened."""

    provider: str
    model: str
    fields: ExtractedInvoice | None
    issues: list[IssueOut]
    retries: int
    cost_usd: float
    model_seconds: float
    flow_id: str | None
    error: str | None
    photo_url: str
    facturx_url: str | None
    events: list[EventOut]


class ReviewAnswer(BaseModel):
    """A reviewer's decision. `correct` carries the whole invoice as the reviewer reads it."""

    action: Literal["approve", "correct", "reject"]
    reviewer: str = Field(min_length=1, max_length=120)
    fields: ExtractedInvoice | None = None
    note: str = Field(default="", max_length=1000)


def _pa_status(row: dict[str, Any]) -> PAStatus | None:
    if row["pa_status_code"] is None:
        return None
    return PAStatus(code=row["pa_status_code"], name=row["pa_status_name"], at=row["pa_status_at"])


def _summary(row: dict[str, Any]) -> dict[str, Any]:
    fields: dict[str, Any] = row["fields"] or {}
    seller: dict[str, Any] = fields.get("seller", {})
    totals: dict[str, Any] = fields.get("totals", {})
    return {
        "id": row["id"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "source": row["source"],
        "status": row["status"],
        "invoice_number": row["invoice_number"],
        "seller_name": seller.get("name"),
        "grand_total": totals.get("grand_total"),
        "review_reasons": row["review_reasons"],
        "pa_status": _pa_status(row),
    }


def _detail(svc: Service, row: dict[str, Any]) -> Extraction:
    return Extraction(
        **_summary(row),
        provider=row["provider"],
        model=row["model"],
        fields=row["fields"],
        issues=[IssueOut(**i) for i in row["issues"]],
        retries=row["retries"],
        cost_usd=round(row["cost_usd"], 6),
        model_seconds=round(row["model_seconds"], 2),
        flow_id=row["flow_id"],
        error=row["error"],
        photo_url=f"/extractions/{row['id']}/photo",
        facturx_url=f"/extractions/{row['id']}/facturx" if row["facturx_sha256"] else None,
        events=[EventOut(**asdict(e)) for e in svc.store.events(row["id"])],
    )


def _row(svc: Service, extraction_id: str) -> dict[str, Any]:
    try:
        return svc.store.get(extraction_id)
    except NotFoundError:
        raise HTTPException(status_code=404, detail=f"no extraction {extraction_id}") from None


# Extractions ---------------------------------------------------------------------------------


@app.post("/extractions", status_code=202, response_model=Extraction)
async def create_extraction(
    svc: Svc,
    photo: Annotated[UploadFile | None, File(description="JPEG or PNG of one invoice")] = None,
    dataset_id: Annotated[
        str | None, Form(description="Or an invoice of the dataset, e.g. INV-001")
    ] = None,
) -> Extraction:
    """Queue a photo for extraction. Poll the extraction until its status stops moving."""
    if (photo is None) == (dataset_id is None):
        raise HTTPException(status_code=422, detail="send either photo or dataset_id")
    if photo is not None:
        if photo.content_type not in PHOTO_TYPES:
            raise HTTPException(status_code=415, detail="photo must be JPEG or PNG")
        data = await photo.read(MAX_PHOTO_BYTES + 1)
        if len(data) > MAX_PHOTO_BYTES or not data:
            raise HTTPException(status_code=413, detail="photo must be 1 byte to 15 MB")
        source = "upload"
    else:
        entry = _entry(dataset_id or "")
        data = (dataset.DATA_DIR / entry["files"]["photo"]).read_bytes()
        source = f"dataset:{entry['id']}"
    extraction_id, _ = svc.create(data, source)
    return _detail(svc, svc.store.get(extraction_id))


@app.get("/extractions", response_model=list[ExtractionSummary])
def list_extractions(
    svc: Svc,
    status: Annotated[Status | None, Query(description=f"one of {', '.join(STATUSES)}")] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> list[dict[str, Any]]:
    """Most recent first. `status=review` is the review queue."""
    return [_summary(row) for row in svc.store.list(status, limit)]


@app.get("/extractions/{extraction_id}", response_model=Extraction)
def get_extraction(svc: Svc, extraction_id: str) -> Extraction:
    """One extraction in full: fields read, failed checks, journal, PA status."""
    return _detail(svc, _row(svc, extraction_id))


@app.get("/extractions/{extraction_id}/photo", response_class=FileResponse)
def extraction_photo(svc: Svc, extraction_id: str) -> FileResponse:
    """The photo as it was sent, JPEG or PNG."""
    _row(svc, extraction_id)
    path = svc.store.photo_path(extraction_id)
    with path.open("rb") as file:
        media_type = photo_media_type(file.read(len(PNG_SIGNATURE)))
    return FileResponse(path, media_type=media_type)


@app.get("/extractions/{extraction_id}/facturx", response_class=FileResponse)
def extraction_facturx(svc: Svc, extraction_id: str) -> FileResponse:
    """The generated Factur-X, once the invoice passed its checks or its review."""
    row = _row(svc, extraction_id)
    if not row["facturx_sha256"]:
        raise HTTPException(status_code=404, detail=f"{extraction_id} has no Factur-X yet")
    filename = f"{row['invoice_number'] or extraction_id}.pdf".replace("/", "-")
    return FileResponse(
        svc.store.facturx_path(extraction_id), media_type="application/pdf", filename=filename
    )


@app.post("/extractions/{extraction_id}/review", status_code=202, response_model=Extraction)
def review_extraction(svc: Svc, extraction_id: str, answer: ReviewAnswer) -> Extraction:
    """Approve, correct or reject an extraction waiting for review. A correction must pass
    every check; approval is refused while a check fails."""
    _row(svc, extraction_id)
    payload: dict[str, Any] = {
        "action": answer.action,
        "reviewer": answer.reviewer.strip(),
        "note": answer.note,
    }
    if answer.fields is not None:
        payload["fields"] = answer.fields.model_dump()
    try:
        svc.answer(extraction_id, payload)  # pyright: ignore[reportArgumentType]
    except ConflictError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except ReviewError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return _detail(svc, svc.store.get(extraction_id))


@app.post("/extractions/{extraction_id}/submit", status_code=202, response_model=Extraction)
def resubmit_extraction(svc: Svc, extraction_id: str) -> Extraction:
    """Deposit again a Factur-X the PA refused or could not receive."""
    _row(svc, extraction_id)
    try:
        svc.resubmit(extraction_id)
    except ConflictError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    return _detail(svc, svc.store.get(extraction_id))


@app.post("/pa/webhook", status_code=204, include_in_schema=False)
async def pa_webhook(svc: Svc, request: Request) -> Response:
    """Lifecycle flows from the PA, signed. Called by the PA, not by clients."""
    platform = svc.platform
    if platform is None:
        raise HTTPException(status_code=404, detail="no PA configured")
    body = await request.body()
    # Fetching the CDAR from the PA and writing SQLite block: off the event loop.
    return await run_in_threadpool(_apply_webhook, platform, request, body)


def _apply_webhook(platform: Platform, request: Request, body: bytes) -> Response:
    signature = request.headers.get("afnor-signature")
    timestamp = request.headers.get("afnor-signature-timestamp")
    if not platform.verify(body, signature, timestamp):
        raise HTTPException(status_code=401, detail="bad or stale signature")
    try:
        log.info("PA webhook: %s", platform.apply(body))
    except (pa.PAError, ValueError) as error:
        # A 5xx makes the PA deliver again later.
        log.warning("PA webhook not applied: %s", error)
        raise HTTPException(status_code=502, detail="could not apply the lifecycle flow") from error
    return Response(status_code=204)


# Dataset -------------------------------------------------------------------------------------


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
    """Liveness, and the version of the dataset served."""
    return {"status": "ok", "dataset": _truth()["version"]}


@app.get("/invoices")
def invoices(
    noise: int | None = Query(default=None, ge=0, le=3),
    layout: str | None = None,
    trap: str | None = None,
) -> list[dict[str, Any]]:
    """Invoices of the dataset with their difficulty, filtered by noise level, layout or trap."""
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
    """The ground truth of one invoice of the dataset."""
    return _entry(invoice_id)


@app.get("/invoices/{invoice_id}/photo", response_class=FileResponse)
def invoice_photo(invoice_id: str) -> FileResponse:
    """The noisy photo of one invoice of the dataset, JPEG."""
    path = dataset.DATA_DIR / _entry(invoice_id)["files"]["photo"]
    return FileResponse(path, media_type="image/jpeg")


@app.get("/invoices/{invoice_id}/facturx", response_class=FileResponse)
def invoice_facturx(invoice_id: str) -> FileResponse:
    """The reference Factur-X of one invoice of the dataset."""
    path = dataset.DATA_DIR / _entry(invoice_id)["files"]["facturx"]
    return FileResponse(path, media_type="application/pdf", filename=path.name)


# The review front, built by `make web`; mounted last so it never shadows a route.
if WEB_DIR.is_dir():
    app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
