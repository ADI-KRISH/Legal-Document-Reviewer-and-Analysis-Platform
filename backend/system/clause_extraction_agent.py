"""
Clause_Extraction_Agent — the slow LLM step, run ONCE at ingestion.

Every downstream agent reasons over the same validated clause objects instead of
re-deriving them from raw text, which removes a whole class of drift and makes
re-analysis reproducible. Each clause keeps a pointer back to its source
chunk_id(s), so a risk finding about a clause stays transitively traceable to
document text.

A clause that fails schema validation does not enter the source of truth.
"""

import logging
from typing import List, Optional

from langchain_core.output_parsers import PydanticOutputParser
from langchain_core.prompts import PromptTemplate
from pydantic import BaseModel, Field

from Database.vector_db import get_vector_db
from system.config import EXTRACTION_TIMEOUT_SECONDS, get_cheap_llm
from system.envelope import agent_step
from system.guardrails.inputs import as_untrusted_data

log = logging.getLogger("agents.clause_extraction")


class ClauseSection(BaseModel):
    clause_id: str = Field(..., description="Unique ID like CLS-001")
    heading: str = Field(..., description="Clause heading, including its section number")
    full_text: str = Field(..., description="Exact clause text copied from the contract")
    summary: str = Field(..., description="Short neutral summary (2-3 sentences)")
    section_ref: str = Field("", description="Section reference this clause came from")
    chunk_ids: List[str] = Field(default_factory=list, description="chunk_id(s) it came from")


class KeyEntities(BaseModel):
    parties: List[str] = Field(default_factory=list)
    dates: List[str] = Field(default_factory=list)
    durations: List[str] = Field(default_factory=list)
    financial_terms: List[str] = Field(default_factory=list)
    obligations: List[str] = Field(default_factory=list)
    liabilities: List[str] = Field(default_factory=list)
    termination_clauses: List[str] = Field(default_factory=list)
    confidentiality_clauses: List[str] = Field(default_factory=list)
    arbitration_clauses: List[str] = Field(default_factory=list)
    governing_law: List[str] = Field(default_factory=list)


class ClauseExtractionOutput(BaseModel):
    document_title: Optional[str] = None
    sections: List[ClauseSection] = Field(default_factory=list)
    key_entities: KeyEntities = Field(default_factory=KeyEntities)


PROMPT = PromptTemplate(
    input_variables=["document"],
    template="""You extract structured clauses and key entities from a legal contract.

STRICT RULES:
- Extract ONLY what is explicitly present in the document. Invent nothing.
- Copy original wording into "full_text".
- Each clause MUST list the chunk_id(s) it came from, copied exactly from the
  [chunk_id] labels, and its section_ref.
- clause_id must be sequential: CLS-001, CLS-002, ...
- heading should include the section number when the document has one.
- If a field has no value, return an empty list. Do not guess.

{document}

{format_instructions}
""",
    partial_variables={
        "format_instructions": PydanticOutputParser(
            pydantic_object=ClauseExtractionOutput
        ).get_format_instructions()
    },
)


class Clause_Extraction_Agent:
    def __init__(self):
        self.llm = get_cheap_llm(timeout=EXTRACTION_TIMEOUT_SECONDS)
        self.parser = PydanticOutputParser(pydantic_object=ClauseExtractionOutput)
        self.vector_db = get_vector_db()
        self.chain = PROMPT | self.llm | self.parser

    @agent_step("clause_extraction")
    def extract_clauses(self, document_id: str) -> dict:
        chunks = self.vector_db.get_document_chunks(document_id)
        if not chunks:
            raise ValueError("no chunks indexed for document_id=" + str(document_id))

        labelled = "\n\n".join(
            "[" + c.chunk_id + "] (section: " + c.section_ref + ")\n" + c.text for c in chunks
        )
        result = self.chain.invoke({"document": as_untrusted_data(labelled, "CONTRACT")})

        # Drop citations the model invented; a clause may only point at real chunks.
        valid = {c.chunk_id for c in chunks}
        for sec in result.sections:
            sec.chunk_ids = [c for c in sec.chunk_ids if c in valid]

        log.info(
            "clauses_extracted",
            extra={"document_id": document_id, "clauses": len(result.sections)},
        )
        return result.model_dump()
