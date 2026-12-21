from __future__ import annotations

import threading
from collections.abc import Callable

import pytest

from invoice_to_facturx.llm.batch import Gather
from invoice_to_facturx.llm.pricing import cost
from invoice_to_facturx.llm.providers import SPECS, Reply, Request, Usage


def _request(text: str) -> Request:
    return Request(system="sys", text=text)


class Batches:
    """A batch API that answers every question with its own text, and counts the batches."""

    def __init__(self, fail_on: str = "") -> None:
        self.sizes: list[int] = []
        self.fail_on = fail_on
        self.lock = threading.Lock()

    def send(self, requests: dict[str, Request]) -> dict[str, Reply]:
        with self.lock:
            self.sizes.append(len(requests))
        if any(r.text == self.fail_on for r in requests.values()):
            raise RuntimeError("batch failed")
        return {key: Reply(r.text.upper(), Usage(10, 5), 0.0) for key, r in requests.items()}


def _job(gather: Gather, name: str, steps: int) -> Callable[[], list[str]]:
    def job() -> list[str]:
        return [
            gather.complete({"step": _request(f"{name}-{n}")})["step"].text for n in range(steps)
        ]

    return job


def test_questions_asked_together_go_out_together() -> None:
    api = Batches()
    gather = Gather(api.send)
    results = gather.map([_job(gather, name, 2) for name in ("a", "b", "c")])
    assert results == [["A-0", "A-1"], ["B-0", "B-1"], ["C-0", "C-1"]]
    assert api.sizes == [3, 3]


def test_a_job_that_asks_more_gets_a_batch_of_its_own() -> None:
    api = Batches()
    gather = Gather(api.send)
    results = gather.map([_job(gather, "short", 1), _job(gather, "long", 3)])
    assert results == [["SHORT-0"], ["LONG-0", "LONG-1", "LONG-2"]]
    assert api.sizes == [2, 1, 1]


def test_a_failed_batch_fails_its_jobs_only_once_every_job_is_done() -> None:
    api = Batches(fail_on="b-1")
    gather = Gather(api.send)
    with pytest.raises(RuntimeError, match="batch failed"):
        gather.map([_job(gather, "a", 1), _job(gather, "b", 2)])
    assert api.sizes == [2, 1]


def test_outside_map_a_question_goes_alone() -> None:
    api = Batches()
    assert Gather(api.send).complete({"x": _request("q")})["x"].text == "Q"
    assert api.sizes == [1]


def test_a_batch_costs_half() -> None:
    spec = SPECS["claude"]
    standard = cost(spec, Usage(1_000_000, 100_000))
    assert standard == pytest.approx(4.0 + 2.0)
    assert cost(spec, Usage(1_000_000, 100_000, service="batch")) == pytest.approx(standard / 2)
