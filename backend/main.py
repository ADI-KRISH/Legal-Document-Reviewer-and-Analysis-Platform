"""
main.py — API surface for the Legal Document Reviewer.

Two lanes:
  upload  -> object store -> Redis queue -> worker (parse, chunk, embed, extract)
  query   -> intent router -> coded DAG -> guardrails -> answer

Documents are referenced by `document_id`, never by filename, and free-form
values (queries, filenames) travel in the request body — filenames with slashes
or spaces and queries containing a slash break path routing.
"""

import logging
import os
import sys
from contextlib import asynccontextmanager
from typing import Optional

import boto3
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field

BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
if BACKEND_DIR not in sys.path:
    sys.path.append(BACKEND_DIR)

from system.config import (
    MINIO_ACCESS_KEY,
    MINIO_BUCKET,
    MINIO_ENDPOINT,
    MINIO_SECRET_KEY,
)
from system.dags import execute
from system.db import repository as repo
from system.guardrails.inputs import UploadRejected, validate_upload
from system.intent_router import route

logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
log = logging.getLogger("api")

s3_client = None


def get_s3():
    if s3_client is None:
        raise HTTPException(status_code=503, detail="Object storage is not available.")
    return s3_client


@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Storage and database are initialised here and fail loudly. Building the S3
    client lazily at import time with a swallowed error leaves every endpoint
    raising NameError later instead of reporting the real problem.
    """
    global s3_client
    s3_client = boto3.client(
        "s3",
        endpoint_url=MINIO_ENDPOINT,
        aws_access_key_id=MINIO_ACCESS_KEY,
        aws_secret_access_key=MINIO_SECRET_KEY,
    )
    try:
        s3_client.head_bucket(Bucket=MINIO_BUCKET)
    except Exception:
        s3_client.create_bucket(Bucket=MINIO_BUCKET)

    repo.init_db()
    log.info("startup_complete bucket=%s", MINIO_BUCKET)
    yield


app = FastAPI(lifespan=lifespan, title="Legal Document Reviewer AI")
app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv("CORS_ORIGINS", "http://localhost:5173").split(","),
    allow_methods=["*"],
    allow_headers=["*"],
)


class QueryRequest(BaseModel):
    query: str = Field(..., min_length=1, description="What the user is asking for")
    document_id: Optional[str] = Field(None, description="Contract to analyse, by ID")
    owner_id: Optional[str] = None


@app.get("/")
async def root():
    return {"message": "Legal AI Platform Backend is Running"}


@app.get("/health")
async def health():
    from system.queue.tasks import queue_depth

    return {"status": "ok", "queue": queue_depth()}


@app.post("/documents")
async def upload_document(file: UploadFile = File(...), owner_id: Optional[str] = None):
    """Store the raw file, register it, and queue ingestion. Returns a document_id."""
    data = await file.read()
    try:
        meta = validate_upload(file.filename or "", data)
    except UploadRejected as e:
        log.info("upload_rejected", extra={"reason": e.reason_code})
        raise HTTPException(
            status_code=400, detail={"reason": e.reason_code, "message": e.message}
        )

    content_hash = repo.file_hash(data)
    object_key = content_hash[:16] + os.path.splitext(file.filename or "")[1].lower()

    try:
        get_s3().put_object(Bucket=MINIO_BUCKET, Key=object_key, Body=data)
    except HTTPException:
        raise
    except Exception as e:
        log.exception("upload_store_failed")
        raise HTTPException(status_code=502, detail="Could not store the file: " + str(e))

    contract = repo.create_contract(
        filename=file.filename,
        object_key=object_key,
        content_hash=content_hash,
        owner_id=owner_id,
    )

    if contract["status"] == "INDEXED":
        # Identical content already processed: reuse everything, charge nothing.
        log.info("upload_deduplicated", extra={"document_id": contract["document_id"]})
        return {**contract, "message": "This document was already processed.", "reused": True}

    from system.queue.tasks import enqueue_ingestion

    try:
        job = enqueue_ingestion(contract["document_id"], MINIO_BUCKET)
        job_id = job.id
    except Exception as e:
        log.exception("enqueue_failed")
        raise HTTPException(status_code=503, detail="Ingestion queue unavailable: " + str(e))

    return {**contract, "job_id": job_id, "page_count": meta["page_count"], "reused": False}


@app.get("/documents")
async def list_documents(owner_id: Optional[str] = None):
    return {"documents": repo.list_contracts(owner_id)}


@app.get("/documents/{document_id}")
async def get_document(document_id: str, owner_id: Optional[str] = None):
    contract = repo.get_contract(document_id, owner_id)
    if contract is None:
        raise HTTPException(status_code=404, detail="No such document.")
    return contract


@app.get("/documents/{document_id}/clauses")
async def get_clauses(document_id: str, owner_id: Optional[str] = None):
    """Read clauses extracted at ingestion. This never calls the LLM."""
    contract = repo.get_contract(document_id, owner_id)
    if contract is None:
        raise HTTPException(status_code=404, detail="No such document.")
    clauses = repo.load_clauses(contract["file_hash"])
    if clauses is None:
        return {
            "document_id": document_id,
            "status": contract["status"],
            "clauses": None,
            "message": "Clauses are not available yet.",
        }
    return {"document_id": document_id, "clauses": clauses}


@app.get("/documents/{document_id}/summary")
async def get_summary(document_id: str, owner_id: Optional[str] = None):
    """Short neutral description of the document, cached as an artifact."""
    contract = repo.get_contract(document_id, owner_id)
    if contract is None:
        raise HTTPException(status_code=404, detail="No such document.")
    if contract["status"] != "INDEXED":
        return {"document_id": document_id, "status": contract["status"], "summary": None,
                "message": "This document is still being processed."}

    from system.db.models import ArtifactKind

    cached = repo.get_artifact(contract["file_hash"], ArtifactKind.SUMMARY)
    if cached:
        return {"document_id": document_id, **cached, "cached": True}

    import asyncio

    from system.summariser import Summariser

    env = await asyncio.to_thread(lambda: Summariser().summarize(document_id))
    if env["status"] != "ok":
        raise HTTPException(status_code=502, detail=env["error"])
    repo.put_artifact(contract["file_hash"], ArtifactKind.SUMMARY, env["data"])
    return {"document_id": document_id, **env["data"], "cached": False}


@app.delete("/documents/{document_id}")
async def delete_document(document_id: str, owner_id: Optional[str] = None):
    """Remove a contract and all of its artifacts and vectors."""
    contract = repo.get_contract(document_id, owner_id)
    if contract is None:
        raise HTTPException(status_code=404, detail="No such document.")

    from Database.vector_db import get_vector_db

    removed_vectors = get_vector_db().delete_document(document_id)
    try:
        get_s3().delete_object(Bucket=MINIO_BUCKET, Key=contract["object_key"])
    except Exception:
        log.warning("object_delete_failed", extra={"document_id": document_id})
    repo.delete_contract(document_id)
    return {"deleted": document_id, "vectors_removed": removed_vectors}


@app.post("/query")
async def query(request: QueryRequest):
    """
    The whole query lane: classify once, then run a coded DAG.

    Free-form text stays in the body so slashes and spaces cannot break routing.
    """
    contract = None
    if request.document_id:
        contract = repo.get_contract(request.document_id, request.owner_id)
        if contract is None:
            raise HTTPException(status_code=404, detail="No such document.")

    decision = route(request.query, doc_status=contract["status"] if contract else None)
    if decision.blocked:
        log.info("request_blocked", extra={"reason": decision.reason})
        return {
            "blocked": True,
            "reason": decision.reason,
            "message": decision.message,
            "intent": None,
        }

    if contract is None and decision.intent.value != "research":
        raise HTTPException(
            status_code=400,
            detail="That request needs a document. Upload one and pass its document_id.",
        )

    result = await execute(decision.intent, contract or {}, request.query)
    return {
        "blocked": False,
        "intent": decision.intent.value,
        "router_reason": decision.reason,
        **result,
    }


if __name__ == "__main__":
    import uvicorn

    from system.config import configure_event_loop

    # Must happen before uvicorn starts a loop, or the LangGraph Postgres
    # checkpointer cannot connect on Windows and silently falls back to memory.
    configure_event_loop()
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
