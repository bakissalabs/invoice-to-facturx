from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from conftest import FakePA, Scripted, fields_of, scripted
from invoice_to_facturx import dataset
from invoice_to_facturx.agent import graph
from invoice_to_facturx.agent.service import ConflictError, ReviewError, Service, Settings

Truth = dict[str, dict[str, Any]]


def _service(data_dir: Path, provider: Scripted, pa: FakePA | None = None) -> Service:
    return Service(Settings(data_dir=data_dir), provider=provider, platform=pa)  # pyright: ignore[reportArgumentType]


def _photo(entry: dict[str, Any]) -> bytes:
    return (dataset.DATA_DIR / entry["files"]["photo"]).read_bytes()


def _steps(provider: Scripted) -> list[str]:
    return [step for step, _ in provider.asked]


def test_a_clean_read_goes_straight_to_the_pa(truth: Truth, data_dir: Path) -> None:
    entry = truth["INV-004"]
    provider, pa = scripted(fields_of(entry)), FakePA()
    service = _service(data_dir, provider, pa)
    extraction_id, run = service.create(_photo(entry), "upload")
    run.result()
    row = service.store.get(extraction_id)
    assert row["status"] == "submitted"
    assert row["flow_id"] == "flow-1"
    assert _steps(provider) == ["ocr", "extract"]
    pdf, filename, number, tracking = pa.deposits[0]
    assert service.store.facturx_path(extraction_id).read_bytes() == pdf
    assert (filename, number, tracking) == ("FA-2026-0002.pdf", "FA-2026-0002", extraction_id)
    assert row["cost_usd"] == 0
    assert row["model_seconds"] == 1.0
    kinds = [event.kind for event in service.store.events(extraction_id)]
    assert kinds == ["queued", "transcribed", "checked", "generated", "submitted"]
    service.close()


def test_a_retry_reads_only_the_faulty_fields(truth: Truth, data_dir: Path) -> None:
    entry = truth["INV-002"]
    wrong = copy.deepcopy(fields_of(entry))
    wrong["lines"][2]["allowance"] = None
    provider = scripted(wrong, {"lines": fields_of(entry)["lines"]})
    service = _service(data_dir, provider, FakePA())
    extraction_id, run = service.create(_photo(entry), "upload")
    run.result()
    assert service.store.get(extraction_id)["status"] == "submitted"
    assert _steps(provider) == ["ocr", "extract", "retry"]
    retry = provider.asked[2][1]
    assert retry.schema is not None
    assert list(retry.schema["properties"]) == ["lines"]
    assert "6 x 43.41 - 0.00 = 260.46, not 221.40" in retry.text
    service.close()


def test_what_retries_do_not_fix_goes_to_review_then_to_the_pa(
    truth: Truth, data_dir: Path
) -> None:
    entry = truth["INV-004"]
    wrong = fields_of(entry) | {"iban": "FR769999967645796514310029"}
    provider = scripted(wrong, {"iban": wrong["iban"]}, {"iban": wrong["iban"]})
    pa = FakePA()
    service = _service(data_dir, provider, pa)
    extraction_id, run = service.create(_photo(entry), "upload")
    run.result()
    row = service.store.get(extraction_id)
    assert row["status"] == "review"
    assert row["retries"] == graph.MAX_RETRIES
    assert row["review_reasons"] == ["IBAN 'FR769999967645796514310029' fails its check digits"]
    assert graph.waiting_for_review(service.graph, extraction_id)

    with pytest.raises(ReviewError, match="checks still fail"):
        service.answer(extraction_id, {"action": "approve", "reviewer": "Ana"})
    with pytest.raises(ReviewError, match="reviewer is empty"):
        service.answer(extraction_id, {"action": "reject", "reviewer": " "})
    with pytest.raises(ReviewError, match="IBAN"):
        service.answer(extraction_id, {"action": "correct", "reviewer": "Ana", "fields": wrong})
    assert service.store.get(extraction_id)["status"] == "review"

    service.answer(
        extraction_id, {"action": "correct", "reviewer": "Ana", "fields": fields_of(entry)}
    ).result()
    row = service.store.get(extraction_id)
    assert row["status"] == "submitted"
    assert row["fields"]["iban"] == "FR7699999967645796514310029"
    kinds = [e.kind for e in service.store.events(extraction_id)]
    assert kinds.count("review_requested") == 1
    reviewed = [e for e in service.store.events(extraction_id) if e.kind == "reviewed"]
    assert reviewed[0].actor == "Ana"
    assert len(pa.deposits) == 1
    with pytest.raises(ConflictError, match="not waiting for review"):
        service.answer(extraction_id, {"action": "reject", "reviewer": "Ana"})
    service.close()


