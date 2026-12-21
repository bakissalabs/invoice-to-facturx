"""Model providers: the local model and Claude, behind one small interface.

Keys come from the environment and are never logged. A provider is only built when a live
call is asked for: tests and `make check` replay recorded answers and need no key.
"""

from __future__ import annotations

import base64
import os
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol, cast

if TYPE_CHECKING:
    from openai.types.chat import ChatCompletion


@dataclass(frozen=True, slots=True)
class Image:
    """A JPEG or PNG sent with a prompt."""

    data: bytes
    media_type: str = "image/jpeg"

    @classmethod
    def of(cls, data: bytes) -> Image:
        """The image with the media type its bytes have: APIs refuse a mismatch."""
        return cls(data, photo_media_type(data))


PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


def photo_media_type(data: bytes) -> str:
    """`image/png` or `image/jpeg`, the two kinds of photo the API accepts."""
    return "image/png" if data.startswith(PNG_SIGNATURE) else "image/jpeg"


@dataclass(frozen=True, slots=True)
class Request:
    """One question: instructions, a text, images, and the JSON schema of the answer if any."""

    system: str
    text: str
    images: tuple[Image, ...] = ()
    schema: Mapping[str, Any] | None = None
    max_tokens: int = 4000


@dataclass(frozen=True, slots=True)
class Usage:
    """Tokens billed for one request."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    service: str = "standard"
    """`batch` when answered through a batch API, billed at half the price."""


@dataclass(frozen=True, slots=True)
class Reply:
    """A raw model answer and what it cost to get. `text` is empty when the answer was cut."""

    text: str
    usage: Usage
    seconds: float


@dataclass(frozen=True, slots=True)
class Spec:
    """Everything that shapes an answer, so that a recorded answer is only reused for it."""

    provider: str
    model: str
    params: Mapping[str, Any] = field(default_factory=dict[str, Any])


class Provider(Protocol):
    """Sends requests to a model."""

    spec: Spec

    def complete(self, requests: Mapping[str, Request]) -> dict[str, Reply]:
        """Answer every request, keyed as given."""
        ...


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


class OpenAICompatible:
    """A chat-completions endpoint with images and JSON-schema output, such as llama-server."""

    def __init__(self, spec: Spec, base_url: str, api_key: str) -> None:
        from openai import OpenAI  # noqa: PLC0415 - only live runs need the SDK loaded

        self.spec = spec
        self.client = OpenAI(base_url=base_url, api_key=api_key, max_retries=2, timeout=600)

    def complete(self, requests: Mapping[str, Request]) -> dict[str, Reply]:
        """One request at a time: a local model serves one."""
        replies: dict[str, Reply] = {}
        params = dict(self.spec.params)
        extra_body = params.pop("extra_body", None)
        for key, request in requests.items():
            content: list[dict[str, Any]] = [
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{image.media_type};base64,{_b64(image.data)}"},
                }
                for image in request.images
            ]
            content.append({"type": "text", "text": request.text})
            options: dict[str, Any] = {}
            if request.schema is not None:
                options["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {"name": "answer", "schema": request.schema, "strict": True},
                }
            start = time.monotonic()
            # Parameters vary per provider, so the SDK's overloads cannot type this call.
            create = cast(Any, self.client.chat.completions).create
            response = cast(
                "ChatCompletion",
                create(
                    model=self.spec.model,
                    messages=[
                        {"role": "system", "content": request.system},
                        {"role": "user", "content": content},
                    ],
                    max_tokens=request.max_tokens,
                    extra_body=extra_body,
                    **options,
                    **params,
                ),
            )
            choice = response.choices[0]
            usage = response.usage
            replies[key] = Reply(
                # A cut answer is half a JSON object: read back as no answer.
                text="" if choice.finish_reason == "length" else choice.message.content or "",
                usage=Usage(
                    input_tokens=usage.prompt_tokens if usage else 0,
                    output_tokens=usage.completion_tokens if usage else 0,
                ),
                seconds=round(time.monotonic() - start, 2),
            )
        return replies


def _key(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"{name} is not set; pass --env-file or export it")
    return value


class Claude:
    """Claude through the Messages API, one request at a time, instructions cached."""

    def __init__(self, spec: Spec) -> None:
        import anthropic  # noqa: PLC0415 - only live runs need the SDK loaded

        self.spec = spec
        self.client = anthropic.Anthropic(api_key=_key("ANTHROPIC_API_KEY"), max_retries=4)

    def params(self, request: Request) -> dict[str, Any]:
        """The Messages API parameters of one request."""
        content: list[Any] = [
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": image.media_type,
                    "data": _b64(image.data),
                },
            }
            for image in request.images
        ]
        content.append({"type": "text", "text": request.text})
        options: dict[str, Any] = dict(self.spec.params)
        # Thinking cannot be turned off and counts against max_tokens: without room for it, an
        # answer the local model gives in full would come back cut.
        extra = int(options.pop("max_tokens_extra", 0))
        if request.schema is not None:
            options["output_config"] = {
                "format": {"type": "json_schema", "schema": request.schema},
                **options.pop("output_config", {}),
            }
        return {
            "model": self.spec.model,
            "max_tokens": request.max_tokens + extra,
            "system": [
                {"type": "text", "text": request.system, "cache_control": {"type": "ephemeral"}}
            ],
            "messages": [{"role": "user", "content": content}],
            **options,
        }

    @staticmethod
    def reply(message: Any, seconds: float, service: str = "standard") -> Reply:
        """A Messages API answer as a `Reply`; a cut or refused answer has no text."""
        text = next((b.text for b in message.content if b.type == "text"), "")
        if message.stop_reason in {"refusal", "max_tokens"}:
            text = ""
        u = message.usage
        return Reply(
            text=text,
            usage=Usage(
                input_tokens=u.input_tokens,
                output_tokens=u.output_tokens,
                cache_read_tokens=u.cache_read_input_tokens or 0,
                cache_write_tokens=u.cache_creation_input_tokens or 0,
                service=service,
            ),
            seconds=seconds,
        )

    def complete(self, requests: Mapping[str, Request]) -> dict[str, Reply]:
        """One Messages API call per request."""
        replies: dict[str, Reply] = {}
        for key, request in requests.items():
            start = time.monotonic()
            message = cast(Any, self.client.messages).create(**self.params(request))
            replies[key] = self.reply(message, round(time.monotonic() - start, 2))
        return replies


class ClaudeBatch(Claude):
    """Claude through the Message Batches API: half the price, answers within the hour.

    `map` runs graphs side by side and sends their questions together (`batch.Gather`). A reply
    has no latency of its own: its `seconds` is 0.
    """

    def __init__(self, spec: Spec, poll_seconds: float = 20) -> None:
        from invoice_to_facturx.llm.batch import Gather  # noqa: PLC0415 - imports this module

        super().__init__(spec)
        self.poll_seconds = poll_seconds
        self.gather = Gather(self._send)

    def complete(self, requests: Mapping[str, Request]) -> dict[str, Reply]:
        """Answered with the other questions waiting, or on its own outside `map`."""
        return self.gather.complete(requests)

    def map[T](self, jobs: Sequence[Callable[[], T]]) -> list[T]:
        """Run the jobs side by side, their questions sent in batches."""
        return self.gather.map(jobs)

    def _send(self, requests: dict[str, Request]) -> dict[str, Reply]:
        replies: dict[str, Reply] = {}
        todo = dict(requests)
        errors: dict[str, str] = {}
        # One more batch for the requests the API failed on (overloaded, server error): a
        # request it refused as invalid fails the same way again and stops the run.
        for _attempt in range(2):
            batches = cast(Any, self.client.messages.batches)
            batch = batches.create(
                requests=[
                    {"custom_id": key, "params": self.params(request)}
                    for key, request in todo.items()
                ]
            )
            while batch.processing_status != "ended":
                time.sleep(self.poll_seconds)
                batch = batches.retrieve(batch.id)
            errors: dict[str, str] = {}
            for result in batches.results(batch.id):
                if result.result.type == "succeeded":
                    replies[result.custom_id] = self.reply(result.result.message, 0.0, "batch")
                else:
                    errors[result.custom_id] = result.result.type
            todo = {key: todo[key] for key in errors}
            if not todo:
                return replies
        kinds = sorted(set(errors.values()))
        raise RuntimeError(f"{len(todo)} batch requests failed twice: {kinds}")


LOCAL_URL = "http://127.0.0.1:8642/v1"

SPECS: dict[str, Spec] = {
    # A Qwen vision model served by llama-server as `qwen4`, without reasoning, at temperature 0.
    "local": Spec(
        "local",
        "qwen4",
        {"temperature": 0, "extra_body": {"chat_template_kwargs": {"enable_thinking": False}}},
    ),
    # Opus 5.5 at low effort; thinking cannot be turned off, so it gets room on top of the
    # answer's own max_tokens.
    "claude": Spec(
        "claude", "claude-opus-5-5", {"output_config": {"effort": "low"}, "max_tokens_extra": 8000}
    ),
}
"""One configuration per provider. Changing one invalidates its recorded answers."""


def live_provider(name: str, *, batch: bool = False) -> Provider:
    """Build the provider that really calls the model; `batch`: Claude through the Batches API."""
    spec = SPECS[name]
    if name == "local":
        return OpenAICompatible(spec, os.environ.get("LOCAL_LLM_URL") or LOCAL_URL, "local")
    if name == "claude":
        return ClaudeBatch(spec) if batch else Claude(spec)
    raise ValueError(f"unknown provider {name!r}")
