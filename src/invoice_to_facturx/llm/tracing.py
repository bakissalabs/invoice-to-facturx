"""Langfuse traces of real model calls, when `LANGFUSE_PUBLIC_KEY` is set.

Replayed answers are not traced: they cost nothing and were traced when recorded. Images are
traced by their size and hash, not their bytes.
"""

from __future__ import annotations

import hashlib
import os

from invoice_to_facturx.llm.pricing import cost
from invoice_to_facturx.llm.replay import Recorded


def enabled() -> bool:
    """Tracing is on when Langfuse keys are in the environment."""
    return bool(os.environ.get("LANGFUSE_PUBLIC_KEY") and os.environ.get("LANGFUSE_SECRET_KEY"))


def trace_calls(recorded: Recorded, name: str) -> None:
    """One trace for the real calls not traced yet, one generation per call. They are taken
    off `recorded` either way: a long-running API must not keep every photo it sent."""
    calls = recorded.take_calls()
    if not enabled() or not calls:
        return
    from langfuse import get_client  # noqa: PLC0415 - loaded only when tracing is on

    client = get_client()
    spec = recorded.spec
    with client.start_as_current_observation(
        name=name, as_type="chain", metadata={"provider": spec.provider, "calls": len(calls)}
    ):
        for request, reply in calls:
            usage = reply.usage
            images = [
                f"{i.media_type} {len(i.data)} bytes sha256:{hashlib.sha256(i.data).hexdigest()[:16]}"  # noqa: E501
                for i in request.images
            ]
            with client.start_as_current_observation(
                name="generation",
                as_type="generation",
                model=spec.model,
                model_parameters={k: str(v) for k, v in spec.params.items()},
                input=[
                    {"role": "system", "content": request.system},
                    {"role": "user", "content": [*images, request.text]},
                ],
                output=reply.text,
                usage_details={
                    "input": usage.input_tokens,
                    "output": usage.output_tokens,
                    "cache_read_input_tokens": usage.cache_read_tokens,
                    "cache_creation_input_tokens": usage.cache_write_tokens,
                },
                cost_details={"total": cost(spec, usage)},
                metadata={"seconds": reply.seconds},
            ):
                pass
    client.flush()
