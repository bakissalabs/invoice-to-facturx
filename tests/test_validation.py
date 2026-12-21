from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from invoice_to_facturx import validation

VALID = b"""<?xml version="1.0" encoding="UTF-8"?>
<validation filename="INV-001.pdf" datetime="2026-12-20 15:23:04">
  <pdf>ValidationResult [flavour=3b, totalAssertions=3242, assertions=[], isCompliant=true]
    <summary status="valid"/>
  </pdf>
  <xml>
    <messages>
      <notice type="27">Buyer electronic address MUST be provided [ID PEPPOL-EN16931-R010]</notice>
      <notice type="27">[BR-DE-15] Buyer reference [ID BR-DE-15] from XRechnung</notice>
    </messages>
    <summary status="valid"/>
  </xml>
  <messages></messages>
  <summary status="valid"/>
</validation>
"""

INVALID = b"""<?xml version="1.0" encoding="UTF-8"?>
<validation filename="INV-002.pdf">
  <pdf>ValidationResult [flavour=1b, assertions=[...], isCompliant=false]
    <messages><error type="23">Not a PDF/A-3</error></messages>
    <summary status="invalid"/>
  </pdf>
  <xml><summary status="valid"/></xml>
  <summary status="invalid"/>
</validation>
"""


SVRL_OK = b"""<svrl:schematron-output xmlns:svrl="http://purl.oclc.org/dsdl/svrl">
  <svrl:fired-rule context="/rsm:CrossIndustryInvoice"/>
</svrl:schematron-output>"""

SVRL_FAILED = b"""<svrl:schematron-output xmlns:svrl="http://purl.oclc.org/dsdl/svrl">
  <svrl:failed-assert id="BR-FR-12_BT-49"><svrl:text>BT-49</svrl:text></svrl:failed-assert>
  <svrl:failed-assert id="BR-FR-08_BT-23"><svrl:text>BT-23</svrl:text></svrl:failed-assert>
</svrl:schematron-output>"""


def test_summary_of_a_valid_report() -> None:
    assert validation.summarize(VALID, SVRL_OK) == {
        "valid": True,
        "br_fr": "valid",
        "br_fr_failed": [],
        "pdf": "valid",
        "pdfa": "PDF/A-3b",
        "pdfa_compliant": True,
        "xml": "valid",
        "notices": ["BR-DE-15", "PEPPOL-EN16931-R010"],
        "errors": [],
    }


def test_summary_of_an_invalid_report() -> None:
    summary = validation.summarize(INVALID, SVRL_OK)
    assert not summary["valid"]
    assert summary["pdfa"] == "PDF/A-1b"
    assert not summary["pdfa_compliant"]
    assert summary["errors"] == ["Not a PDF/A-3"]


def test_a_failed_french_rule_makes_a_valid_en16931_file_invalid() -> None:
    summary = validation.summarize(VALID, SVRL_FAILED)
    assert summary["xml"] == "valid"
    assert not summary["valid"]
    assert summary["br_fr_failed"] == ["BR-FR-08_BT-23", "BR-FR-12_BT-49"]


def test_french_rules_that_did_not_run_are_not_a_pass() -> None:
    assert not validation.summarize(VALID)["valid"]


def _exits_with(code: int) -> Callable[..., subprocess.CompletedProcess[str]]:
    def fake(*_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args=(), returncode=code, stdout="", stderr="boom")

    return fake


@pytest.mark.parametrize("code", [0, validation.SOME_INVALID])
def test_a_verdict_is_a_result(code: int, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subprocess, "run", _exits_with(code))
    validation.run(tmp_path)


def test_a_crashed_validator_is_an_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subprocess, "run", _exits_with(1))
    with pytest.raises(validation.ValidationError, match="boom"):
        validation.run(tmp_path)
