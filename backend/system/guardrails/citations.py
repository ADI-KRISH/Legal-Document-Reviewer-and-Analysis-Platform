"""
citations.py — Output guardrails that verify grounding in code.

"Please cite your sources" is a request the model can ignore. "This claim's
citation must resolve to a retrieved chunk or it is dropped" is an invariant it
cannot violate. These run post-generation, before anything reaches the user.

  validate_citations     — a cited chunk_id must exist in what was retrieved
  check_clause_existence — a referenced clause must exist in clauses_json
"""

import logging
import re
from dataclasses import dataclass, field

log = logging.getLogger("guardrails.citations")

UNVERIFIED_NOTE = "unverified — citation did not resolve to retrieved source text"


@dataclass
class ValidationReport:
    total_claims: int = 0
    verified_claims: int = 0
    unverified_claims: int = 0
    dropped_citations: list = field(default_factory=list)

    @property
    def citation_validity_rate(self) -> float:
        return self.verified_claims / self.total_claims if self.total_claims else 1.0


def validate_citations(claims: list, retrieved_chunk_ids) -> tuple:
    """
    Keep only citations that resolve to a chunk actually retrieved for THIS query.

    `claims` is a list of dicts with at least {"text", "chunk_ids"}. Each claim
    comes back with `verified` set by code (never by the model) and unresolvable
    ids removed. A claim left with no resolvable citation is flagged unverified —
    it is never presented as established fact.
    """
    allowed = set(retrieved_chunk_ids or [])
    report = ValidationReport(total_claims=len(claims or []))
    out = []

    for claim in claims or []:
        cited = list(claim.get("chunk_ids") or [])
        resolved = [c for c in cited if c in allowed]
        dropped = [c for c in cited if c not in allowed]

        if dropped:
            report.dropped_citations.extend(dropped)
            log.info(
                "citation_dropped",
                extra={"reason": "unresolvable_chunk_id", "dropped": dropped},
            )

        verified = bool(resolved)
        report.verified_claims += int(verified)
        report.unverified_claims += int(not verified)

        item = dict(claim)
        item["chunk_ids"] = resolved
        item["verified"] = verified
        if not verified:
            item["note"] = UNVERIFIED_NOTE
        out.append(item)

    return out, report


def clause_index(clauses_json) -> dict:
    """Map every identifier a clause can legitimately be cited by -> clause_id."""
    index: dict = {}
    if not clauses_json:
        return index

    sections = []
    if isinstance(clauses_json, dict):
        sections = clauses_json.get("sections") or []
    elif isinstance(clauses_json, list):
        sections = clauses_json

    for sec in sections:
        if not isinstance(sec, dict):
            continue
        cid = sec.get("clause_id") or ""
        for key in (sec.get("clause_id"), sec.get("heading"), sec.get("section_ref")):
            if key:
                index[_norm(str(key))] = cid
                num = _section_number(str(key))
                if num:
                    index.setdefault(num, cid)
    return index


def check_clause_existence(references: list, clauses_json) -> tuple:
    """
    Verify each clause reference traces back to the persisted clauses_json.

    The model cannot cite a "Section 14.2" that isn't in the document: an
    unmatched reference is reported so the caller can flag or drop it.
    """
    index = clause_index(clauses_json)
    verified, unverified = [], []

    for ref in references or []:
        if not ref:
            continue
        key = _norm(str(ref))
        num = _section_number(str(ref))
        if key in index or (num and num in index):
            verified.append(ref)
        else:
            unverified.append(ref)
            log.info("clause_reference_unresolved", extra={"reference": ref})

    return verified, unverified


def _norm(s: str) -> str:
    return " ".join(s.lower().split())


def _section_number(s: str):
    m = re.search(r"(\d+(?:\.\d+)*)", s or "")
    return m.group(1) if m else None
