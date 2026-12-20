"""Where extractions live between requests: SQLite for their state and journal, files for the
photo and the Factur-X.

One database file holds the extractions, their journal, the PA subscription and the webhook
deliveries already applied. LangGraph keeps its checkpoints beside it, in `checkpoints.sqlite`.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast

type Status = Literal[
    "queued",
    "extracting",
    "review",
    "generating",
    "generated",
    "submitting",
    "submitted",
    "rejected",
    "failed",
    "submit_failed",
]
STATUSES: tuple[Status, ...] = (
    "queued",
    "extracting",
    "review",
    "generating",
    "generated",
    "submitting",
    "submitted",
    "rejected",
    "failed",
    "submit_failed",
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS extractions (
    id TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    source TEXT NOT NULL,
    photo_sha256 TEXT NOT NULL,
    status TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    transcript TEXT,
    fields TEXT,
    issues TEXT NOT NULL DEFAULT '[]',
    review_reasons TEXT NOT NULL DEFAULT '[]',
    retries INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0,
    model_seconds REAL NOT NULL DEFAULT 0,
    invoice_number TEXT,
    facturx_sha256 TEXT,
    flow_id TEXT,
    pa_status_code TEXT,
    pa_status_name TEXT,
    pa_status_at TEXT,
    error TEXT
);
CREATE INDEX IF NOT EXISTS extractions_status ON extractions (status);
CREATE INDEX IF NOT EXISTS extractions_number ON extractions (invoice_number);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    extraction_id TEXT NOT NULL REFERENCES extractions (id),
    at TEXT NOT NULL,
    kind TEXT NOT NULL,
    actor TEXT NOT NULL,
    detail TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_extraction ON events (extraction_id);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS deliveries (flow_id TEXT PRIMARY KEY, received_at TEXT NOT NULL);
"""

JSON_COLUMNS = ("fields", "issues", "review_reasons")


def now() -> str:
    """UTC, to the second, ISO 8601."""
    return datetime.now(UTC).replace(microsecond=0).isoformat()


@dataclass(frozen=True, slots=True)
class Event:
    """One line of an extraction's journal."""

    at: str
    kind: str
    actor: str
    detail: dict[str, Any]


class NotFoundError(LookupError):
    """No extraction with this id."""


