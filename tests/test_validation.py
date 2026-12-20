from __future__ import annotations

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
