# Changelog

## 0.1.0 - 2026-12-21

First release.

- Dataset 1.1.0: 99 French invoices as noisy photos, Factur-X files and ground truth; every file
  valid under Mustang (EN 16931, PDF/A-3b) and the French BR-FR rules.
- An extraction graph: transcription, extraction into a strict schema, deterministic checks,
  targeted retries, a review queue for what stays in doubt.
- Generation of the Factur-X and deposit on a PA (reformock), status followed by signed webhooks.
- A benchmark of a local model and Claude on 40 invoices: field accuracy, valid Factur-X, cost
  per invoice, latency.
- A quality gate on 10 invoices, replayed on every pull request.
- Review front, API, MCP tools, Docker Compose setup, optional Langfuse tracing.