class Store:
    """SQLite and the files beside it. Safe to share between threads."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "photos").mkdir(exist_ok=True)
        (directory / "facturx").mkdir(exist_ok=True)
        self.path = directory / "extractions.sqlite"
        self.conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(SCHEMA)
        self._lock = threading.RLock()

    def close(self) -> None:
        """Close the database; the store is unusable afterwards."""
        with self._lock:
            self.conn.close()

    def _rows(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        """A read, fetched whole under the lock: the one connection serves every thread."""
        with self._lock:
            return self.conn.execute(sql, params).fetchall()

    def _row(self, sql: str, params: tuple[Any, ...]) -> sqlite3.Row | None:
        rows = self._rows(sql, params)
        return rows[0] if rows else None

    @contextmanager
    def transaction(self) -> Generator[sqlite3.Connection]:
        """One write at a time, all or nothing."""
        with self._lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield self.conn
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            self.conn.execute("COMMIT")

    # Files ---------------------------------------------------------------------------------

    def photo_path(self, extraction_id: str) -> Path:
        # JPEG or PNG: readers go by the bytes (`photo_media_type`), never by this name.
        """Where the photo of an extraction is kept."""
        return self.directory / "photos" / f"{extraction_id}.jpg"

    def facturx_path(self, extraction_id: str) -> Path:
        """Where the generated Factur-X of an extraction is kept."""
        return self.directory / "facturx" / f"{extraction_id}.pdf"

    def photo(self, extraction_id: str) -> bytes:
        """The photo of an extraction, as sent."""
        return self.photo_path(extraction_id).read_bytes()

    # Extractions ---------------------------------------------------------------------------

    def create(  # noqa: PLR0913 - one column each
        self, extraction_id: str, *, source: str, photo: bytes, photo_sha256: str,
        provider: str, model: str,
    ) -> None:  # fmt: skip
        """A new extraction, queued, its photo on disk."""
        self.photo_path(extraction_id).write_bytes(photo)
        stamp = now()
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO extractions (id, created_at, updated_at, source, photo_sha256, "
                "status, provider, model) VALUES (?, ?, ?, ?, ?, 'queued', ?, ?)",
                (extraction_id, stamp, stamp, source, photo_sha256, provider, model),
            )
            self._event(conn, extraction_id, "queued", "system", {"source": source})

    def update(self, extraction_id: str, **values: Any) -> None:
        """Set columns of one extraction; JSON columns take Python values."""
        if not values:
            return
        for column in JSON_COLUMNS:
            if column in values:
                values[column] = json.dumps(values[column], ensure_ascii=False)
        values["updated_at"] = now()
        assignments = ", ".join(f"{column} = ?" for column in values)
        with self.transaction() as conn:
            cursor = conn.execute(
                f"UPDATE extractions SET {assignments} WHERE id = ?",  # noqa: S608 - column names are ours
                (*values.values(), extraction_id),
            )
            if cursor.rowcount == 0:
                raise NotFoundError(extraction_id)

    def add_cost(self, extraction_id: str, cost_usd: float, seconds: float) -> None:
        """Add one model call's cost and time to an extraction."""
        with self.transaction() as conn:
            conn.execute(
                "UPDATE extractions SET cost_usd = cost_usd + ?, "
                "model_seconds = model_seconds + ? WHERE id = ?",
                (cost_usd, seconds, extraction_id),
            )

    def get(self, extraction_id: str) -> dict[str, Any]:
        """One extraction, JSON columns decoded; `NotFoundError` if unknown."""
        row = self._row("SELECT * FROM extractions WHERE id = ?", (extraction_id,))
        if row is None:
            raise NotFoundError(extraction_id)
        return _decoded(row)

    def list(self, status: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
        """Most recent first."""
        if status is None:
            rows = self._rows(
                "SELECT * FROM extractions ORDER BY created_at DESC, id DESC LIMIT ?", (limit,)
            )
        else:
            rows = self._rows(
                "SELECT * FROM extractions WHERE status = ? "
                "ORDER BY created_at DESC, id DESC LIMIT ?",
                (status, limit),
            )
        return [_decoded(row) for row in rows]

    def submitted_with_number(self, invoice_number: str) -> list[dict[str, Any]]:
        """The extractions submitted to the PA under this invoice number, latest first."""
        rows = self._rows(
            "SELECT * FROM extractions WHERE invoice_number = ? AND flow_id IS NOT NULL "
            "ORDER BY updated_at DESC, id DESC",
            (invoice_number,),
        )
        return [_decoded(row) for row in rows]

    # Journal -------------------------------------------------------------------------------

    def _event(
        self, conn: sqlite3.Connection, extraction_id: str, kind: str, actor: str,
        detail: dict[str, Any],
    ) -> None:  # fmt: skip
        conn.execute(
            "INSERT INTO events (extraction_id, at, kind, actor, detail) VALUES (?, ?, ?, ?, ?)",
            (extraction_id, now(), kind, actor, json.dumps(detail, ensure_ascii=False)),
        )

    def event(
        self, extraction_id: str, kind: str, actor: str = "agent",
        detail: dict[str, Any] | None = None,
    ) -> None:  # fmt: skip
        """Add a step to an extraction's journal."""
        with self.transaction() as conn:
            self._event(conn, extraction_id, kind, actor, detail or {})

    def events(self, extraction_id: str) -> list[Event]:
        """The journal of an extraction, oldest first."""
        rows = self._rows(
            "SELECT at, kind, actor, detail FROM events WHERE extraction_id = ? ORDER BY id",
            (extraction_id,),
        )
        return [Event(r["at"], r["kind"], r["actor"], json.loads(r["detail"])) for r in rows]

    # PA ------------------------------------------------------------------------------------

    def setting(self, key: str) -> str | None:
        """A stored setting, or None."""
        row = self._row("SELECT value FROM settings WHERE key = ?", (key,))
        return None if row is None else cast(str, row["value"])

    def set_setting(self, key: str, value: str) -> None:
        """Store a setting, replacing any previous value."""
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO settings (key, value) VALUES (?, ?) "
                "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    def delivered(self, flow_id: str) -> bool:
        """Whether a webhook about this flow was already applied."""
        return self._row("SELECT 1 FROM deliveries WHERE flow_id = ?", (flow_id,)) is not None

    def record_delivery(self, flow_id: str) -> None:
        """Mark a webhook as applied, once it was: a failed one must stay retryable."""
        with self.transaction() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO deliveries (flow_id, received_at) VALUES (?, ?)",
                (flow_id, now()),
            )


def _decoded(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    for column in JSON_COLUMNS:
        if data.get(column) is not None:
            data[column] = json.loads(data[column])
    return data
