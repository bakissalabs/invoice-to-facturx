.PHONY: setup check lint types test data verify-data validate validate-check bench bench-check \
	record openapi openapi-check web web-check api up e2e tracing

UV := uv run --locked
NPM := npm --prefix web

setup:
	uv sync --locked
	$(NPM) ci

## check: everything a pull request must pass; models are replayed, never called (needs Docker
## for the validator)
check: lint types test verify-data validate-check bench-check openapi-check web-check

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

## bench: rewrite reports/extraction.{json,md} from the recorded answers in replays/
bench:
	$(UV) facturx-data bench

bench-check:
	$(UV) facturx-data bench --check

## record: ask the local model at LOCAL_LLM_URL for the answers never recorded, then bench
record:
	$(UV) facturx-data bench --record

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
