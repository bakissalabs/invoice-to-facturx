from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import pytest

from conftest import Scripted
from invoice_to_facturx.llm.providers import Image, Reply, Request, Spec, Usage
from invoice_to_facturx.llm.replay import MissingReplayError, Recorded, request_key

SPEC = Spec("scripted", "qwen4", {"temperature": 0})


def _request(photo: bytes = b"jpeg", text: str = "Transcribe this invoice.") -> Request:
    return Request(system="sys", text=text, images=(Image(photo),))


def test_the_key_covers_what_shapes_an_answer() -> None:
    base = request_key(SPEC, _request())
    assert base == request_key(SPEC, _request())
    assert base != request_key(SPEC, _request(photo=b"other"))
    assert base != request_key(SPEC, _request(text="other"))
    assert base != request_key(Spec("scripted", "qwen4", {"temperature": 1}), _request())


def test_record_then_replay_then_prune(tmp_path: Path) -> None:
    live = Scripted({"a": ["first"], "b": ["second"]})
    recorder = Recorded(SPEC, "record", lambda: live, tmp_path)
    assert recorder.complete({"a": _request(b"1")})["a"].text == "first"
    assert recorder.complete({"b": _request(b"2")})["b"].text == "second"
    assert len(recorder.take_calls()) == 2
    assert recorder.calls == []
    assert sorted(p.name for p in tmp_path.iterdir()) == ["scripted.json"]

    replay = Recorded(SPEC, "replay", None, tmp_path)
    assert replay.complete({"a": _request(b"1")})["a"].text == "first"
    assert replay.calls == []
    with pytest.raises(MissingReplayError, match="never recorded"):
        replay.complete({"c": _request(b"3")})
    assert replay.prune() == 1
    assert Recorded(SPEC, "replay", None, tmp_path).complete({"a": _request(b"1")})["a"].text


def test_live_mode_records_nothing(tmp_path: Path) -> None:
    live = Scripted({"a": ["answer"]})
    Recorded(SPEC, "live", lambda: live, tmp_path).complete({"a": _request()})
    assert not (tmp_path / "scripted.json").exists()


class Batching:
    """A live provider that runs jobs itself, as the Batches API one does."""

    spec = SPEC

    def __init__(self) -> None:
        self.mapped = 0

    def complete(self, requests: Mapping[str, Request]) -> dict[str, Reply]:
        return {name: Reply("answer", Usage(1, 1), 0.0) for name in requests}

    def map[T](self, jobs: Sequence[Callable[[], T]]) -> list[T]:
        self.mapped += len(jobs)
        return [job() for job in jobs]


def test_record_runs_jobs_through_a_batching_provider_built_once(tmp_path: Path) -> None:
    built: list[Batching] = []

    def build() -> Batching:
        built.append(Batching())
        return built[-1]

    recorder = Recorded(SPEC, "record", build, tmp_path)
    assert recorder.recorded_on() is None
    jobs = [lambda n=n: recorder.complete({"a": _request(bytes([n]))})["a"].text for n in range(3)]
    assert recorder.map(jobs) == ["answer"] * 3
    assert len(built) == 1
    assert built[0].mapped == 3
    assert recorder.recorded_on() is not None

    replay = Recorded(SPEC, "replay", build, tmp_path)
    assert replay.map(jobs[:1]) == ["answer"]
    assert len(built) == 1
