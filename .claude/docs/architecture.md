# ARCHITECTURE.md

Full system architecture for the Legal Document Reviewer and Analysis Platform, organized around a single goal: **produce accurate output where every claim is traceable to a source.** Every design decision below is justified by how it serves accuracy and traceability. Where a choice trades off speed or simplicity for correctness, that trade is stated.

This document is the "why." CLAUDE.md holds conventions, GUARDRAILS.md the runtime checks, EVALS.md the offline tests, SCALING.md the capacity story. Read this one first.

---

## 1. The accuracy problem, stated precisely

An LLM asked about a contract will, by default, produce fluent text that *sounds* authoritative whether or not it is grounded in anything. For a legal tool this is the core hazard. Accuracy here decomposes into two distinct sub-problems with different failure modes:

- **Internal grounding** — claims about the user's own contract ("Section 8 caps liability at fees paid"). Failure mode: the model invents a clause or misreads one. The fix is retrieval + citation binding to the actual document.
- **External authority** — claims about law itself ("under UCC §2-207..."). Failure mode: the model fabricates a plausible-looking statute or case that does not exist — the well-documented legal-hallucination problem. The fix is that external legal claims may only come from actually-retrieved sources, never from model memory, and are labeled as model-surfaced-and-unverified otherwise.

The entire architecture is built to make both failure modes structurally hard rather than merely discouraged by a prompt.

**Principle: grounding is enforced in code, not requested in a prompt.** "Please cite your sources" is a request the model can ignore. "This claim's citation must resolve to a retrieved chunk or it is dropped" is an invariant the model cannot violate. We prefer the latter everywhere.

---

## 2. System overview

Two lanes, sharing three stores. The split exists for accuracy as much as speed: doing extraction once, deterministically, at ingestion, means every downstream analysis reasons over the *same* validated structured representation of the contract rather than re-parsing raw text differently each time.

```
INGESTION LANE (async, at upload)
  upload ─▶ object store ─▶ queue ─▶ worker: parse ─▶ chunk ─▶ embed ─▶ clause-extract ─▶ persist
                                                          │                    │              │
                                                       Chroma              clauses_json    Postgres
                                                    (vectors)              (structured)    (status)

QUERY LANE (sync)
  query ─▶ intent router ─▶ execution DAG ─▶ [grounded agents] ─▶ output guardrails ─▶ answer
                                                    │                      │
                                              read clauses/          citation + clause
                                              retrieve chunks        validation
```

The LLM makes exactly one open-ended decision per request — *what the user wants* (the router). Everything after that is a coded, deterministic path. This is deliberate: the more the workflow is fixed in code, the fewer places the model can introduce ungrounded behavior.

---

## 3. Ingestion lane — building a trustworthy source of truth

Accuracy downstream is only as good as the representation built here. Every step exists to make the contract faithfully and traceably queryable.

### 3.1 Parsing
PDF/DOCX → markdown via PyMuPDF, preserving structure (headings, section numbers, lists). Section numbering is retained because citations later refer to it — "Section 8.2" must survive parsing intact. Parsing failures are surfaced (status ⇒ FAILED), never silently partial.

### 3.2 Chunking — the most under-appreciated accuracy lever
Chunking quality bounds retrieval quality, which bounds answer quality. A clause split across two chunks, or merged with an unrelated one, produces wrong retrieval no matter how good the model is.

- Chunk on semantic/structural boundaries (clause and sub-clause), not blind fixed-size windows, so a chunk is a coherent unit of legal meaning.
- Preserve section identifiers and a small overlap so cross-references resolve.
- Store, per chunk: `chunk_id`, `document_id`, source `section_ref`, char span, and text. The `section_ref` and span are what make a later citation *checkable* and *human-verifiable* — a user can click a claim and land on the exact contract text.

### 3.3 Embedding
Chunks embedded via the provider embedding model, stored in Chroma behind the `vector_db` interface. Content-hash dedupe so identical chunks aren't re-embedded (also prevents cache drift).

### 3.4 Clause extraction (once, at ingestion)
The slow LLM step that everything depends on, done a single time and persisted as `clauses_json` in Postgres. Doing it once means:
- every downstream agent reasons over the *same* structured clauses (consistency ⇒ reproducibility),
- risk/negotiation analyze structured clause objects, never re-derive them from raw text (removes a whole class of drift),
- each extracted clause keeps a pointer back to its source chunk(s) — so a risk finding about a clause is transitively traceable to document text.

Extraction output is schema-validated (Pydantic). A clause that can't be validated doesn't enter the source of truth.

### 3.5 Status machine
`UPLOADED → PROCESSING → INDEXED → FAILED` in Postgres. The query lane checks this before answering: a query against a still-`PROCESSING` document returns "still processing," never an answer over half-built (and therefore untrustworthy) data.

---

## 4. Query lane — grounded answering

### 4.1 Intent router
One cheap LLM call, temperature 0, output constrained to a fixed enum. It also reads document status. It does not plan a workflow — it classifies. Constrained output means it cannot emit an unknown action; anything unmapped is refused, not improvised. This is the only non-deterministic control decision in the request.

### 4.2 Execution DAGs (coded, per intent)
Each intent maps to a fixed dependency graph in code. `full_review`: load clauses ▶ (risk ∥ research) ▶ negotiate ▶ report. Because the order is code, the model cannot skip grounding, reorder dependencies, or run risk on un-extracted clauses. Independent agents (risk, research) run under `asyncio.gather` — parallelism that costs nothing in accuracy because they share no state.

