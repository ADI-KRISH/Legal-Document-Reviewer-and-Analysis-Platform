"""
config.py — Single source of truth for model tiers, thresholds, and store locations.

Model names MUST NOT appear inline in an agent. Agents ask for a *tier*
(get_strong_llm / get_cheap_llm), never a specific model string, so a tier
change is one edit here instead of ten across the codebase.

Tiers (see CLAUDE.md "Model tiering"):
  strong — risk analysis and report synthesis (highest-stakes reasoning)
  cheap  — intent routing, retrieval-grounded Q&A, clause extraction, negotiation
"""

import os
from dotenv import load_dotenv, find_dotenv

load_dotenv(find_dotenv())

# ── Models ────────────────────────────────────────────────────────────────────
STRONG_MODEL = os.getenv("LLM_STRONG_MODEL", "gpt-4o")
CHEAP_MODEL = os.getenv("LLM_CHEAP_MODEL", "gpt-4o-mini")
EMBEDDING_MODEL = os.getenv("LLM_EMBEDDING_MODEL", "text-embedding-3-small")

# ── LLM call budget ───────────────────────────────────────────────────────────
LLM_TIMEOUT_SECONDS = float(os.getenv("LLM_TIMEOUT_SECONDS", "60"))
#: Clause extraction reads a whole document in one structured call, so it gets
#: a longer budget than an ordinary query-path call.
EXTRACTION_TIMEOUT_SECONDS = float(os.getenv("EXTRACTION_TIMEOUT_SECONDS", "300"))
LLM_MAX_RETRIES = int(os.getenv("LLM_MAX_RETRIES", "2"))

# ── Retrieval ─────────────────────────────────────────────────────────────────
RETRIEVAL_TOP_K = int(os.getenv("RETRIEVAL_TOP_K", "5"))
# Chroma cosine "distance": 0 = identical, 2 = opposite. A chunk is considered
# relevant when distance <= this. If every top-k chunk is above it, the
# retrieval-quality gate fires and we answer "insufficient context".
#
# Calibrated against evals/golden (see evals/README.md). On that set answerable
# and unanswerable questions OVERLAP: the hardest answerable question scores
# 1.028 while the easiest unanswerable one scores 1.032. No single threshold
# separates them, so this is deliberately set on the conservative side of that
# overlap: it costs some over-refusal and yields a 0% false-answer rate. In a
# legal tool a trustworthy "I don't know" beats a confident guess, so we err
# toward refusing. Re-calibrate once the golden set reaches 20+ contracts.
RETRIEVAL_MAX_DISTANCE = float(os.getenv("RETRIEVAL_MAX_DISTANCE", "1.0"))

# ── Chunking ──────────────────────────────────────────────────────────────────
CHUNK_SIZE = int(os.getenv("CHUNK_SIZE", "1000"))
CHUNK_OVERLAP = int(os.getenv("CHUNK_OVERLAP", "200"))

# ── Event loop ────────────────────────────────────────────────────────────────

def configure_event_loop() -> None:
    """
    Call once, before any event loop starts, from every process entrypoint.

    Windows defaults to ProactorEventLoop, which psycopg3 refuses to run async
    on — so the LangGraph Postgres checkpointer silently degrades to in-memory
    and durable runs stop being durable. Selector is the fix psycopg documents.
    The only thing Proactor gives us that Selector does not is asyncio
    subprocess support, which nothing here uses.

    No-op off Windows, where Proactor does not exist and the default is fine.
    """
    import asyncio
    import sys

    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


# ── Caching / invalidation ────────────────────────────────────────────────────
# Bump whenever a prompt or a model tier changes, so cached artifacts produced
# by old logic can never leak into new results.
# v2: risk findings carry `direction`/`favours`; v1 artifacts lack both.
ANALYSIS_VERSION = os.getenv("ANALYSIS_VERSION", "v2")

# Clauses are an INGESTION artifact and are versioned separately on purpose.
# They are written once, at upload, and never rebuilt on the query path — so if
# they shared ANALYSIS_VERSION, bumping it for a risk or report change would
# orphan the clauses of every document already ingested. Each would still report
# INDEXED while every agent downstream saw an empty contract. Bump this one only
# when the extraction prompt or ClauseSection schema changes, and expect to
# re-ingest when you do.
EXTRACTION_VERSION = os.getenv("EXTRACTION_VERSION", "v1")

# ── Stores ────────────────────────────────────────────────────────────────────
_BACKEND_DIR = os.path.dirname(os.path.abspath(__file__ + "/.."))
CHROMA_PATH = os.getenv("CHROMA_PATH", os.path.join(_BACKEND_DIR, "db", "chroma_storage"))
COLLECTION_NAME = os.getenv("CHROMA_COLLECTION", "Legal_Docs")

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://legal_user:legal_password@localhost:5434/legal_platform")
REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
REDIS_CACHE_URL = os.getenv("REDIS_CACHE_URL", "redis://localhost:6379/1")

MINIO_ENDPOINT = os.getenv("MINIO_ENDPOINT", "http://localhost:9000")
MINIO_ACCESS_KEY = os.getenv("MINIO_ACCESS_KEY", "minioadmin")
MINIO_SECRET_KEY = os.getenv("MINIO_SECRET_KEY", "minioadmin")
MINIO_BUCKET = os.getenv("MINIO_BUCKET_NAME", "legal-uploads")

# ── Ingestion limits (input guardrails) ───────────────────────────────────────
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_BYTES", str(25 * 1024 * 1024)))
MAX_PAGE_COUNT = int(os.getenv("MAX_PAGE_COUNT", "300"))
ALLOWED_EXTENSIONS = {".pdf", ".docx"}


def get_strong_llm(**kwargs):
    """Highest-stakes reasoning: risk analysis, report synthesis."""
    from langchain_openai import ChatOpenAI
    params = {
        "model": STRONG_MODEL,
        "temperature": 0,
        "timeout": LLM_TIMEOUT_SECONDS,
        "max_retries": LLM_MAX_RETRIES,
    }
    params.update(kwargs)
    return ChatOpenAI(**params)


def get_cheap_llm(**kwargs):
    """Grounded / classification work: routing, Q&A, extraction, negotiation."""
    from langchain_openai import ChatOpenAI
    params = {
        "model": CHEAP_MODEL,
        "temperature": 0,
        "timeout": LLM_TIMEOUT_SECONDS,
        "max_retries": LLM_MAX_RETRIES,
    }
    params.update(kwargs)
    return ChatOpenAI(**params)


def get_embeddings():
    from langchain_openai import OpenAIEmbeddings
    return OpenAIEmbeddings(model=EMBEDDING_MODEL)
