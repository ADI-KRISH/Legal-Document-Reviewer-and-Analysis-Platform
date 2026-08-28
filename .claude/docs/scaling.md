# SCALING.md

How the Legal Document Reviewer scales, where it breaks, and what to do about it. The headline: **your own infrastructure is not the bottleneck — the LLM API and your cost budget are.** Design for that reality rather than over-building your own boxes.

## Why the architecture scales (the one idea)

Ingestion is separated from serving. Heavy work (parse, embed, clause-extract) happens in queue workers behind the upload; the query path just reads pre-computed artifacts. This means the two axes scale independently:

- **Upload burst** ⇒ add workers. The API tier stays responsive because it only enqueues and returns.
- **Query burst** ⇒ add API instances. They're cheap because clauses are already extracted and cached.

In the old design, upload processing and query serving shared one process, so a few large documents processing could starve the API answering a chat question. Decoupling removes that contention. That's the whole scaling story in one sentence: **decouple, pre-compute, cache.**

## Stateless services scale horizontally

The API tier holds no per-request state — everything lives in Postgres / Chroma / Redis. So you run N identical API instances behind a load balancer and any instance serves any request. Same for workers: pull from the queue, N of them, add more under load. This is the easy kind of scaling ("run more copies").

## The real bottlenecks, in the order you'll hit them

1. **LLM API rate limits and cost.** You will hit provider tokens-per-minute / requests-per-minute limits and per-call cost long before Postgres or FastAPI strains. Mitigations:
   - Pre-computation (clause extraction once at ingestion, not per query) — already core to the design.
   - Caching: Postgres artifact cache + Redis retrieval cache, both keyed by file hash. Identical re-uploads and repeat questions cost zero LLM calls.
   - Model tiering: cheap model for routing/Q&A/extraction, strong model only for risk + report. Most calls should hit the cheap tier.
   - Request-level token/cost caps so one pathological document can't run away.
   - Batch where possible; back off and retry on 429 (the queue absorbs this for ingestion).
2. **Vector store (Chroma).** Fine for a project and moderate collections; not built for very large multi-tenant vector workloads. It's the first component you'd outgrow. Keep everything behind the `vector_db` interface so you can swap to pgvector / Qdrant / Weaviate without touching agents. Don't migrate preemptively — just don't couple to Chroma specifics.
3. **Embedding throughput** during ingestion spikes — bounded by the embedding API. Workers + queue backpressure handle this; add workers up to your rate limit, then the queue holds the rest (which is correct behavior, not failure).
4. **Postgres.** Last to strain. Standard playbook when it does: indexes on the hot lookups (owner_id, file_hash, status), connection pooling, read replicas for read-heavy reporting, partition the artifacts table if it gets huge. You're unlikely to reach this as a project.

## Caching strategy (the highest-leverage scaling lever, because it cuts the expensive axis)

- **Artifact cache (Postgres):** risk/negotiation/report keyed by (file_hash, analysis_version). Re-review of an unchanged doc = free.
- **Retrieval cache (Redis):** keyed by (file_hash, normalized_query). Repeat/similar questions skip retrieval + generation.
- **Embedding cache:** identical chunks (by content hash) never re-embedded.
- Invalidate by bumping analysis_version when a prompt or model tier changes, so cached artifacts from an old prompt don't leak into new results.

## Concurrency within a request

Independent agents run under asyncio.gather (risk ∥ research in full_review). This cuts wall-clock latency without adding infrastructure — free parallelism on the critical path. Keep adding it wherever steps have no data dependency.

## Reliability under load (scaling isn't just throughput)

- **Queue with retries + dead-letter** absorbs bursts and transient LLM failures instead of dropping work.
- **Durable status machine (Postgres)** makes a crash mid-review resumable — retry skips completed stages.
- **Backpressure:** when workers are saturated, the queue grows and uploads stay "processing" longer — the system slows gracefully instead of falling over. Surface queue depth as a metric.
- **Timeouts + circuit breakers** on the LLM provider: if the provider degrades, fail fast with partial results rather than piling up hung requests.

## What to observe (you can't scale what you can't see)

Track: request latency (p50/p95/p99) split by intent, LLM tokens + cost per request, cache hit rates (artifact/retrieval/embedding), queue depth + job failure/retry rates, retrieval-gate firing rate, and per-tenant usage. Cost-per-request and cache-hit-rate are the two that tell you whether scaling is healthy or just getting expensive.

## Deployment shape

- API tier: multiple stateless containers behind a load balancer, autoscaled on CPU/latency.
- Worker tier: separate autoscaling pool, scaled on queue depth (not CPU).
- Postgres: managed instance, pooled, replicas if/when read-heavy.
- Redis: managed, used for both queue and cache (separate logical databases).
- Object storage: MinIO/S3 for raw files.
- Vector store: Chroma now, behind an interface so it's swappable.

## Honest scoping — don't over-build

Scalability you don't need is a liability: more to deploy, more to break, more to pay for. This full shape is right **for the stated target** (a real multi-user tool on real contracts). If the project is actually serving a handful of users or a demo, run Postgres + Redis + one API + one worker on a single box and skip autoscaling entirely — the *architecture* (decoupled lanes, caches, stateless services) is what matters and it scales up later without a rewrite. Build the seams now; add the horizontal replicas only when real load demands them.