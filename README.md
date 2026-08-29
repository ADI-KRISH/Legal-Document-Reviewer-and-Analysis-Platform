# Legal Document Reviewer and Analysis Platform

Ingests legal contracts, extracts their clauses, analyses risk, researches
relevant law, proposes safer negotiation wording, and generates a structured
review report.

The design goal is one thing: **produce accurate output where every claim is
traceable to a source.** It is built to be used on real contracts, so honest
"I don't know" behaviour matters more than breadth of features.

> This tool is an informational aid, **not legal advice**. It surfaces analysis
> to help a human think; it does not tell them what is legally true or what to do.

---

## Stack

| Layer | Choice |
|---|---|
| Backend | FastAPI (Python, async) |
| Frontend | React + Vite |
| LLM provider | OpenAI, tiered (see below) |
| Vector store | Chroma, behind the `vector_db` interface only |
| Relational store | Postgres — status machine, clauses, artifact cache |
| Queue | Redis + RQ, with retries and a dead-letter queue |
| Object storage | MinIO / S3 for raw uploads |
| Orchestration | LangGraph, as a durable checkpointed state machine — **not** a runtime planner |

## Two lanes

```
INGESTION (async, at upload)
  upload ─▶ MinIO ─▶ Redis queue ─▶ worker: parse ─▶ chunk ─▶ embed ─▶ clause-extract ─▶ persist
                                                       │            │             │
                                                    Chroma      clauses_json   Postgres
                                                   (vectors)    (structured)   (status)

QUERY (sync)
  query ─▶ intent router ─▶ coded DAG ─▶ [grounded agents] ─▶ output guardrails ─▶ answer
```

The LLM makes exactly **one** open-ended decision per request — what the user
wants (a classification into a fixed enum). Everything after that is a
LangGraph state machine whose topology is hardcoded. There is no runtime LLM
planner: nothing in `dags.py` asks a model what to do next. Routing is a
classification problem; execution is a graph problem.

Every superstep is checkpointed to Postgres, so a run that dies mid-report
resumes from its last completed node instead of re-running risk and
negotiation.

### The `full_review` DAG

```
load clauses (Postgres)
        │
   ┌────┴────┐
   ▼         ▼
 risk    research      ← one LangGraph superstep; no data dependency
   └────┬────┘
        ▼
    negotiate
        ▼
      report
```

## How accuracy is enforced

Grounding is enforced **in code, not requested in a prompt**:

| Risk | Mechanism | Where |
|---|---|---|
| Answering when the document lacks the answer | retrieval-quality gate | `system/guardrails/retrieval.py` |
| Fabricated grounding (bad citation) | citation validation vs retrieved chunks | `system/guardrails/citations.py` |
| Fabricated clause ("Section 14.2") | clause-existence check vs `clauses_json` | `system/guardrails/citations.py` |
| Citing a real but **wrong** clause | clause-correspondence: the cited id must be the clause the finding names | `system/guardrails/citations.py` |
| Hallucinated statute/case | authority status set by code, from retrieved sources only | `system/research_agent.py` |
| Outside knowledge posing as the contract | research kept in its own channel | `system/dags.py` |
| Prompt injection via contract text | document text neutralised and wrapped as data | `system/guardrails/inputs.py` |
| Directive legal assertions | framing guardrail softens and flags | `system/guardrails/framing.py` |
| Weak reasoning on a high-stakes step | model tiering | `system/config.py` |
| Silent malformed output | Pydantic schemas + agent envelope | `system/envelope.py` |

Every chunk carries `chunk_id`, `section_ref` and a character span, so a claim
resolves to a specific place in the contract the reader can check.

## Model tiering

Model names live **only** in `system/config.py`; agents ask for a tier.

- **Strong** (`gpt-4o`) — risk analysis, report synthesis
- **Cheap** (`gpt-4o-mini`) — routing, Q&A, clause extraction, negotiation, summary

## Running it

### 1. Infrastructure

```bash
docker compose up -d          # Postgres :5434, MinIO :9000, Redis :6379
```

### 2. Backend

```bash
cd backend
python -m venv .venv
.venv/Scripts/pip install -r ../requirements.txt

# .env (or environment)
#   OPENAI_API_KEY=sk-...
#   DATABASE_URL=postgresql://legal_user:legal_password@localhost:5434/legal_platform
#   REDIS_URL=redis://localhost:6379/0

.venv/Scripts/python main.py                     # API on :8000
.venv/Scripts/python -m system.queue.worker      # ingestion worker (separate shell)
```

The worker is a **separate process on purpose**: upload processing can never
starve the API answering a question. Scale workers on queue depth, not CPU.

### 3. Frontend

```bash
cd frontend
npm install
npm run dev                   # :5173
```

## API

Documents are referenced by `document_id`, never by filename. Free-form values
travel in the request body, so a query containing `/` cannot break routing.

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/documents` | Upload; validates, stores, queues ingestion |
| `GET` | `/documents` | List with status |
| `GET` | `/documents/{id}` | Status machine: `UPLOADED → PROCESSING → INDEXED → FAILED` |
| `GET` | `/documents/{id}/clauses` | Clauses extracted at ingestion (no LLM call) |
| `GET` | `/documents/{id}/summary` | Cached summary |
| `DELETE` | `/documents/{id}` | Remove document, artifacts and vectors |
| `POST` | `/query` | Router + DAG; the whole query lane |
| `GET` | `/health` | Liveness plus queue depth |

Every agent returns `{"status": "ok" | "failed", "data": ..., "error": ...}`.
A single failed agent degrades the run — the report notes what is unavailable —
rather than failing the whole request.

## Tests and evals

```bash
cd backend && .venv/Scripts/python -m pytest tests -q     # 45 tests, no network, free

# evals need an INDEXED document
.venv/Scripts/python -m evals.run --document-id <id> --safety --risk
```

`tests/` covers the deterministic machinery (guardrails, DAG wiring, chunking,
status machine). `evals/` measures model-dependent quality — retrieval recall,
citation validity, gate calibration, risk-direction agreement, refusal
correctness — and exits non-zero on a regression so it can gate CI. See `evals/README.md`, which is candid about the
golden set currently holding one labelled contract against a target of 20+.

## Documentation

| Doc | Contents |
|---|---|
| `.claude/docs/architecture.md` | The "why" — read first |
| `.claude/docs/claude.md` | Conventions and invariants |
| `.claude/docs/guardrails.md` | Runtime safety controls |
| `.claude/docs/evals.md` | Offline measurement |
| `.claude/docs/scaling.md` | Capacity and bottlenecks |
| `.claude/docs/completed.md` | What is built, and what was verified live |
| `.claude/docs/remaining.md` | Open work and every known defect |
