"""
repository.py — All Postgres access. Status transitions, clause persistence,
and the artifact cache live here so agents never touch the ORM directly.
"""

import hashlib
import logging
import uuid
from contextlib import contextmanager
from typing import Any, Optional

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from system.config import ANALYSIS_VERSION, DATABASE_URL, EXTRACTION_VERSION
from system.db.models import Artifact, ArtifactKind, Base, Contract, ProcessingStatus

log = logging.getLogger("db")

_engine = None
_SessionLocal = None


def get_engine():
    global _engine
    if _engine is None:
        kwargs: dict = {"pool_pre_ping": True, "future": True}
        if DATABASE_URL.startswith("postgresql"):
            kwargs.update(pool_size=10, max_overflow=20)
        _engine = create_engine(DATABASE_URL, **kwargs)
    return _engine


def get_sessionmaker():
    global _SessionLocal
    if _SessionLocal is None:
        _SessionLocal = sessionmaker(bind=get_engine(), autocommit=False, autoflush=False)
    return _SessionLocal


def init_db():
    Base.metadata.create_all(bind=get_engine())


@contextmanager
def session_scope():
    s = get_sessionmaker()()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def file_hash(data: bytes) -> str:
    """Content hash — the idempotency and cache key. Never hash the filename."""
    return hashlib.sha256(data).hexdigest()


def new_document_id() -> str:
    return uuid.uuid4().hex


# ── Contracts ─────────────────────────────────────────────────────────────────

def create_contract(
    *, filename: str, object_key: str, content_hash: str, owner_id: Optional[str] = None
) -> dict:
    """
    Register an upload. If this exact content was already indexed, reuse it —
    re-processing is safe and deduplicated.
    """
    with session_scope() as s:
        existing = (
            s.query(Contract)
            .filter(Contract.file_hash == content_hash, Contract.owner_id == owner_id)
            .first()
        )
        if existing is not None:
            return _contract_dict(existing)

        c = Contract(
            document_id=new_document_id(),
            file_hash=content_hash,
            filename=filename,
            object_key=object_key,
            owner_id=owner_id,
            status=ProcessingStatus.UPLOADED,
            stages={},
        )
        s.add(c)
        s.flush()
        return _contract_dict(c)


def get_contract(document_id: str, owner_id: Optional[str] = None) -> Optional[dict]:
    with session_scope() as s:
        q = s.query(Contract).filter(Contract.document_id == document_id)
        if owner_id is not None:
            q = q.filter(Contract.owner_id == owner_id)
        c = q.first()
        return _contract_dict(c) if c else None


def list_contracts(owner_id: Optional[str] = None) -> list[dict]:
    with session_scope() as s:
        q = s.query(Contract)
        if owner_id is not None:
            q = q.filter(Contract.owner_id == owner_id)
        return [_contract_dict(c) for c in q.order_by(Contract.created_at.desc()).all()]


def set_status(document_id: str, status: ProcessingStatus, error: Optional[str] = None) -> None:
    with session_scope() as s:
        c = s.query(Contract).filter(Contract.document_id == document_id).first()
        if c is None:
            return
        c.status = status
        c.error = error
        log.info("status_change", extra={"document_id": document_id, "status": status.value})


def mark_stage(document_id: str, stage: str, **fields) -> None:
    """Record a finished ingestion stage so a retry can skip it."""
    with session_scope() as s:
        c = s.query(Contract).filter(Contract.document_id == document_id).first()
        if c is None:
            return
        stages = dict(c.stages or {})
        stages[stage] = True
        c.stages = stages
        for k, v in fields.items():
            if hasattr(c, k):
                setattr(c, k, v)


def stage_done(document_id: str, stage: str) -> bool:
    with session_scope() as s:
        c = s.query(Contract).filter(Contract.document_id == document_id).first()
        return bool(c and (c.stages or {}).get(stage))


def delete_contract(document_id: str) -> Optional[dict]:
    """Remove a contract and its artifacts. Vectors are deleted by the caller."""
    with session_scope() as s:
        c = s.query(Contract).filter(Contract.document_id == document_id).first()
        if c is None:
            return None
        data = _contract_dict(c)
        s.query(Artifact).filter(Artifact.file_hash == c.file_hash).delete()
        s.delete(c)
        return data


def _contract_dict(c: Contract) -> dict:
    return {
        "document_id": c.document_id,
        "file_hash": c.file_hash,
        "filename": c.filename,
        "object_key": c.object_key,
        "owner_id": c.owner_id,
        "status": c.status.value if c.status else None,
        "stages": dict(c.stages or {}),
        "error": c.error,
        "page_count": c.page_count,
        "chunk_count": c.chunk_count,
        "created_at": c.created_at.isoformat() if c.created_at else None,
    }


# ── Artifact cache ────────────────────────────────────────────────────────────

def get_artifact(content_hash: str, kind: ArtifactKind, version: str = ANALYSIS_VERSION):
    with session_scope() as s:
        a = (
            s.query(Artifact)
            .filter(
                Artifact.file_hash == content_hash,
                Artifact.analysis_version == version,
                Artifact.kind == kind,
            )
            .first()
        )
        return a.payload if a else None


def put_artifact(
    content_hash: str, kind: ArtifactKind, payload: Any, version: str = ANALYSIS_VERSION
) -> None:
    with session_scope() as s:
        a = (
            s.query(Artifact)
            .filter(
                Artifact.file_hash == content_hash,
                Artifact.analysis_version == version,
                Artifact.kind == kind,
            )
            .first()
        )
        if a is None:
            s.add(
                Artifact(
                    file_hash=content_hash,
                    analysis_version=version,
                    kind=kind,
                    payload=payload,
                )
            )
        else:
            a.payload = payload


# ── Clauses (the canonical `clauses_json`) ────────────────────────────────────

def save_clauses(content_hash: str, clauses_json: dict) -> None:
    put_artifact(content_hash, ArtifactKind.CLAUSES, clauses_json, version=EXTRACTION_VERSION)


def load_clauses(content_hash: str) -> Optional[dict]:
    """
    Read the clauses extracted once at ingestion. Never re-extract here.

    Versioned by EXTRACTION_VERSION, not ANALYSIS_VERSION: nothing on the query
    path can rebuild clauses, so tying them to the analysis version would let a
    risk-prompt bump silently empty every already-ingested document.
    """
    return get_artifact(content_hash, ArtifactKind.CLAUSES, version=EXTRACTION_VERSION)
