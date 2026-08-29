"""
dags.py — LangGraph execution graphs, one per intent.

The router decides WHAT the user wants, once. Everything here decides HOW. The
graph topology is hardcoded, so dependency order is a property of the structure
and not a request in a prompt: the model cannot skip grounding, reorder
dependencies, or run risk on un-extracted clauses.

LangGraph is used here as a DURABLE CHECKPOINTED STATE MACHINE, not as a runtime
planner. Nothing in this module asks a model what to do next. The distinction
matters — the old design had an LLM emit a plan on every request, which was
slower, costlier, and could produce invalid plans with mismatched state keys.
Routing is a classification problem; execution is a graph problem.

What the graph buys over hand-rolled asyncio:

  * checkpoints — every superstep is persisted, so a run that dies mid-report
    resumes from the last completed node instead of re-running risk and
    negotiation. Combined with the artifact cache, re-review of an unchanged
    contract is close to free.
  * topology as data — the fan-out/fan-in is declared with edges and can be
    inspected (`get_graph().draw_mermaid()`), rather than being implicit in the
    shape of a coroutine.
  * one execution model for every intent, so adding an intent means adding
    nodes and edges, not another bespoke async function.

full_review (the reference graph):

    load_clauses
          |
      +---+---+
      v       v
    risk   research      <- one superstep: no data dependency between them
      +---+---+
          v
      negotiate
          v
       report

Risk and research both consume the extracted clauses and neither feeds the
other, so LangGraph schedules them into the same superstep and they run
concurrently. `negotiate` fans them back in.

Every node writes the standard envelope into state. A failed node degrades the
run — the report notes what was unavailable — rather than failing the whole
request and discarding work that already succeeded.
"""

import asyncio
import logging
import operator
import os
from typing import Annotated, Any, Optional, TypedDict

from langgraph.graph import END, START, StateGraph

from system.config import DATABASE_URL
from system.db import repository as repo
from system.db.models import ArtifactKind
from system.envelope import failed, is_ok, ok, unwrap
from system.guardrails.framing import soften_payload, with_disclaimer
from system.intent_router import Intent

log = logging.getLogger("dags")


# ── shared state ──────────────────────────────────────────────────────────────

class ReviewState(TypedDict, total=False):
    """
    The graph's shared state.

    One canonical name per value (see claude.md). Every step output is a full
    envelope, never a bare payload, so a downstream node can always tell the
    difference between "this failed" and "this produced nothing".
    """

    # inputs
    document_id: str
    file_hash: str
    query: str

    # step outputs, each a {status, data, error} envelope
    clauses: dict
    risk: dict
    research: dict
    negotiation: dict
    report: dict
    qna: dict

    # Concurrent nodes both write this, so it needs a reducer: without one,
    # LangGraph raises InvalidUpdateError when risk and research land in the
    # same superstep.
    degraded_steps: Annotated[list, operator.add]


# ── checkpointer ──────────────────────────────────────────────────────────────

_checkpointer = None
_checkpointer_pool = None
_checkpointer_ready = False


async def get_checkpointer():
    """
    Postgres-backed checkpoints when the database is reachable, in-memory
    otherwise.

    The fallback is deliberate and logged loudly: an unreachable checkpoint
    store must not take the query lane down with it. Durability is a property
    worth having, not worth 500-ing over.
    """
    global _checkpointer, _checkpointer_pool, _checkpointer_ready
    if _checkpointer_ready:
        return _checkpointer

    _checkpointer_ready = True
    try:
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
        from psycopg.rows import dict_row
        from psycopg_pool import AsyncConnectionPool

        # A pool, not `from_conn_string`: that helper is an async context
        # manager that closes its connection the moment the manager exits, so a
        # long-lived server holding only the saver ends up writing through a
        # closed connection. The pool owns connection lifetime instead.
        #
        # autocommit + prepare_threshold=0 are what the checkpointer needs;
        # dict_row is how it expects rows back.
        pool = AsyncConnectionPool(
            conninfo=DATABASE_URL,
            max_size=int(os.getenv("CHECKPOINT_POOL_SIZE", "5")),
            open=False,
            kwargs={
                "autocommit": True,
                "prepare_threshold": 0,
                "row_factory": dict_row,
            },
        )
        await pool.open(wait=True, timeout=10)

        saver = AsyncPostgresSaver(pool)
        await saver.setup()

        _checkpointer_pool = pool                # module-level: keeps it alive
        _checkpointer = saver
        log.info("checkpointer_ready", extra={"backend": "postgres"})
    except Exception as e:
        from langgraph.checkpoint.memory import InMemorySaver

        _checkpointer = InMemorySaver()
        log.warning(
            "checkpointer_degraded_to_memory - runs will not survive a restart. "
            "On Windows this usually means configure_event_loop() was not called "
            "before the loop started: psycopg cannot run async on ProactorEventLoop.",
            extra={"error": str(e)},
        )
    return _checkpointer


