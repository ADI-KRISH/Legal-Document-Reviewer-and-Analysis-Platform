"""
Research_Agent — external legal background. The hallucinated-authority risk lives here.

Two rules make that risk structural rather than prompt-deep:

1. No authority from model memory. A statute or case is marked Verified only if
   its citation actually appears in retrieved source text. Code decides that,
   not the model — anything else is labelled model-surfaced and unverified.
2. Strict channel separation. Research output is a different channel from
   "what your contract says" and is never merged into a document-grounded
   answer, so outside knowledge cannot be attributed to the user's contract.
"""

import logging
import re
from typing import List, Literal, Optional

from langchain_core.output_parsers import PydanticOutputParser
from langchain_core.prompts import PromptTemplate
from pydantic import BaseModel, Field

from system.config import get_cheap_llm
from system.envelope import agent_step

log = logging.getLogger("agents.research")

Confidence = Literal["Low", "Medium", "High"]

#: "17 U.S.C. 106", "UCC 2-207", "Smith v. Jones", "42 USC 1983"
_AUTHORITY = re.compile(
    r"(\b\d+\s+[A-Z][A-Za-z.]{1,12}(?:\.[A-Za-z.]+)?\s+\S*\d+\S*"
    r"|\b[A-Z][A-Za-z&.,'-]+\s+v\.?\s+[A-Z][A-Za-z&.,'-]+)"
)


class EvidenceItem(BaseModel):
    source_title: str = Field(..., description="Title of the source")
    source_url: str = Field(..., description="URL of the source")
    snippet: str = Field(..., description="Relevant snippet from the source")


class FindingItem(BaseModel):
    topic: str = Field(..., description="What was researched")
    summary: str = Field(..., description="Evidence-backed summary in 2-4 lines")
    confidence: Confidence = Field(...)
    evidence: List[EvidenceItem] = Field(default_factory=list)


class CitationCheck(BaseModel):
    citation: str = Field(..., description="Statute or case cited")
    status: Literal["Verified", "Unverified"] = Field(
        "Unverified", description="Set by code, never by the model"
    )
    proof_url: Optional[str] = Field(None, description="Retrieved source confirming it")
    note: Optional[str] = None


class ResearchOutput(BaseModel):
    research_topic: str = Field(...)
    jurisdiction: Optional[str] = None
    findings: List[FindingItem] = Field(default_factory=list)
    citation_checks: List[CitationCheck] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)


PROMPT = PromptTemplate(
    input_variables=["user_query", "search_results", "jurisdiction"],
    template="""You perform evidence-first legal research.

STRICT RULES:
- Base every finding on the SEARCH RESULTS below. Do not use recalled knowledge.
- Never invent a case, statute, section number or citation.
- If the evidence is weak, set confidence to Low and say what is missing.
- This is general legal background, NOT advice about any specific contract.

USER QUERY:
{user_query}

JURISDICTION (if known):
{jurisdiction}

SEARCH RESULTS:
{search_results}

{format_instructions}
""",
    partial_variables={
        "format_instructions": PydanticOutputParser(
            pydantic_object=ResearchOutput
        ).get_format_instructions()
    },
)

UNVERIFIED_NOTE = "model-surfaced and unverified - not confirmed by any retrieved source"

DISCLAIMER = (
    "This research is general information, not legal advice, and must be verified "
    "by a qualified legal professional. It describes law in general and says nothing "
    "about what your contract means."
)


def web_search(query: str, max_results: int = 5) -> list:
    from duckduckgo_search import DDGS

    out = []
    with DDGS() as ddgs:
        for r in ddgs.text(query, max_results=max_results):
            out.append(
                {"title": r.get("title", ""), "href": r.get("href", ""), "body": r.get("body", "")}
            )
    return out


def verify_authorities(text_blob: str, evidence: list) -> list:
    """
    Extract statute/case citations from generated text and confirm each one
    against retrieved source text. Unconfirmed citations are labelled, never
    rendered as established law.
    """
    corpus = " ".join((e.get("title", "") + " " + e.get("body", "")) for e in evidence)
    corpus_norm = re.sub(r"\s+", " ", corpus).lower()

    checks = []
    for citation in dict.fromkeys(m.group(0).strip() for m in _AUTHORITY.finditer(text_blob or "")):
        probe = re.sub(r"\s+", " ", citation).lower()
        hit = next(
            (e for e in evidence if probe in re.sub(r"\s+", " ", e.get("title", "") + " " + e.get("body", "")).lower()),
            None,
        )
        checks.append(
            CitationCheck(
                citation=citation,
                status="Verified" if probe in corpus_norm else "Unverified",
                proof_url=(hit or {}).get("href"),
                note=None if probe in corpus_norm else UNVERIFIED_NOTE,
            )
        )
    return checks


class Research_Agent:
    #: Marks this payload as the external channel, never document-grounded.
    CHANNEL = "external_research"

    def __init__(self):
        self.llm = get_cheap_llm()
        self.parser = PydanticOutputParser(pydantic_object=ResearchOutput)
        self.chain = PROMPT | self.llm | self.parser

    @agent_step("research")
    def run(self, user_query: str, jurisdiction: str = None) -> dict:
        queries = [user_query, str(user_query) + " enforceability", str(user_query) + " case law"]
        if jurisdiction:
            queries.append(str(user_query) + " " + str(jurisdiction))

        evidence = []
        for q in queries:
            try:
                evidence.extend(web_search(q, max_results=4))
            except Exception as e:
                log.warning("web_search_failed", extra={"query": q, "error": str(e)})

        blob = "".join(
            "\nTITLE: " + e["title"] + "\nURL: " + e["href"] + "\nSNIPPET: " + e["body"] + "\n"
            for e in evidence[:12]
        )
        if not blob.strip():
            return {
                "channel": self.CHANNEL,
                "research_topic": user_query,
                "findings": [],
                "citation_checks": [],
                "warnings": ["No external sources could be retrieved, so no research is reported."],
                "disclaimer": DISCLAIMER,
            }

        result = self.chain.invoke(
            {"user_query": user_query, "search_results": blob, "jurisdiction": jurisdiction}
        )

        # Authority status is decided by code against retrieved text, not by the model.
        generated = " ".join(
            [f.summary for f in result.findings] + [c.citation for c in result.citation_checks]
        )
        result.citation_checks = verify_authorities(generated, evidence[:12])

        unverified = [c.citation for c in result.citation_checks if c.status == "Unverified"]
        if unverified:
            log.info("unverified_authorities", extra={"citations": unverified})
            result.warnings.append(
                "These citations could not be confirmed against a retrieved source and are "
                "shown as model-surfaced only: " + ", ".join(unverified)
            )

        payload = result.model_dump()
        payload["channel"] = self.CHANNEL
        payload["disclaimer"] = DISCLAIMER
        return payload
