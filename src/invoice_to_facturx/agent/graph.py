"""The extraction graph: read the photo, check, read again what is wrong, ask a person if
still in doubt, then generate the Factur-X and deposit it on the PA.

    ocr -> extract -> check -> generate -> submit -> end
                        |  ^
                        v  |
                       retry              (at most MAX_RETRIES times, on the fields at fault)
                        |
                        v
                  queue_review -> review <-> (interrupt: a person approves, corrects or rejects)
                        |
                        v
                   apply_review -> generate | end

`check` runs deterministic rules only: the model is never asked whether its own answer is
right. What a retry does not fix, and every handwritten correction of the amount due, goes to
review. The checkpointer keeps a graph waiting for review across requests and restarts: one
thread per extraction.
"""

# LangGraph overloads carry unbound type variables that strict mode reports on every call.
# pyright: reportUnknownMemberType=false

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any, Literal, NotRequired, TypedDict, cast

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt

from invoice_to_facturx.agent import tools
from invoice_to_facturx.agent.checks import Issue, review_reasons
from invoice_to_facturx.agent.extractor import (
    ExtractionError,
    extract_request,
    fields_to_read,
    merge_retry,
    ocr_request,
    parse_fields,
    retry_request,
)
from invoice_to_facturx.agent.schema import ExtractedInvoice
from invoice_to_facturx.agent.store import Store
from invoice_to_facturx.llm.pricing import cost
from invoice_to_facturx.llm.providers import Provider, Reply, Request
from invoice_to_facturx.llm.replay import Recorded
from invoice_to_facturx.llm.tracing import trace_calls
from invoice_to_facturx.pa import PAError

MAX_RETRIES = 2
"""Targeted reads after the first extraction. A third rarely fixes what two did not."""

type Action = Literal["approve", "correct", "reject"]


class Answer(TypedDict):
    """A reviewer's decision."""

    action: Action
    reviewer: str
    fields: NotRequired[dict[str, Any]]
    """For `correct`: the whole invoice as the reviewer reads it."""
    note: NotRequired[str]


class State(TypedDict):
    """What the checkpointer keeps between requests."""

    extraction_id: str
    transcript: str
    fields: dict[str, Any] | None
    issues: list[dict[str, Any]]
    reasons: list[str]
    retries: int
    outcome: Literal["", "rejected", "failed"]
    answer: NotRequired[Answer]


@dataclass(frozen=True, slots=True)
class Context:
    """What the nodes need and the checkpoint must not hold."""

    store: Store
    provider: Provider
    pa: tools.Depositor | None = None
    """None: stop once the Factur-X is generated."""


def initial(extraction_id: str) -> State:
    """The state a new extraction starts from."""
    return {
        "extraction_id": extraction_id,
        "transcript": "",
        "fields": None,
        "issues": [],
        "reasons": [],
        "retries": 0,
        "outcome": "",
    }


def _ask(context: Context, extraction_id: str, step: str, request: Request) -> Reply:
    """One model call, its cost added to the extraction, traced if it was a real one."""
    provider = context.provider
    reply = provider.complete({step: request})[step]
    context.store.add_cost(extraction_id, cost(provider.spec, reply.usage), reply.seconds)
    if isinstance(provider, Recorded):
        trace_calls(provider, f"{step} {extraction_id}")
    return reply


def _ocr(state: State, runtime: Runtime[Context]) -> dict[str, Any]:
    context, extraction_id = runtime.context, state["extraction_id"]
    context.store.update(extraction_id, status="extracting")
    reply = _ask(context, extraction_id, "ocr", ocr_request(context.store.photo(extraction_id)))
    context.store.update(extraction_id, transcript=reply.text)
    context.store.event(extraction_id, "transcribed", detail={"characters": len(reply.text)})
    return {"transcript": reply.text}