# ── cached step helper ────────────────────────────────────────────────────────

async def _cached(file_hash, kind, produce):
    """
    Return a cached artifact when one exists for (file_hash, analysis_version),
    otherwise produce it and persist it. Re-reviewing an unchanged contract
    returns the identical prior result rather than a fresh generation.
    """
    try:
        hit = repo.get_artifact(file_hash, kind)
    except Exception as e:                      # the cache must never break the run
        log.warning("artifact_cache_unavailable", extra={"error": str(e)})
        hit = None

    if hit is not None:
        log.info("artifact_cache_hit", extra={"kind": kind.value})
        return ok(hit)

    env = await asyncio.to_thread(produce)
    if is_ok(env):
        try:
            repo.put_artifact(file_hash, kind, env["data"])
        except Exception as e:
            log.warning("artifact_cache_write_failed", extra={"error": str(e)})
    return env


def _degraded(name, env):
    """Nodes report their own failure into the reducer-backed list."""
    return [] if is_ok(env) else [name]


# ── nodes ─────────────────────────────────────────────────────────────────────

async def load_clauses_node(state: ReviewState) -> dict:
    """Clauses are extracted ONCE at ingestion; the query lane only reads them."""
    try:
        clauses = repo.load_clauses(state["file_hash"])
    except Exception as e:
        env = failed("clause load failed: " + str(e))
    else:
        env = (
            ok(clauses)
            if clauses
            else failed("clauses not available - the document has not finished ingestion")
        )
    return {"clauses": env, "degraded_steps": _degraded("clauses", env)}


async def risk_node(state: ReviewState) -> dict:
    from system.risk_agent import Risk_Agent

    clauses = unwrap(state.get("clauses"))
    if clauses is None:
        env = failed("risk skipped - clauses unavailable")
    else:
        env = await _cached(
            state["file_hash"],
            ArtifactKind.RISK,
            lambda: Risk_Agent().analyze_risk(clauses),
        )
    return {"risk": env, "degraded_steps": _degraded("risk", env)}


async def research_node(state: ReviewState) -> dict:
    from system.research_agent import Research_Agent

    query = state.get("query") or "contract clause risk and enforceability"
    env = await asyncio.to_thread(lambda: Research_Agent().run(query, None))
    return {"research": env, "degraded_steps": _degraded("research", env)}


async def negotiate_node(state: ReviewState) -> dict:
    from system.negotiation_agent import Negotiation_Agent

    clauses = unwrap(state.get("clauses"))
    risk = unwrap(state.get("risk"))
    if clauses is None or risk is None:
        env = failed("negotiation skipped - risk analysis unavailable")
    else:
        env = await _cached(
            state["file_hash"],
            ArtifactKind.NEGOTIATION,
            lambda: Negotiation_Agent().negotiate(clauses, risk),
        )
    return {"negotiation": env, "degraded_steps": _degraded("negotiation", env)}


async def report_node(state: ReviewState) -> dict:
    from system.report_generator_agent import Report_Generator_Agent

    clauses = unwrap(state.get("clauses"))
    env = await _cached(
        state["file_hash"],
        ArtifactKind.REPORT,
        lambda: Report_Generator_Agent().generate_report(
            clauses=clauses,
            risk=unwrap(state.get("risk")),
            negotiation=unwrap(state.get("negotiation")),
            research=unwrap(state.get("research")),
        ),
    )
    return {"report": env, "degraded_steps": _degraded("report", env)}


async def qna_node(state: ReviewState) -> dict:
    from system.QnA_Agent import QnA_Agent

    env = await asyncio.to_thread(
        lambda: QnA_Agent(state["document_id"]).get_answer(state["query"])
    )
    return {"qna": env, "degraded_steps": _degraded("qna", env)}


# ── graphs ────────────────────────────────────────────────────────────────────

def _compile(builder, checkpointer):
    return builder.compile(checkpointer=checkpointer)


def _risk_if_ready(state: ReviewState):
    """Route to risk only when clauses actually loaded, else stop the run."""
    return "risk" if is_ok(state.get("clauses")) else END


def _fan_out_if_ready(state: ReviewState):
    """
    Fan out to risk AND research in one superstep, but only when clauses loaded.

    Returning a list is how LangGraph expresses a conditional fan-out; a
    path_map cannot carry a list as a value.

    The gate matters: research has no data dependency on clauses, so without it
    the graph would still run a web search for a document that has not finished
    ingesting — spending money to decorate a run that cannot produce an answer,
    and doing exactly what the router exists to prevent.
    """
    return ["risk", "research"] if is_ok(state.get("clauses")) else END


def build_qna_graph(checkpointer=None):
    g = StateGraph(ReviewState)
    g.add_node("qna", qna_node)
    g.add_edge(START, "qna")
    g.add_edge("qna", END)
    return _compile(g, checkpointer)


def build_research_graph(checkpointer=None):
    g = StateGraph(ReviewState)
    g.add_node("research", research_node)
    g.add_edge(START, "research")
    g.add_edge("research", END)
    return _compile(g, checkpointer)


