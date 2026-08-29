# CLAUDE.md

Guidance for Claude (and humans) working in the Legal Document Reviewer and Analysis Platform. Read this before making changes. It describes the target architecture, not just the current state of the code — where the two differ, the target wins and the current code is being migrated toward it.

## What this project is

An agentic platform that ingests legal contracts, extracts their clauses, analyses risk, researches relevant law, proposes safer negotiation wording, and generates a structured review report. It is intended as a real tool used on real contracts, not a demo, so correctness, reliability, and honest "I don't know" behaviour matter more than breadth of features.

## Stack (authoritative — the README is out of date)

- Backend: FastAPI (Python), async.
- Frontend: React + Vite. (Not Streamlit, not Flask — ignore any mention of those.)
- LLM provider: OpenAI. Models are tiered (see "Model tiering") — never hardcode a model name in an agent.
- Vector store: Chroma, accessed only through the `vector_db` interface.
- Relational store: Postgres — contract status, extracted clauses, and analysis artifacts.
- Queue: Redis-backed (RQ or Celery — confirm which before touching worker code) for ingestion jobs, with retries and a dead-letter queue.
- Object storage: MinIO / S3 for raw uploaded files.
- Graph framework: LangGraph, used as a durable checkpointed state machine — not as a runtime LLM planner.

If you find code contradicting this list (e.g. `sympy` imports, Streamlit deps, hardcoded absolute paths, faiss, autogen), treat it as legacy cruft to remove, not a pattern to follow.

## Core design principle

The contract-review workflow is predictable, so the predictable parts live in code and the LLM is used only where judgment is genuinely needed.

- The LLM decides **what the user wants** — once, via a thin intent router that returns a fixed enum.
- Code decides **how to fulfil it** — via deterministic, hardcoded execution graphs (DAGs), one per intent.

Do NOT reintroduce a runtime LLM orchestrator that re-plans the workflow on every request. That pattern was removed deliberately: it was slower (planning tokens), more expensive, and unreliable (it could emit invalid plans and mismatched state keys). Routing is a classification problem, not a generation problem.

## Two-lane architecture

### Ingestion lane (asynchronous, runs at upload time)

Expensive work happens once, ahead of the query path:

1. Store the raw file in MinIO/S3.
2. Enqueue an ingestion job on Redis (never FastAPI `BackgroundTasks` — those die with the process and cannot be retried).
3. A worker parses (PyMuPDF → markdown), chunks, embeds, and writes vectors to Chroma.
4. The worker runs clause extraction **at ingestion time** and persists the structured clause JSON to Postgres.
5. Postgres tracks status: `UPLOADED → PROCESSING → INDEXED → FAILED`.

Clause extraction is the slow, dependency-heavy LLM step. Doing it at upload means every later query reads clauses from Postgres instead of re-calling the LLM. This is the single biggest speed and reliability lever — do not move it back onto the query path.

### Query lane (synchronous, fast)

1. User query hits the API.
2. Intent router: one cheap LLM call, `temperature=0`, structured output constrained to a fixed enum (`qna`, `full_review`, `risk_only`, `negotiate`, `research`, `report`). It also reads contract status — if the document is still `PROCESSING`, it returns a "still processing" response rather than running agents on missing clauses.
3. The intent maps to a coded execution DAG, built with LangGraph and compiled with a Postgres checkpointer. Dependency order is a property of the graph topology, not requested in a prompt. Every superstep is checkpointed, so an interrupted run resumes from its last completed node.

`config.configure_event_loop()` must be called from every process entrypoint before an event loop starts. On Windows, psycopg 3 cannot run async on the default `ProactorEventLoop`, and without it the checkpointer silently degrades to in-memory.

### full_review DAG (the reference DAG)

```
load clauses (from Postgres)
        │
        ├──────────────┐
        ▼              ▼
   risk agent     research agent      ← one LangGraph superstep (concurrent)
        └──────┬───────┘
               ▼
          negotiate
               ▼
            report
```

Risk and research have no data dependency on each other — both consume the extracted clauses, neither feeds the other — so LangGraph schedules them into a single superstep and runs them concurrently. A conditional edge out of `load_clauses` skips the whole fan-out when clauses are missing, so an un-ingested document never costs a web search. Risk analyses the extracted clause JSON, never raw document text. Research is web-based and kept strictly separate from document-grounded answers.

## Shared stores

- Postgres — contract status machine, extracted clauses, and cached analysis artifacts (risk, negotiation, report). Cache key includes a content hash of the file so identical re-uploads reuse everything.
- Chroma — chunks and embeddings, behind the `vector_db` interface only.
- Redis — the ingestion queue AND a retrieval cache keyed by `(file_hash, query)`.

