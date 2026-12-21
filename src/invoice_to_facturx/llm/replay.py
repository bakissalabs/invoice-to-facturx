"""Recorded model answers, so that tests, `make check` and the demo run without a model or a key.

An answer is keyed by the hash of everything that shapes it: provider, model, parameters,
instructions, schema, text and the SHA-256 of each image. Change any of them and the recording
no longer applies: replay fails loudly instead of scoring stale answers.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

from invoice_to_facturx.llm.providers import (
    SPECS,
    Provider,
    Reply,
    Request,
    Spec,
    Usage,
    live_provider,
)

type Mode = Literal["replay", "record", "live"]
MODES: tuple[Mode, ...] = ("replay", "record", "live")

REPLAY_DIR = Path("replays")


class MissingReplayError(LookupError):
    """Replay was asked for a request that was never recorded."""


@runtime_checkable
class Mapper(Protocol):
    """A provider that answers best when the jobs asking run side by side (a batch API)."""

    def map[T](self, jobs: Sequence[Callable[[], T]]) -> list[T]:
        """Run the jobs, returning their results in order."""
        ...


def request_key(spec: Spec, request: Request) -> str:
    """A stable hash of one request."""
    shape = {
        "provider": spec.provider,
        "model": spec.model,
        "params": spec.params,
        "system": request.system,
        "text": request.text,
        "images": [hashlib.sha256(image.data).hexdigest() for image in request.images],
        "schema": request.schema,
        "max_tokens": request.max_tokens,
    }
    data = json.dumps(shape, sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(data).hexdigest()


def _reply(data: Mapping[str, Any]) -> Reply:
    return Reply(str(data["text"]), Usage(**data["usage"]), float(data["seconds"]))


# One lock per recording file: the API answers requests on several threads.
_locks: dict[Path, threading.Lock] = {}


class Recorded:
    """Replays recorded answers; in `record` mode, asks `live` for the missing ones and saves.

    `live` mode calls the model every time and records nothing.
    """

    def __init__(
        self,
        spec: Spec,
        mode: Mode = "replay",
        live: Callable[[], Provider] | None = None,
        directory: Path = REPLAY_DIR,
    ) -> None:
        self.spec = spec
        self.mode = mode
        self.live = live
        self.path = directory / f"{spec.provider}.json"
        self.calls: list[tuple[Request, Reply]] = []
        """Answers that came from a real call and were not traced yet (`take_calls`)."""
        self._lock = _locks.setdefault(self.path.resolve(), threading.Lock())
        self.used: set[str] = set()
        """Keys of every answer given in this run, recorded or replayed."""
        self._live: Provider | None = None

    def _provider(self) -> Provider:
        """The live provider, built once: a batching one gathers the calls of every job."""
        with self._lock:
            if self._live is None:
                if self.live is None:
                    raise MissingReplayError("no live provider to answer")
                self._live = self.live()
            return self._live

    def map[T](self, jobs: Sequence[Callable[[], T]]) -> list[T]:
        """Run the jobs, side by side when the live provider batches its calls."""
        if self.mode != "replay" and self.live is not None:
            provider = self._provider()
            if isinstance(provider, Mapper):
                return provider.map(jobs)
        return [job() for job in jobs]

    def recorded_on(self) -> str | None:
        """The day answers were last added to the recording."""
        if not self.path.is_file():
            return None
        return json.loads(self.path.read_text(encoding="utf-8")).get("recorded_on")

    def _load(self) -> dict[str, dict[str, Any]]:
        if not self.path.is_file():
            return {}
        # `_write` replaces the file whole, so a read never sees half of one.
        return json.loads(self.path.read_text(encoding="utf-8"))["answers"]

    def complete(self, requests: Mapping[str, Request]) -> dict[str, Reply]:
        """Answer from the recording, calling the model only where `mode` allows."""
        keys = {name: request_key(self.spec, request) for name, request in requests.items()}
        self.used.update(keys.values())
        stored = {} if self.mode == "live" else self._load()
        missing = {name: r for name, r in requests.items() if keys[name] not in stored}
        if missing and self.mode == "replay":
            raise MissingReplayError(
                f"{len(missing)} of {len(requests)} requests were never recorded for "
                f"{self.spec.provider}/{self.spec.model}; record them (EXTRACT_LLM_MODE=record)"
            )
        if missing:
            if self.live is None:
                raise MissingReplayError(f"no live provider to answer {len(missing)} requests")
            fresh = self._provider().complete(missing)
            with self._lock:
                self.calls += [(missing[name], reply) for name, reply in fresh.items()]
            if self.mode == "record":
                self._save({keys[name]: asdict(reply) for name, reply in fresh.items()})
            for name, reply in fresh.items():
                stored[keys[name]] = asdict(reply)
        return {name: _reply(stored[keys[name]]) for name in requests}

    def take_calls(self) -> list[tuple[Request, Reply]]:
        """The real calls made since the last time, removed from `calls`."""
        with self._lock:
            taken, self.calls = self.calls, []
        return taken

    def prune(self) -> int:
        """Drop the recorded answers this run did not use; return how many were dropped."""
        with self._lock:
            answers = self._load()
            kept = {key: value for key, value in answers.items() if key in self.used}
            self._write(kept)
            return len(answers) - len(kept)

    def _save(self, fresh: dict[str, dict[str, Any]]) -> None:
        """Merge `fresh` into the file, read again under the lock: another run may have added."""
        with self._lock:
            answers = self._load()
            answers.update(fresh)
            self._write(answers, datetime.now(UTC).date().isoformat())

    def _write(self, answers: dict[str, dict[str, Any]], recorded_on: str | None = None) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "provider": self.spec.provider,
            "model": self.spec.model,
            "params": self.spec.params,
            "recorded_on": recorded_on or self.recorded_on(),
            "answers": dict(sorted(answers.items())),
        }
        text = json.dumps(data, indent=1, sort_keys=True, ensure_ascii=False) + "\n"
        # Written beside, then renamed: another process reading meanwhile, or a run stopped
        # half way, never finds a truncated recording.
        partial = self.path.with_name(f".{self.path.name}.{os.getpid()}-{threading.get_ident()}")
        partial.write_text(text, encoding="utf-8")
        partial.replace(self.path)


def recorded(
    name: str, mode: Mode, directory: Path = REPLAY_DIR, *, batch: bool = False
) -> Recorded:
    """Provider `name` (`local` or `claude`) behind its recording; `batch`: through the
    Batches API when a live call is needed."""
    if name not in SPECS or mode not in MODES:
        raise ValueError(f"unknown provider {name!r} or mode {mode!r}")
    return Recorded(SPECS[name], mode, lambda: live_provider(name, batch=batch), directory)