### 4.3 Retrieval + the quality gate
For any document-grounded answer:
1. Retrieve top-k chunks for the query from *that document only* (scope binding — no cross-document leakage).
2. **Retrieval-quality gate:** if all top-k similarities fall below threshold, the document does not contain the answer ⇒ return "insufficient context in this document." This is the single most important accuracy control. It converts the default LLM behavior (improvise from weak matches) into an honest refusal. A trustworthy "I don't know" is worth more than a confident guess in legal work.

### 4.4 Grounded generation
The agent answers *from the retrieved chunks*, and is required to attach, per claim, the `chunk_id`(s) it relied on. This is a prompt instruction — but it is not trusted; §5 enforces it.

---

## 5. The traceability chain — how every claim earns its source

This is the heart of the accuracy design. A claim reaches the user only if it survives this chain:

```
document text
   └─ chunk (chunk_id, section_ref, span)          ← ingestion preserves the link
        └─ extracted clause (points to chunk_id)   ← extraction preserves the link
             └─ agent claim (cites chunk_id/clause) ← generation asserts the link
                  └─ VALIDATION (code checks it)    ← we verify the link is real
                       └─ displayed with source     ← user can click through to text
```

Enforcement points (all in code, post-generation):

- **Citation validation.** Every factual claim carries chunk_id(s). Each cited chunk_id must exist in what was retrieved for this query. Unresolvable ⇒ claim flagged "unverified" or dropped. Catches fabricated grounding deterministically.
- **Clause-existence check.** Any clause a risk/negotiation agent references must trace to `clauses_json` for this contract. The model cannot cite a "Section 14.2" that isn't in the document.
- **Schema validation.** All agent outputs validated against their models before use; malformed output fails the agent (standard `{status, data, error}` envelope) rather than propagating.
- **Source display.** Surviving claims are shown *with* their source pointer, so the human can verify against the actual contract text in one click. Traceability isn't just internal — it's surfaced to the user as the primary trust mechanism.

The result: a claim about the contract is either (a) backed by a resolvable pointer to specific document text the user can inspect, or (b) explicitly labeled unverified. There is no third "fluent but ungrounded" state, which is the default an unguarded LLM would produce.

---

## 6. External sources — legal authority without hallucination

The research agent is where legal-hallucination risk lives. Rules:

- **No authority from model memory.** Statute/case citations may only be presented as confirmed if they came from an *actually retrieved* external source. A citation the model produced from memory is labeled model-surfaced and unverified — never rendered as established law.
- **Strict separation from document answers.** Research output and "what your contract says" are different channels, visually and structurally. External legal knowledge must never merge into a document-grounded answer as if it were in the user's contract. This separation is itself an accuracy property — it prevents outside (possibly wrong) knowledge from being attributed to the document.
- **Verification over generation.** Where feasible, research retrieves from a real legal source and cites *it*, rather than the model asserting law. Unverifiable authority is flagged, not shown as fact.

---

## 7. Consistency and reproducibility

Accuracy includes *stability* — the same input should give the same analysis.

- Deterministic settings (temperature 0) on extraction, routing, and analysis.
- Single-extraction-at-ingestion means every query sees identical clauses.
- Artifact caching keyed by (file_hash, analysis_version): re-reviewing an unchanged contract returns the identical prior result, not a fresh (possibly divergent) generation. `analysis_version` bumps when a prompt or model tier changes, so stale cached artifacts never leak into new logic.
- EVALS.md measures run-to-run variance explicitly; high variance is treated as a reliability bug, not noise.

---

## 8. Model tiering for accuracy

Model choice is centralized (never inline in an agent) and tiered by stakes:
- **Strong model** — risk analysis and report synthesis (the highest-judgment steps).
- **Cheap model** — routing, retrieval-grounded Q&A, extraction (where grounding, not raw reasoning, carries correctness).

Rationale: grounded tasks lean on retrieval quality more than model horsepower, so a cheap model suffices when the context is right; ungrounded-reasoning tasks (risk) get the strong model. Using a weak model for risk is explicitly wrong — it's the step where reasoning quality most affects the outcome.

---

## 9. Where accuracy is *not* solved by this architecture

Honesty about the ceiling:
- The architecture *enables* accuracy (grounding, validation, source display) but does not guarantee correct legal *reasoning*. A well-grounded risk assessment can still be a poor judgment call — that's bounded by the model.
- Retrieval quality, chunking strategy, and embedding choice set the real accuracy ceiling and live partly outside this document (tuned via EVALS.md).
- The tool is an **informational aid, not legal advice** (see GUARDRAILS.md). Accurate-and-sourced does not mean authoritative; outputs are framed informationally and carry a not-legal-advice disclaimer. Traceability is what lets a human verify — the human, not the tool, remains the authority.

---

## 10. How the pieces enforce accuracy — summary table

| Risk | Mechanism | Where |
|---|---|---|
| Fabricated clause | clause-existence check vs clauses_json | §5 |
| Fabricated grounding (bad citation) | citation validation vs retrieved chunks | §5 |
| Answering when doc lacks the answer | retrieval-quality gate | §4.3 |
| Hallucinated statute/case | external claims only from retrieved sources; else labeled unverified | §6 |
| Outside knowledge posing as the contract | strict research/document channel separation | §6 |
| Inconsistent re-analysis | temperature 0 + single extraction + versioned artifact cache | §7 |
| Prompt injection via contract text | document text treated as untrusted data, never instructions | GUARDRAILS §1 |
| Weak reasoning on high-stakes step | model tiering (strong model for risk/report) | §8 |
| Silent malformed output | schema validation + agent envelope | §5 |
| Regression from a code/prompt change | eval gates in CI | EVALS.md |

The through ne: the LLM decides what the user wants, once; code decides how to fulfill it and verifies every claim against a real source before it reaches the user. Accuracy is a property of the pipeline, not a hope placed in the model.