## Conventions that must hold

### Agent return envelope

Every agent returns the same shape:

```python
{"status": "ok" | "failed", "data": <payload> | None, "error": <str> | None}
```

A single failed agent must degrade gracefully (e.g. the report notes "risk analysis unavailable") rather than 500-ing the whole run and discarding work already done. Never raise raw exceptions out of an agent; catch, log structured, and return `status: "failed"`.

### State keys — one canonical name each

Historic bugs came from the same value being written and read under different names. Canonical keys:

- `clauses_json` — the extracted clauses (NOT `clause_json`, NOT `clause_data`).

If you add a state key, add it here in the same commit. Grep for the value before naming it; do not invent a second name for something that already exists.

### Model tiering

Model names live in one config/env module, never inline in an agent. Tiers:

- Strong model — risk analysis and report synthesis (highest-stakes reasoning).
- Cheap model — retrieval-grounded Q&A, intent routing, clause extraction.

Do not use a weak model (e.g. gpt-3.5-class) for risk analysis. Historic code did this and it was backwards — risk is the step where reasoning quality matters most.

### Accuracy invariants (enforced in code, not prompts)

- Citation validation: after any grounded answer, verify each cited `chunk_id` actually exists in what was retrieved for that query. If a citation does not resolve, mark that claim "unverified" — do not present it as fact.
- Retrieval-quality gate: if the top-k similarity scores are all below threshold, return "insufficient context in this document" instead of letting the model improvise from weak matches. A trustworthy "I don't know" beats a confident guess in a legal tool.
- Document-grounded answers and web research are labelled differently and never merged. Outside knowledge must never be presented as "what your contract says."

### Reliability invariants

- Ingestion jobs go through the Redis queue with retry + backoff and a dead-letter queue. No silent `except Exception: print(...)`.
- Contract and artifact status live in Postgres so a mid-run crash is resumable — on retry, skip completed stages, don't restart from zero.
- Idempotency via file content hash: re-processing is safe and deduplicated.
- The MinIO/S3 client is initialised in the app lifespan and fails loudly, not lazily at import time with a swallowed error.

### API surface

- Do not put free-form values (queries, filenames) in URL path parameters — filenames with slashes/spaces and queries containing `/` break routing. Pass them in the request body or query string. Reference documents by an ID, not a raw filename.
- Guard all Chroma/vector lookups against empty results before indexing into them (`results['documents'][0]` will `IndexError` on an empty query).
- Pydantic bounds should permit real values — e.g. a risk score is `ge=0, le=1`, not `gt=0, lt=1` (a genuinely zero- or max-risk document is valid and must not raise mid-request).

## Known legacy issues to fix on sight

These exist in the current codebase and should be cleaned up whenever touched:

- Hardcoded absolute `sys.path.append(r"C:/Users/.../system")` in `main.py` — remove; use the portable path computation already present.
- Leftover `from sympy...` import in `main.py` — delete; unused and not a real dependency.
- `get_report_agent()` references `ReportGeneratorAgent()` but imports `Report_Generator_Agent` — `NameError` on the report endpoint. Reconcile the name.
- ~~`build_graph()` in `state.py` is defined but never invoked~~ — RESOLVED. Requests now route through LangGraph state machines in `dags.py`, checkpointed to Postgres. `state.py` itself is dead and pending deletion (see `remaining.md`, D5).
- `requirements.txt` has non-existent version pins and unused deps (Streamlit, faiss, autogen). Regenerate from a working venv via `pip freeze`.
- README describes a different stack (Flask/Gemini/Streamlit). Rewrite to match the actual stack above.
- `docker-compose.yml` defines Postgres/Redis/MinIO that the code doesn't yet wire up (or defaults to SQLite / `BackgroundTasks`). Either wire them per this document or trim the compose file so it reflects reality.

## When adding a new capability

1. Decide whether it's a new intent (add to the router enum + a new coded DAG) or a step inside an existing DAG.
2. If it needs an LLM call, pick the tier, not a specific model string.
3. Return the standard agent envelope.
4. If it produces a durable artifact, persist it to Postgres with the file-hash cache key and add its status flag.
5. If it's expensive and not query-specific, do it in the ingestion lane, not the query lane.
6. Add any new state key to the canonical list above.

## What to optimise for, in order

Speed, reliability, and scalability all follow from the architecture (pre-computation, coded DAGs, decoupled ingestion/serving, durable state). Accuracy does not follow from architecture alone — it depends on chunking, retrieval quality, embedding choice, and the reasoning model. The architecture only *enables* accuracy (validated citations, quality gates, model tiering); it does not substitute for good retrieval and model choices. Treat accuracy as a first-class concern that lives partly outside this diagram.