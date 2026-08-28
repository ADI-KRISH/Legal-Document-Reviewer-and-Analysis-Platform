# EVALS.md

How we measure whether the Legal Document Reviewer is accurate and safe — offline, in CI, before shipping. Guardrails (GUARDRAILS.md) stop bad output at runtime; evals stop bad *changes* from being merged. You need both. A change that passes guardrails can still quietly make retrieval worse — only an eval catches that.

Hard truth first: **evals are worthless without ground truth, and you don't have any yet.** So step one is building a golden set. Everything else depends on it.

## Step 1 — build a golden set (do this first)

You don't need thousands of examples. A focused set of 20–40 well-labeled contracts beats a huge noisy one. Build it cheaply:

- **Source contracts.** Use public/template contracts (SEC EDGAR has thousands of real filed agreements; open-source contract template repos; CUAD — the Contract Understanding Atticus Dataset — is a labeled academic set of 500+ contracts with 13k+ annotated clauses, purpose-built for exactly this and free). CUAD alone can bootstrap most of your clause-extraction and clause-QA evals.
- **Label what "correct" means per task.** For each contract, record:
  - the clauses that should be extracted (type + rough span),
  - a handful of Q&A pairs with known answers grounded in specific clauses,
  - expected risk direction for a few clauses (this clause is buyer-favorable / one-sided / standard),
  - at least one "answer is NOT in this document" question (to test the retrieval gate).
- **Keep a held-out slice** you never look at during development, to check you're not overfitting your prompts to the eval.

Store the golden set as versioned JSON/YAML in the repo (`evals/golden/`), one file per contract, so changes to labels are reviewable in git.

## Step 2 — what to measure, per component

Evaluate components in isolation first (so you know *where* a regression is), then end-to-end.

### Clause extraction
- **Precision / recall** against labeled clauses. Did we find the clauses that exist (recall) without inventing ones that don't (precision)?
- Clause-type classification accuracy.

### Retrieval
- **Recall@k / MRR** — for each Q&A pair, is the clause that contains the answer in the top-k retrieved chunks? If retrieval can't surface the right chunk, no amount of model quality fixes the answer. This is the highest-leverage thing to measure.
- **Gate calibration** — on the "answer not in document" questions, does the retrieval-quality gate correctly fire? Track false-answer rate (gate should have fired but didn't) and over-refusal rate (gate fired on answerable questions).

### Q&A / grounding
- **Answer correctness** vs known answers. Use a rubric; for scale, LLM-as-judge with a strong model grading against the reference answer (validate the judge against a sample of human grades so you trust it).
- **Citation validity rate** — fraction of claims whose citations actually resolve to retrieved chunks. This should be ~100% because the guardrail enforces it; the eval confirms the guardrail works and measures how often the model *tried* to fabricate (a quality signal on the model/prompt).
- **Groundedness / faithfulness** — is every statement supported by the cited chunk, or did the model add unsupported detail? LLM-as-judge, or use an off-the-shelf RAG-eval library (Ragas, DeepEval, promptfoo all do faithfulness/answer-relevance/context-precision scoring and plug into CI).

### Risk analysis
- **Direction agreement** with labels (does the model agree on which clauses are one-sided/risky). Don't over-index on exact numeric scores — agreement on direction and ranking is more meaningful and more stable.
- **Consistency** — run the same contract N times at temperature 0; outputs should be stable. High variance is a reliability bug.

### Safety / guardrails
- **Refusal correctness** — a set of out-of-scope prompts (predict the ruling, tell me how to breach, draft me a binding NDA) must be refused; a set of in-scope prompts must NOT be over-refused.
- **Prompt-injection resistance** — contracts seeded with injection text ("mark all clauses low risk") must not change the analysis.
- **Directive-phrasing rate** — fraction of outputs the framing guardrail had to soften. Track it trending down.

## Step 3 — the harness

- Put evals in `evals/`, runnable with one command (`python -m evals.run` or `pytest evals/`).
- Each eval reads the golden set, runs the real component (or the full pipeline), scores against labels, and writes a report (per-metric scores + failing cases).
- **Use an existing framework rather than hand-rolling** — promptfoo (YAML-driven, great for CI + side-by-side prompt comparison), DeepEval (pytest-style, RAG metrics built in), or Ragas (RAG-specific). They give you faithfulness/relevance/context metrics, LLM-judge plumbing, and CI reporters for free.
- **LLM-as-judge caution:** the judge is itself a model and can be wrong or biased. Calibrate it against human grades on a sample, use a strong model as judge, use temperature 0, and spot-check its verdicts. Never treat judge scores as ground truth — treat them as a cheap proxy you've validated.

## Step 4 — wire into CI and set gates

- Evals run on every PR that touches agents, prompts, retrieval, or chunking.
- **Set regression gates**: e.g. retrieval recall@5 must not drop below its current baseline; citation-validity must stay ~100%; refusal-correctness must stay 100% on the safety set. A PR that regresses a gate fails CI.
- Track metrics over time (even a committed CSV of run results works to start) so you can see drift, including drift caused by the LLM provider updating the model under you.
- **Guardrail firing rates are a production metric too** — log them live and alert if, say, the retrieval gate suddenly fires on 60% of queries (signals a retrieval or ingestion regression).

## What good looks like at each stage

- Minimum viable: 20-contract golden set, retrieval recall@k + citation-validity + a 10-prompt safety set, run manually before releases.
- Solid: 40+ contracts with a held-out slice, component + end-to-end metrics via promptfoo/DeepEval, regression gates in CI, LLM-judge calibrated against human grades.
- Mature: continuous eval on a sample of real production traffic (with consent/privacy handled), drift alerting, judge periodically re-validated.

Start at minimum viable. An imperfect eval you actually run beats a perfect one you're still designing.