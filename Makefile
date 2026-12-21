.PHONY: setup check lint types test data verify-data validate validate-check bench bench-check \
	record record-claude gate gate-live openapi openapi-check web web-check api up e2e tracing

UV := uv run --locked
# Where the Anthropic key is read from, for the targets that call Claude (never logged).
ENV_FILE ?= .env
NPM := npm --prefix web
# numpy picks its float routines by CPU: with AVX-512 they differ from AVX2 and ARM in the last
# bits, enough to change some photo pixels. Without them the photos regenerate byte for byte on
# macOS arm64 and Linux arm64 and x86-64.
ifeq ($(shell uname -m),x86_64)
export NPY_DISABLE_CPU_FEATURES := AVX512F AVX512_SKX AVX512_ICL AVX512_SPR
endif

setup:
	uv sync --locked
	$(NPM) ci

## check: everything a pull request must pass; models are replayed, never called (needs Docker
## for the validator)
check: lint types test verify-data validate-check bench-check gate openapi-check web-check

lint:
	$(UV) ruff check .
	$(UV) ruff format --check .

types:
	$(UV) pyright

test:
	$(UV) pytest

## data: regenerate the dataset (Factur-X, photos, ground truth, manifest)
data:
	$(UV) facturx-data generate

verify-data:
	$(UV) facturx-data verify

## validate: run Mustang over every Factur-X and rewrite reports/validation.json
validate:
	$(UV) facturx-data validate

validate-check:
	$(UV) facturx-data validate --check

## bench: rewrite reports/extraction*.{json,md} and reports/benchmark.md from the recorded
## answers in replays/, every provider; Mustang validates the Factur-X made from what was read
bench:
	$(UV) facturx-data bench

bench-check:
	$(UV) facturx-data bench --check

## record: ask the local model at LOCAL_LLM_URL for the answers never recorded, then bench
record:
	$(UV) facturx-data bench --record

## record-claude: the same for Claude, through the Batches API with the instructions cached,
## then the gate's invoices timed with plain calls. Costs money: about $1.50 for both.
record-claude:
	$(UV) --env-file $(ENV_FILE) facturx-data bench --provider claude --record --batch
	$(UV) --env-file $(ENV_FILE) facturx-data bench --provider claude --record --latency

## gate: the gate's 10 invoices replayed, held to gate.json
gate:
	$(UV) facturx-data gate

## gate-live: the same with real calls to Claude through the Batches API, by hand before a
## release (about $0.30)
gate-live:
	$(UV) --env-file $(ENV_FILE) facturx-data gate --live --provider claude

## openapi: rewrite openapi.json, the API contract, from the code
openapi:
	$(UV) facturx-data openapi

openapi-check:
	$(UV) facturx-data openapi --check

## web: build the review front into web/dist, served by the API
web:
	$(NPM) ci
	$(NPM) run build

web-check:
	$(NPM) ci
	$(NPM) run lint
	$(NPM) run build

api: web
	$(UV) uvicorn invoice_to_facturx.api:app --reload

## up: the API, the review front and the PA mock in Docker: http://127.0.0.1:8000 (left running)
up:
	docker compose up -d --build --wait api pa

## e2e: one photo from the API to the PA's last status, against `make up`
e2e:
	$(UV) python scripts/e2e.py

## tracing: self-hosted Langfuse on http://127.0.0.1:3001 (left running)
tracing:
	docker compose --profile tracing up -d --wait langfuse-web langfuse-worker
