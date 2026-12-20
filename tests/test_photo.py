from __future__ import annotations

import io
from collections.abc import Callable

from PIL import Image

from invoice_to_facturx import photo, render
from invoice_to_facturx.derive import Sample


def test_photos_are_reproducible_and_sized_by_level(pick: Callable[[str], Sample]) -> None:
    sample = pick("stamp")
    printed = render.render(sample.invoice, sample.difficulty.layout)
    shots = {
        level: photo.photograph(
            printed.pdf, sample.difficulty.annotations, printed.anchors, level, 7
        )
        for level in range(4)
    }
    again = photo.photograph(printed.pdf, sample.difficulty.annotations, printed.anchors, 3, 7)
    assert shots[3] == again
    for level, data in shots.items():
        image = Image.open(io.BytesIO(data))
        assert image.format == "JPEG"
        assert max(image.size) == photo.LEVELS[level].long_side
    assert len(set(shots.values())) == 4


def test_seed_is_per_invoice() -> None:
    assert photo.seed_for(1, "INV-001") == photo.seed_for(1, "INV-001")
    assert photo.seed_for(1, "INV-001") != photo.seed_for(1, "INV-002")
    assert photo.seed_for(1, "INV-001") != photo.seed_for(2, "INV-001")


def test_every_anchor_a_mark_needs_exists(samples: tuple[Sample, ...]) -> None:
    for sample in samples[:12]:
        anchors = render.render(sample.invoice, sample.difficulty.layout).anchors
        assert {"top", "bottom", "margin", "totals", "total_due", "middle"} <= set(anchors)