def build_risk_only_graph(checkpointer=None):
    g = StateGraph(ReviewState)
    g.add_node("load_clauses", load_clauses_node)
    g.add_node("risk", risk_node)
    g.add_edge(START, "load_clauses")
    g.add_conditional_edges("load_clauses", _risk_if_ready, ["risk", END])
    g.add_edge("risk", END)
    return _compile(g, checkpointer)


def build_negotiate_graph(checkpointer=None):
    g = StateGraph(ReviewState)
    g.add_node("load_clauses", load_clauses_node)
    g.add_node("risk", risk_node)
    g.add_node("negotiate", negotiate_node)
    g.add_edge(START, "load_clauses")
    g.add_conditional_edges("load_clauses", _risk_if_ready, ["risk", END])
    g.add_edge("risk", "negotiate")
    g.add_edge("negotiate", END)
    return _compile(g, checkpointer)


def build_full_review_graph(checkpointer=None):
    """
    The reference graph. `load_clauses` fans out to risk and research, which
    LangGraph schedules into ONE superstep because neither depends on the
    other; `negotiate` fans them back in.
    """
    g = StateGraph(ReviewState)
    g.add_node("load_clauses", load_clauses_node)
    g.add_node("risk", risk_node)
    g.add_node("research", research_node)
    g.add_node("negotiate", negotiate_node)
    g.add_node("report", report_node)

    g.add_edge(START, "load_clauses")
    # Fan out to BOTH only when clauses actually loaded; otherwise stop, so an
    # un-ingested document never costs a web search.
    g.add_conditional_edges(
        "load_clauses", _fan_out_if_ready, ["risk", "research", END]
    )
    g.add_edge("risk", "negotiate")           # ─┐ fan-in barrier
    g.add_edge("research", "negotiate")       # ─┘
    g.add_edge("negotiate", "report")
    g.add_edge("report", END)
    return _compile(g, checkpointer)


#: intent -> graph builder. Every Intent must appear here; a test enforces it.
GRAPHS = {
    Intent.QNA: build_qna_graph,
    Intent.RESEARCH: build_research_graph,
    Intent.RISK_ONLY: build_risk_only_graph,
    Intent.NEGOTIATE: build_negotiate_graph,
    Intent.FULL_REVIEW: build_full_review_graph,
    Intent.REPORT: build_full_review_graph,   # a report needs clause + risk + negotiation first
}

#: Retained name — `DAGS` is what the rest of the codebase and the docs call this.
DAGS = GRAPHS


# ── output shaping ────────────────────────────────────────────────────────────

def _framed(env):
    """Soften directive phrasing and attach the not-legal-advice disclaimer."""
    if env is None or not is_ok(env):
        return env
    payload, codes = soften_payload(env["data"])
    payload = with_disclaimer(payload)
    if codes:
        payload["framing_softened"] = codes
    return {"status": "ok", "data": payload, "error": None}


#: Document-grounded outputs get framed. `research` deliberately does NOT — it
#: never claimed to describe the contract, and framing it would blur the line
#: this system exists to keep sharp.
_FRAMED_KEYS = ("risk", "negotiation", "report")
_RAW_KEYS = ("clauses", "research", "qna")


def _shape(intent: Intent, state: dict) -> dict:
    out: dict[str, Any] = {"intent": intent.value}
    for key in _FRAMED_KEYS:
        if state.get(key) is not None:
            out[key] = _framed(state[key])
    for key in _RAW_KEYS:
        if state.get(key) is not None:
            out[key] = state[key]

    degraded = list(dict.fromkeys(state.get("degraded_steps") or []))
    if degraded:
        log.info("run_degraded", extra={"failed_steps": degraded})
    out["degraded"] = bool(degraded)
    out["degraded_steps"] = degraded
    return out


# ── entry point ───────────────────────────────────────────────────────────────

def thread_id(intent: Intent, contract: dict) -> str:
    """
    A run is identified by (intent, contract content). Re-running the same
    review resumes the same checkpointed thread rather than starting a new one,
    so an interrupted run picks up where it stopped.
    """
    return f"{intent.value}:{contract.get('file_hash') or contract.get('document_id') or 'none'}"


async def execute(intent: Intent, contract: dict, query: Optional[str] = None) -> dict:
    builder = GRAPHS.get(intent)
    if builder is None:
        return {"intent": getattr(intent, "value", str(intent)),
                "degraded": True, "degraded_steps": ["router"],
                "error": "no graph for intent"}

    graph = builder(await get_checkpointer())

    initial: ReviewState = {
        "document_id": contract.get("document_id", ""),
        "file_hash": contract.get("file_hash", ""),
        "query": query or "",
        "degraded_steps": [],
    }

    final = await graph.ainvoke(
        initial, config={"configurable": {"thread_id": thread_id(intent, contract)}}
    )
    return _shape(intent, final)
