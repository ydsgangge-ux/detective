from __future__ import annotations

import statistics
from collections import defaultdict
from typing import Any

RATING_SCORE = {"CC": 2, "C": 1, "N": 0, "I": -1, "II": -2}
RELIABILITY_WEIGHT = {"A": 1.0, "B": 0.9, "C": 0.75, "D": 0.5, "E": 0.3, "F": 0.2}


def merge_evaluator_cells(cells: list[dict]) -> list[dict]:
    """Keep evaluator disagreement instead of averaging it away."""
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for cell in cells:
        groups[(cell["evidence_id"], cell["hypothesis_id"])].append(cell)

    merged: list[dict] = []
    for (evidence_id, hypothesis_id), group in groups.items():
        ratings = [c.get("rating", "N") for c in group]
        disagreement = len(set(ratings)) > 1
        primary = group[0]
        merged.append({
            "id": f"mx_{evidence_id}_{hypothesis_id}",
            "evidence_id": evidence_id,
            "hypothesis_id": hypothesis_id,
            "rating": primary.get("rating", "N"),
            "alternative_ratings": sorted(set(ratings)),
            "disagreement": disagreement,
            "rationale": " | ".join(dict.fromkeys(c.get("rationale", "") for c in group if c.get("rationale"))),
            "rated_by": list(dict.fromkeys(r for c in group for r in (c.get("rated_by") or []))),
        })
    return merged


def compute_ach_stats(
    cells: list[dict],
    evidence: list[dict],
    hypotheses: list[dict],
    sources: list[dict] | None = None,
) -> dict[str, Any]:
    sources_by_id = {s["id"]: s for s in (sources or [])}
    evidence_by_id = {e["id"]: e for e in evidence}
    hypothesis_by_id = {h["id"]: h for h in hypotheses}

    def weight(evidence_id: str) -> float:
        ev = evidence_by_id.get(evidence_id, {})
        source = sources_by_id.get(ev.get("source_id"), {})
        rel = RELIABILITY_WEIGHT.get(source.get("reliability_grade", "C"), 0.75)
        cred = max(1, min(6, int(ev.get("credibility", 3) or 3)))
        cred_weight = {1: 1.0, 2: 0.9, 3: 0.75, 4: 0.5, 5: 0.3, 6: 0.2}[cred]
        return round(rel * cred_weight, 4)

    by_hyp: dict[str, list[dict]] = defaultdict(list)
    by_ev: dict[str, list[dict]] = defaultdict(list)
    for cell in cells:
        by_hyp[cell["hypothesis_id"]].append(cell)
        by_ev[cell["evidence_id"]].append(cell)

    hypothesis_stats: dict[str, dict[str, Any]] = {}
    for hyp_id, hyp in hypothesis_by_id.items():
        rows = by_hyp.get(hyp_id, [])
        refutation = sum(
            abs(RATING_SCORE.get(c["rating"], 0)) * weight(c["evidence_id"])
            for c in rows if RATING_SCORE.get(c["rating"], 0) < 0
        )
        support = sum(
            RATING_SCORE.get(c["rating"], 0) * weight(c["evidence_id"])
            for c in rows if RATING_SCORE.get(c["rating"], 0) > 0
        )
        hypothesis_stats[hyp_id] = {
            "id": hyp_id,
            "title": hyp.get("title", hyp_id),
            "refutation_score": round(refutation, 4),
            "support_score": round(support, 4),
            "disagreement_count": sum(1 for c in rows if c.get("disagreement")),
            "status": "active",
        }

    diagnosticity: dict[str, dict[str, Any]] = {}
    for ev_id, rows in by_ev.items():
        scores = [RATING_SCORE.get(c["rating"], 0) for c in rows]
        spread = max(scores) - min(scores) if scores else 0
        variance = statistics.pvariance(scores) if len(scores) > 1 else 0
        if spread >= 3 or variance >= 2:
            grade = "high"
        elif spread >= 2 or variance >= 0.5:
            grade = "medium"
        else:
            grade = "low"
        diagnosticity[ev_id] = {
            "evidence_id": ev_id,
            "grade": grade,
            "spread": spread,
            "variance": round(variance, 4),
            "weight": weight(ev_id),
        }

    ranked = sorted(hypothesis_stats.values(), key=lambda h: (h["refutation_score"], -h["support_score"]))
    if ranked:
        ranked[0]["status"] = "leading"
    return {
        "hypotheses": hypothesis_stats,
        "diagnosticity": diagnosticity,
        "ranking": [h["id"] for h in ranked],
        "leading_hypothesis_id": ranked[0]["id"] if ranked else None,
        "method": "minimum_refutation_score",
    }
