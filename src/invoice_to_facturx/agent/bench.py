"""Runs the graph over the dataset photos and scores the extraction against the ground truth.

The graph stops before generating: what is measured is what the agent read, and whether it
sent the invoice to review. An invoice that passes every check with a wrong field is a silent
error, the number that matters most: it would reach the PA unseen.

Replayed answers give the same report every time; `--record` asks the model for the missing
ones first.
"""

from __future__ import annotations

import hashlib
import json
import re
import tempfile
from collections.abc import Iterable
from pathlib import Path
from statistics import median
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver

from invoice_to_facturx import dataset
from invoice_to_facturx.agent import graph
from invoice_to_facturx.agent.schema import decimal
from invoice_to_facturx.agent.store import Store
from invoice_to_facturx.llm.providers import Provider

REPORT_JSON = Path("reports/extraction.json")
REPORT_MD = Path("reports/extraction.md")

PER_NOISE_LEVEL = 10
"""40 invoices, 10 per noise level: enough to separate the levels, few enough to record on a
shared local model in an hour."""


def bench_ids(entries: list[dict[str, Any]]) -> list[str]:
    """The benched invoices: per noise level, the handwritten corrections first (the case that
    must reach review), then the others in id order."""
    chosen: list[str] = []
    for level in range(4):
        at_level = sorted(
            (e for e in entries if e["difficulty"]["noise"] == level),
            key=lambda e: (not e["review_expected"], e["id"]),
        )
        chosen += [e["id"] for e in at_level[:PER_NOISE_LEVEL]]
    return sorted(chosen)


PARTY = ("name", "siren", "vat_id", "street", "postcode", "city", "country")
LINE = ("description", "quantity", "unit_code", "unit_price", "vat_rate", "net_amount")
NUMERIC = re.compile(
    r"(quantity|unit_price|vat_rate|net_amount|amount|rate|taxable_amount|tax_amount|"
    r"line_total|allowance_total|tax_basis|tax_total|grand_total|amount_due)$"
)


def _norm(path: str, value: Any) -> str:
    if value is None:
        return "-"
    if NUMERIC.search(path):
        try:
            return str(decimal(str(value)).normalize())
        except ValueError:
            return f"?{value}"
    return " ".join(str(value).casefold().split())


def flatten(fields: dict[str, Any]) -> dict[str, str]:
    """Every scored field of an invoice, by path, normalised for comparison."""
    out: dict[str, Any] = {
        key: fields[key]
        for key in ("number", "issue_date", "due_date", "currency", "iban", "payment_terms")
    }
    for role in ("seller", "buyer"):
        out |= {f"{role}.{key}": fields[role][key] for key in PARTY}
    for n, line in enumerate(fields["lines"]):
        out |= {f"lines[{n}].{key}": line[key] for key in LINE}
        allowance = line.get("allowance")
        out[f"lines[{n}].allowance.amount"] = allowance["amount"] if allowance else None
    for n, allowance in enumerate(fields["allowances"]):
        out[f"allowances[{n}].amount"] = allowance["amount"]
        out[f"allowances[{n}].vat_rate"] = allowance["vat_rate"]
    for group in fields["vat"]:
        rate = _norm("rate", group["rate"])
        out[f"vat[{rate}].taxable_amount"] = group["taxable_amount"]
        out[f"vat[{rate}].tax_amount"] = group["tax_amount"]
    out |= {f"totals.{key}": value for key, value in fields["totals"].items()}
    return {path: _norm(path, value) for path, value in out.items()}


def score(truth: dict[str, Any], read: dict[str, Any] | None) -> list[str]:
    """The paths of the truth the extraction got wrong (all of them if nothing was read)."""
    expected = flatten(truth)
    got = flatten(read) if read is not None else {}
    return sorted(path for path, value in expected.items() if got.get(path) != value)


def _photo(entry: dict[str, Any], data_dir: Path) -> bytes:
    return (data_dir / entry["files"]["photo"]).read_bytes()


def run(
    provider: Provider, ids: Iterable[str] | None = None, data_dir: Path = dataset.DATA_DIR
) -> dict[str, Any]:
    """The benched invoices (or `ids`) through the graph, scored."""
    truth = dataset.load_truth(data_dir)
    wanted = set(ids) if ids is not None else set(bench_ids(truth["invoices"]))
    entries = [e for e in truth["invoices"] if e["id"] in wanted]
    rows: list[dict[str, Any]] = []
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(Path(tmp))
        compiled = graph.compile_graph(InMemorySaver(), stop_before_generate=True)
        context = graph.Context(store, provider)
        for entry in entries:
            photo = _photo(entry, data_dir)
            store.create(
                entry["id"],
                source=f"dataset:{entry['id']}",
                photo=photo,
                photo_sha256=hashlib.sha256(photo).hexdigest(),
                provider=provider.spec.provider,
                model=provider.spec.model,
            )
            graph.run(compiled, context, entry["id"])
            row = store.get(entry["id"])
            checked = [e for e in store.events(entry["id"]) if e.kind == "checked"]
            outcome = (
                "failed"
                if row["status"] == "failed"
                else "review"
                if graph.waiting_for_review(compiled, entry["id"])
                else "auto"
            )
            wrong = score(entry["fields"], row["fields"])
            rows.append(
                {
                    "id": entry["id"],
                    "noise": entry["difficulty"]["noise"],
                    "layout": entry["difficulty"]["layout"],
                    "traps": entry["difficulty"]["traps"],
                    "review_expected": entry["review_expected"],
                    "outcome": outcome,
                    "retries": row["retries"],
                    "first_check_issues": len(checked[0].detail["issues"]) if checked else None,
                    "issues": [i["message"] for i in row["issues"]],
                    "fields": len(flatten(entry["fields"])),
                    "wrong": wrong,
                    "cost_usd": round(row["cost_usd"], 6),
                    "model_seconds": round(row["model_seconds"], 2),
                }
            )
        store.close()
    return summarize(provider, rows)


