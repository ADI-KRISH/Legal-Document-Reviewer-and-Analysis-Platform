"""
retrieval.py — The retrieval-quality gate.

The single most important accuracy control. If every top-k chunk is a weak
match, the document does not contain the answer, so we say so instead of
letting the model improvise from noise.

A trustworthy "I don't know" is worth more than a confident guess in legal work.
"""

import logging
from dataclasses import dataclass, field

from system.config import RETRIEVAL_MAX_DISTANCE

log = logging.getLogger("guardrails.retrieval")

INSUFFICIENT_CONTEXT = (
    "There is insufficient context in this document to answer that. "
    "The retrieved passages were not a close enough match, so no answer is given "
    "rather than guessing from weak matches."
)


@dataclass
class GateResult:
    passed: bool
    chunks: list = field(default_factory=list)
    reason: str = ""
    message: str = ""
    best_distance: float = None


def retrieval_gate(chunks: list, max_distance: float = RETRIEVAL_MAX_DISTANCE) -> GateResult:
    """
    Decide whether retrieval is strong enough to answer from.

    `chunks` are RetrievedChunk objects. Chroma distances are "smaller is
    closer", so a chunk qualifies when distance <= max_distance.
    """
    if not chunks:
        log.info("gate_fired", extra={"reason": "no_chunks"})
        return GateResult(False, [], "no_chunks", INSUFFICIENT_CONTEXT, None)

    best = min(c.distance for c in chunks)
    strong = [c for c in chunks if c.distance <= max_distance]

    if not strong:
        log.info("gate_fired", extra={"reason": "below_threshold", "best_distance": best})
        return GateResult(False, [], "below_threshold", INSUFFICIENT_CONTEXT, best)

    return GateResult(True, strong, "ok", "", best)
