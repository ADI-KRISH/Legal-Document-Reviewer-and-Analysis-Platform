"""
Report_Generator_Agent — the client-ready review report.

Runs on the STRONG model tier: report synthesis is a high-judgment step.

It synthesises the artifacts produced upstream (clauses, risk, negotiation,
research) rather than re-reading raw document text, so the report cannot
contradict the analysis it is summarising. A failed upstream agent degrades the
report ("risk analysis unavailable") instead of failing the run.
"""

import json
import logging

from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import PromptTemplate

from system.config import get_strong_llm
from system.envelope import agent_step

log = logging.getLogger("agents.report")

PROMPT = PromptTemplate(
    input_variables=["clauses", "risk", "negotiation", "research", "unavailable"],
    template="""You write a professional contract review report.

Synthesise ONLY the analysis below. Do not introduce new facts, clauses or law.

STRICT RULES:
- Never invent a clause, party, date or citation.
- Findings marked unverified must be described as unverified.
- Sections listed as UNAVAILABLE must be reported as unavailable, not guessed at.
- Keep external legal research clearly separate from what the contract says.
- Write informationally. Suggest that counsel review; never instruct the reader
  on what they must do or assert what a court will decide.

Structure with numbered headings:
  1. Executive summary
  2. Key clauses
  3. Risk findings
  4. Negotiation points
  5. External legal context (clearly marked as general background)
  6. Suggested next steps to discuss with counsel

UNAVAILABLE ANALYSIS: {unavailable}

EXTRACTED CLAUSES:
{clauses}

RISK ANALYSIS:
{risk}

NEGOTIATION ANALYSIS:
{negotiation}

EXTERNAL RESEARCH (general background, NOT about this contract):
{research}

REPORT:
""",
)


class Report_Generator_Agent:
    def __init__(self):
        self.llm = get_strong_llm()
        self.chain = PROMPT | self.llm | StrOutputParser()

    @agent_step("report")
    def generate_report(self, clauses=None, risk=None, negotiation=None, research=None) -> dict:
        parts = {"clauses": clauses, "risk": risk, "negotiation": negotiation, "research": research}
        unavailable = [k for k, v in parts.items() if not v]

        def render(v):
            if not v:
                return "UNAVAILABLE"
            return json.dumps(v, indent=2, default=str)[:12000]

        report = self.chain.invoke(
            {
                "clauses": render(clauses),
                "risk": render(risk),
                "negotiation": render(negotiation),
                "research": render(research),
                "unavailable": ", ".join(unavailable) if unavailable else "none",
            }
        )
        log.info("report_generated", extra={"unavailable": unavailable})
        return {"report": report, "unavailable_sections": unavailable}
