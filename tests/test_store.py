"""The extraction store under the API's thread pool."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from invoice_to_facturx.agent.store import Store


def test_reads_and_writes_from_many_threads(tmp_path: Path) -> None:
    store = Store(tmp_path)
    try:
        store.create(
            extraction_id="x",
            source="test",
            photo=b"",
            photo_sha256="",
            provider="local",
            model="m",
        )

        def work(i: int) -> int:
            store.event("x", "note", detail={"i": i})
            store.get("x")
            store.list()
            return len(store.events("x"))

        with ThreadPoolExecutor(8) as pool:
            counts = list(pool.map(work, range(400)))
        assert max(counts) == 401
        assert len(store.events("x")) == 401
    finally:
        store.close()
