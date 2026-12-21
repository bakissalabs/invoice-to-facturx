"""Validates every Factur-X of the dataset in the validator container, and records the result.

Mustang checks the XML against the Factur-X XSD and the EN 16931 Schematron, and the PDF against
PDF/A-3 with the veraPDF library it embeds. The French BR-FR Schematron (CTC-FR), which a PA
applies to every invoice since October 2026, runs on the same XML. `reports/validation.json`
keeps, per file, its SHA-256 and the verdicts, without times or dates, so the same files always
give the same report.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from lxml import etree

from invoice_to_facturx import dataset

REPORT = Path("reports/validation.json")
RAW_DIR = Path("build/validation")
VALIDATOR = (
    "Mustang 2.17.0 (veraPDF embedded) and the FNFE-MPE BR-FR Schematron 1.4.0.04, "
    "container `validator`"
)
SVRL = "{http://purl.oclc.org/dsdl/svrl}"
SOME_INVALID = 3
"""Exit code of the validator when it ran and some file is invalid."""

FLAVOUR = re.compile(r"flavour=(\w+)")
COMPLIANT = re.compile(r"isCompliant=(true|false)")
RULE_ID = re.compile(r"\[ID ([^\]]+)\]")

type Element = etree._Element  # pyright: ignore[reportPrivateUsage]


class ValidationError(Exception):
    """The validator could not run."""


def run(raw_dir: Path = RAW_DIR, pdf_dir: Path | None = None) -> None:
    """Run the validator container over `pdf_dir` (the dataset's Factur-X by default), one XML
    report per file in `raw_dir`."""
    raw_dir.mkdir(parents=True, exist_ok=True)
    for old in (*raw_dir.glob("*.xml"), *raw_dir.glob("*.svrl")):
        old.unlink()
    # Run as the calling user, so the container can write the reports to the bind mount.
    user = f"{os.getuid()}:{os.getgid()}"
    command: tuple[str, ...] = ("docker", "compose", "run", "--rm", "--build", "--user", user)
    if pdf_dir is None:
        args = ("validator", "/in", "/out")
    else:
        mounts = ("-v", f"{pdf_dir.resolve()}:/other:ro", "-v", f"{raw_dir.resolve()}:/other-out")
        args = (*mounts, "validator", "/other", "/other-out")
    result = subprocess.run(  # noqa: S603
        (*command, *args), capture_output=True, text=True, check=False
    )
    # SOME_INVALID is a result, read from the reports; any other failure is not.
    if result.returncode not in (0, SOME_INVALID):
        raise ValidationError(f"validator failed ({result.returncode}): {result.stderr[-2000:]}")


def verdicts(pdf_dir: Path, raw_dir: Path) -> dict[str, bool]:
    """The verdict of Mustang and BR-FR on every PDF of `pdf_dir`, by file stem."""
    run(raw_dir, pdf_dir)
    return {
        pdf.stem: (raw_dir / f"{pdf.stem}.xml").is_file()
        and _verdict(raw_dir / f"{pdf.stem}.xml")["valid"]
        for pdf in sorted(pdf_dir.glob("*.pdf"))
    }


def summarize(report: bytes, svrl: bytes | None = None) -> dict[str, Any]:
    """The verdicts of one Mustang report and its BR-FR SVRL: overall, PDF/A, XML, BR-FR, and
    the notices' rule IDs. No SVRL is a failed BR-FR check: the rules did not run."""
    root = etree.fromstring(report)
    pdf = root.find("pdf")
    xml = root.find("xml")
    pdf_text = "" if pdf is None else (pdf.text or "")
    flavour = FLAVOUR.search(pdf_text)
    compliant = COMPLIANT.search(pdf_text)

    def status(node: Element | None) -> str:
        found = None if node is None else node.find("summary")
        return "missing" if found is None else str(found.get("status"))

    notices = sorted(
        {
            match.group(1)
            for notice in root.iter("notice")
            if (match := RULE_ID.search(notice.text or ""))
        }
    )
    errors = sorted({(error.text or "").strip() for error in root.iter("error")})
    br_fr = (
        sorted({str(a.get("id")) for a in etree.fromstring(svrl).iter(f"{SVRL}failed-assert")})
        if svrl is not None
        else ["NOT-RUN"]
    )
    return {
        "valid": status(root) == "valid" and not br_fr,
        "br_fr": "valid" if not br_fr else "invalid",
        "br_fr_failed": br_fr,
        "pdf": status(pdf),
        "pdfa": f"PDF/A-{flavour.group(1)}" if flavour else "unknown",
        "pdfa_compliant": bool(compliant and compliant.group(1) == "true"),
        "xml": status(xml),
        "notices": notices,
        "errors": errors,
    }


def _verdict(raw: Path) -> dict[str, Any]:
    svrl = raw.with_suffix(".svrl")
    return summarize(raw.read_bytes(), svrl.read_bytes() if svrl.is_file() else None)


def report(raw_dir: Path = RAW_DIR, data_dir: Path = dataset.DATA_DIR) -> dict[str, Any]:
    """The validation report of the dataset in `data_dir`, from the raw reports in `raw_dir`."""
    manifest = dataset.load_manifest(data_dir)
    pdfs = sorted(path for path in manifest["sha256"] if path.startswith("facturx/"))
    files: dict[str, Any] = {}
    for path in pdfs:
        raw = raw_dir / f"{Path(path).stem}.xml"
        verdict = _verdict(raw) if raw.is_file() else {"valid": False}
        files[path] = {"sha256": manifest["sha256"][path], **verdict}
    valid = sum(1 for entry in files.values() if entry["valid"])
    notices = sorted({n for entry in files.values() for n in entry.get("notices", [])})
    return {
        "validator": VALIDATOR,
        "dataset": {"version": manifest["version"], "manifest_sha256": dataset.digest_of(data_dir)},
        "checks": [
            "XSD Factur-X 1.0 EN 16931",
            "Schematron EN 16931 (CII)",
            "PDF/A-3 (veraPDF)",
            "Schematron BR-FR (CTC-FR) 1.4.0.04, FNFE-MPE",
        ],
        "notices_note": (
            "Notices come from the XRechnung (German CIUS) rules that Mustang also runs; "
            "they do not make a file invalid under EN 16931 or Factur-X."
        ),
        "total": len(files),
        "valid": valid,
        "notices": notices,
        "files": files,
    }


def render(data: dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
