"""
doc_manager.py — The ingestion lane.

Expensive work happens ONCE, behind the upload, so the query path only reads
pre-computed artifacts:

    fetch -> parse -> chunk -> embed -> clause-extract -> persist

Clause extraction runs here, not on the query path. It is the slow,
dependency-heavy LLM step; doing it at upload means every later query reads
clauses from Postgres instead of re-calling the model, and every downstream
agent reasons over the same structured clauses.

Each stage is recorded in Postgres, so a retry after a crash skips completed
work instead of restarting from zero. Parsing failures surface as FAILED —
never a silently partial document.
"""

import logging
import os
import tempfile

from Database.vector_db import get_vector_db
from system.chunking import chunk_markdown
from system.db import repository as repo
from system.db.models import ProcessingStatus
from system.envelope import is_ok

log = logging.getLogger("ingestion")

STAGE_PARSED = "parsed"
STAGE_INDEXED = "indexed"
STAGE_EXTRACTED = "extracted"


class Document_Processor:
    def __init__(self):
        self.vector_db = get_vector_db()

    def parse_to_markdown(self, data: bytes, filename: str) -> str:
        """PDF/DOCX -> markdown, preserving headings and section numbering."""
        suffix = os.path.splitext(filename)[1].lower() or ".pdf"
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
                tmp.write(data)
                tmp_path = tmp.name
            import pymupdf4llm

            return pymupdf4llm.to_markdown(tmp_path)
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    def ingest(self, document_id: str, s3_client, bucket: str) -> dict:
        """
        Run the full ingestion pipeline for one contract.

        Returns a small result dict. Any failure sets status FAILED with the
        reason recorded, so the query lane never answers over a broken document.
        """
        contract = repo.get_contract(document_id)
        if contract is None:
            return {"ok": False, "error": "unknown document_id " + str(document_id)}

        file_hash = contract["file_hash"]
        repo.set_status(document_id, ProcessingStatus.PROCESSING)
        log.info("ingest_start", extra={"document_id": document_id})

        try:
            # ── parse ────────────────────────────────────────────────────────
            body = s3_client.get_object(Bucket=bucket, Key=contract["object_key"])["Body"].read()
            markdown = self.parse_to_markdown(body, contract["filename"])
            if not markdown or not markdown.strip():
                raise ValueError("parsed document contains no text")
            repo.mark_stage(document_id, STAGE_PARSED)

            # ── chunk + embed ────────────────────────────────────────────────
            if repo.stage_done(document_id, STAGE_INDEXED):
                log.info("skip_stage", extra={"stage": STAGE_INDEXED})
                chunk_count = self.vector_db.count(document_id)
            else:
                chunks = chunk_markdown(
                    markdown, document_id=document_id, source=contract["filename"]
                )
                if not chunks:
                    raise ValueError("chunking produced no chunks")
                # Re-ingest replaces this document's vectors rather than duplicating.
                self.vector_db.delete_document(document_id)
                self.vector_db.add_chunks(chunks)
                chunk_count = len(chunks)
                repo.mark_stage(document_id, STAGE_INDEXED, chunk_count=chunk_count)
                log.info("indexed", extra={"document_id": document_id, "chunks": chunk_count})

            # ── clause extraction (once, here — never on the query path) ─────
            if repo.stage_done(document_id, STAGE_EXTRACTED) and repo.load_clauses(file_hash):
                log.info("skip_stage", extra={"stage": STAGE_EXTRACTED})
            else:
                from system.clause_extraction_agent import Clause_Extraction_Agent

                env = Clause_Extraction_Agent().extract_clauses(document_id)
                if not is_ok(env):
                    raise RuntimeError("clause extraction failed: " + str(env.get("error")))
                repo.save_clauses(file_hash, env["data"])
                repo.mark_stage(document_id, STAGE_EXTRACTED)
                log.info(
                    "clauses_persisted",
                    extra={
                        "document_id": document_id,
                        "clauses": len(env["data"].get("sections") or []),
                    },
                )

            repo.set_status(document_id, ProcessingStatus.INDEXED)
            log.info("ingest_complete", extra={"document_id": document_id})
            return {"ok": True, "document_id": document_id, "chunks": chunk_count}

        except Exception as e:
            log.exception("ingest_failed", extra={"document_id": document_id})
            repo.set_status(document_id, ProcessingStatus.FAILED, error=str(e))
            return {"ok": False, "document_id": document_id, "error": str(e)}
