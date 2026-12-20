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


def test_summary_of_a_valid_report() -> None:
    assert validation.summarize(VALID) == {
        "valid": True,
        "pdf": "valid",
        "pdfa": "PDF/A-3b",
        "pdfa_compliant": True,
        "xml": "valid",
        "notices": ["BR-DE-15", "PEPPOL-EN16931-R010"],
        "errors": [],
    }


def test_summary_of_an_invalid_report() -> None:
    summary = validation.summarize(INVALID)
    assert not summary["valid"]
    assert summary["pdfa"] == "PDF/A-1b"
    assert not summary["pdfa_compliant"]
    assert summary["errors"] == ["Not a PDF/A-3"]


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
