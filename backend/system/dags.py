"""
dags.py — Coded execution graphs, one per intent.

The router decides WHAT the user wants, once. Everything here decides HOW, in
code. Dependency order is enforced by the structure of these functions, not
requested in a prompt, so the model cannot skip grounding, reorder dependencies,
or run risk on un-extracted clauses.

full_review (the reference DAG):

    load clauses (from Postgres)
            |
        +---+---+
        v       v
      risk   research      <- concurrent: no data dependency between them
        +---+---+
            v
        negotiate
            v
         report

Risk and research both consume the extracted clauses and neither feeds the
other, so they run concurrently. That is free latency on the critical path and
costs nothing in accuracy because they share no state.

Every step returns the standard envelope. A failed step degrades the run — the
report notes what was unavailable — rather than failing the whole request and
discarding work that already succeeded.
"""

import asyncio
import logging

from system.db import repository as repo
from system.db.models import ArtifactKind
from system.envelope import failed, is_ok, ok, unwrap
from system.guardrails.framing import soften_payload, with_disclaimer
from system.intent_router import Intent

log = logging.getLogger("dags")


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


# ── individual steps ──────────────────────────────────────────────────────────

def _load_clauses(file_hash):
    """Clauses are extracted ONCE at ingestion; the query lane only reads them."""
    try:
        clauses = repo.load_clauses(file_hash)
    except Exception as e:
        return failed("clause load failed: " + str(e))
    if not clauses:
        return failed("clauses not available - the document has not finished ingestion")
    return ok(clauses)


async def _risk(file_hash, clauses):
    from system.risk_agent import Risk_Agent

    return await _cached(
        file_hash, ArtifactKind.RISK, lambda: Risk_Agent().analyze_risk(clauses)
    )


async def _research(query, jurisdiction=None):
    from system.research_agent import Research_Agent

    return await asyncio.to_thread(lambda: Research_Agent().run(query, jurisdiction))


async def _negotiate(file_hash, clauses, risk):
    from system.negotiation_agent import Negotiation_Agent

    if risk is None:
        return failed("negotiation skipped - risk analysis unavailable")
    return await _cached(
        file_hash,
        ArtifactKind.NEGOTIATION,
        lambda: Negotiation_Agent().negotiate(clauses, risk),
    )


async def _report(file_hash, clauses, risk, negotiation, research):
    from system.report_generator_agent import Report_Generator_Agent

    return await _cached(
        file_hash,
        ArtifactKind.REPORT,
        lambda: Report_Generator_Agent().generate_report(
            clauses=clauses, risk=risk, negotiation=negotiation, research=research
        ),
    )


# ── DAGs ──────────────────────────────────────────────────────────────────────

async def run_qna(contract, query):
    from system.QnA_Agent import QnA_Agent

    env = await asyncio.to_thread(
        lambda: QnA_Agent(contract["document_id"]).get_answer(query)
    )
    return {"intent": Intent.QNA.value, "qna": env, "degraded": not is_ok(env)}


async def run_research(contract, query):
    env = await _research(query)
    return {"intent": Intent.RESEARCH.value, "research": env, "degraded": not is_ok(env)}


async def run_risk_only(contract, query):
    fh = contract["file_hash"]
    clauses_env = _load_clauses(fh)
    if not is_ok(clauses_env):
        return {"intent": Intent.RISK_ONLY.value, "clauses": clauses_env, "degraded": True}

    risk_env = await _risk(fh, clauses_env["data"])
    return {
        "intent": Intent.RISK_ONLY.value,
        "clauses": clauses_env,
        "risk": _framed(risk_env),
        "degraded": not is_ok(risk_env),
    }


async def run_negotiate(contract, query):
    fh = contract["file_hash"]
    clauses_env = _load_clauses(fh)
    if not is_ok(clauses_env):
        return {"intent": Intent.NEGOTIATE.value, "clauses": clauses_env, "degraded": True}

    clauses = clauses_env["data"]
    risk_env = await _risk(fh, clauses)
    neg_env = await _negotiate(fh, clauses, unwrap(risk_env))
    return {
        "intent": Intent.NEGOTIATE.value,
        "clauses": clauses_env,
        "risk": _framed(risk_env),
        "negotiation": _framed(neg_env),
        "degraded": not (is_ok(risk_env) and is_ok(neg_env)),
    }


async def run_full_review(contract, query):
    fh = contract["file_hash"]
    clauses_env = _load_clauses(fh)
    if not is_ok(clauses_env):
        return {"intent": Intent.FULL_REVIEW.value, "clauses": clauses_env, "degraded": True}

    clauses = clauses_env["data"]

    # risk || research — independent, so they run concurrently.
    risk_env, research_env = await asyncio.gather(
        _risk(fh, clauses),
        _research(query or "contract clause risk and enforceability"),
    )

    neg_env = await _negotiate(fh, clauses, unwrap(risk_env))
    report_env = await _report(
        fh, clauses, unwrap(risk_env), unwrap(neg_env), unwrap(research_env)
    )

    degraded = [
        name
        for name, env in (
            ("risk", risk_env),
            ("research", research_env),
            ("negotiation", neg_env),
            ("report", report_env),
        )
        if not is_ok(env)
    ]
    if degraded:
        log.info("run_degraded", extra={"failed_steps": degraded})

    return {
        "intent": Intent.FULL_REVIEW.value,
        "clauses": clauses_env,
        "risk": _framed(risk_env),
        # research stays its own channel and is never merged into the contract answer
        "research": research_env,
        "negotiation": _framed(neg_env),
        "report": _framed(report_env),
        "degraded": bool(degraded),
        "degraded_steps": degraded,
    }


def _framed(env):
    """Soften directive phrasing and attach the not-legal-advice disclaimer."""
    if not is_ok(env):
        return env
    payload, codes = soften_payload(env["data"])
    payload = with_disclaimer(payload)
    if codes:
        payload["framing_softened"] = codes
    return {"status": "ok", "data": payload, "error": None}


DAGS = {
    Intent.QNA: run_qna,
    Intent.RESEARCH: run_research,
    Intent.RISK_ONLY: run_risk_only,
    Intent.NEGOTIATE: run_negotiate,
    Intent.FULL_REVIEW: run_full_review,
    Intent.REPORT: run_full_review,   # a report requires clause + risk + negotiation first
}


async def execute(intent, contract, query):
    dag = DAGS.get(intent)
    if dag is None:
        # Unreachable: the router only emits intents that exist here.
        return {"intent": None, "degraded": True, "error": "no DAG for intent " + str(intent)}
    return await dag(contract, query)