def _extract(state: State, runtime: Runtime[Context]) -> dict[str, Any]:
    context, extraction_id = runtime.context, state["extraction_id"]
    photo = context.store.photo(extraction_id)
    reply = _ask(context, extraction_id, "extract", extract_request(photo, state["transcript"]))
    try:
        fields = parse_fields(reply.text)
    except ExtractionError as error:
        context.store.update(extraction_id, status="failed", error=str(error))
        context.store.event(extraction_id, "failed", detail={"error": str(error)})
        return {"outcome": "failed"}
    return {"fields": fields.model_dump()}


def _check(state: State, runtime: Runtime[Context]) -> dict[str, Any]:
    context, extraction_id = runtime.context, state["extraction_id"]
    fields = ExtractedInvoice.model_validate(state["fields"])
    issues = tools.validate(fields)
    reasons = review_reasons(fields, issues)
    context.store.update(
        extraction_id,
        fields=fields.model_dump(),
        issues=[issue.as_dict() for issue in issues],
        review_reasons=reasons,
        invoice_number=fields.number,
    )
    context.store.event(
        extraction_id, "checked", detail={"issues": [issue.message for issue in issues]}
    )
    return {"issues": [issue.as_dict() for issue in issues], "reasons": reasons}


def _issues(state: State) -> list[Issue]:
    return [
        Issue(str(i["code"]), tuple(cast(list[str], i["fields"])), str(i["message"]))
        for i in state["issues"]
    ]


def _retry(state: State, runtime: Runtime[Context]) -> dict[str, Any]:
    context, extraction_id = runtime.context, state["extraction_id"]
    previous = ExtractedInvoice.model_validate(state["fields"])
    issues = _issues(state)
    fields = fields_to_read(issues)
    photo = context.store.photo(extraction_id)
    request = retry_request(photo, state["transcript"], previous, issues)
    reply = _ask(context, extraction_id, "retry", request)
    retries = state["retries"] + 1
    context.store.update(extraction_id, retries=retries)
    try:
        merged = merge_retry(previous, reply.text, fields)
    except ExtractionError as error:
        context.store.event(
            extraction_id, "retried", detail={"fields": fields, "error": str(error)}
        )
        return {"retries": retries}
    context.store.event(extraction_id, "retried", detail={"fields": list(fields)})
    return {"fields": merged.model_dump(), "retries": retries}


def _after_extract(state: State) -> str:
    return END if state["outcome"] == "failed" else "check"


def _after_check(state: State) -> str:
    if state["outcome"] == "failed":
        return END
    if state["issues"] and state["retries"] < MAX_RETRIES:
        return "retry"
    if state["reasons"]:
        return "queue_review"
    return "generate"


def _queue_review(state: State, runtime: Runtime[Context]) -> dict[str, Any]:
    context, extraction_id = runtime.context, state["extraction_id"]
    context.store.update(extraction_id, status="review")
    context.store.event(extraction_id, "review_requested", detail={"reasons": state["reasons"]})
    return {}


def _review(state: State) -> dict[str, Any]:
    # Nothing else here: LangGraph runs a node again from its start when it resumes, so a write
    # before the interrupt would put the extraction back in the queue once answered.
    answer = cast(Answer, interrupt({"reasons": state["reasons"]}))
    return {"answer": answer}


def _apply_review(state: State, runtime: Runtime[Context]) -> dict[str, Any]:
    context, extraction_id = runtime.context, state["extraction_id"]
    answer = state.get("answer")
    if answer is None:
        raise RuntimeError("resumed without an answer")
    detail: dict[str, Any] = {"action": answer["action"], "note": answer.get("note", "")}
    if answer["action"] == "reject":
        context.store.update(extraction_id, status="rejected")
        context.store.event(extraction_id, "rejected", answer["reviewer"], detail)
        return {"outcome": "rejected"}
    fields = state["fields"]
    if answer["action"] == "correct":
        fields = ExtractedInvoice.model_validate(answer.get("fields")).model_dump()
        context.store.update(extraction_id, fields=fields, issues=[])
    context.store.event(extraction_id, "reviewed", answer["reviewer"], detail)
    return {"fields": fields, "issues": []}


def _after_review(state: State) -> str:
    return END if state["outcome"] == "rejected" else "generate"


