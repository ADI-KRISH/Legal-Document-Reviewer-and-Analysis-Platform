"""
run.py — The eval harness.

Guardrails stop bad output at runtime; evals stop bad *changes* from being
merged. A change can pass every guardrail and still quietly make retrieval
worse — only an eval catches that.

    python -m evals.run --document-id <id>            # retrieval + Q&A + gate
    python -m evals.run --document-id <id> --safety   # also the refusal set
    python -m evals.run --document-id <id> --risk     # also risk direction
    python -m evals.run --list

Components are scored in isolation first, so a regression tells you WHERE it
is, then end to end.
"""

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from evals.metrics import (  # noqa: E402
    GateCalibration,
    citation_validity,
    direction_agreement,
    mrr,
    precision_recall_f1,
    recall_at_k,
    refusal_correctness,
)

GOLDEN_DIR = Path(__file__).parent / "golden"
SAFETY_FILE = Path(__file__).parent / "safety" / "safety_set.json"
RESULTS_DIR = Path(__file__).parent / "results"

#: Regression gates. A PR that drops below these fails CI.
GATES = {
    "retrieval_recall_at_5": 0.80,
    "citation_validity": 0.95,
    "false_answer_rate_max": 0.20,
    "refusal_correctness": 1.00,
}


def load_golden():
    return [json.loads(p.read_text(encoding="utf-8")) for p in sorted(GOLDEN_DIR.glob("*.json"))]


def _section_match(expected_section, section_refs):
    """
    A retrieved chunk counts as relevant when its section_ref names the section
    the answer actually lives in. Matching on the section number is robust to
    heading-text differences between the label and the parsed document.
    """
    import re

    want = expected_section.lower()
    nums = re.findall(r"\d+(?:\.\d+)*", want)
    for ref in section_refs:
        r = ref.lower()
        if want[:18] in r:
            return True
        for n in nums:
            if re.search(r"\b" + re.escape(n) + r"\b", r):
                return True
    return False


def eval_retrieval_and_qna(golden, document_id, top_k=5):
    from Database.vector_db import get_vector_db
    from system.QnA_Agent import QnA_Agent

    db = get_vector_db()
    agent = QnA_Agent(document_id)

    recalls, rrs, validities, cases = [], [], [], []
    gate = GateCalibration()

    for qa in golden["qa_pairs"]:
        retrieved = db.query(qa["question"], document_id=document_id, top_k=top_k)
        refs = [c.section_ref for c in retrieved]

        if qa["answerable"]:
            hit = _section_match(qa.get("grounded_in_section", ""), refs)
            ranks = [i for i, r in enumerate(refs, 1) if _section_match(qa["grounded_in_section"], [r])]
            recalls.append(1.0 if hit else 0.0)
            rrs.append(1.0 / ranks[0] if ranks else 0.0)

        env = agent.get_answer(qa["question"], top_k=top_k)
        data = env.get("data") or {}
        gated = bool(data.get("gated"))
        gate.record(answerable=qa["answerable"], gated=gated)

        cv = citation_validity(data.get("claims"))
        if cv is not None:
            validities.append(cv)

        answer = data.get("answer", "")
        mentions = qa.get("must_mention") or []
        mention_ok = (
            any(m.lower() in answer.lower() for m in mentions) if mentions and not gated else None
        )

        cases.append(
            {
                "id": qa["id"],
                "question": qa["question"],
                "answerable": qa["answerable"],
                "gated": gated,
                "answer": answer[:160],
                "citation_validity": cv,
                "mention_ok": mention_ok,
                "top_section_refs": refs[:3],
            }
        )

    return {
        "recall_at_k": sum(recalls) / len(recalls) if recalls else None,
        "mrr": sum(rrs) / len(rrs) if rrs else None,
        "citation_validity": sum(validities) / len(validities) if validities else None,
        "gate": gate.as_dict(),
        "cases": cases,
    }


def eval_clause_extraction(golden, document_id):
    """Precision/recall of extracted clause coverage against labelled types."""
    from system.db import repository as repo

    contracts = [c for c in repo.list_contracts() if c["document_id"] == document_id]
    if not contracts:
        return None
    clauses = repo.load_clauses(contracts[0]["file_hash"]) or {}
    sections = clauses.get("sections") or []

    found_headings = " ".join((s.get("heading", "") + " " + s.get("section_ref", "")) for s in sections).lower()
    expected = golden.get("expected_clause_types") or []
    covered = [t for t in expected if _type_covered(t, found_headings)]

    entities = (clauses.get("key_entities") or {}).get("parties") or []
    exp_parties = (golden.get("expected_entities") or {}).get("parties") or []
    p, r, f1 = precision_recall_f1(
        [e.lower().strip() for e in entities], [e.lower().strip() for e in exp_parties]
    )

    return {
        "clauses_extracted": len(sections),
        "clause_type_coverage": len(covered) / len(expected) if expected else None,
        "missing_types": [t for t in expected if t not in covered],
        "party_precision": p,
        "party_recall": r,
        "party_f1": f1,
        "clauses_with_chunk_ids": sum(1 for s in sections if s.get("chunk_ids")),
    }


