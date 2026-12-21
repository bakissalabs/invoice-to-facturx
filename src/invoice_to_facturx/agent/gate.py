"""The quality gate: ten invoices of the bench through the graph, held to `gate.json`.

On a pull request every answer is replayed, so the gate measures what the change does to the
code around the model: checks, retries, parsing, prices. A change to a prompt or a model
setting changes the requests: they are no longer recorded and the gate fails until they are
(`make record`), then the new answers are held to the same thresholds. A threshold only moves
in `gate.json`, in the diff a reviewer reads. `--live` asks the model for real, by hand, before
a release: it costs money (Claude: about $0.30 through the Batches API) and never runs on a pull
request.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from invoice_to_facturx import dataset
from invoice_to_facturx.agent import bench
from invoice_to_facturx.llm.replay import MissingReplayError, recorded

GATE_FILE = Path("gate.json")


@dataclass(frozen=True, slots=True)
class Result:
    """One provider's run of the gate."""

    provider: str
    measured: dict[str, float]
    failures: list[str]

    @property
    def passed(self) -> bool:
        """Every threshold held."""
        return not self.failures


def measure(report: dict[str, Any]) -> dict[str, float]:
    """What the thresholds bear on, from a bench report."""
    overall = report["overall"]
    caught, expected = (int(n) for n in report["review_expected_caught"].split("/"))
    return {
        "field_accuracy": overall["field_accuracy"],
        "silent_errors": overall["silent_errors"],
        "missed_corrections": expected - caught,
        "failed": overall["failed"],
        "review_share": overall["review_share"],
        "cost_per_invoice_usd": report["cost_per_invoice_usd"],
    }


def judge(measured: dict[str, float], thresholds: dict[str, float]) -> list[str]:
    """The thresholds not held: `min_<metric>` and `max_<metric>`, both inclusive."""
    failures: list[str] = []
    for key, limit in sorted(thresholds.items()):
        bound, _, metric = key.partition("_")
        value = measured[metric]
        if (bound == "min" and value < limit) or (bound == "max" and value > limit):
            failures.append(f"{metric} {value} {'<' if bound == 'min' else '>'} {limit}")
    return failures


def thresholds(path: Path = GATE_FILE) -> dict[str, dict[str, float]]:
    """The thresholds of each provider."""
    return json.loads(path.read_text(encoding="utf-8"))["thresholds"]


def run(provider: str | None = None, *, live: bool = False) -> list[Result]:
    """Every provider of `gate.json` (or `provider`), replayed unless `live`."""
    limits = thresholds()
    ids = bench.gate_ids(dataset.load_truth()["invoices"])
    results: list[Result] = []
    for name in [provider] if provider else list(limits):
        try:
            # Live, Claude answers through the Batches API, at the price the thresholds hold.
            report = bench.run(recorded(name, "live" if live else "replay", batch=live), ids)
        except MissingReplayError as error:
            results.append(Result(name, {}, [f"{error}; record them with `make record`"]))
            continue
        measured = measure(report)
        results.append(Result(name, measured, judge(measured, limits[name])))
    return results


def render(results: list[Result]) -> str:
    """A line per provider, then what failed."""
    lines: list[str] = []
    for result in results:
        values = ", ".join(f"{k} {v}" for k, v in result.measured.items())
        lines.append(f"{result.provider}: {'pass' if result.passed else 'FAIL'}  {values}")
        lines += [f"  - {failure}" for failure in result.failures]
    return "\n".join(lines)
