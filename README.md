# invoice-to-facturx

Turns photos of French invoices into Factur-X files (EN 16931) that pass the official
validators. This first part ships the test bed: 99 invoices, each as a noisy photo, a validated
Factur-X and a field-by-field ground truth.

Technical demo. The author is an integrator, never a certified e-invoicing platform (PA). No
warranty of tax compliance, no warranty of any kind.

## Quick start

Needs Python 3.13, [uv](https://docs.astral.sh/uv/) and Docker.

```sh
make setup      # install dependencies
make check      # lint, types, tests, dataset replay, Mustang validation (builds the validator)
make data       # regenerate data/dataset/
make validate   # validate every Factur-X, rewrite reports/validation.json
make up         # the dataset over HTTP on http://127.0.0.1:8000 (Docker)
```

The API is read-only: `GET /invoices?noise=3&layout=banded&trap=stamp`, `GET /invoices/{id}`
(ground truth), `GET /invoices/{id}/photo`, `GET /invoices/{id}/facturx`.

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
