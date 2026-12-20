"""Runs extractions for the API: one graph at a time, in the background, from the photo to
the review queue or the PA.

One worker thread: a local model answers one request at a time, and graphs that wait for
review cost nothing while they wait. Every answer a reviewer gives is checked here, before
the graph resumes, so a wrong answer is refused with its reason and the graph keeps waiting.
"""

from __future__ import annotations

import hashlib
import logging
import os
import sqlite3
import threading
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from langgraph.checkpoint.sqlite import SqliteSaver

from invoice_to_facturx import pa
from invoice_to_facturx.agent import graph, tools
from invoice_to_facturx.agent.checks import check
from invoice_to_facturx.agent.platform import Platform
from invoice_to_facturx.agent.schema import ExtractedInvoice
from invoice_to_facturx.agent.store import Store
from invoice_to_facturx.llm.providers import Provider
from invoice_to_facturx.llm.replay import Mode, recorded

log = logging.getLogger(__name__)


class ReviewError(ValueError):
    """An answer that cannot be applied, with the reason; nothing was changed."""


class ConflictError(RuntimeError):
    """The extraction is not in a state that allows this action."""


@dataclass(frozen=True, slots=True)
class Settings:
    """From the environment; every default runs without a model, a key or a PA."""

    data_dir: Path = Path("var")
    provider: str = "local"
    mode: Mode = "replay"
    pa_url: str | None = None
    pa_client_id: str = "test-client"
    pa_client_secret: str = "test-secret"  # noqa: S105 - reformock's documented test account
    callback_url: str | None = None

    @classmethod
    def from_env(cls) -> Settings:
        """Read `APP_DATA_DIR`, `EXTRACT_LLM`, `EXTRACT_LLM_MODE` and `PA_*`."""
        env = os.environ
        return cls(
            data_dir=Path(env.get("APP_DATA_DIR") or "var"),
            provider=env.get("EXTRACT_LLM") or "local",
            mode=cast(Mode, env.get("EXTRACT_LLM_MODE") or "replay"),
            pa_url=env.get("PA_URL") or None,
            pa_client_id=env.get("PA_CLIENT_ID") or "test-client",
            pa_client_secret=env.get("PA_CLIENT_SECRET") or "test-secret",
            callback_url=env.get("PA_CALLBACK_URL") or None,
        )


class Service:
    """The store, the compiled graph, the model and the PA, shared by every request."""

    def __init__(
        self, settings: Settings, provider: Provider | None = None,
        platform: Platform | None = None,
    ) -> None:  # fmt: skip
        self.settings = settings
        self.store = Store(settings.data_dir)
        self.provider = provider or recorded(settings.provider, settings.mode)
        if platform is None and settings.pa_url and settings.callback_url:
            client = pa.Client(settings.pa_url, settings.pa_client_id, settings.pa_client_secret)
            platform = Platform(client, self.store, settings.callback_url)
        self.platform = platform
        self._checkpoints = sqlite3.connect(
            settings.data_dir / "checkpoints.sqlite", check_same_thread=False
        )
        self.graph = graph.compile_graph(SqliteSaver(self._checkpoints))
        self.context = graph.Context(self.store, self.provider, platform)
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="graph")
        self._answers = threading.Lock()
        self._recover()

    def _recover(self) -> None:
        """Settle what a stop left half done: a graph waiting for review resumes from its
        checkpoint, but nothing runs the others again. A deposit can be retried; the rest is
        marked failed rather than left looking busy."""
        for status, after in (
            ("submitting", "submit_failed"),
            ("queued", "failed"),
            ("extracting", "failed"),
            ("generating", "failed"),
        ):
            for row in self.store.list(status, limit=10_000):
                error = f"interrupted by a restart while {status}"
                self.store.update(row["id"], status=after, error=error)
                self.store.event(row["id"], after, "system", {"error": error})

    def close(self) -> None:
        """Wait for the running graph, then close the databases."""
        self._worker.shutdown(wait=True)
        self._checkpoints.close()
        self.store.close()

    def _background(self, extraction_id: str, step: str, *args: Any) -> Future[None]:
        def task() -> None:
            try:
                if step == "run":
                    graph.run(self.graph, self.context, extraction_id)
                elif step == "resume":
                    graph.resume(self.graph, self.context, extraction_id, args[0])
                else:
                    graph.submit(self.store, self.platform, extraction_id)
            except Exception as error:  # any model, PA or file failure, recorded as one
                log.exception("extraction %s failed at %s", extraction_id, step)
                self.store.update(extraction_id, status="failed", error=str(error)[:500])
                self.store.event(extraction_id, "failed", detail={"error": str(error)[:500]})

        return self._worker.submit(task)

    def create(self, photo: bytes, source: str) -> tuple[str, Future[None]]:
        """Queue a photo; return the extraction id and the run, done when it waits or ends."""
        extraction_id = uuid.uuid4().hex[:16]
        self.store.create(
            extraction_id,
            source=source,
            photo=photo,
            photo_sha256=hashlib.sha256(photo).hexdigest(),
            provider=self.provider.spec.provider,
            model=self.provider.spec.model,
        )
        return extraction_id, self._background(extraction_id, "run")

    def check_answer(self, extraction_id: str, answer: graph.Answer) -> None:
        """Refuse an answer that cannot be applied, before anything moves."""
        row = self.store.get(extraction_id)
        if row["status"] != "review" or not graph.waiting_for_review(self.graph, extraction_id):
            raise ConflictError(f"{extraction_id} is {row['status']}, not waiting for review")
        if not answer.get("reviewer", "").strip():
            raise ReviewError("say who decides: reviewer is empty")
        if answer["action"] == "reject":
            return
        if answer["action"] == "approve":
            if row["issues"]:
                raise ReviewError(
                    "checks still fail on the fields read: correct them, or reject the invoice"
                )
            return
        try:
            fields = ExtractedInvoice.model_validate(answer.get("fields"))
        except ValueError as error:
            raise ReviewError(f"the corrected fields are not an invoice: {error}") from error
        issues = check(fields)
        if issues:
            raise ReviewError("; ".join(issue.message for issue in issues))
        # The checks cover consistency, not everything the Factur-X needs: generate it once
        # here, so a correction that cannot become one is refused while the graph still waits.
        try:
            tools.generate(fields, extraction_id)
        except Exception as error:  # any generator or XSD failure, shown to the reviewer
            raise ReviewError(f"the corrected fields do not make a Factur-X: {error}") from error

    def answer(self, extraction_id: str, answer: graph.Answer) -> Future[None]:
        """Check the answer, then resume the graph with it in the background."""
        with self._answers:
            self.check_answer(extraction_id, answer)
            # Out of `review` at once, so a second reviewer is refused instead of resuming twice.
            status = "rejected" if answer["action"] == "reject" else "generating"
            self.store.update(extraction_id, status=status)
        return self._background(extraction_id, "resume", answer)

    def resubmit(self, extraction_id: str) -> Future[None]:
        """Deposit again a Factur-X the PA did not take; a second call while it runs is refused."""
        with self._answers:
            row = self.store.get(extraction_id)
            if row["status"] != "submit_failed":
                raise ConflictError(
                    f"{extraction_id} is {row['status']}; only a failed deposit retries"
                )
            if self.platform is None:
                raise ConflictError("no PA configured (PA_URL, PA_CALLBACK_URL)")
            self.store.update(extraction_id, status="submitting")
        return self._background(extraction_id, "submit")
