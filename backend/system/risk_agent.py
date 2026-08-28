"""
Risk_Agent — risk and compliance analysis over the extracted clauses.

Runs on the STRONG model tier: this is the step where reasoning quality most
affects the outcome. It reads the structured clause JSON, never raw document
text, so it cannot re-derive clauses differently from everyone else.

Every clause it references is checked against clauses_json before the finding
reaches the user, so the model cannot invent a "Section 14.2".
"""

import logging
from typing import List, Literal

from langchain_core.output_parsers import PydanticOutputParser
from langchain_core.prompts import PromptTemplate
from pydantic import BaseModel, Field

from system.config import get_strong_llm
from system.envelope import agent_step
from system.guardrails.citations import (
    MISATTRIBUTED_NOTE,
    check_clause_correspondence,
)

log = logging.getLogger("agents.risk")

Severity = Literal["High", "Medium", "Low"]

#: Which way a clause leans. Deliberately party-neutral so the same three values
#: work on an NDA, an MSA or an employment contract — the system is not told
#: which side the reader is on, so a "buyer-favourable" style label would not be
#: answerable. Direction and ranking are more stable than a numeric score, which
#: is why the eval scores this and not `risk_score`.
Direction = Literal["one_sided", "balanced", "unclear"]


class ClauseRisk(BaseModel):
    clause_id: str = Field(..., description="clause_id from clauses_json, e.g. CLS-001")
    clause_reference: str = Field(..., description="Clause heading as written in clauses_json")
    severity: Severity = Field(..., description="Severity of this finding")
    direction: Direction = Field(
        "unclear",
        description="one_sided if the clause allocates risk to one party, "
        "balanced if it applies evenly, unclear if the text does not say",
    )
    favours: str = Field(
        "",
        description="When direction is one_sided, the party name from clauses_json "
        "that the clause favours. Empty otherwise.",
    )
    finding: str = Field(..., description="What about this clause carries risk")
    rationale: str = Field(..., description="Why, referring only to the clause text")
    verified: bool = Field(True, description="Set by code: does this clause exist in clauses_json")


class RiskAnalysis(BaseModel):
    # A genuinely zero- or max-risk document is valid and must not raise.
    risk_score: float = Field(..., description="Overall risk, 0 = none, 1 = severe", ge=0, le=1.0)
    clause_risks: List[ClauseRisk] = Field(default_factory=list)
    missing_clauses: List[str] = Field(default_factory=list)
    conflicts: List[str] = Field(default_factory=list)
    compliance_flags: List[str] = Field(default_factory=list)


PROMPT = PromptTemplate(
    input_variables=["clauses_json"],
    template="""You are a risk and compliance analyst reviewing a contract.

Analyse risk using ONLY the extracted clause JSON below.

STRICT RULES:
- Use ONLY information in clauses_json. Invent no clauses and no legal citations.
- Every finding MUST reference a real clause_id from clauses_json.
- COPY the clause_id character for character from the clause object whose text
  you are describing. Do NOT build it from the article or section number:
  "ARTICLE 4" is NOT necessarily CLS-004. Put that same clause object's heading,
  copied exactly, in clause_reference. The id and the heading must come from the
  SAME clause object, or the finding is rejected before the user sees it.
- If something is unknown, leave the list empty.
- Write informationally, not directively: say a clause appears one-sided and
  counsel should review it, rather than asserting what is enforceable.
- Set "direction" from the clause text alone: "one_sided" when the obligation,
  remedy or risk falls on one party, "balanced" when it applies to both equally,
  "unclear" when the text does not settle it. When it is one_sided, put the
  party it favours in "favours", named exactly as clauses_json names them.

EXTRACTED CLAUSES JSON:
{clauses_json}

{format_instructions}
""",
    partial_variables={
        "format_instructions": PydanticOutputParser(
            pydantic_object=RiskAnalysis
        ).get_format_instructions()
    },
)


class Risk_Agent:
    def __init__(self):
        self.model = get_strong_llm()
        self.parser = PydanticOutputParser(pydantic_object=RiskAnalysis)
        self.chain = PROMPT | self.model | self.parser

    @agent_step("risk")
    def analyze_risk(self, clauses_json) -> dict:
        result = self.chain.invoke({"clauses_json": clauses_json})

        # Existence alone is not enough: the model has been seen deriving
        # clause_ids from article numbers, producing a citation that resolves
        # to a real but WRONG clause. Correspondence catches that.
        pairs = [(r.clause_id, r.clause_reference) for r in result.clause_risks]
        _, problems = check_clause_correspondence(pairs, clauses_json)
        bad = {p["clause_id"] for p in problems}

        for r in result.clause_risks:
            r.verified = r.clause_id not in bad

        if problems:
            log.info("risk_clause_refs_rejected", extra={"problems": problems})

        payload = result.model_dump()
        payload["unverified_clause_references"] = sorted(bad)
        payload["clause_citation_problems"] = problems
        if problems:
            payload["citation_note"] = MISATTRIBUTED_NOTE
        return payload
