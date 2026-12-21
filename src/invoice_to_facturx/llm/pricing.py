"""List prices, to turn recorded token counts into what a run costs."""

from __future__ import annotations

from dataclasses import dataclass

from invoice_to_facturx.llm.providers import Spec, Usage


@dataclass(frozen=True, slots=True)
class Price:
    """US dollars per million tokens."""

    input: float
    output: float
    cache_read: float = 0.0
    cache_write: float = 0.0


PRICES: dict[str, Price] = {
    # The local model runs on the machine: no bill, only electricity.
    "qwen4": Price(0, 0),
    # platform.claude.com pricing, December 2026: cache writes at 1.25x the input price.
    "claude-opus-5-5": Price(4.0, 20.0, cache_read=0.20, cache_write=5.0),
}


def cost(spec: Spec, usage: Usage) -> float:
    """What one request cost, in US dollars."""
    price = PRICES[spec.model]
    total = (
        usage.input_tokens * price.input
        + usage.output_tokens * price.output
        + usage.cache_read_tokens * price.cache_read
        + usage.cache_write_tokens * price.cache_write
    )
    # The Batches API bills every token at half the price.
    return total / 1_000_000 * (0.5 if usage.service == "batch" else 1)
