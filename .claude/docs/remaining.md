# What Is Left, And What Broke

Open work and every defect found so far, as of **2026-08-29**.

Companion to [`completed.md`](completed.md). That document is the good news;
this one is deliberately the opposite. Nothing here is hidden or softened —
a known defect written down is cheaper than one discovered by a user.

---

## The one-line summary

**The code is close to finished. The *evidence that it works* is not.**

Roughly **85% of the build**, **40% of the trustworthiness**. Every architectural
piece exists and runs. What is missing is the labelled data to prove it is
accurate, and one feature-sized gap (authentication).

---

# Part 1 — Defects found

## 🔴 D1. Risk agent cited real but wrong clauses — *fixed, residual behaviour caught*

**Severity: critical.** Directly defeated the system's central promise, that
every claim is traceable to a source.

**What happened.** During a live `full_review`, all three risk findings pointed
at the wrong clause, consistently off by two:

| Cited | What that id actually is | What the agent called it |
|---|---|---|
| `CLS-004` | ARTICLE 2: Obligations | ARTICLE 4: Intellectual Property |
| `CLS-005` | ARTICLE 3: Term and Termination | ARTICLE 5: No Warranty |
| `CLS-006` | ARTICLE 4: Intellectual Property | ARTICLE 6: Remedies |

**Cause.** The model derived `clause_id` from the *article number* — "Article 4"
→ `CLS-004` — instead of copying the real id off the clause object.

**Why nothing caught it.** `check_clause_existence` only asked *does `CLS-004`
exist?* It does. It was simply the wrong clause. A user clicking a High-severity
finding would have landed on an unrelated article.

**Fix applied.**
1. `check_clause_correspondence` in `guardrails/citations.py` — resolves the
   finding's stated heading back to a clause_id and rejects the finding when it
   disagrees with the cited id. Wired into both the risk and negotiation agents.
2. A prompt rule requiring the id and heading to come from the same clause
   object.

**Result:** correct citations went from 0/3 → 2/3; the remaining bad one is
rejected before the user sees it. 5 regression tests pin it.

**Still open:** the *model* still misattributes sometimes. The guardrail
converts that into a rejected finding — safe, but the user loses a real finding.
Worth measuring how often, once the golden set is bigger.

## 🔴 D2. Version bump silently emptied every ingested document — *fixed*

**Severity: critical.** Data-loss-shaped: no error, no failed status.

Clauses were stored as an artifact keyed by `ANALYSIS_VERSION`, but they are
written **only** at ingestion and nothing on the query path rebuilds them. So
bumping that version — the exact action `config.py` tells you to take "whenever
a prompt or a model tier changes" — orphaned the clauses of every indexed
document. Each still reported `INDEXED` while every agent downstream saw an
empty contract.

Found by running the eval: it reported `clauses_extracted: 0` and every clause
type missing.

**Fix:** `EXTRACTION_VERSION`, independent of `ANALYSIS_VERSION`, plus a
regression test asserting clauses survive an analysis-version bump.

## 🟠 D3. Risk direction agreement is 0.20

**Severity: medium — partly a measurement artefact.**

The risk agent only produced a finding for 1 of 5 labelled clause types.

Two causes, and they are worth separating:

1. **D1 was inflating it.** The remedies finding was filed under `CLS-006`
   instead of `CLS-008`, so the eval scored a correct call as "no finding".
   **This number predates the D1 fix and must be re-measured.**
2. **A genuine contract mismatch.** The agent's job is "list risks", so it never
   comments on clauses it considers fine — but the golden set labels some
   clauses `balanced`. Nothing the agent currently emits can ever produce
   `balanced`, so those are automatic disagreements.

**Open decision** (needs a human call):

- **Leave it** — the score honestly reads "covers 1 of 5 labelled clauses", and
  coverage is a real weakness worth tracking.
- **Widen the agent** to classify direction for every major clause, not only
  risky ones — then `balanced` becomes reachable and the metric measures
  agreement rather than coverage.

Leaning toward the second: `balanced` is in the enum and is currently dead.

## 🟡 D4. Over-refusal rate 0.17

**Severity: low — a deliberate trade-off, documented.**

One answerable question ("Where is the seat of arbitration?") is refused.
Answerable and unanswerable questions **overlap** in embedding distance on this
contract — the hardest answerable sits 0.004 from the easiest unanswerable — so
no single threshold separates them. `RETRIEVAL_MAX_DISTANCE` sits on the
conservative side, giving false-answer 0.00 and over-refusal 0.17.

For a legal tool that is the right direction to err. Note retrieval was **not**
the problem: the correct section ranked first; only the absolute distance was
above cutoff. If over-refusal stays high on a larger set, the fix is better
retrieval (a reranker, or hybrid keyword+vector), **not** a looser gate.

## 🟡 D5. Dead pre-migration modules still on disk

**Severity: low — confusing, not dangerous.**

Six modules from the old runtime-planner design remain:
`orchestrator.py`, `state.py`, `supervisor_planned.py`, `supervisor_dynamic.py`,
`synthesizer_agent.py`, `database.py`, plus `backend/system/test/`.

Nothing live imports them, and a test asserts that. But `claude.md` says don't
leave both the graph and the dead code. Deletion was blocked by a permission
prompt during the session and never completed.

## 🟡 D6. Environment fragility found while running the stack

**Severity: low — local dev only.**

