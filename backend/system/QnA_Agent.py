"""
QnA_Agent — retrieval-grounded question answering over ONE document.

The grounding chain, and where each link is enforced:
  1. retrieve  — scope-bound to this document_id           (vector_db)
  2. gate      — weak matches => "insufficient context"     (guardrails.retrieval)
  3. generate  — model attaches chunk_id(s) per claim       (prompt: asserted)
  4. validate  — code checks every citation resolves        (guardrails.citations)

Step 3 is a prompt instruction and therefore untrusted. Step 4 is what makes it
real: a claim whose citation does not resolve is flagged unverified, never
presented as fact.
"""

import logging
from typing import List

from langchain_core.output_parsers import PydanticOutputParser
from langchain_core.prompts import PromptTemplate
from pydantic import BaseModel, Field

from Database.vector_db import get_vector_db
from system.config import RETRIEVAL_TOP_K, get_cheap_llm
from system.envelope import agent_step
from system.guardrails.citations import validate_citations
from system.guardrails.retrieval import retrieval_gate

log = logging.getLogger("agents.qna")


class Claim(BaseModel):
    text: str = Field(..., description="A single factual statement drawn from the context")
    chunk_ids: List[str] = Field(
        default_factory=list, description="chunk_id(s) from the CONTEXT this claim relies on"
    )


class QnA_Output(BaseModel):
    answer: str = Field(..., description="Grounded answer to the question")
    claims: List[Claim] = Field(
        default_factory=list, description="Each factual statement with its supporting chunk_id(s)"
    )


PROMPT = PromptTemplate(
    input_variables=["context", "query"],
    template="""You answer questions about a legal contract using ONLY the CONTEXT below.

Each passage is labelled with its chunk_id in square brackets.

RULES:
- Answer ONLY from the CONTEXT. Never use outside knowledge or assumptions.
- Break your answer into individual factual claims.
- Every claim MUST list the chunk_id(s) it came from, copied exactly from the labels.
- Never cite a chunk_id that is not in the CONTEXT.
- If the CONTEXT does not answer the question, set answer to "not found" and claims to [].
- Be short, factual and professional. This is informational, not legal advice.

CONTEXT:
{context}

QUESTION:
{query}

{format_instructions}
""",
    partial_variables={
        "format_instructions": PydanticOutputParser(
            pydantic_object=QnA_Output
        ).get_format_instructions()
    },
)


class QnA_Agent:
    def __init__(self, document_id: str):
        self.document_id = document_id
        self.llm = get_cheap_llm()
        self.parser = PydanticOutputParser(pydantic_object=QnA_Output)
        self.vector_db = get_vector_db()
        self.chain = PROMPT | self.llm | self.parser

    @agent_step("qna")
    def get_answer(self, query: str, top_k: int = RETRIEVAL_TOP_K) -> dict:
        retrieved = self.vector_db.query(query, document_id=self.document_id, top_k=top_k)

        gate = retrieval_gate(retrieved)
        if not gate.passed:
            log.info("qna_gated", extra={"document_id": self.document_id, "reason": gate.reason})
            return {
                "answer": gate.message,
                "claims": [],
                "sources": [],
                "gated": True,
                "gate_reason": gate.reason,
                "citation_validity_rate": 1.0,
            }

        context = "\n\n".join(
            f"[{c.chunk_id}] (section: {c.section_ref})\n{c.text}" for c in gate.chunks
        )
        result = self.chain.invoke({"context": context, "query": query})

        # The model asserted its grounding; now code verifies it.
        claims, report = validate_citations(
            [c.model_dump() for c in result.claims],
            retrieved_chunk_ids={c.chunk_id for c in gate.chunks},
        )

        by_id = {c.chunk_id: c for c in gate.chunks}
        cited = {cid for cl in claims for cid in cl["chunk_ids"]}
        sources = [
            {
                "chunk_id": cid,
                "section_ref": by_id[cid].section_ref,
                "char_start": by_id[cid].metadata.get("char_start"),
                "char_end": by_id[cid].metadata.get("char_end"),
                "text": by_id[cid].text,
            }
            for cid in cited
            if cid in by_id
        ]

        return {
            "answer": result.answer,
            "claims": claims,
            "sources": sources,
            "gated": False,
            "gate_reason": "",
            "citation_validity_rate": report.citation_validity_rate,
            "dropped_citations": report.dropped_citations,
        }