def _generate(state: State, runtime: Runtime[Context]) -> dict[str, Any]:
    context, extraction_id = runtime.context, state["extraction_id"]
    context.store.update(extraction_id, status="generating")
    fields = ExtractedInvoice.model_validate(state["fields"])
    generated = tools.generate(fields, extraction_id)
    context.store.facturx_path(extraction_id).write_bytes(generated.pdf)
    digest = hashlib.sha256(generated.pdf).hexdigest()
    context.store.update(
        extraction_id, facturx_sha256=digest, invoice_number=generated.invoice_number
    )
    context.store.event(extraction_id, "generated", detail={"sha256": digest})
    return {}


def _submit(state: State, runtime: Runtime[Context]) -> dict[str, Any]:
    submit(runtime.context.store, runtime.context.pa, state["extraction_id"])
    return {}


def submit(store: Store, pa: tools.Depositor | None, extraction_id: str) -> None:
    """Deposit the generated Factur-X. A PA that fails leaves the extraction retryable."""
    if pa is None:
        store.update(extraction_id, status="generated")
        return
    row = store.get(extraction_id)
    store.update(extraction_id, status="submitting", error=None)
    try:
        flow_id = tools.submit(
            pa, store.facturx_path(extraction_id).read_bytes(), row["invoice_number"], extraction_id
        )
    except PAError as error:
        store.update(extraction_id, status="submit_failed", error=str(error))
        store.event(extraction_id, "submit_failed", detail={"error": str(error)})
        return
    store.update(extraction_id, status="submitted", flow_id=flow_id)
    store.event(extraction_id, "submitted", detail={"flow_id": flow_id})


def build() -> StateGraph[State, Context, State, State]:
    """The graph, not yet compiled: compile it with a checkpointer."""
    graph = StateGraph(State, context_schema=Context)
    graph.add_node("ocr", _ocr)
    graph.add_node("extract", _extract)
    graph.add_node("check", _check)
    graph.add_node("retry", _retry)
    graph.add_node("queue_review", _queue_review)
    graph.add_node("review", _review)
    graph.add_node("apply_review", _apply_review)
    graph.add_node("generate", _generate)
    graph.add_node("submit", _submit)
    graph.add_edge(START, "ocr")
    graph.add_edge("ocr", "extract")
    graph.add_conditional_edges("extract", _after_extract, ["check", END])
    graph.add_conditional_edges("check", _after_check, ["retry", "queue_review", "generate", END])
    graph.add_edge("retry", "check")
    graph.add_edge("queue_review", "review")
    graph.add_edge("review", "apply_review")
    graph.add_conditional_edges("apply_review", _after_review, ["generate", END])
    graph.add_edge("generate", "submit")
    graph.add_edge("submit", END)
    return graph


type Compiled = CompiledStateGraph[State, Context, State, State]


def compile_graph(
    checkpointer: BaseCheckpointSaver[str], *, stop_before_generate: bool = False
) -> Compiled:
    """`stop_before_generate`: the bench measures the extraction and the review decision only."""
    return build().compile(
        checkpointer=checkpointer,
        interrupt_before=["generate"] if stop_before_generate else None,
    )


def config(extraction_id: str) -> Any:
    """The checkpointer thread of one extraction."""
    return {"configurable": {"thread_id": extraction_id}}


def run(graph: Compiled, context: Context, extraction_id: str) -> State:
    """From the photo to the PA, or to the review queue."""
    return cast(State, graph.invoke(initial(extraction_id), config(extraction_id), context=context))


def waiting_for_review(graph: Compiled, extraction_id: str) -> bool:
    """Whether the graph of this extraction waits for a reviewer's answer."""
    return graph.get_state(config(extraction_id)).next == ("review",)


def resume(graph: Compiled, context: Context, extraction_id: str, answer: Answer) -> State:
    """Feed a reviewer's answer to a graph waiting for one."""
    return cast(State, graph.invoke(Command(resume=answer), config(extraction_id), context=context))
