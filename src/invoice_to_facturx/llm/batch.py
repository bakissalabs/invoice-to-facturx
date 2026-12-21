"""Many graph runs asking one question at a time, their questions sent together.

A graph asks the model one question and waits for the answer before the next. A batch API
answers a whole list of questions at once, cheaper but late. `Gather` runs every job in its own
thread; once every job still running is waiting for an answer, the questions asked so far go
out as one batch. Forty invoices take a few rounds: transcription, extraction, then retries.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping, Sequence
from itertools import count
from typing import cast

from invoice_to_facturx.llm.providers import Reply, Request

type Send = Callable[[dict[str, Request]], dict[str, Reply]]


class Gather:
    """Answers `complete` calls made from the jobs of `map` in batches sent by `send`.

    Outside `map`, a call is sent on its own.
    """

    def __init__(self, send: Send) -> None:
        self._send = send
        self._cond = threading.Condition()
        self._ids = count()
        self._queue: dict[str, Request] = {}
        self._done: dict[str, Reply] = {}
        self._failed: dict[str, BaseException] = {}
        self._running = 0
        self._blocked = 0
        """Jobs waiting for an answer not delivered yet, whether queued or in a batch out."""
        self._callers: dict[str, int] = {}
        """Ticket -> caller, so that a delivered batch unblocks each caller once."""
        self.batches: list[int] = []
        """Size of each batch sent, for the report."""

    def complete(self, requests: Mapping[str, Request]) -> dict[str, Reply]:
        """The answers, once the batch holding these requests is back."""
        if not requests:
            return {}
        with self._cond:
            if self._running:
                caller = next(self._ids)
                tickets = {name: f"q{next(self._ids)}" for name in requests}
                for name, ticket in tickets.items():
                    self._queue[ticket] = requests[name]
                    self._callers[ticket] = caller
                self._blocked += 1
                self._cond.notify_all()
                self._cond.wait_for(
                    lambda: all(t in self._done or t in self._failed for t in tickets.values())
                )
                errors = [self._failed.pop(t) for t in tickets.values() if t in self._failed]
                replies = {
                    name: self._done.pop(t) for name, t in tickets.items() if t in self._done
                }
                if errors:
                    raise errors[0]
                return replies
        return self._send(dict(requests))

    def map[T](self, jobs: Sequence[Callable[[], T]]) -> list[T]:
        """Run every job in its own thread, sending their questions in batches."""
        results: list[T | None] = [None] * len(jobs)
        errors: list[BaseException] = []

        def work(index: int, job: Callable[[], T]) -> None:
            try:
                results[index] = job()
            except BaseException as error:  # noqa: BLE001 - re-raised once every job is done
                errors.append(error)
            finally:
                with self._cond:
                    self._running -= 1
                    self._cond.notify_all()

        with self._cond:
            self._running = len(jobs)
        threads = [
            threading.Thread(target=work, args=(i, job), daemon=True) for i, job in enumerate(jobs)
        ]
        for thread in threads:
            thread.start()
        while True:
            with self._cond:
                self._cond.wait_for(
                    lambda: self._running == 0 or (self._queue and self._blocked == self._running)
                )
                if not self._queue:
                    break
                batch, self._queue = self._queue, {}
            self._deliver(batch)
        for thread in threads:
            thread.join()
        if errors:
            raise errors[0]
        return cast(list[T], results)

    def _deliver(self, batch: dict[str, Request]) -> None:
        self.batches.append(len(batch))
        failed: dict[str, BaseException] = {}
        try:
            replies = self._send(batch)
        except Exception as error:  # noqa: BLE001 - handed to every caller of the batch
            failed, replies = dict.fromkeys(batch, cast(BaseException, error)), {}
        missing = set(batch) - set(replies) - set(failed)
        if missing:
            error = RuntimeError(f"the batch came back without {len(missing)} answers")
            failed |= dict.fromkeys(missing, error)
        with self._cond:
            self._done.update(replies)
            self._failed.update(failed)
            callers = {self._callers.pop(ticket) for ticket in batch}
            self._blocked -= len(callers)
            self._cond.notify_all()