| Issue | Detail |
|---|---|
| Redis port | `docker-compose.yml` hardcodes `6379`; it was already taken. Ran on `6380`. |
| CORS default | `main.py` defaults to `http://localhost:5173` only. Vite falls back to `5174` when 5173 is busy, and then every browser call fails with no useful error. Now set via `CORS_ORIGINS` in `.env`. |
| uvicorn reload | `reload=True` spawns a watcher that respawns its child, so the server survives being killed by PID and duplicate listeners accumulate. |
| Windows event loop | psycopg 3 refuses to run async on Windows' default `ProactorEventLoop`, so the LangGraph Postgres checkpointer silently degrades to in-memory. `config.configure_event_loop()` sets the selector policy and **must be called from every process entrypoint before a loop starts**. A new entrypoint that forgets it loses durability with only a log line to say so. |

## ⚪ D7. Verification gaps

- **The UI was never screenshotted.** The browser extension was unavailable, so
  the frontend was verified by API calls and CORS checks, not by looking at it.
- **Docker was killed mid-session** while identifying which process held a port;
  the PID belonged to `com.docker.backend`. Restarted, no data lost — but a
  reminder to identify a process before killing it.

---

# Part 2 — Work not started or unfinished

## 🔥 R1. The golden set is one contract — *highest value remaining work*

**This is the single most valuable thing left in the repo.**

Everything in the metrics table rests on **1 labelled contract, 9 questions, 5
risk-direction labels**. `evals.md` sets minimum viable at 20. One question
moving changes recall by 11 points. The current scores prove the pipeline is
*measurable*, not that it is *accurate*.

**Path forward:**
- **CUAD** — 500+ real contracts, 13k+ annotated clauses, free, purpose-built
  for exactly this. Can bootstrap most clause-extraction and clause-QA labels.
- **SEC EDGAR** — thousands of real filed agreements, full text, public.
- Keep a **held-out slice** never looked at during development.
- One file per contract in `evals/golden/`, so label changes are reviewable.

Until this is done, treat every accuracy claim as provisional.

## 🔥 R2. No authentication

`owner_id` is a **client-supplied query parameter** (`main.py:106`). The
repository layer can enforce tenant isolation and there is a test for it, but
nothing verifies the caller is who they claim. Anyone can pass any `owner_id`
and read another owner's documents.

This is the only remaining **feature-sized** gap. Everything else is polish or
measurement.

## R3. Evals not yet built

- **LLM-as-judge** for answer correctness and faithfulness, calibrated against
  human grades on a sample. The harness records answers but grades them only by
  keyword checks — so *correctness* is currently unmeasured.
- **Run-to-run variance** at temperature 0. High variance is a reliability bug
  and nothing currently detects it.
- **Directive-phrasing rate** — the framing guardrail fires, but how often it
  has to soften output is not tracked.
- **A gate on risk direction** — deliberately absent until the golden set is
  large enough that a threshold means something.

## R4. Checkpointing is not yet used for recovery

Checkpoints are written and read back correctly, but nothing *resumes* from
them yet: `execute()` always invokes the graph from the start, and the artifact
cache is what actually saves the repeated work. The thread id is stable per
`(intent, file_hash)`, so resuming an interrupted run is a small change — but
until something calls the graph with a partially-completed thread and asserts
the finished nodes are skipped, "durable" is a property of the storage, not yet
a behaviour of the system.

## R5. Operational maturity

- **No metrics or tracing.** `/health` reports queue depth; there is no
  per-agent latency, cost, or guardrail firing rate. `evals.md` notes guardrail
  firing rates are a *production* signal — if the retrieval gate suddenly fires
  on 60% of queries, that is an ingestion regression, and today nobody would
  know.
- **Worker isolation.** Runs as `SimpleWorker` on Windows (no fork), so a job
  that hard-crashes takes the worker with it. Linux containers give per-job
  isolation.
- **No migrations.** Schema is created by `init_db()`; there is no Alembic, so
  a model change against an existing database has no upgrade path.

## R6. Repository hygiene

- `sample_documents/` is gitignored, but `evals/golden/sample_nda.json` declares
  `"source_file": "sample_documents/sample_nda.txt"`. A fresh clone **cannot
  reproduce the eval** — the labelled contract is not in the repo.
- `markdowns/` is gitignored by choice; the plain-language architecture
  explainers live there and are therefore local-only.
- `.gitignore` still names `supervisor_dynamic.py` / `supervisor_planned.py`
  individually — noise that should go when D5 is resolved.

---

# Suggested order

| # | Task | Why this order |
|---|---|---|
| 1 | **Grow the golden set to 20+** (R1) | Everything else is unmeasurable without it. Also re-measures D1 and D3 for free. |
| 2 | **Re-run the risk-direction eval** (D3) | Cheap, and tells you whether D3 was mostly D1. |
| 3 | **Decide the `balanced` question** (D3) | Blocks making risk direction a real gate. |
| 4 | **Add authentication** (R2) | The only feature-sized gap; blocks any real deployment. |
| 5 | **Delete the dead modules** (D5) | Five minutes, removes lasting confusion. |
| 6 | **LLM-as-judge** (R3) | Answer correctness is the biggest unmeasured quality. |
| 7 | **Metrics + tracing** (R4) | Needed before anyone relies on it in production. |

Items 1–3 are all really one task: **get more labelled contracts.** Nearly every
open accuracy question resolves itself once that exists.
