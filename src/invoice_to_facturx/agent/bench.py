"""Runs the graph over the dataset photos and scores the extraction against the ground truth.

The graph stops before generating: what is measured is what the agent read, and whether it
sent the invoice to review. An invoice that passes every check with a wrong field is a silent
error, the number that matters most: it would reach the PA unseen.

Each invoice also gets the Factur-X its read fields make, before any review, and the verdict
of Mustang and BR-FR on it: what would be deposited if a person approved as is.

Replayed answers give the same report every time; `--record` asks the model for the missing
ones first.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import tempfile
from collections.abc import Callable, Iterable
from functools import partial
from pathlib import Path
from statistics import median
from typing import Any

from langgraph.checkpoint.memory import InMemorySaver

from invoice_to_facturx import dataset
from invoice_to_facturx.agent import graph, tools
from invoice_to_facturx.agent.schema import ExtractedInvoice, decimal
from invoice_to_facturx.agent.store import Store
from invoice_to_facturx.llm.providers import Provider
from invoice_to_facturx.llm.replay import Recorded

REPORT_JSON = Path("reports/extraction.json")
REPORT_MD = Path("reports/extraction.md")
COMPARISON = Path("reports/benchmark.md")
FACTURX_DIR = Path("build/bench")
"""`<provider>/<id>.pdf`: the Factur-X of each benched invoice, validated by Mustang and BR-FR."""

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


GATE_PER_NOISE_LEVEL = (2, 2, 3, 3)
"""10 of the 40 for the quality gate, more where the photos are worse."""


def gate_ids(entries: list[dict[str, Any]]) -> list[str]:
    """The invoices the quality gate replays: the first of the bench at each noise level,
    handwritten corrections first, as `bench_ids` orders them."""
    benched = set(bench_ids(entries))
    chosen: list[str] = []
    for level, size in enumerate(GATE_PER_NOISE_LEVEL):
        at_level = sorted(
            (e for e in entries if e["difficulty"]["noise"] == level and e["id"] in benched),
            key=lambda e: (not e["review_expected"], e["id"]),
        )
        chosen += [e["id"] for e in at_level[:size]]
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


def _bench_one(
    entry: dict[str, Any],
    data_dir: Path,
    compiled: graph.Compiled,
    context: graph.Context,
    pdf_dir: Path | None,
) -> dict[str, Any]:
    store, provider = context.store, context.provider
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
    return {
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
        "wrong": score(entry["fields"], row["fields"]),
        "cost_usd": round(row["cost_usd"], 6),
        "model_seconds": round(row["model_seconds"], 2),
        "facturx": facturx(entry["id"], row["fields"], pdf_dir),
    }


def facturx(invoice_id: str, fields: dict[str, Any] | None, pdf_dir: Path | None) -> dict[str, Any]:
    """The Factur-X the read fields make, written to `pdf_dir`: its SHA-256, or why none."""
    if fields is None:
        return {"generated": False, "why": "nothing read"}
    try:
        generated = tools.generate(ExtractedInvoice.model_validate(fields), invoice_id)
    except tools.InvalidInvoiceError as error:
        return {"generated": False, "why": f"{len(error.issues)} failed checks"}
    if pdf_dir is not None:
        pdf_dir.mkdir(parents=True, exist_ok=True)
        (pdf_dir / f"{invoice_id}.pdf").write_bytes(generated.pdf)
    return {"generated": True, "sha256": hashlib.sha256(generated.pdf).hexdigest()}


def run(
    provider: Provider,
    ids: Iterable[str] | None = None,
    data_dir: Path = dataset.DATA_DIR,
    pdf_dir: Path | None = None,
) -> dict[str, Any]:
    """The benched invoices (or `ids`) through the graph, scored. Each Factur-X generated from
    what was read goes to `pdf_dir`, if given, for the validator (`set_verdicts`)."""
    truth = dataset.load_truth(data_dir)
    wanted = set(ids) if ids is not None else set(bench_ids(truth["invoices"]))
    entries = [e for e in truth["invoices"] if e["id"] in wanted]
    if pdf_dir is not None and pdf_dir.is_dir():
        for old in pdf_dir.glob("*.pdf"):
            old.unlink()
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(Path(tmp))
        compiled = graph.compile_graph(InMemorySaver(), stop_before_generate=True)
        context = graph.Context(store, provider)
        jobs = [
            partial(_bench_one, entry, data_dir, compiled, context, pdf_dir) for entry in entries
        ]
        # Side by side when the provider batches its calls, one after the other otherwise.
        rows = provider.map(jobs) if isinstance(provider, Recorded) else [job() for job in jobs]
        store.close()
    report = summarize(provider, rows)
    if isinstance(provider, Recorded):
        report["recorded_on"] = provider.recorded_on()
    return report


def set_verdicts(report: dict[str, Any], verdicts: dict[str, bool]) -> None:
    """The verdict of Mustang and BR-FR per generated Factur-X, by SHA-256, and the totals."""
    for row in report["invoices"]:
        if row["facturx"]["generated"]:
            row["facturx"]["valid"] = verdicts.get(row["facturx"]["sha256"], False)
    rows = report["invoices"]
    report["facturx_generated"] = sum(1 for r in rows if r["facturx"]["generated"])
    report["facturx_valid"] = sum(1 for r in rows if r["facturx"].get("valid"))
    report["facturx_valid_rate"] = _rate(report["facturx_valid"], len(rows))


def verdicts_of(report: dict[str, Any]) -> dict[str, bool]:
    """The verdicts a report holds, by SHA-256: the same bytes get the same verdict."""
    return {
        r["facturx"]["sha256"]: bool(r["facturx"]["valid"])
        for r in report.get("invoices", [])
        if r.get("facturx", {}).get("generated") and "valid" in r["facturx"]
    }


def percentile(values: list[float], share: float) -> float | None:
    """Nearest-rank percentile: a value that was measured, never one interpolated."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(share * len(ordered)) - 1)]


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
    # A batch answer has no latency of its own (0 s): the latency comes from a separate run.
    seconds = [r["model_seconds"] for r in rows if r["model_seconds"] > 0]
    cost = sum(r["cost_usd"] for r in rows)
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
        "model_seconds_median": round(median(seconds), 2) if seconds else None,
        "latency_p50": percentile(seconds, 0.5),
        "latency_p95": percentile(seconds, 0.95),
        "cost_usd": round(cost, 4),
        "cost_per_invoice_usd": round(cost / len(rows), 5) if rows else 0.0,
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
        f"- Factur-X made from the read fields, before review, valid under Mustang and BR-FR: "
        f"{report.get('facturx_valid', '?')}/{overall['invoices']} "
        f"({report.get('facturx_generated', '?')} generated)",
        f"- Model time per invoice: {_latency(report)}",
        f"- API cost: ${report['cost_usd']}, ${report['cost_per_invoice_usd']} per invoice"
        + (" at the Batches API price" if _batched(report) else ""),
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


