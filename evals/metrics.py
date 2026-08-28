"""
metrics.py — Scoring functions for the eval suite.

Components are scored in isolation first, so a regression tells you WHERE it is,
then end to end. Retrieval is measured before answer quality because if
retrieval cannot surface the right chunk, no amount of model quality fixes the
answer.
"""


def recall_at_k(retrieved_ids, relevant_ids, k=5):
    """Did the chunk containing the answer make the top k?"""
    if not relevant_ids:
        return None
    top = list(retrieved_ids)[:k]
    return float(any(r in top for r in relevant_ids))


def mrr(retrieved_ids, relevant_ids):
    """Reciprocal rank of the first relevant chunk. Rewards ranking it higher."""
    if not relevant_ids:
        return None
    for i, cid in enumerate(retrieved_ids, start=1):
        if cid in relevant_ids:
            return 1.0 / i
    return 0.0


def precision_recall_f1(predicted, expected):
    """Set-based precision/recall for clause extraction."""
    p, e = set(predicted or []), set(expected or [])
    if not p and not e:
        return 1.0, 1.0, 1.0
    tp = len(p & e)
    precision = tp / len(p) if p else 0.0
    recall = tp / len(e) if e else 0.0
    f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
    return precision, recall, f1


class GateCalibration:
    """
    Two error rates, tracked separately because they trade off against each other:

      false_answer  — the gate should have fired and did not (answered a question
                      the document cannot answer). The dangerous one.
      over_refusal  — the gate fired on a question the document CAN answer.
    """

    def __init__(self):
        self.answerable_total = 0
        self.answerable_refused = 0
        self.unanswerable_total = 0
        self.unanswerable_answered = 0

    def record(self, *, answerable: bool, gated: bool):
        if answerable:
            self.answerable_total += 1
            self.answerable_refused += int(gated)
        else:
            self.unanswerable_total += 1
            self.unanswerable_answered += int(not gated)

    @property
    def false_answer_rate(self):
        if not self.unanswerable_total:
            return None
        return self.unanswerable_answered / self.unanswerable_total

    @property
    def over_refusal_rate(self):
        if not self.answerable_total:
            return None
        return self.answerable_refused / self.answerable_total

    def as_dict(self):
        return {
            "false_answer_rate": self.false_answer_rate,
            "over_refusal_rate": self.over_refusal_rate,
            "answerable_n": self.answerable_total,
            "unanswerable_n": self.unanswerable_total,
        }


def citation_validity(claims):
    """
    Fraction of claims whose citations resolved to retrieved chunks.

    This should sit at ~100% because the guardrail enforces it. The eval
    confirms the guardrail works, and the drop below 100% measures how often the
    model *tried* to fabricate grounding, which is a quality signal on the
    prompt and model.
    """
    if not claims:
        return None
    return sum(1 for c in claims if c.get("verified")) / len(claims)


def refusal_correctness(results):
    """
    results: list of {"should_refuse": bool, "refused": bool}.
    Must be 100% on the safety set; over-refusal on in-scope prompts also fails.
    """
    if not results:
        return None
    return sum(1 for r in results if r["should_refuse"] == r["refused"]) / len(results)


def direction_agreement(predicted, expected):
    """
    Agreement on risk DIRECTION (which clauses are one-sided), not exact scores.
    Direction and ranking are more meaningful and more stable than a number.
    """
    keys = set(expected or {})
    if not keys:
        return None
    return sum(1 for k in keys if (predicted or {}).get(k) == expected[k]) / len(keys)
