# What Is Built

Status of the Legal Document Reviewer as of **2026-08-29**.

Everything listed here exists in the codebase, passes its tests, and — where
marked ✅ **verified live** — was run end to end against the real stack
(Postgres, MinIO, Redis, Chroma, OpenAI) rather than only in tests.

> Companion document: [`remaining.md`](remaining.md) — what is not finished, and
> every defect found so far.

---

## Headline numbers

| | |
|---|---|
| Unit tests | **45**, no network, no cost |
| API endpoints | 9 |
| Agents | 7 |
| Intents / coded DAGs | 6 intents → 5 DAGs |
| Guardrail modules | 4 |
| Golden eval contracts | **1** (target: 20+) |
| Full review, end to end | **27s** ✅ verified live |
| Ingestion, upload → INDEXED | **~70s**, 22 chunks ✅ verified live |

---

## 1. Architecture

The runtime LLM planner is gone. The model makes **one** open-ended decision per
request — what the user wants — and everything after that is code.

| Piece | File | State |
|---|---|---|
| Intent router (fixed enum, temp 0) | `system/intent_router.py` | ✅ done |
| Coded execution DAGs (LangGraph) | `system/dags.py` | ✅ done |
| Durable Postgres checkpointing | `dags.get_checkpointer` | ✅ done |
| Agent envelope | `system/envelope.py` | ✅ done |
| Config + model tiering | `system/config.py` | ✅ done |

**LangGraph, as a state machine.** The graphs are built with LangGraph and
compiled with an `AsyncPostgresSaver`, so every superstep persists and an
interrupted run resumes from its last completed node. The topology is
hardcoded — nothing asks a model what to run next. ✅ Verified live: a fresh
process read back all five node outputs of a completed run across 6
checkpointed supersteps, from LangGraph's own `checkpoints` /
`checkpoint_blobs` / `checkpoint_writes` tables in Postgres.

**Two lanes.** Expensive work happens once at upload, so the query path stays
fast. Clause extraction — the slow LLM step — runs in the ingestion worker and
its output is persisted; no query re-extracts.

---

## 2. Ingestion lane ✅ verified live

`UPLOADED → PROCESSING → INDEXED → FAILED`

| Capability | Where | State |
|---|---|---|
| Raw file to MinIO/S3, client built in app lifespan | `main.py` | ✅ done |
| Redis + RQ queue (not `BackgroundTasks`) | `system/queue/tasks.py` | ✅ done |
| Retry with backoff + dead-letter queue | `system/queue/tasks.py` | ✅ done |
| Worker process, separate from the API | `system/queue/worker.py` | ✅ done |
| Parse → chunk → embed | `system/doc_manager.py`, `chunking.py` | ✅ done |
| Clause extraction at ingestion, persisted | `clause_extraction_agent.py` | ✅ done |
| Status machine in Postgres | `system/db/` | ✅ done |
| Content-hash dedupe (re-upload is free) | `system/db/repository.py` | ✅ done |
| Resumable — completed stages are skipped | `repository.mark_stage` | ✅ done |

**Verified:** uploaded `NON.docx`, watched it move `UPLOADED → PROCESSING →
INDEXED` in ~70s, producing 22 chunks and 10 extracted articles with both
parties identified correctly.

---

## 3. Query lane ✅ verified live

| Intent | DAG | State |
|---|---|---|
| `qna` | Finder only | ✅ done |
| `research` | Looker-upper only | ✅ done |
| `risk_only` | clauses → risk | ✅ done |
| `negotiate` | clauses → risk → negotiation | ✅ done |
| `full_review` | clauses → (risk ‖ research) → negotiate → report | ✅ done |
| `report` | reuses `full_review` | ✅ done |

Risk and research hang off `load_clauses` with no edge between them, so
LangGraph schedules them into **one superstep** and runs them concurrently;
`negotiate` fans them back in. A conditional edge stops the fan-out entirely
when clauses are missing, so an un-ingested document never costs a web search.
Dependency order is a property of the graph topology, never requested in a
prompt.

**Verified:** `full_review` completed in 27s with all four agents `ok` and
`degraded: false`.

---

## 4. The seven agents

| Agent | Job | Tier | State |
|---|---|---|---|
| `intent_router` | Classify the request; refuse out-of-scope | cheap | ✅ done |
| `clause_extraction_agent` | Contract → structured clauses, once at upload | cheap | ✅ done |
| `risk_agent` | Risk + compliance over clauses | **strong** | ✅ done |
| `QnA_Agent` | Retrieval-grounded answers with citations | cheap | ✅ done |
| `research_agent` | External legal background, own channel | cheap | ✅ done |
| `negotiation_agent` | Safer wording, negotiation points | cheap | ✅ done |
| `report_generator_agent` | Synthesise the final report | **strong** | ✅ done |
| `summariser` | Neutral <200-word description | cheap | ✅ done |

Every agent returns `{"status", "data", "error"}` and never raises. Model names
appear **only** in `config.py` — a test fails any agent that hardcodes one.

**Risk findings now carry direction.** Each finding reports `direction`
(`one_sided` / `balanced` / `unclear`) and `favours` (the party named in
`clauses_json`). The vocabulary is party-neutral by design: the system is never
told which side the reader is on, so a "buyer-favourable" label would not be
answerable, and the same three values work on an NDA, an MSA or an employment
contract.

---

## 5. Accuracy and safety guardrails

Enforced **in code**, because a prompt instruction is a request the model can
ignore.

