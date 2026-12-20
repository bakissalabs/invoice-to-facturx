"""One invoice from its photo to its last status on the PA, against the stack of `make up`.

Sends a photo to the API, waits for the graph to deposit the Factur-X on reformock, waits for
the lifecycle statuses reformock sends back by signed webhook, then validates the Factur-X with
Mustang. A photo that goes to review is approved or corrected with the ground truth, as a
reviewer would.

    uv run python scripts/e2e.py [INV-004] [--api http://127.0.0.1:8000]
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from invoice_to_facturx import dataset
from invoice_to_facturx.pa import FINAL

SETTLED = {"generated", "submitted", "review", "rejected", "failed", "submit_failed"}


type Done = Callable[[dict[str, Any]], bool]


def _settled(extraction: dict[str, Any]) -> bool:
    return extraction["status"] in SETTLED


def _final(extraction: dict[str, Any]) -> bool:
    status: dict[str, Any] = extraction["pa_status"] or {}
    return status.get("code") in FINAL


def wait(client: httpx.Client, extraction_id: str, done: Done, timeout: float) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    while True:
        extraction = client.get(f"/extractions/{extraction_id}").raise_for_status().json()
        if done(extraction):
            return extraction
        if time.monotonic() > deadline:
            raise TimeoutError(f"{extraction_id} still {extraction['status']}")
        time.sleep(1)


def mustang(pdf: bytes) -> dict[str, Any]:
    """The validator container's verdict on one PDF."""
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "in").mkdir()
        (root / "out").mkdir()
        (root / "in" / "e2e.pdf").write_bytes(pdf)
        user = f"{os.getuid()}:{os.getgid()}"
        command = [
            "docker", "compose", "run", "--rm", "--user", user,
            "-v", f"{root / 'in'}:/in:ro", "-v", f"{root / 'out'}:/out", "validator", "/in", "/out",
        ]  # fmt: skip
        # Mustang exits non-zero on an invalid file: its report says why, so only a missing
        # report is a failure of the run itself.
        run = subprocess.run(command, check=False, capture_output=True, text=True)  # noqa: S603
        report = root / "out" / "e2e.xml"
        if not report.is_file():
            raise RuntimeError(f"the validator wrote no report: {run.stderr[-2000:]}")
        from invoice_to_facturx.validation import summarize  # noqa: PLC0415

        return summarize(report.read_bytes())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("invoice", nargs="?", default="INV-004")
    parser.add_argument("--api", default="http://127.0.0.1:8000")
    args = parser.parse_args()

    entry = next(e for e in dataset.load_truth()["invoices"] if e["id"] == args.invoice)
    photo = (dataset.DATA_DIR / entry["files"]["photo"]).read_bytes()
    started = time.monotonic()
    with httpx.Client(base_url=args.api, timeout=30) as client:
        created = client.post(
            "/extractions", files={"photo": (f"{args.invoice}.jpg", photo, "image/jpeg")}
        )
        extraction_id = created.raise_for_status().json()["id"]
        print(f"sent {args.invoice} as an upload: extraction {extraction_id}")
        extraction = wait(client, extraction_id, _settled, 900)
        print(f"graph: {extraction['status']} after {extraction['retries']} retries, "
              f"{extraction['model_seconds']} s of model time")  # fmt: skip
        if extraction["status"] == "review":
            print(f"review: {extraction['review_reasons']}")
            fields = {k: v for k, v in entry["fields"].items() if k != "type_code"}
            for line in fields["lines"]:
                if line["allowance"]:
                    line["allowance"].pop("vat_rate")
            fields["marks"] = extraction["fields"]["marks"] if extraction["fields"] else []
            answer = {"action": "correct", "reviewer": "e2e", "fields": fields}
            client.post(f"/extractions/{extraction_id}/review", json=answer).raise_for_status()
            extraction = wait(client, extraction_id, _settled, 120)
        if extraction["status"] != "submitted":
            print(f"not deposited: {extraction['status']} {extraction['error']}")
            return 1
        print(f"deposited on the PA: flow {extraction['flow_id']}")
        extraction = wait(client, extraction_id, _final, 180)
        statuses = [
            f"{e['detail']['code']} {e['detail']['name']}"
            for e in extraction["events"]
            if e["kind"] == "pa_status"
        ]
        print(f"statuses by signed webhook: {', '.join(statuses)}")
        pdf = client.get(f"/extractions/{extraction_id}/facturx").raise_for_status().content
    verdict = mustang(pdf)
    print(f"Mustang: {json.dumps(verdict)}")
    seconds = round(time.monotonic() - started)
    ok = verdict["valid"] and extraction["pa_status"]["code"] == "212"
    print(f"{'OK' if ok else 'FAILED'}: photo to cashed in {seconds} s")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