def test_a_handwritten_correction_waits_for_a_person(truth: Truth, data_dir: Path) -> None:
    entry = truth["INV-010"]
    fields = fields_of(entry, [{"kind": "correction", "text": "Reste dû 100,00"}])
    service = _service(data_dir, scripted(fields), FakePA())
    extraction_id, run = service.create(_photo(entry), "upload")
    run.result()
    assert service.store.get(extraction_id)["status"] == "review"
    service.answer(extraction_id, {"action": "reject", "reviewer": "Ana", "note": "dispute"})
    row = service.store.get(extraction_id)
    assert row["status"] == "rejected"
    assert not service.store.facturx_path(extraction_id).exists()
    service.close()


def test_a_correction_that_cannot_be_generated_is_refused(
    truth: Truth, data_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = truth["INV-010"]
    fields = fields_of(entry, [{"kind": "correction", "text": "100,00"}])
    service = _service(data_dir, scripted(fields), FakePA())
    extraction_id, run = service.create(_photo(entry), "upload")
    run.result()

    def broken(*_: object) -> None:
        raise ValueError("CountryID 'France' is not a code")

    monkeypatch.setattr("invoice_to_facturx.agent.tools.generate", broken)
    answer: Any = {"action": "correct", "reviewer": "Ana", "fields": fields_of(entry)}
    with pytest.raises(ReviewError, match="do not make a Factur-X: CountryID"):
        service.answer(extraction_id, answer)
    assert service.store.get(extraction_id)["status"] == "review"
    assert graph.waiting_for_review(service.graph, extraction_id)
    service.close()


def test_an_unreadable_answer_fails_the_extraction(truth: Truth, data_dir: Path) -> None:
    provider = Scripted({"ocr": ["text"], "extract": [""]})
    service = _service(data_dir, provider)
    extraction_id, run = service.create(_photo(truth["INV-004"]), "upload")
    run.result()
    row = service.store.get(extraction_id)
    assert row["status"] == "failed"
    assert "no answer" in row["error"]
    service.close()


def test_a_pa_failure_can_be_retried(truth: Truth, data_dir: Path) -> None:
    entry = truth["INV-004"]
    pa = FakePA(fail=True)
    service = _service(data_dir, scripted(fields_of(entry)), pa)
    extraction_id, run = service.create(_photo(entry), "upload")
    run.result()
    assert service.store.get(extraction_id)["status"] == "submit_failed"
    pa.fail = False
    retry = service.resubmit(extraction_id)
    with pytest.raises(ConflictError):
        service.resubmit(extraction_id)
    retry.result()
    assert len(pa.deposits) == 1
    assert service.store.get(extraction_id)["status"] == "submitted"
    with pytest.raises(ConflictError):
        service.resubmit(extraction_id)
    service.close()


def test_a_waiting_graph_survives_a_restart(truth: Truth, data_dir: Path) -> None:
    entry = truth["INV-010"]
    fields = fields_of(entry, [{"kind": "correction", "text": "100,00"}])
    first = _service(data_dir, scripted(fields), FakePA())
    extraction_id, run = first.create(_photo(entry), "upload")
    run.result()
    first.close()

    pa = FakePA()
    second = _service(data_dir, Scripted({}), pa)
    second.answer(extraction_id, {"action": "approve", "reviewer": "Ana"}).result()
    assert second.store.get(extraction_id)["status"] == "submitted"
    assert json.loads(json.dumps(pa.deposits[0][2])) == entry["fields"]["number"]
    second.close()


def test_without_a_pa_the_factur_x_is_the_end(truth: Truth, data_dir: Path) -> None:
    entry = truth["INV-004"]
    service = _service(data_dir, scripted(fields_of(entry)))
    extraction_id, run = service.create(_photo(entry), "upload")
    run.result()
    assert service.store.get(extraction_id)["status"] == "generated"
    assert service.store.facturx_path(extraction_id).read_bytes().startswith(b"%PDF-")
    service.close()


def test_a_restart_settles_what_was_running(truth: Truth, data_dir: Path) -> None:
    first = _service(data_dir, scripted(fields_of(truth["INV-004"])))
    for status in ("queued", "submitting"):
        first.store.create(
            status, source="upload", photo=b"", photo_sha256="", provider="p", model="m"
        )
        first.store.update(status, status=status)
    first.close()
    second = _service(data_dir, Scripted({}))
    assert second.store.get("queued")["status"] == "failed"
    assert second.store.get("submitting")["status"] == "submit_failed"
    assert "restart" in second.store.get("queued")["error"]
    second.close()
