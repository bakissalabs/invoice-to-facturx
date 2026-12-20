"""Builds the dataset files and checks that they regenerate byte for byte.

Layout of `data/dataset/`:

- `facturx/<id>.pdf`: the Factur-X (PDF/A-3 with its EN 16931 XML);
- `photos/<id>.jpg`: a photo of the printed invoice, with its noise level;
- `ground_truth.json`: the fields of every invoice and what makes its photo hard;
- `manifest.json`: version, seed, source, SHA-256 of every file.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterator
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

from invoice_to_facturx import cii, derive, facturx_pdf, photo, render, source, truth
from invoice_to_facturx.derive import Sample

DATA_DIR = Path("data/dataset")
TRUTH = "ground_truth.json"
MANIFEST = "manifest.json"

PUBLISHED = {
    "1.0.0": "027d35799746905dee34d0b6ac6f75f0a99dba7d182b7ed9080816d89485703e",
}
"""Digest of each released version with the default seed: `verify` fails if it moves."""


def _json(data: Any) -> bytes:
    return (json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _files_of(sample: Sample, seed: int) -> dict[str, bytes]:
    """The Factur-X and the photo of one invoice."""
    invoice, difficulty = sample.invoice, sample.difficulty
    printed = render.render(invoice, difficulty.layout)
    facturx = facturx_pdf.build(invoice, printed.pdf, cii.build(invoice))
    shot = photo.photograph(
        printed.pdf,
        difficulty.annotations,
        printed.anchors,
        difficulty.noise,
        photo.seed_for(seed, invoice.id),
    )
    return {f"facturx/{invoice.id}.pdf": facturx, f"photos/{invoice.id}.jpg": shot}


def _workers() -> int:
    # The machine is shared: a few processes are enough to keep a rebuild around a minute.
    return max(1, min(4, (os.cpu_count() or 2) // 2))


def build(
    seed: int = derive.DEFAULT_SEED, source_dir: Path = source.SOURCE_DIR
) -> dict[str, bytes]:
    """Every file of the dataset, by path relative to the dataset directory."""
    samples = derive.derive(source.load(source_dir), seed)
    with ProcessPoolExecutor(max_workers=_workers()) as pool:
        per_sample = list(pool.map(_files_of, samples, [seed] * len(samples)))
    files: dict[str, bytes] = {}
    entries: list[dict[str, Any]] = []
    for sample, produced in zip(samples, per_sample, strict=True):
        files.update(produced)
        paths = sorted(produced)
        entries.append(truth.entry(sample, {"facturx": paths[0], "photo": paths[1]}))
    files[TRUTH] = _json(truth.document(entries, seed))
    files[MANIFEST] = _json(
        {
            "generator": "invoice-to-facturx",
            "version": derive.VERSION,
            "seed": seed,
            "invoices": len(samples),
            "source": {
                "repository": source.REPOSITORY,
                "commit": source.COMMIT,
                "version": source.VERSION,
                "manifest_sha256": source.MANIFEST_SHA256,
            },
            "sha256": {path: sha256(data) for path, data in sorted(files.items())},
        }
    )
    return files


def digest(files: dict[str, bytes]) -> str:
    """One SHA-256 for the whole dataset: the hash of its manifest."""
    return sha256(files[MANIFEST])


def write(files: dict[str, bytes], directory: Path = DATA_DIR) -> None:
    """Write `files` under `directory`, removing dataset files that are no longer produced."""
    for folder in ("facturx", "photos"):
        target = directory / folder
        if target.is_dir():
            for stale in target.iterdir():
                if f"{folder}/{stale.name}" not in files:
                    stale.unlink()
    for path, data in files.items():
        destination = directory / path
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)


def stale(files: dict[str, bytes], directory: Path = DATA_DIR) -> Iterator[str]:
    """Paths whose bytes on disk differ from `files`."""
    for path, data in files.items():
        on_disk = directory / path
        if not on_disk.is_file() or on_disk.read_bytes() != data:
            yield path


def load_manifest(directory: Path = DATA_DIR) -> dict[str, Any]:
    return json.loads((directory / MANIFEST).read_bytes())


def load_truth(directory: Path = DATA_DIR) -> dict[str, Any]:
    return json.loads((directory / TRUTH).read_bytes())


def digest_of(directory: Path = DATA_DIR) -> str:
    """The digest of the dataset on disk: the SHA-256 of its manifest."""
    return sha256((directory / MANIFEST).read_bytes())
