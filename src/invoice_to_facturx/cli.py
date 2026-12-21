"""Command line: `facturx-data generate | verify | validate | bench | openapi`."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from invoice_to_facturx import dataset, derive, source, validation
from invoice_to_facturx.agent import bench, gate
from invoice_to_facturx.llm.providers import SPECS
from invoice_to_facturx.llm.replay import REPLAY_DIR, recorded


def _generate(args: argparse.Namespace) -> int:
    files = dataset.build(args.seed)
    dataset.write(files, args.out)
    print(
        f"dataset {derive.VERSION}, seed {args.seed}: {len(files)} files, {dataset.digest(files)}"
    )
    return 0


def _verify(args: argparse.Namespace) -> int:
    """Rebuild from the source and the manifest's seed, and compare byte for byte."""
    source.check()
    manifest = dataset.load_manifest(args.dir)
    if manifest["version"] != derive.VERSION:
        print(f"{args.dir} holds {manifest['version']}, generator is {derive.VERSION}")
        return 1
    files = dataset.build(manifest["seed"])
    out_of_date = sorted(dataset.stale(files, args.dir))
    extra = sorted(
        f"{folder}/{path.name}"
        for folder in ("facturx", "photos")
        if (args.dir / folder).is_dir()
        for path in (args.dir / folder).iterdir()
        if f"{folder}/{path.name}" not in files
    )
    if out_of_date or extra:
        listed = ", ".join((out_of_date + extra)[:10])
        print(f"out of date: {listed} ({len(out_of_date) + len(extra)} files); run `make data`")
        return 1
    published = dataset.PUBLISHED.get(derive.VERSION)
    if manifest["seed"] == derive.DEFAULT_SEED and published != dataset.digest(files):
        print(f"output of {derive.VERSION} changed: bump derive.VERSION and dataset.PUBLISHED")
        return 1
    print(f"dataset {derive.VERSION} regenerates identically: {dataset.digest(files)}")
    return 0


def _validate(args: argparse.Namespace) -> int:
    validation.run()
    data = validation.report()
    text = validation.render(data)
    if args.check:
        if not validation.REPORT.is_file() or validation.REPORT.read_text(encoding="utf-8") != text:
            print(f"{validation.REPORT} is out of date; run `make validate`")
            return 1
    else:
        validation.REPORT.parent.mkdir(parents=True, exist_ok=True)
        validation.REPORT.write_text(text, encoding="utf-8")
    print(f"{data['valid']}/{data['total']} Factur-X valid ({validation.VALIDATOR})")
    return 0 if data["valid"] == data["total"] else 1


def _report_paths(name: str) -> tuple[Path, Path]:
    """`reports/extraction.*` for the local model, `reports/extraction-<name>.*` otherwise."""
    if name == "local":
        return bench.REPORT_JSON, bench.REPORT_MD
    stem = f"{bench.REPORT_JSON.stem}-{name}"
    return bench.REPORT_JSON.with_stem(stem), bench.REPORT_MD.with_stem(stem)


def _benched_providers() -> list[str]:
    """Every provider with recorded answers, the local model first."""
    return [name for name in SPECS if (REPLAY_DIR / f"{name}.json").is_file()]


def _bench_report(name: str, *, check: bool) -> dict[str, Any]:
    """One provider's report from its recording, Factur-X verdicts included: from Mustang, or
    with `check`, from the report on disk for the files whose bytes did not change."""
    pdf_dir = bench.FACTURX_DIR / name
    report = bench.run(recorded(name, "replay"), pdf_dir=None if check else pdf_dir)
    latency = REPLAY_DIR / "latency" / f"{name}.json"
    if latency.is_file():
        ids = bench.gate_ids(dataset.load_truth()["invoices"])
        sample = bench.run(recorded(name, "replay", latency.parent), ids)
        report["latency_sample"] = {
            key: sample[key]
            for key in ("latency_p50", "latency_p95", "cost_per_invoice_usd", "recorded_on")
        } | {"invoices": sample["overall"]["invoices"]}
    if check:
        json_path = _report_paths(name)[0]
        old: dict[str, Any] = (
            json.loads(json_path.read_text(encoding="utf-8")) if json_path.is_file() else {}
        )
        verdicts = bench.verdicts_of(old)
    else:
        by_id = validation.verdicts(pdf_dir, bench.FACTURX_DIR / f"{name}-reports")
        verdicts = {
            row["facturx"]["sha256"]: by_id.get(row["id"], False)
            for row in report["invoices"]
            if row["facturx"]["generated"]
        }
    bench.set_verdicts(report, verdicts)
    return report


def _record(args: argparse.Namespace) -> None:
    """Ask the model for the answers never recorded: the bench, or the latency sample."""
    if args.latency:
        # Plain Messages API calls, timed, into a recording of their own: the bench's answers
        # would otherwise be replayed and nothing timed.
        ids = args.ids or bench.gate_ids(dataset.load_truth()["invoices"])
        provider = recorded(args.provider, "record", REPLAY_DIR / "latency")
        bench.run(provider, ids)
        return
    provider = recorded(args.provider, "record", batch=args.batch)
    bench.run(provider, args.ids or None)
    if not args.ids:
        print(f"dropped {provider.prune()} recorded answers no longer asked for")


