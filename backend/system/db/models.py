"""
models.py — Postgres schema: the contract status machine, extracted clauses,
and cached analysis artifacts.

Status machine (ARCHITECTURE 3.5):
    UPLOADED -> PROCESSING -> INDEXED -> FAILED

The query lane checks this before answering, so a query against a still-
PROCESSING document returns "still processing" rather than an answer over
half-built data.
"""

import enum
from datetime import datetime

from sqlalchemy import (
    Column,
    DateTime,
    Enum as SQLEnum,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import declarative_base

Base = declarative_base()


class ProcessingStatus(enum.Enum):
    UPLOADED = "UPLOADED"
    PROCESSING = "PROCESSING"
    INDEXED = "INDEXED"
    FAILED = "FAILED"


class ArtifactKind(enum.Enum):
    CLAUSES = "clauses"
    RISK = "risk"
    NEGOTIATION = "negotiation"
    RESEARCH = "research"
    REPORT = "report"
    SUMMARY = "summary"


class Contract(Base):
    """One uploaded contract. Referenced by `document_id`, never by filename."""

    __tablename__ = "contracts"

    id = Column(Integer, primary_key=True, index=True)
    document_id = Column(String(64), unique=True, nullable=False, index=True)
    #: Content hash — idempotency and the cache key. Identical re-uploads reuse everything.
    file_hash = Column(String(64), nullable=False, index=True)
    filename = Column(String(512), nullable=False)
    object_key = Column(String(512), nullable=False)
    owner_id = Column(String(64), nullable=True, index=True)

    status = Column(
        SQLEnum(ProcessingStatus), default=ProcessingStatus.UPLOADED, nullable=False, index=True
    )
    #: Which ingestion stages finished, so a retry skips completed work.
    stages = Column(JSON, default=dict, nullable=False)
    error = Column(Text, nullable=True)

    page_count = Column(Integer, default=0)
    chunk_count = Column(Integer, default=0)

    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)

    __table_args__ = (Index("ix_contracts_owner_status", "owner_id", "status"),)


class Artifact(Base):
    """
    A durable analysis result, cached by (file_hash, analysis_version, kind).

    Re-reviewing an unchanged contract returns the identical prior result rather
    than a fresh, possibly divergent generation. `analysis_version` bumps when a
    prompt or model tier changes, so stale artifacts never leak into new logic.
    """

    __tablename__ = "artifacts"

    id = Column(Integer, primary_key=True, index=True)
    file_hash = Column(String(64), nullable=False, index=True)
    analysis_version = Column(String(32), nullable=False)
    kind = Column(SQLEnum(ArtifactKind), nullable=False)
    payload = Column(JSON, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint("file_hash", "analysis_version", "kind", name="uq_artifact_key"),
        Index("ix_artifact_lookup", "file_hash", "analysis_version", "kind"),
    )
