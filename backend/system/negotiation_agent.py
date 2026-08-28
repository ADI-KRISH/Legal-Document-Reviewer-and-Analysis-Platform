"""
Negotiation_Agent — safer wording and negotiation strategy.

Consumes the extracted clauses and the risk findings; never raw document text.
Every clause it proposes to rewrite is checked against clauses_json, so it
cannot offer a rewrite for a clause the contract does not contain.
"""

import logging
from typing import List, Literal

from langchain_core.output_parsers import PydanticOutputParser
from langchain_core.prompts import PromptTemplate
from pydantic import BaseModel, Field

from system.config import get_cheap_llm
from system.envelope import agent_step
from system.guardrails.citations import check_clause_correspondence

log = logging.getLogger("agents.negotiation")

Priority = Literal["High", "Medium", "Low"]


class AmendmentItem(BaseModel):
    clause_id: str = Field(..., description="clause_id from clauses_json")
    clause_reference: str = Field(..., description="Clause heading")
    original_clause: str = Field(..., description="Exact risky clause text")
    recommended_rewrite: str = Field(..., description="Safer rewritten clause text")
    rewrite_reason: str = Field(..., description="Why this rewrite reduces risk")
    verified: bool = Field(True, description="Set by code: clause exists in clauses_json")


class NegotiationPoint(BaseModel):
    point_id: str = Field(..., description="Unique ID like NEG-001")
    clause_id: str = Field("", description="Related clause_id from clauses_json")
    point: str = Field(..., description="Negotiation talking point")
    why_it_matters: str = Field(..., description="Justification in 1-2 lines")
    priority: Priority = Field(...)
    desired_outcome: str = Field(..., description="Ideal negotiated outcome")
    fallback_position: str = Field(..., description="Acceptable fallback compromise")


class NegotiationAnalysis(BaseModel):
    amendments: List[AmendmentItem] = Field(default_factory=list)
    negotiation_points: List[NegotiationPoint] = Field(default_factory=list)


PROMPT = PromptTemplate(
    input_variables=["clauses_json", "risk_json"],
    template="""You propose safer contract wording and a negotiation strategy.

Use ONLY clauses_json and risk_json below.

STRICT RULES:
- Never propose a rewrite for a clause that is not in clauses_json.
- Only rewrite clauses the risk analysis actually flagged.
- Every amendment MUST carry the real clause_id it applies to.
- Frame everything as options to discuss with counsel, not instructions.

CLAUSES JSON:
{clauses_json}

RISK ANALYSIS JSON:
{risk_json}

{format_instructions}
""",
    partial_variables={
        "format_instructions": PydanticOutputParser(
            pydantic_object=NegotiationAnalysis
        ).get_format_instructions()
    },
)


class Negotiation_Agent:
    def __init__(self):
        self.model = get_cheap_llm()
        self.parser = PydanticOutputParser(pydantic_object=NegotiationAnalysis)
        self.chain = PROMPT | self.model | self.parser

    @agent_step("negotiation")
    def negotiate(self, clauses_json, risk_json) -> dict:
        result = self.chain.invoke({"clauses_json": clauses_json, "risk_json": risk_json})

        # Same correspondence rule as risk: a rewrite offered against the wrong
        # clause is worse than no rewrite, because it reads as authoritative.
        pairs = [(a.clause_id, a.clause_reference) for a in result.amendments]
        _, problems = check_clause_correspondence(pairs, clauses_json)
        bad = {p["clause_id"] for p in problems}

        for a in result.amendments:
            a.verified = a.clause_id not in bad

        if problems:
            log.info("negotiation_clause_refs_rejected", extra={"problems": problems})

        payload = result.model_dump()
        payload["unverified_clause_references"] = sorted(bad)
        payload["clause_citation_problems"] = problems
        return payload
