"""
vector_db.py — The ONLY way to touch the vector store.

Nothing else constructs a Chroma client. Keeping every caller behind this
interface is what makes the store swappable (pgvector / Qdrant / Weaviate)
without touching agents, and it guarantees writes and reads share one
embedding space.

A chunk carries the pointers that make a later citation checkable:
    chunk_id, document_id, section_ref, char_start, char_end
"""

import logging
from dataclasses import dataclass, field
from typing import Optional

import chromadb

from system.config import (
    CHROMA_PATH,
    COLLECTION_NAME,
    EMBEDDING_MODEL,
    RETRIEVAL_TOP_K,
    get_embeddings,
)

log = logging.getLogger("vector_db")


@dataclass
class Chunk:
    chunk_id: str
    document_id: str
    text: str
    section_ref: str = ""
    chunk_index: int = 0
    char_start: int = 0
    char_end: int = 0
    source: str = ""
    content_hash: str = ""

    def metadata(self) -> dict:
        return {
            "document_id": self.document_id,
            "section_ref": self.section_ref,
            "chunk_index": self.chunk_index,
            "char_start": self.char_start,
            "char_end": self.char_end,
            "source": self.source,
            "content_hash": self.content_hash,
        }


@dataclass
class RetrievedChunk:
    chunk_id: str
    text: str
    section_ref: str
    distance: float
    metadata: dict = field(default_factory=dict)

    @property
    def char_span(self) -> tuple:
        return (self.metadata.get("char_start", 0), self.metadata.get("char_end", 0))


class VectorDB:
    def __init__(self, path: str = CHROMA_PATH, collection: str = COLLECTION_NAME):
        self._client = chromadb.PersistentClient(path=path)
        self._collection = self._client.get_or_create_collection(name=collection)
        self._embeddings = None

    @property
    def embeddings(self):
        # Built lazily so importing this module never requires an API key.
        if self._embeddings is None:
            self._embeddings = get_embeddings()
        return self._embeddings

    # ── writes ───────────────────────────────────────────────────────────────
    def add_chunks(self, chunks: list) -> int:
        """
        Embed and store chunks. Chunks whose content hash is already present for
        this document are skipped, so identical content is never re-embedded.
        """
        if not chunks:
            return 0

        known = self.existing_content_hashes(chunks[0].document_id)
        fresh = [c for c in chunks if c.content_hash not in known]
        if not fresh:
            log.info("add_chunks_all_cached", extra={"document_id": chunks[0].document_id})
            return 0

        vectors = self.embeddings.embed_documents([c.text for c in fresh])
        try:
            self._collection.add(
                ids=[c.chunk_id for c in fresh],
                documents=[c.text for c in fresh],
                embeddings=vectors,
                metadatas=[c.metadata() for c in fresh],
            )
        except Exception as e:
            if "dimension" in str(e).lower():
                # The collection was built with a different embedding model, so
                # writes and reads would sit in different vector spaces.
                raise RuntimeError(
                    "Chroma collection '" + COLLECTION_NAME + "' was created with a different "
                    "embedding model (" + str(e) + "). Recreate it with "
                    "VectorDB.recreate_collection() and re-ingest documents."
                ) from e
            raise
        return len(fresh)

    def recreate_collection(self) -> None:
        """Drop and rebuild the collection. All documents must be re-ingested."""
        try:
            self._client.delete_collection(self._collection.name)
        except Exception:
            pass
        self._collection = self._client.get_or_create_collection(
            name=COLLECTION_NAME, metadata={"embedding_model": EMBEDDING_MODEL}
        )
        log.warning("collection_recreated", extra={"collection": COLLECTION_NAME})

    def delete_document(self, document_id: str) -> int:
        existing = self._collection.get(where={"document_id": document_id})
        ids = existing.get("ids") or []
        if ids:
            self._collection.delete(ids=ids)
        return len(ids)

    # ── reads ────────────────────────────────────────────────────────────────
    def query(self, query_text: str, document_id: str, top_k: int = RETRIEVAL_TOP_K) -> list:
        """
        Retrieve top-k chunks for `query_text` from THAT document only.

        Scope binding is not optional: `document_id` is required, so a
        document-grounded answer can never cite another document's text.
        """
        if not document_id:
            raise ValueError("document_id is required — retrieval is always scope-bound")

        vector = self.embeddings.embed_query(query_text)
        res = self._collection.query(
            query_embeddings=[vector],
            n_results=top_k,
            where={"document_id": document_id},
        )
        return self._to_retrieved(res)

    def get_document_chunks(self, document_id: str) -> list:
        res = self._collection.get(where={"document_id": document_id})
        ids = res.get("ids") or []
        docs = res.get("documents") or []
        metas = res.get("metadatas") or []
        chunks = [
            Chunk(
                chunk_id=i,
                document_id=document_id,
                text=t,
                section_ref=(m or {}).get("section_ref", ""),
                chunk_index=(m or {}).get("chunk_index", 0),
                char_start=(m or {}).get("char_start", 0),
                char_end=(m or {}).get("char_end", 0),
                source=(m or {}).get("source", ""),
                content_hash=(m or {}).get("content_hash", ""),
            )
            for i, t, m in zip(ids, docs, metas)
        ]
        chunks.sort(key=lambda c: c.chunk_index)
        return chunks

    def get_document_text(self, document_id: str) -> str:
        return "\n\n".join(c.text for c in self.get_document_chunks(document_id))

    def existing_content_hashes(self, document_id: str) -> set:
        res = self._collection.get(where={"document_id": document_id})
        return {
            (m or {}).get("content_hash")
            for m in (res.get("metadatas") or [])
            if (m or {}).get("content_hash")
        }

    def count(self, document_id: Optional[str] = None) -> int:
        if document_id is None:
            return self._collection.count()
        return len((self._collection.get(where={"document_id": document_id}) or {}).get("ids") or [])

    @staticmethod
    def _to_retrieved(res: dict) -> list:
        # Chroma returns list-of-lists (one per query). Guard the empty case —
        # indexing [0] on an empty result is an IndexError.
        ids = (res.get("ids") or [[]])
        if not ids or not ids[0]:
            return []
        docs = (res.get("documents") or [[]])[0]
        metas = (res.get("metadatas") or [[]])[0]
        dists = (res.get("distances") or [[]])[0]
        out = []
        for i, cid in enumerate(ids[0]):
            m = metas[i] if i < len(metas) else {}
            out.append(
                RetrievedChunk(
                    chunk_id=cid,
                    text=docs[i] if i < len(docs) else "",
                    section_ref=(m or {}).get("section_ref", ""),
                    distance=dists[i] if i < len(dists) else 1.0,
                    metadata=m or {},
                )
            )
        return out


_db = None


def get_vector_db() -> VectorDB:
    """Process-wide singleton."""
    global _db
    if _db is None:
        _db = VectorDB()
    return _db