def _rate(part: int, whole: int) -> float:
    return round(100 * part / whole, 1) if whole else 0.0


def _group(rows: list[dict[str, Any]]) -> dict[str, Any]:
    fields = sum(r["fields"] for r in rows)
    wrong = sum(len(r["wrong"]) for r in rows)
    auto = [r for r in rows if r["outcome"] == "auto"]
    return {
        "invoices": len(rows),
        "field_accuracy": _rate(fields - wrong, fields),
        "invoices_exact": _rate(sum(1 for r in rows if not r["wrong"]), len(rows)),
        "auto": len(auto),
        "review": sum(1 for r in rows if r["outcome"] == "review"),
        "failed": sum(1 for r in rows if r["outcome"] == "failed"),
        "review_share": _rate(sum(1 for r in rows if r["outcome"] != "auto"), len(rows)),
        "silent_errors": sum(1 for r in auto if r["wrong"]),
    }


def summarize(provider: Provider, rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Totals of a bench run: accuracy, review, retries, time and cost."""
    expected = [r for r in rows if r["review_expected"]]
    fixed = [r for r in rows if r["first_check_issues"] and not r["issues"]]
    seconds = [r["model_seconds"] for r in rows]
    return {
        "provider": provider.spec.provider,
        "model": provider.spec.model,
        "params": dict(provider.spec.params),
        "max_retries": graph.MAX_RETRIES,
        "overall": _group(rows),
        "by_noise": {str(n): _group([r for r in rows if r["noise"] == n]) for n in range(4)},
        "review_expected_caught": f"{sum(1 for r in expected if r['outcome'] != 'auto')}/"
        f"{len(expected)}",
        "fixed_by_retry": len(fixed),
        "retried": sum(1 for r in rows if r["retries"]),
        "model_seconds_median": round(median(seconds), 2) if seconds else 0,
        "cost_usd": round(sum(r["cost_usd"] for r in rows), 4),
        "invoices": rows,
    }


def _wrong_fields(rows: list[dict[str, Any]]) -> list[tuple[str, int]]:
    counts: dict[str, int] = {}
    for row in rows:
        for path in row["wrong"]:
            key = re.sub(r"\[[^\]]*\]", "[]", path)
            counts[key] = counts.get(key, 0) + 1
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))


def markdown(report: dict[str, Any]) -> str:
    """The report for people: totals, per noise level, what goes wrong."""
    overall = report["overall"]
    lines = [
        f"# Extraction: {report['provider']} ({report['model']})",
        "",
        "Generated by `make bench` from the recorded answers in `replays/`.",
        "",
        f"- Invoices: {overall['invoices']}; fields scored per invoice: about "
        f"{round(sum(r['fields'] for r in report['invoices']) / max(1, overall['invoices']))}",
        f"- Field accuracy before review: {overall['field_accuracy']} %",
        f"- Invoices read without a single error: {overall['invoices_exact']} %",
        f"- Sent to review: {overall['review']} ({overall['review_share']} %); "
        f"failed to read: {overall['failed']}",
        f"- Silent errors (passed every check with a wrong field): {overall['silent_errors']}",
        f"- Handwritten corrections sent to review: {report['review_expected_caught']}",
        f"- Invoices retried: {report['retried']}; fixed by a targeted retry: "
        f"{report['fixed_by_retry']} (at most {report['max_retries']} retries)",
        f"- Model time per invoice, median: {report['model_seconds_median']} s; "
        f"API cost: ${report['cost_usd']}",
        "",
        "| Noise | Invoices | Field accuracy | Exact invoices | Review | Silent errors |",
        "|---|---|---|---|---|---|",
    ]
    for level, group in report["by_noise"].items():
        lines.append(
            f"| {level} | {group['invoices']} | {group['field_accuracy']} % | "
            f"{group['invoices_exact']} % | {group['review']} | {group['silent_errors']} |"
        )
    lines += ["", "Fields most often wrong:", "", "| Field | Invoices |", "|---|---|"]
    lines += [f"| `{path}` | {count} |" for path, count in _wrong_fields(report["invoices"])[:15]]
    silent = [r for r in report["invoices"] if r["outcome"] == "auto" and r["wrong"]]
    if silent:
        lines += ["", "Silent errors:", ""]
        lines += [f"- {r['id']} (noise {r['noise']}): {', '.join(r['wrong'])}" for r in silent]
    return "\n".join(lines) + "\n"


def render_json(report: dict[str, Any]) -> str:
    """The bench report as written to `reports/extraction.json`."""
    return json.dumps(report, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
