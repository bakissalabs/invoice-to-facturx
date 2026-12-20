# invoice-to-facturx

Turns photos of French invoices into Factur-X files (EN 16931) that pass the official
validators, then deposits them on an e-invoicing platform (PA) and follows their status. It ships
the test bed (99 invoices, each as a noisy photo, a validated Factur-X and a field-by-field ground
truth) and the agent that reads the photos, checks what it read, asks a person when in doubt and
submits the result.

Technical demo. The author is an integrator, never a certified e-invoicing platform (PA). No
warranty of tax compliance, no warranty of any kind.

## Quick start

Needs Python 3.13, [uv](https://docs.astral.sh/uv/), Node 24 and Docker.

```sh
make setup      # install dependencies (Python and the review front)
make check      # lint, types, tests, dataset replay, Mustang, bench replay, API contract, front
make up         # API, review front and PA mock in Docker: http://127.0.0.1:8000
make e2e        # one photo from the API to the PA's last status, against `make up`
```

Other targets: `make data` regenerates `data/dataset/`, `make validate` validates every Factur-X,
`make bench` rewrites the extraction report, `make record` asks the model for what was never
recorded, `make openapi` rewrites the API contract, `make tracing` starts Langfuse.

## Extraction agent

A [LangGraph](https://langchain-ai.github.io/langgraph/) graph in `src/invoice_to_facturx/agent/`:

1. **OCR**: a vision model transcribes the photo and lists what was written by hand or stamped.
2. **Extraction**: a second call turns the transcript into a strict Pydantic model; the JSON
   schema is the model's output grammar, amounts are decimal strings.
3. **Checks**, deterministic (`checks.py`): EN 16931 sums (line nets, VAT per rate, totals,
   amount due), French VAT rates, SIREN key, the VAT number derived from the SIREN, IBAN key,
   dates.
4. **Targeted retry**: when a check fails, the model reads the photo again for the fields that
   check names only, with the error spelled out. Two retries at most.
5. **Review queue**: what still fails, and any amount corrected by hand on the paper, waits for a
   person. The graph stops (`interrupt`) and resumes from its SQLite checkpoint, even after a
   restart. The reviewer approves, corrects the fields or rejects; a correction must pass the
   same checks.
6. **Generation and deposit**: the fields become the Factur-X of `facturx_pdf.py`, which is
   deposited on the PA.

The model is local by default: any OpenAI-compatible server at `LOCAL_LLM_URL` (llama.cpp's
`llama-server` with a Qwen vision model here, thinking off, temperature 0). `EXTRACT_LLM=claude`
switches to Claude through the Messages API (`ANTHROPIC_API_KEY`). Prices are in
`llm/pricing.py`; every call adds its cost and time to the extraction.

**Replayed by default.** Every answer of the model is recorded in `replays/<provider>.json`,
keyed by the SHA-256 of the exact request. `EXTRACT_LLM_MODE=replay` (the default, and what
`make check` and the tests use) answers from there and fails on a request never recorded;
`record` asks the model for what is missing; `live` always asks. Recorded answers are traces of
real runs, so the bench and the tests need neither a model nor a key. With `LANGFUSE_*` set, live
calls are also traced to Langfuse (`make tracing` runs one locally).

## API

FastAPI, contract frozen in [`openapi.json`](openapi.json): `make check` fails if the code and
the file differ, `make openapi` rewrites it.

| Endpoint | What it does |
|---|---|
| `POST /extractions` | A photo (JPEG or PNG, 15 MB at most), or `dataset_id` for one of the 99 photos; 202 |
| `GET /extractions?status=review` | The queue, most recent first |
| `GET /extractions/{id}` | Fields read, failed checks, why it waits, cost, journal, PA status |
| `GET /extractions/{id}/photo`, `/facturx` | The photo, the Factur-X once generated |
| `POST /extractions/{id}/review` | `approve`, `correct` with fields, or `reject`, with the reviewer's name; 409 if not waiting, 422 if the fields fail the checks |
| `POST /extractions/{id}/submit` | Deposit again after the PA refused or failed |
| `GET /invoices`, `/invoices/{id}`, `/photo`, `/facturx` | The dataset, read-only |

The review front (`web/`, Vite and TypeScript, no framework) is built into `web/dist` and served
by the API at `/`: the queue with the photo beside the fields, why each one waits, and the list
of everything sent with its PA status. Light and dark, from 360 px.

The same tools are exposed over MCP for an agent host (`facturx-mcp`, stdio, local only):
`validate_invoice`, `generate_facturx`, `submit_facturx`.

### Measured

`make bench` runs 40 invoices of the dataset through the graph (ten per noise level, the six
handwritten corrections included) up to the review decision, from the recorded answers, and
scores every field against the ground truth: [`reports/extraction.md`](reports/extraction.md).
Recorded on 20 December 2026 with a Qwen vision model quantized IQ4_XS (32 GB), served by
llama.cpp on one local machine shared with other work:

| | |
|---|---|
| Field accuracy before review | 99.1 % (about 47 fields per invoice) |
| Invoices read without a single error | 82.5 % |
| Sent to review | 22.5 %, of which 6/6 handwritten corrections |
| Silent errors (wrong field, every check passed) | 3 invoices: country codes, a buyer name, payment terms; never an amount |
| Model time per invoice, median | 44 s; cost 0 |

Amounts are what the checks hold: every wrong amount the model read either was fixed by a
targeted retry or went to review. Names, addresses and payment terms have no check, so they are
the silent errors left.

## Deposit on a PA

The PA is [reformock](https://github.com/bakissalabs/reformock), a mock of the AFNOR XP Z12-013
Flow Service, built by Compose from a pinned commit. The agent gets an OAuth2 token
(client credentials), deposits the Factur-X as a flow, subscribes once to the lifecycle
webhooks, and verifies each one (HMAC-SHA256 over body and timestamp, five minutes of tolerance,
every signing key it was given). A status arrives as a CDAR message; an older or repeated one
never overwrites a newer. reformock does not read the invoice inside a Factur-X, so the deposit
also sends the invoice number as a form field.

`make e2e` sends a photo through the whole chain: extraction, review if needed (answered from the
ground truth), generation, deposit, every status up to 212 Cashed by signed webhook, then Mustang
on the Factur-X the PA received.

## Dataset

`data/dataset/`:

| Path | Content |
|---|---|
| `facturx/<id>.pdf` | Factur-X: PDF/A-3b with its CII XML (`factur-x.xml`, EN 16931 profile) |
| `photos/<id>.jpg` | A photo of the printed invoice, at one of four noise levels |
| `ground_truth.json` | Every field of every invoice, with its EN 16931 term, and what makes the photo hard |
| `manifest.json` | Version, seed, source, SHA-256 of every file |

The invoices are the 99 synthetic invoices of
[bank-reconciliation-agent](https://github.com/bakissalabs/bank-reconciliation-agent), dataset
1.0.0, copied unchanged into `data/source/` and checked against its manifest. Numbers, parties,
VAT and amounts due stay the same here, so an invoice can be followed from the bank statement to
the Factur-X. What changes is how each one is printed and photographed.

A synthetic invoice printed cleanly is easy to read. The difficulty here is in the extraction
itself:

**Noise levels**, about 25 invoices each:

| Level | Photo |
|---|---|
| 0 | Scan: flat, tilt up to 0.4°, sharp, JPEG quality 92, 1754 px |
| 1 | Careful photo: on a desk, tilt up to 2°, slight perspective, soft uneven light, light blur, quality 85, 1600 px |
| 2 | Quick photo: tilt up to 4°, stronger perspective, one fold, shading, blur, quality 72, 1400 px |
| 3 | Bad photo: tilt up to 7°, steep perspective, two folds, a shadow, motion blur, low contrast, quality 55, 1200 px |

**Layouts**, crossed with every level:

| Layout | What it does |
|---|---|
| `classic` | Seller top left, buyer in a box, ruled table; `1 234,56 €`, `31/07/2026` |
| `banded` | Coloured band, seller only in the footer; `1.234,56 EUR`, `31 juillet 2026` |
| `compact` | Small print, buyer box first, totals in a row; `1234,56`, `2026-07-31` |
| `letter` | No table, one sentence per line, VAT written out; `1 234,56 €`, `31.07.2026` |

**Traps**, listed per invoice in the ground truth:

| Trap | Invoices | What it is |
|---|---|---|
| `multi_vat` | 39 | More than one VAT rate |
| `line_allowance` | 31 | A line discount: net = quantity x unit price - discount |
| `document_allowance` | 18 | A discount at the foot of the invoice lowers one rate's base |
| `handwritten_note` | 57 | Pen notes with no amount: paid on, approval, order, account |
| `handwritten_amount` | 19 | A pen note with an amount that is not the amount due |
| `handwritten_correction` | 6 | The amount due struck through and rewritten by hand: the printed one stands, `review_expected` is true |
| `stamp` | 26 | PAYÉ, REÇU LE, COMPTABILISÉ over the page |
| `seller_in_footer`, `dotted_thousands`, `buyer_first`, `no_table` | 24-25 | Layout traps |

Discounts never change what an invoice is worth: a line discount shows a higher unit price
brought back to the same net amount, a document discount prices one line higher and gives the
difference back at the foot. Pen marks and stamps are on the paper only, never in the Factur-X.

### Reproducible

`make check` rebuilds the whole dataset and compares it byte for byte (`facturx-data verify`).
Every random choice comes from the seed, every photo from a per-invoice seed, and every date in
the PDFs is noon UTC on the issue date. With the libraries of `uv.lock`, the same seed gives the
same files. A change to the output ships as a new version: `verify` fails while
`dataset.PUBLISHED` still holds the old digest.

To depend on the dataset, pin a commit and check the SHA-256 of `data/dataset/manifest.json`
(`1.0.0`: `9eba0b1c289bbfd143080e4a607594bff9fac2d1243102cac127b24c10c079fd`).

## Validation

`make validate` runs [Mustang](https://www.mustangproject.org) 2.17.0 in a container
(`validator/`, images pinned by digest, jar checked by SHA-256) over every Factur-X: Factur-X XSD,
EN 16931 Schematron, and PDF/A-3 through the veraPDF library Mustang embeds.
`reports/validation.json` keeps the verdict and the SHA-256 of each file; `make check` runs the
validator again and fails if any verdict changes.

Result for 1.0.0: **99/99 valid**, PDF/A-3b, XML valid. Mustang also runs the German XRechnung and
Peppol rules and reports six notices on every file (`BR-DE-*`, `PEPPOL-EN16931-R*`: buyer
reference, electronic addresses, seller contact). They do not apply to a French Factur-X and do
not make a file invalid.

Two details of the PDF/A side, for anyone generating Factur-X in Python: ReportLab and
`factur-x` write no output intent, so an sRGB one is added (the LittleCMS profile, its date
fixed); and the XMP of `factur-x` 7.10 declares every namespace on `x:xmpmeta`, which veraPDF
cannot read, so the file gets checked as PDF/A-1b and fails. `facturx_pdf.py` writes the XMP
again with each namespace declared where it is used.

## License

MIT. Third-party notices, including the BSD-3-Clause license of `factur-x` and the Bitstream Vera
font license, are in `THIRD_PARTY_NOTICES.md`.
