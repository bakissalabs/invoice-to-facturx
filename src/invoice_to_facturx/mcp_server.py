"""The agent's tools over MCP, for an assistant or another agent on the same machine.

Three tools, the same functions the graph calls: `validate_invoice`, `generate_facturx` and
`submit_facturx`. It runs over stdio only (`facturx-mcp`): an internal tool, never exposed on
the network, since `submit_facturx` deposits on a PA with this machine's credentials.
"""

from __future__ import annotations

import base64
import hashlib
import os
from typing import Any

from mcp.server.mcpserver import MCPServer

from invoice_to_facturx import pa
from invoice_to_facturx.agent import tools
from invoice_to_facturx.agent.schema import ExtractedInvoice

server = MCPServer(
    name="invoice-to-facturx",
    instructions=(
        "Validate invoice fields read from a French invoice, turn them into a Factur-X "
        "EN 16931, and deposit it on the configured e-invoicing platform (PA)."
    ),
)


@server.tool()
def validate_invoice(fields: ExtractedInvoice) -> dict[str, Any]:
    """Check sums, VAT, SIREN, VAT number, IBAN and dates. `valid` is true when nothing fails."""
    issues = tools.validate(fields)
    return {"valid": not issues, "issues": [issue.as_dict() for issue in issues]}


@server.tool()
def generate_facturx(fields: ExtractedInvoice, invoice_id: str = "mcp") -> dict[str, Any]:
    """The Factur-X of valid fields: PDF/A-3 with its EN 16931 XML, base64-encoded."""
    try:
        generated = tools.generate(fields, invoice_id)
    except tools.InvalidInvoiceError as error:
        return {"generated": False, "issues": [issue.as_dict() for issue in error.issues]}
    return {
        "generated": True,
        "invoice_number": generated.invoice_number,
        "sha256": hashlib.sha256(generated.pdf).hexdigest(),
        "pdf_base64": base64.b64encode(generated.pdf).decode(),
    }


def _client() -> pa.Client:
    url = os.environ.get("PA_URL")
    if not url:
        raise RuntimeError("PA_URL is not set: no PA to deposit on")
    return pa.Client(
        url,
        os.environ.get("PA_CLIENT_ID") or "test-client",
        os.environ.get("PA_CLIENT_SECRET") or "test-secret",
    )


@server.tool()
def submit_facturx(pdf_base64: str, invoice_number: str, tracking_id: str) -> dict[str, Any]:
    """Deposit a Factur-X on the PA at `PA_URL`; returns the PA's flow id."""
    try:
        pdf = base64.b64decode(pdf_base64, validate=True)
    except ValueError:
        return {"submitted": False, "error": "pdf_base64 is not base64"}
    if not pdf.startswith(b"%PDF-"):
        return {"submitted": False, "error": "not a PDF"}
    try:
        flow_id = tools.submit(_client(), pdf, invoice_number, tracking_id)
    except (pa.PAError, RuntimeError) as error:  # RuntimeError: no PA configured
        return {"submitted": False, "error": str(error)}
    return {"submitted": True, "flow_id": flow_id}


def main() -> None:
    """Serve the tools over stdio."""
    server.run("stdio")


if __name__ == "__main__":
    main()