def _bench(args: argparse.Namespace) -> int:
    """Score the graph on the dataset for every recorded provider, and compare them."""
    if args.record:
        _record(args)
        if args.ids:
            return 0
    elif args.ids:
        print(bench.markdown(bench.run(recorded(args.provider, "replay"), args.ids)))
        return 0
    reports = {name: _bench_report(name, check=args.check) for name in _benched_providers()}
    bodies: dict[Path, str] = {bench.COMPARISON: bench.compare(reports)}
    for name, report in reports.items():
        json_path, md_path = _report_paths(name)
        bodies |= {json_path: bench.render_json(report), md_path: bench.markdown(report)}
    if args.check:
        stale = [p for p, body in bodies.items() if not p.is_file() or p.read_text("utf-8") != body]
        if stale:
            print(f"{', '.join(map(str, stale))} out of date; run `make bench` (needs Docker)")
            return 1
    else:
        for path, body in bodies.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body, encoding="utf-8")
    for name, report in reports.items():
        overall = report["overall"]
        print(
            f"{name}: {overall['invoices']} invoices, {overall['field_accuracy']} % of fields "
            f"right, {overall['review_share']} % to review, {overall['silent_errors']} silent "
            f"errors, {report['facturx_valid']} valid Factur-X, "
            f"${report['cost_per_invoice_usd']} per invoice"
        )
    return 0


def _gate(args: argparse.Namespace) -> int:
    """Replay (or, `--live`, really ask) the gate's invoices and hold them to `gate.json`."""
    results = gate.run(args.provider, live=args.live)
    print(gate.render(results))
    return 0 if all(r.passed for r in results) else 1


OPENAPI = Path("openapi.json")


def openapi_text() -> str:
    """The API contract as published: sorted keys, so a diff shows what changed."""
    from invoice_to_facturx.api import app  # noqa: PLC0415 - the API is not needed elsewhere

    return json.dumps(app.openapi(), ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _openapi(args: argparse.Namespace) -> int:
    text = openapi_text()
    if args.check:
        if not OPENAPI.is_file() or OPENAPI.read_text(encoding="utf-8") != text:
            print(f"{OPENAPI} differs from the API; run `make openapi` if the change is meant")
            return 1
    else:
        OPENAPI.write_text(text, encoding="utf-8")
    print(f"{OPENAPI}: {len(json.loads(text)['paths'])} paths")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="facturx-data", description=__doc__)
    commands = parser.add_subparsers(required=True)

    generate = commands.add_parser("generate", help="write the dataset")
    generate.add_argument("--seed", type=int, default=derive.DEFAULT_SEED)
    generate.add_argument("--out", type=Path, default=dataset.DATA_DIR)
    generate.set_defaults(run=_generate)

    verify = commands.add_parser("verify", help="check the dataset regenerates identically")
    verify.add_argument("--dir", type=Path, default=dataset.DATA_DIR)
    verify.set_defaults(run=_verify)

    validate = commands.add_parser("validate", help="validate every Factur-X with Mustang")
    validate.add_argument(
        "--check", action="store_true", help="fail if reports/validation.json would change"
    )
    validate.set_defaults(run=_validate)

    bench_parser = commands.add_parser(
        "bench", help="score the extraction graph for every recorded provider and compare them"
    )
    bench_parser.add_argument("--provider", choices=tuple(SPECS), default="local")
    bench_parser.add_argument(
        "--record", action="store_true", help="ask --provider for answers never recorded"
    )
    bench_parser.add_argument(
        "--batch", action="store_true", help="with --record: through Claude's Batches API"
    )
    bench_parser.add_argument(
        "--latency",
        action="store_true",
        help="with --record: time the gate's invoices with plain calls, into replays/latency/",
    )
    bench_parser.add_argument("--check", action="store_true", help="fail if a report would change")
    bench_parser.add_argument(
        "ids", nargs="*", help="only these invoices of --provider; prints, writes nothing"
    )
    bench_parser.set_defaults(run=_bench)

    gate_parser = commands.add_parser(
        "gate", help="hold the gate's invoices to the thresholds of gate.json"
    )
    gate_parser.add_argument(
        "--provider", choices=tuple(SPECS), help="only this one; default: every one in gate.json"
    )
    gate_parser.add_argument(
        "--live", action="store_true", help="call the model instead of replaying (costs money)"
    )
    gate_parser.set_defaults(run=_gate)

    contract = commands.add_parser("openapi", help="write the API contract to openapi.json")
    contract.add_argument("--check", action="store_true", help="fail if openapi.json would change")
    contract.set_defaults(run=_openapi)

    args = parser.parse_args(argv)
    return args.run(args)


if __name__ == "__main__":
    sys.exit(main())
