from __future__ import annotations

from pathlib import Path

from invoice_to_facturx import dataset
from invoice_to_facturx.agent import bench, gate


def test_the_gate_takes_ten_of_the_bench() -> None:
    entries = dataset.load_truth()["invoices"]
    ids = bench.gate_ids(entries)
    noise = {e["id"]: e["difficulty"]["noise"] for e in entries}
    assert len(ids) == 10
    assert set(ids) <= set(bench.bench_ids(entries))
    assert [sum(1 for i in ids if noise[i] == level) for level in range(4)] == [2, 2, 3, 3]


def test_percentile_is_a_measured_value() -> None:
    values = [float(n) for n in range(1, 41)]
    assert bench.percentile(values, 0.5) == 20.0
    assert bench.percentile(values, 0.95) == 38.0
    assert bench.percentile([], 0.5) is None


def test_thresholds_are_inclusive() -> None:
    measured = {"field_accuracy": 99.0, "silent_errors": 1, "cost_per_invoice_usd": 0.02}
    assert gate.judge(measured, {"min_field_accuracy": 99.0, "max_silent_errors": 1}) == []
    assert gate.judge(measured, {"min_field_accuracy": 99.5, "max_cost_per_invoice_usd": 0.01}) == [
        "cost_per_invoice_usd 0.02 > 0.01",
        "field_accuracy 99.0 < 99.5",
    ]


def test_every_provider_of_the_gate_has_thresholds_for_every_metric() -> None:
    metrics = {
        "field_accuracy",
        "silent_errors",
        "missed_corrections",
        "failed",
        "review_share",
        "cost_per_invoice_usd",
    }
    for limits in gate.thresholds(Path("gate.json")).values():
        assert {key.partition("_")[2] for key in limits} == metrics


def test_the_recorded_answers_pass_the_gate() -> None:
    results = gate.run()
    assert [r.failures for r in results] == [[] for _ in results]
