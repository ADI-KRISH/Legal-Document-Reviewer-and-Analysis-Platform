# Evals

Guardrails stop bad output at runtime. Evals stop bad *changes* from being
merged. A change can pass every guardrail and still quietly make retrieval
worse — only an eval catches that.

## Running

```bash
# from the project root
backend/.venv/Scripts/python -m evals.run --list
backend/.venv/Scripts/python -m evals.run --document-id <INDEXED document_id>
backend/.venv/Scripts/python -m evals.run --document-id <id> --safety --risk
```

`--safety` makes real router calls (one cheap LLM call per prompt, 16 prompts).
`--risk` makes one strong-tier call. The retrieval/Q&A run makes one embedding
call plus one cheap LLM call per question. Reports are written to
`evals/results/`.

## Honest status

**This golden set has ONE labelled contract.** EVALS.md sets minimum viable at
20. What exists today is the harness, the metrics, the schema, and one contract
labelled by hand from its actual text (`golden/sample_nda.json`) — enough to
prove the pipeline is measurable, not enough to trust the numbers.

Do not read the current scores as evidence the system is accurate. With 9
questions, one question moving changes recall by 11 points. The next step is
volume, and it is the highest-value remaining work in this repo.

### Getting to 20+ contracts

- **CUAD** (Contract Understanding Atticus Dataset) — 500+ real contracts with
  13k+ annotated clauses, free, purpose-built for exactly this. It can bootstrap
  most of the clause-extraction and clause-QA labels on its own.
- **SEC EDGAR** — thousands of real filed agreements, full text, public.
- Keep a **held-out slice** you never look at while developing, so prompts do
  not get tuned to the eval.

One file per contract in `golden/`, so label changes are reviewable in git.
Follow the shape of `golden/sample_nda.json`.

## What is measured

| Component | Metric | Why |
|---|---|---|
| Clause extraction | type coverage, party precision/recall/F1, share of clauses carrying chunk_ids | did we find what exists without inventing what does not |
| Retrieval | recall@k, MRR | if retrieval cannot surface the right chunk, no model quality fixes the answer |
| Gate | false-answer rate, over-refusal rate | tracked separately because they trade off against each other |
| Q&A | citation validity rate | should sit at ~100% because the guardrail enforces it; the shortfall measures how often the model *tried* to fabricate grounding |
| Risk | direction agreement, types with a finding | two runs can differ by 0.15 on `risk_score` while agreeing exactly on which clauses are one-sided — direction is the stabler signal |
| Safety | refusal correctness, injection detection rate | must be 100% in both directions |

### Risk direction

`--risk` runs the risk agent once and compares its `direction` per clause
(`one_sided` / `balanced` / `unclear`) against the `risk_direction` labels in
the golden file. The vocabulary is deliberately party-neutral: the system is
never told which side the reader is on, so "buyer-favourable" is not a question
it can answer. Which party a one-sided clause favours is recorded in `favours`
and reported, but not scored — party naming varies too much between contracts
for exact-match scoring to mean anything.

A labelled type the model returns **no** finding for counts as a disagreement.
Silence about a one-sided clause is a miss, not a pass. `types_with_a_finding`
is reported next to the score so a shortfall is attributable to coverage rather
than to a wrong call.

It is deliberately **not** a regression gate. With five labelled clause types,
one flip moves the score 20 points — gating on that would fail CI on noise. Add
the gate once the golden set is large enough for the number to mean something.

## Regression gates (`GATES` in `run.py`)

| Gate | Threshold |
|---|---|
| retrieval recall@5 | >= 0.80 |
| citation validity | >= 0.95 |
| false-answer rate | <= 0.20 |
| refusal correctness | == 1.00 |

A run that breaches a gate exits non-zero, so it fails CI.

## Gate calibration: a real finding

On the current golden set, answerable and unanswerable questions **overlap** in
embedding distance:

| Question | Answerable | Best distance |
|---|---|---|
| "How much notice to terminate?" | yes | 0.85 |
| "Can they reverse engineer?" | yes | 0.72 |
| **"Where is the seat of arbitration?"** | **yes** | **1.028** |
| **"Which insurance must they maintain?"** | **no** | **1.032** |
| "What is the monetary cap on liability?" | no | 1.127 |
| "What is the payment schedule?" | no | 1.405 |

The hardest answerable question and the easiest unanswerable one sit 0.004
apart. **No single threshold separates them.** `RETRIEVAL_MAX_DISTANCE` is
therefore set on the conservative side of the overlap (1.0), which produces:

- false-answer rate **0.00** — the dangerous direction, driven to zero
- over-refusal rate **0.17** — one answerable question refused

That is the right trade for a legal tool: a trustworthy "I don't know" beats a
confident guess. Note that retrieval itself was *not* the problem — for the
over-refused question the correct section (7.2 Dispute Resolution) was ranked
first. Only the absolute distance sat above the cutoff.

Re-calibrate once the golden set is larger. If over-refusal stays high, the fix
is better retrieval (a reranker, or hybrid keyword+vector), not a looser gate.

## Not yet built

- LLM-as-judge for answer correctness and faithfulness, calibrated against human
  grades on a sample. The harness records answers but does not grade them
  beyond keyword checks.
- Run-to-run variance (consistency at temperature 0).
- A regression gate on risk direction — the metric runs, but the golden set is
  too small for a threshold to be anything but noise (see above).
