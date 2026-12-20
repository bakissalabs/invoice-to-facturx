"""Command line: `facturx-data generate | verify | validate [--check]`."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from invoice_to_facturx import dataset, derive, source, validation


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

    args = parser.parse_args(argv)
    return args.run(args)


if __name__ == "__main__":
    sys.exit(main())
