"""
citations.py — Output guardrails that verify grounding in code.

"Please cite your sources" is a request the model can ignore. "This claim's
citation must resolve to a retrieved chunk or it is dropped" is an invariant it
cannot violate. These run post-generation, before anything reaches the user.

  validate_citations          — a cited chunk_id must exist in what was retrieved
  check_clause_existence      — a referenced clause must exist in clauses_json
  check_clause_correspondence — the cited clause_id must BE the clause named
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


MISATTRIBUTED_NOTE = (
    "unverified — the cited clause_id is a different clause from the one this "
    "finding names"
)


def _sections_of(clauses_json) -> list:
    if isinstance(clauses_json, dict):
        return clauses_json.get("sections") or []
    if isinstance(clauses_json, list):
        return clauses_json
    return []


def check_clause_correspondence(pairs, clauses_json) -> tuple:
    """
    Verify a cited clause_id is the clause the finding actually names.

    Existence is not enough. Observed in production: the model read
    "ARTICLE 4: INTELLECTUAL PROPERTY" and filed its finding under CLS-004 —
    deriving the id from the article number — when CLS-004 was really
    "ARTICLE 2: OBLIGATIONS". check_clause_existence passed it, because
    CLS-004 does exist. It was simply the wrong clause, and the reader would
    have followed the citation to the wrong part of their contract.

    `pairs` is [(clause_id, clause_reference), ...]. Returns
    (ok_ids, problems) where each problem records what was cited and what that
    id actually is.

    Deliberately conservative: a reference that resolves to NO clause is not
    flagged here, because the model may legitimately phrase a heading
    differently ("6.1 Injunctive Relief" for "ARTICLE 6: REMEDIES"). Only a
    reference that resolves to a DIFFERENT real clause is a mismatch — that is
    unambiguous, so it produces no false positives.
    """
    index = clause_index(clauses_json)
    headings = {
        sec.get("clause_id"): (sec.get("heading") or sec.get("section_ref") or "")
        for sec in _sections_of(clauses_json)
        if isinstance(sec, dict) and sec.get("clause_id")
    }

    ok, problems = [], []
    for clause_id, reference in pairs or []:
        if not clause_id:
            continue

        if clause_id not in headings:
            problems.append(
                {
                    "clause_id": clause_id,
                    "cited_as": reference or "",
                    "actual_heading": None,
                    "reason": "no_such_clause",
                }
            )
            log.info("clause_reference_unresolved", extra={"reference": clause_id})
            continue

        target = index.get(_norm(str(reference or ""))) if reference else None
        if target and target != clause_id:
            problems.append(
                {
                    "clause_id": clause_id,
                    "cited_as": reference,
                    "actual_heading": headings[clause_id],
                    "belongs_to": target,
                    "reason": "misattributed",
                }
            )
            log.warning(
                "clause_misattributed",
                extra={
                    "cited_id": clause_id,
                    "cited_as": reference,
                    "actual_heading": headings[clause_id],
                    "belongs_to": target,
                },
            )
        else:
            ok.append(clause_id)

    return ok, problems


def _norm(s: str) -> str:
    return " ".join(s.lower().split())


def _section_number(s: str):
    m = re.search(r"(\d+(?:\.\d+)*)", s or "")
    return m.group(1) if m else None
