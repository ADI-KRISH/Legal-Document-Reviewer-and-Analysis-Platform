"""
tasks.py — Redis-backed ingestion queue (RQ).

Ingestion jobs go through Redis, never FastAPI BackgroundTasks: background tasks
die with the process and cannot be retried, which silently loses work on every
restart. The queue absorbs upload bursts, retries transient LLM/network
failures with backoff, and routes exhausted jobs to a dead-letter queue instead
of dropping them.

Backpressure is the correct behaviour under load: when workers saturate, the
queue grows and uploads stay "processing" longer. The system slows gracefully
rather than falling over. Queue depth is exposed as a metric.
"""

import logging

from redis import Redis
from rq import Queue, Retry

from system.config import REDIS_URL

log = logging.getLogger("queue")

QUEUE_NAME = "ingestion"
DLQ_NAME = "ingestion-dead"

#: Retry transient failures with backoff before giving up.
RETRY_INTERVALS = [10, 60, 300]
JOB_TIMEOUT = 1800


def get_redis():
    return Redis.from_url(REDIS_URL)


def get_queue(name: str = QUEUE_NAME) -> Queue:
    return Queue(name, connection=get_redis())


def get_dead_letter_queue() -> Queue:
    return get_queue(DLQ_NAME)


def enqueue_ingestion(document_id: str, bucket: str):
    """Queue one contract for ingestion. Returns the RQ job."""
    q = get_queue()
    job = q.enqueue(
        run_ingestion,
        document_id,
        bucket,
        retry=Retry(max=len(RETRY_INTERVALS), interval=RETRY_INTERVALS),
        job_timeout=JOB_TIMEOUT,
        on_failure=move_to_dead_letter,
        description="ingest " + str(document_id),
    )
    log.info("job_enqueued", extra={"document_id": document_id, "job_id": job.id})
    return job


def run_ingestion(document_id: str, bucket: str) -> dict:
    """Worker entry point. Runs in the worker process, not the API process."""
    import boto3

    from system.config import MINIO_ACCESS_KEY, MINIO_ENDPOINT, MINIO_SECRET_KEY
    from system.doc_manager import Document_Processor

    s3 = boto3.client(
        "s3",
        endpoint_url=MINIO_ENDPOINT,
        aws_access_key_id=MINIO_ACCESS_KEY,
        aws_secret_access_key=MINIO_SECRET_KEY,
    )
    result = Document_Processor().ingest(document_id, s3, bucket)
    if not result.get("ok"):
        # Raise so RQ retries; the status row already records the failure.
        raise RuntimeError(result.get("error") or "ingestion failed")
    return result


def move_to_dead_letter(job, connection, type, value, traceback):
    """Called when a job has exhausted its retries. Work is parked, never dropped."""
    try:
        get_dead_letter_queue().enqueue(
            record_dead_letter, job.args[0] if job.args else None, str(value)
        )
        log.error("job_dead_lettered", extra={"job_id": job.id, "error": str(value)})
    except Exception:
        log.exception("dead_letter_enqueue_failed", extra={"job_id": job.id})


def record_dead_letter(document_id, error):
    from system.db import repository as repo
    from system.db.models import ProcessingStatus

    if document_id:
        repo.set_status(
            document_id, ProcessingStatus.FAILED, error="ingestion exhausted retries: " + str(error)
        )
    return {"document_id": document_id, "error": error}


def queue_depth() -> dict:
    """Observable metric: scale workers on this, not CPU."""
    try:
        q, dlq = get_queue(), get_dead_letter_queue()
        return {"pending": len(q), "failed": len(q.failed_job_registry), "dead_letter": len(dlq)}
    except Exception as e:
        return {"error": str(e)}