def _batched(report: dict[str, Any]) -> bool:
    return any(r["cost_usd"] and not r["model_seconds"] for r in report["invoices"])


def _latency(report: dict[str, Any]) -> str:
    """p50 and p95 per invoice, from this run, or from the latency sample of a batched run."""
    sample = report.get("latency_sample")
    if report["latency_p50"] is not None:
        source, how = report, f"{report['overall']['invoices']} invoices"
    elif sample:
        source, how = sample, f"{sample['invoices']} invoices, plain API calls"
    else:
        return "not measured (Batches API)"
    return f"p50 {source['latency_p50']} s, p95 {source['latency_p95']} s ({how})"


PROVIDERS = {
    "local": "Qwen4-35B-A3B, GGUF UD-IQ4_XS, llama.cpp `llama-server`, thinking off, temperature 0",
    "claude": "`claude-opus-5-5`, effort low, Message Batches API, instructions cached",
}
"""What each provider of `SPECS` is, for the comparison table."""


def compare(reports: dict[str, dict[str, Any]]) -> str:
    """The side-by-side table of the providers' reports, for the README."""
    names = list(reports)

    def row(label: str, cell: Callable[[dict[str, Any]], Any]) -> str:
        return f"| {label} | " + " | ".join(str(cell(reports[n])) for n in names) + " |"

    def per_noise(report: dict[str, Any]) -> str:
        return " / ".join(f"{g['field_accuracy']}" for g in report["by_noise"].values())

    lines = [
        "# Benchmark: local model and Claude",
        "",
        "Generated by `make bench` from the recorded answers in `replays/`. Same invoices, same",
        "graph, same checks; only the model changes. Factur-X validity is the verdict of",
        "Mustang and BR-FR on the file made from the fields as read, before any review.",
        "",
        "| | " + " | ".join(names) + " |",
        "|---|" + "---|" * len(names),
        row("Model", lambda r: PROVIDERS.get(r["provider"], r["model"])),
        row("Recorded on", lambda r: r.get("recorded_on") or "?"),
        row("Invoices", lambda r: r["overall"]["invoices"]),
        row("Field accuracy before review", lambda r: f"{r['overall']['field_accuracy']} %"),
        row("Field accuracy by noise level 0 / 1 / 2 / 3 (%)", per_noise),
        row(
            "Invoices read without a single error", lambda r: f"{r['overall']['invoices_exact']} %"
        ),
        row(
            "Sent to review",
            lambda r: f"{r['overall']['review']} ({r['overall']['review_share']} %)",
        ),
        row(
            "Silent errors (wrong field, every check passed)",
            lambda r: r["overall"]["silent_errors"],
        ),
        row("Handwritten corrections sent to review", lambda r: r["review_expected_caught"]),
        row(
            "Valid Factur-X from the read fields",
            lambda r: f"{r.get('facturx_valid', '?')}/{r['overall']['invoices']}",
        ),
        row("Cost per invoice", lambda r: f"${r['cost_per_invoice_usd']}"),
        row("Model time per invoice", _latency),
    ]
    return "\n".join(lines) + "\n"


def render_json(report: dict[str, Any]) -> str:
    """The bench report as written to `reports/extraction.json`."""
    return json.dumps(report, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
