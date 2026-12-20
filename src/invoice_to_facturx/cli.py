"""Command line: `facturx-data generate | verify | validate | bench | openapi`."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from invoice_to_facturx import dataset, derive, source, validation
from invoice_to_facturx.agent import bench
from invoice_to_facturx.llm.replay import recorded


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


def _bench(args: argparse.Namespace) -> int:
    """Score the graph on the dataset, from recorded answers unless `--record`."""
    provider = recorded(args.provider, "record" if args.record else "replay")
    report = bench.run(provider, args.ids or None)
    if args.record and not args.ids:
        print(f"dropped {provider.prune()} recorded answers no longer asked for")
    text, md = bench.render_json(report), bench.markdown(report)
    paths = (bench.REPORT_JSON, bench.REPORT_MD)
    if args.provider != "local":
        paths = tuple(p.with_stem(f"{p.stem}-{args.provider}") for p in paths)
    if args.ids:
        print(md)
        return 0
    if args.check:
        stale = [
            p
            for p, body in zip(paths, (text, md), strict=True)
            if not p.is_file() or p.read_text(encoding="utf-8") != body
        ]
        if stale:
            print(f"{', '.join(map(str, stale))} out of date; run `make bench`")
            return 1
    else:
        for path, body in zip(paths, (text, md), strict=True):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(body, encoding="utf-8")
    overall = report["overall"]
    print(
        f"{overall['invoices']} invoices: {overall['field_accuracy']} % of fields right, "
        f"{overall['review_share']} % to review, {overall['silent_errors']} silent errors"
    )
    return 0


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

    bench_parser = commands.add_parser("bench", help="score the extraction graph")
    bench_parser.add_argument("--provider", choices=("local", "claude"), default="local")
    bench_parser.add_argument(
        "--record", action="store_true", help="ask the model for answers never recorded"
    )
    bench_parser.add_argument(
        "--check", action="store_true", help="fail if the report would change"
    )
    bench_parser.add_argument("ids", nargs="*", help="only these invoices; prints, writes nothing")
    bench_parser.set_defaults(run=_bench)

    contract = commands.add_parser("openapi", help="write the API contract to openapi.json")
    contract.add_argument("--check", action="store_true", help="fail if openapi.json would change")
    contract.set_defaults(run=_openapi)

    args = parser.parse_args(argv)
    return args.run(args)


if __name__ == "__main__":
    sys.exit(main())
