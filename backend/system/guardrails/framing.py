"""
framing.py — Presentation guardrails.

This tool is an informational aid, not legal advice. Outputs should read
"this clause appears one-sided; consider having counsel review the
indemnification scope", not "this clause is unenforceable; you must remove it".
"""

import logging
import re

log = logging.getLogger("guardrails.framing")

DISCLAIMER = (
    "This analysis is informational only and is not legal advice. "
    "It is generated to help you think about the document, not to tell you what is "
    "legally true or what to do. Please have qualified counsel review anything you rely on."
)

_DIRECTIVE_RULES = [
    (r"\byou\s+must\b", "you may wish to", "imperative_instruction"),
    (r"\byou\s+should\b", "you may want to consider whether you should", "imperative_instruction"),
    (r"\byou\s+are\s+entitled\s+to\b", "you may have a claim to", "entitlement_assertion"),
    (r"\bis\s+illegal\b", "may raise legal concerns", "legality_assertion"),
    (r"\bis\s+unenforceable\b", "may be difficult to enforce", "enforceability_assertion"),
    (r"\bis\s+enforceable\b", "appears likely to be enforceable", "enforceability_assertion"),
    (r"\bwill\s+be\s+enforced\b", "may be enforced", "prediction"),
    (r"\bthe\s+court\s+will\b", "a court might", "prediction"),
    (r"\bguarantees?\s+that\b", "suggests that", "certainty_assertion"),
]

_COMPILED = [(re.compile(p, re.IGNORECASE), repl, code) for p, repl, code in _DIRECTIVE_RULES]


def soften(text: str) -> tuple:
    """Rewrite directive legal assertions into informational phrasing."""
    if not text:
        return text, []
    out, codes = text, []
    for rx, repl, code in _COMPILED:
        out, n = rx.subn(repl, out)
        if n:
            codes.append(code)
    if codes:
        log.info("framing_softened", extra={"codes": codes})
    return out, codes


def soften_payload(payload):
    """Recursively soften every string in a nested agent payload."""
    codes: list = []

    def walk(node):
        if isinstance(node, str):
            new, c = soften(node)
            codes.extend(c)
            return new
        if isinstance(node, dict):
            return {k: walk(v) for k, v in node.items()}
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node

    return walk(payload), sorted(set(codes))


def with_disclaimer(payload: dict) -> dict:
    """Attach the not-legal-advice disclaimer. Non-dismissable, not buried."""
    out = dict(payload or {})
    out["disclaimer"] = DISCLAIMER
    return out
