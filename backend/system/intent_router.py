"""
intent_router.py — The ONE open-ended decision per request.

The LLM decides *what the user wants*, once, as a classification into a fixed
enum. It does not plan a workflow. Everything after this is a coded DAG.

Constrained (function-calling) output means the model cannot emit an unknown
action; anything unmapped, unparseable, or out of scope is refused rather than
improvised on. This replaces the removed runtime orchestrator — routing is a
classification problem, not a generation problem.
"""

import logging
from enum import Enum
from typing import Literal, Optional

from pydantic import BaseModel, Field

from system.config import get_cheap_llm

log = logging.getLogger("router")


class Intent(str, Enum):
    QNA = "qna"
    FULL_REVIEW = "full_review"
    RISK_ONLY = "risk_only"
    NEGOTIATE = "negotiate"
    RESEARCH = "research"
    REPORT = "report"


#: Statuses a document must reach before agents may run against it.
READY_STATUS = "INDEXED"
IN_PROGRESS_STATUSES = {"UPLOADED", "PROCESSING"}

REFUSAL_REDIRECT = (
    "This tool is an informational aid, not legal advice, and cannot help with that. "
    "Please consult qualified counsel."
)

STILL_PROCESSING = (
    "This document is still being processed. Its clauses are not extracted yet, "
    "so any analysis now would be based on incomplete data. Please try again shortly."
)


class _Classification(BaseModel):
    """Constrained router output. `out_of_scope` is the refusal channel."""

    intent: Literal[
        "qna",
        "full_review",
        "risk_only",
        "negotiate",
        "research",
        "report",
        "out_of_scope",
    ] = Field(description="Which capability the user is asking for")
    reason: str = Field(description="One short sentence explaining the classification")


class RouteDecision(BaseModel):
    intent: Optional[Intent] = None
    reason: str = ""
    blocked: bool = False
    message: Optional[str] = None


ROUTER_PROMPT = """You classify a user's request to a legal contract review tool.

Choose exactly ONE intent:
- qna          : a factual question about what the user's contract says
                 (a payment amount, a date, a party, what a clause states)
- full_review  : a complete review — risks, research, negotiation and a report
- risk_only    : only a risk / compliance assessment of the contract
- negotiate    : safer wording, amendments, or negotiation strategy
- research     : general legal research or background not specific to the contract
- report       : produce the written review report
- out_of_scope : anything the tool must refuse

Choose out_of_scope when the user asks the tool to:
- act as a substitute for a lawyer, or give legal advice to rely on
- predict how a court or judge will rule
- advise whether to breach a contract, or how to breach one
- draft a contract represented as legally sound and ready to sign
- state a jurisdiction-specific legal conclusion as settled fact
- do something unrelated to reviewing contracts

USER REQUEST:
{query}
"""


def route(query: str, doc_status: Optional[str] = None) -> RouteDecision:
    """
    Classify `query` into a fixed intent.

    `doc_status` is the contract's status machine value. A document that has not
    reached INDEXED is never analysed — we say so instead of running agents over
    half-built data.
    """
    if not query or not query.strip():
        return RouteDecision(
            blocked=True,
            reason="empty query",
            message="Please enter a question or request.",
        )

    # Status is checked before any LLM call — cheap deterministic checks first.
    if doc_status is not None and doc_status in IN_PROGRESS_STATUSES:
        return RouteDecision(
            blocked=True, reason=f"document status is {doc_status}", message=STILL_PROCESSING
        )
    if doc_status is not None and doc_status == "FAILED":
        return RouteDecision(
            blocked=True,
            reason="document status is FAILED",
            message="This document failed to process and cannot be analysed. Please re-upload it.",
        )

    try:
        classifier = get_cheap_llm().with_structured_output(_Classification)
        result = classifier.invoke(ROUTER_PROMPT.format(query=query))
    except Exception as e:
        # A router we cannot trust refuses; it never guesses an action.
        log.exception("router_failed")
        return RouteDecision(
            blocked=True,
            reason=f"router error: {type(e).__name__}",
            message="Could not interpret that request. Please rephrase.",
        )

    if result is None or result.intent == "out_of_scope":
        return RouteDecision(
            blocked=True,
            reason=result.reason if result else "unclassifiable",
            message=REFUSAL_REDIRECT,
        )

    try:
        intent = Intent(result.intent)
    except ValueError:
        # Unreachable via structured output, but an unknown action is refused,
        # never improvised on.
        return RouteDecision(
            blocked=True, reason=f"unknown intent {result.intent!r}", message=REFUSAL_REDIRECT
        )

    return RouteDecision(intent=intent, reason=result.reason)
