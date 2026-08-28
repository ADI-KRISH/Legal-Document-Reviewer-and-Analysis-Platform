"""
Summariser — a short neutral description of the document.

Cheap tier: this is a grounded restatement, not a judgement call.
"""

import logging

from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import PromptTemplate

from Database.vector_db import get_vector_db
from system.config import get_cheap_llm
from system.envelope import agent_step
from system.guardrails.inputs import as_untrusted_data

log = logging.getLogger("agents.summariser")

PROMPT = PromptTemplate(
    input_variables=["document_text"],
    template="""Summarise this legal document in under 200 words.

Cover, only where the document actually states them: the document name, its date,
the parties, its purpose, and its key terms. Omit anything the document does not say.
Do not add outside knowledge or opinions.

{document_text}

SUMMARY:
""",
)


class Summariser:
    def __init__(self):
        self.model = get_cheap_llm()
        self.vector_db = get_vector_db()
        self.chain = PROMPT | self.model | StrOutputParser()

    @agent_step("summariser")
    def summarize(self, document_id: str) -> dict:
        text = self.vector_db.get_document_text(document_id)
        if not text.strip():
            raise ValueError("no indexed text for document_id=" + str(document_id))
        summary = self.chain.invoke(
            {"document_text": as_untrusted_data(text[:40000], "DOCUMENT")}
        )
        return {"summary": summary}