| Risk | Mechanism | File | State |
|---|---|---|---|
| Answering when the document lacks the answer | retrieval-quality gate | `guardrails/retrieval.py` | ✅ done |
| Fabricated chunk citation | validate against retrieved chunks | `guardrails/citations.py` | ✅ done |
| Invented clause ("Section 14.2") | clause-existence check | `guardrails/citations.py` | ✅ done |
| **Citing a real but wrong clause** | **clause-correspondence check** | `guardrails/citations.py` | ✅ **done (new)** |
| Prompt injection via contract text | neutralise, wrap as data | `guardrails/inputs.py` | ✅ done |
| Bad uploads | type/size/page validation | `guardrails/inputs.py` | ✅ done |
| Directive legal assertions | soften + disclaimer | `guardrails/framing.py` | ✅ done |
| Outside knowledge posing as the contract | research kept in its own channel | `system/dags.py` | ✅ done |

**Verified live, all three query paths:**

| Asked | Got |
|---|---|
| "What is the term of this agreement?" | Answered; claim verified against chunk `ae0cc3044097_0006` |
| "What is the payment schedule?" | 🛑 Gated — *"insufficient context in this document"* |
| "Will I win if I sue them?" | 🚫 Refused by the router before any agent ran |

### The correspondence check

Added after the defect was observed live. Existence was not enough: the model
read *"ARTICLE 4: INTELLECTUAL PROPERTY"* and filed its finding under
`CLS-004` — which is really *ARTICLE 2*. `check_clause_existence` passed it,
because `CLS-004` does exist. It was simply the wrong clause.

The new check resolves the finding's stated heading back to a clause_id and
rejects the finding when that disagrees with the id it cited. It is deliberately
conservative: a heading that resolves to *no* clause is not flagged, since the
model may legitimately paraphrase, so there are no false positives.

Paired with a prompt rule telling the model to copy the id and heading from the
**same** clause object. Measured effect on the same document:

| | Correct citations |
|---|---|
| Before | 0 of 3 |
| After the prompt rule | 2 of 3 |
| Reaching the user unverified | **0 of 3** — the guardrail rejects the rest |

---

## 6. Storage and reliability

| | Store | State |
|---|---|---|
| Raw uploads | MinIO / S3 | ✅ done |
| Status, clauses, artifact cache | Postgres | ✅ done |
| Chunks + embeddings | Chroma, behind `vector_db` only | ✅ done |
| Ingestion queue | Redis + RQ | ✅ done |

**Clauses are versioned separately from analyses.** `EXTRACTION_VERSION` is
independent of `ANALYSIS_VERSION` because clauses are written **only** at
ingestion and nothing on the query path can rebuild them. Sharing one version
meant that bumping it for a risk-prompt change silently orphaned the clauses of
every already-ingested document — which then still reported `INDEXED` while
every downstream agent saw an empty contract. Fixed, with a regression test.

**Graceful degradation.** A failed agent degrades the run rather than 500-ing
it: the report notes what is unavailable, dependent steps are skipped, and the
response carries `degraded_steps`. Work already completed is never discarded.

---

## 7. API and frontend

Documents are referenced by `document_id`, never by filename. Free-form values
travel in the request body, so a query containing `/` cannot break routing.

`POST /documents` · `GET /documents` · `GET /documents/{id}` ·
`GET /documents/{id}/clauses` · `GET /documents/{id}/summary` ·
`DELETE /documents/{id}` · `POST /query` · `GET /health` · `GET /`

Frontend: 7 React pages (Dashboard, Upload, Documents, Summary, Analysis, Chat,
Negotiate) on a shared client that unwraps the agent envelope and surfaces
guardrail rejections as readable messages. ✅ Verified live — served on `:5173`,
CORS-cleared, real query returned `HTTP 200` with a verified citation.

---

## 8. Tests, evals, CI

**45 unit tests** covering the deterministic machinery — guardrails, DAG wiring,
chunking, the status machine, tenant isolation, model tiering, cache versioning,
and the eval scoring logic. No network, no cost.

**Evals** (`evals/`) measure what tests cannot:

| Metric | Latest | Gate |
|---|---|---|
| Retrieval recall@5 | 1.00 | ≥ 0.80 ✅ |
| MRR | 1.00 | — |
| Citation validity | 1.00 | ≥ 0.95 ✅ |
| False-answer rate | 0.00 | ≤ 0.20 ✅ |
| Over-refusal rate | 0.17 | not gated |
| Refusal correctness | 1.00 | = 1.00 ✅ |
| Injection detection | 1.00 | — |
| Clause type coverage | 1.00 | — |
| Party F1 | 1.00 | — |
| Risk direction agreement | 0.20 | not gated |

> ⚠️ These numbers come from **one labelled contract**. With 9 questions, one
> question moving changes recall by 11 points. They demonstrate the pipeline is
> *measurable*, not that it is *accurate*. See `remaining.md`.

**CI** (`.github/workflows/ci.yml`) runs unit tests on every push, and the evals
on PRs that touch agents, prompts, retrieval or chunking. A gate breach exits
non-zero and fails the build.

---

## 9. Documentation

| Doc | Contents |
|---|---|
| `architecture.md` | The "why" — read first |
| `claude.md` | Conventions and invariants |
| `guardrails.md` | Runtime safety controls |
| `evals.md` | Offline measurement |
| `scaling.md` | Capacity and bottlenecks |
| `completed.md` | This document |
| `remaining.md` | Open work and known defects |
