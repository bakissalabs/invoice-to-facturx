.PHONY: setup check lint types test data verify-data validate validate-check api up

UV := uv run --locked

setup:
	uv sync --locked

## check: everything a pull request must pass (needs Docker for the validator)
check: lint types test verify-data validate-check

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

api:
	$(UV) uvicorn invoice_to_facturx.api:app --reload

## up: the API in Docker, on http://127.0.0.1:8000
up:
	docker compose up -d --build --wait api