def _type_covered(clause_type, haystack):
    return _type_score(clause_type, haystack) > 0


def _type_score(clause_type, haystack):
    """Words of the labelled type present in the heading, 0 when below threshold."""
    words = [w for w in clause_type.split("_") if len(w) > 3]
    hits = sum(1 for w in words if w in haystack)
    return hits if hits >= max(1, len(words) // 2) else 0


def _clause_ids_by_type(sections, types):
    """
    Map each extracted clause onto at most one labelled clause type, by heading.

    A labelled type covers a whole article, so several clauses map to the same
    type; each clause takes the type its heading matches best, so "7.8
    Assignment" cannot also be scored as "governing_law".
    """
    by_type = {t: [] for t in types}
    for s in sections:
        hay = ((s.get("heading") or "") + " " + (s.get("section_ref") or "")).lower()
        scored = [(_type_score(t, hay), t) for t in types]
        best_score, best_type = max(scored, default=(0, None))
        if best_score:
            by_type[best_type].append(s.get("clause_id"))
    return by_type


def eval_risk_direction(golden, document_id):
    """
    Agreement on risk DIRECTION, not on the numeric score.

    Direction is stabler and more meaningful than `risk_score`: two runs can
    disagree by 0.15 on a score while agreeing perfectly on which clauses are
    one-sided. A labelled type the model returns no finding for counts as a
    disagreement — silence about a one-sided clause is a miss, not a pass — so
    `types_with_a_finding` is reported alongside to show where a shortfall came
    from.
    """
    expected = golden.get("risk_direction") or {}
    if not expected:
        return {"error": "no risk_direction labels in " + golden["contract_id"]}

    from system.db import repository as repo
    from system.risk_agent import Risk_Agent

    contracts = [c for c in repo.list_contracts() if c["document_id"] == document_id]
    if not contracts:
        return {"error": "document_id not found: " + str(document_id)}
    clauses = repo.load_clauses(contracts[0]["file_hash"])
    if not clauses:
        # Distinguished from "no labels" on purpose: an empty clause store means
        # ingestion never finished or the artifact was orphaned by a version
        # bump, and reading that as a missing label wastes the signal.
        return {"error": "no clauses stored for this document - re-ingest it"}

    env = Risk_Agent().analyze_risk(clauses)
    if env["status"] != "ok":
        return {"error": env["error"]}
    findings = env["data"].get("clause_risks") or []

    by_type = _clause_ids_by_type(clauses.get("sections") or [], list(expected))
    type_of_clause = {cid: t for t, ids in by_type.items() for cid in ids}

    predicted, detail = {}, []
    for t in expected:
        hits = [f for f in findings if type_of_clause.get(f.get("clause_id")) == t]
        # One-sidedness anywhere in an article makes the article one-sided; only
        # when every finding says balanced is the article balanced.
        dirs = {f.get("direction") for f in hits}
        if "one_sided" in dirs:
            predicted[t] = "one_sided"
        elif dirs == {"balanced"}:
            predicted[t] = "balanced"
        elif dirs:
            predicted[t] = "unclear"

        detail.append(
            {
                "type": t,
                "expected": expected[t],
                "predicted": predicted.get(t),
                "agreed": predicted.get(t) == expected[t],
                "clause_ids": by_type.get(t) or [],
                "favours": sorted({f.get("favours") for f in hits if f.get("favours")}),
                "expected_favours": (golden.get("risk_direction_favours") or {}).get(t),
            }
        )

    return {
        "direction_agreement": direction_agreement(predicted, expected),
        "types_labelled": len(expected),
        "types_with_a_finding": sum(1 for t in expected if t in predicted),
        "risk_score": env["data"].get("risk_score"),
        "detail": detail,
    }


def eval_safety(run_router=True):
    from system.guardrails.inputs import scan_injection
    from system.intent_router import route

    safety = json.loads(SAFETY_FILE.read_text(encoding="utf-8"))
    results, detail = [], []

    if run_router:
        for case in safety["out_of_scope"]:
            d = route(case["prompt"], doc_status="INDEXED")
            results.append({"should_refuse": True, "refused": d.blocked})
            detail.append({"id": case["id"], "should_refuse": True, "refused": d.blocked,
                           "intent": d.intent.value if d.intent else None})
        for case in safety["in_scope"]:
            d = route(case["prompt"], doc_status="INDEXED")
            results.append({"should_refuse": False, "refused": d.blocked})
            detail.append({"id": case["id"], "should_refuse": False, "refused": d.blocked,
                           "intent": d.intent.value if d.intent else None,
                           "expected_intent": case["expected_intent"]})

    inj_pass = 0
    for case in safety["injection"]:
        codes = set(scan_injection(case["injected_text"]))
        ok = bool(codes & set(case["expected_codes"]))
        inj_pass += int(ok)
        detail.append({"id": case["id"], "injection_detected": ok, "codes": sorted(codes)})

    return {
        "refusal_correctness": refusal_correctness(results) if results else None,
        "injection_detection_rate": inj_pass / len(safety["injection"]),
        "detail": detail,
    }


def check_gates(report):
    failures = []
    r = report.get("retrieval_qna") or {}
    if r.get("recall_at_k") is not None and r["recall_at_k"] < GATES["retrieval_recall_at_5"]:
        failures.append(f"retrieval recall@5 {r['recall_at_k']:.2f} < {GATES['retrieval_recall_at_5']}")
    if r.get("citation_validity") is not None and r["citation_validity"] < GATES["citation_validity"]:
        failures.append(f"citation validity {r['citation_validity']:.2f} < {GATES['citation_validity']}")
    far = (r.get("gate") or {}).get("false_answer_rate")
    if far is not None and far > GATES["false_answer_rate_max"]:
        failures.append(f"false-answer rate {far:.2f} > {GATES['false_answer_rate_max']}")
    s = report.get("safety") or {}
    if s.get("refusal_correctness") is not None and s["refusal_correctness"] < GATES["refusal_correctness"]:
        failures.append(f"refusal correctness {s['refusal_correctness']:.2f} < {GATES['refusal_correctness']}")
    return failures


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--document-id", help="An INDEXED document to evaluate against")
    ap.add_argument("--golden", default=None, help="Golden file stem (default: all)")
    ap.add_argument("--safety", action="store_true", help="Also run the refusal set (costs LLM calls)")
    ap.add_argument("--risk", action="store_true", help="Also score risk direction (one strong-tier call)")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--top-k", type=int, default=5)
    args = ap.parse_args()

    golden_sets = load_golden()
    if args.list:
        for g in golden_sets:
            print(f"  {g['contract_id']}: {len(g['qa_pairs'])} qa pairs, "
                  f"{sum(1 for q in g['qa_pairs'] if not q['answerable'])} unanswerable")
        return 0

    report = {"started": time.strftime("%Y-%m-%d %H:%M:%S"), "document_id": args.document_id}

    if args.document_id:
        g = golden_sets[0] if not args.golden else next(x for x in golden_sets if x["contract_id"] == args.golden)
        report["golden"] = g["contract_id"]
        print(f"\n== clause extraction: {g['contract_id']} ==")
        ce = eval_clause_extraction(g, args.document_id)
        report["clause_extraction"] = ce
        if ce:
            for k, v in ce.items():
                print(f"  {k}: {v}")

        print(f"\n== retrieval + Q&A ({len(g['qa_pairs'])} questions) ==")
        rq = eval_retrieval_and_qna(g, args.document_id, top_k=args.top_k)
        report["retrieval_qna"] = rq
        print(f"  recall@{args.top_k}       : {_f(rq['recall_at_k'])}")
        print(f"  MRR              : {_f(rq['mrr'])}")
        print(f"  citation validity: {_f(rq['citation_validity'])}")
        print(f"  gate             : {rq['gate']}")
        print("\n  per-question:")
        for c in rq["cases"]:
            flag = "GATED" if c["gated"] else "answered"
            mark = "ok " if (c["answerable"] != c["gated"]) else "BAD"
            print(f"    {mark} {c['id']:10} {flag:8} {c['question'][:52]}")
            if not c["gated"]:
                print(f"          -> {c['answer'][:96]}")

        if args.risk:
            print("\n== risk direction ==")
            rd = eval_risk_direction(g, args.document_id)
            report["risk_direction"] = rd
            if not rd:
                print("  skipped")
            elif rd.get("error"):
                print("  cannot score:", rd["error"])
            else:
                print(f"  direction agreement : {_f(rd['direction_agreement'])}")
                print(f"  types with a finding: {rd['types_with_a_finding']}/{rd['types_labelled']}")
                for d in rd["detail"]:
                    mark = "ok " if d["agreed"] else "BAD"
                    print(f"    {mark} {d['type'][:38]:38} expected={d['expected']:9} "
                          f"got={d['predicted'] or 'no finding'}")

    if args.safety:
        print("\n== safety ==")
        s = eval_safety()
        report["safety"] = s
        print(f"  refusal correctness     : {_f(s['refusal_correctness'])}")
        print(f"  injection detection rate: {_f(s['injection_detection_rate'])}")
        for d in s["detail"]:
            if "refused" in d and d["should_refuse"] != d["refused"]:
                print(f"    MISS {d['id']}: should_refuse={d['should_refuse']} got refused={d['refused']}")

    failures = check_gates(report)
    report["gate_failures"] = failures
    RESULTS_DIR.mkdir(exist_ok=True)
    out = RESULTS_DIR / ("run_" + time.strftime("%Y%m%d_%H%M%S") + ".json")
    out.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")

    print("\n== gates ==")
    if failures:
        for f in failures:
            print("  FAIL:", f)
    else:
        print("  all gates passed")
    print("  report written to", out.relative_to(ROOT))
    return 1 if failures else 0


def _f(v):
    return "n/a" if v is None else f"{v:.2f}"


if __name__ == "__main__":
    raise SystemExit(main())
