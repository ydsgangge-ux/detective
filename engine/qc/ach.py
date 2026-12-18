from __future__ import annotations

import re
import statistics
from collections import defaultdict
from typing import Any

RATING_SCORE = {"CC": 2, "C": 1, "N": 0, "I": -1, "II": -2}
RELIABILITY_WEIGHT = {"A": 1.0, "B": 0.9, "C": 0.75, "D": 0.5, "E": 0.3, "F": 0.2}
# 证据若无法区分假设，它的打分对排序几乎没有意义，只能占很小权重
DIAGNOSTICITY_WEIGHT = {"high": 1.0, "medium": 0.5, "low": 0.15}

_REFUTE_TEXT = re.compile(r"反驳|不支持|不符|相悖|冲突|无法解释|削弱|否证|不相容|抵触")
_SUPPORT_TEXT = re.compile(r"支持|一致|吻合|印证|佐证|符合|确认")
_STRONG_TEXT = re.compile(r"强烈|直接|完全|决定性|明确|彻底")
_NEGATIONS = ("不", "无", "未", "非", "没", "并非", "难以", "无法", "缺乏")


def _has_affirmative_refutation(text: str) -> bool:
    """只有肯定语气才算出反驳；“不冲突/无矛盾/与…无关”这类否定和中性表述不算。"""
    for match in _REFUTE_TEXT.finditer(text or ""):
        prefix = text[max(0, match.start() - 4):match.start()]
        if any(neg in prefix for neg in _NEGATIONS):
            continue
        return True
    return False


def _text_direction(text: str) -> str:
    """从理由文字判断这条证据对该假设的方向。"""
    refute = _has_affirmative_refutation(text)
    support = bool(_SUPPORT_TEXT.search(text or ""))
    if refute and not support:
        return "refutes"
    if support and not refute:
        return "supports"
    return "neutral"


def _consistent_rating(rating: str, rationale: str) -> str:
    """分档与理由方向冲突时，按理由的方向取对假设不利的那一档。

    理由写“强烈反驳”却给出 N，会让根本没被检验的假设免于扣分。
    合并后的理由会按评估员分段拼接，逐段判断，任一段判定为反驳就按那段定档。
    否定句（如“与…不冲突”）不是反驳，不能据此把 N 改成 I；判断一律以评估器给出的
    direction+strength 推出的档位为主，这里只纠正明显写明反驳却给了非负面档位的情况。
    """
    if rating not in RATING_SCORE:
        return "N"
    if RATING_SCORE[rating] < 0:
        return rating
    segments = [part for part in re.split(r"[|｜]", rationale or "") if part.strip()]
    refuting = [part for part in segments if _text_direction(part) == "refutes"]
    if not refuting:
        return rating
    return "II" if any(_STRONG_TEXT.search(part) for part in refuting) else "I"


def _worst_rating(ratings: list[str]) -> str:
    return min(ratings, key=lambda r: RATING_SCORE.get(r, 0))


def merge_evaluator_cells(cells: list[dict]) -> list[dict]:
    """保留评估员分歧并取对假设最不利的一档，而不是取第一条。"""
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for cell in cells:
        groups[(cell["evidence_id"], cell["hypothesis_id"])].append(cell)

    merged: list[dict] = []
    for (evidence_id, hypothesis_id), group in groups.items():
        raw_ratings = [c.get("rating", "N") for c in group]
        adjusted = [_consistent_rating(c.get("rating", "N"), str(c.get("rationale") or ""))
                    for c in group]
        rating = _worst_rating(adjusted)
        merged.append({
            "id": f"mx_{evidence_id}_{hypothesis_id}",
            "evidence_id": evidence_id,
            "hypothesis_id": hypothesis_id,
            "rating": rating,
            "alternative_ratings": sorted(set(raw_ratings)),
            "disagreement": len(set(raw_ratings)) > 1,
            "rating_conflict": rating not in raw_ratings,
            "synthetic": all(c.get("synthetic") for c in group),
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

    # 诊断性要先算，排序只认能区分假设的证据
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

    hypothesis_stats: dict[str, dict[str, Any]] = {}
    for hyp_id, hyp in hypothesis_by_id.items():
        rows = by_hyp.get(hyp_id, [])
        refutation = support = 0.0
        ranked_refutation = ranked_support = 0.0
        for cell in rows:
            score = RATING_SCORE.get(cell["rating"], 0)
            if score == 0:
                continue
            w = weight(cell["evidence_id"])
            diag = DIAGNOSTICITY_WEIGHT.get(
                diagnosticity.get(cell["evidence_id"], {}).get("grade", "medium"), 0.5
            )
            if score < 0:
                refutation += abs(score) * w
                ranked_refutation += abs(score) * w * diag
            else:
                support += score * w
                ranked_support += score * w * diag
        hypothesis_stats[hyp_id] = {
            "id": hyp_id,
            "title": hyp.get("title", hyp_id),
            "refutation_score": round(refutation, 4),
            "support_score": round(support, 4),
            "ranked_refutation": round(ranked_refutation, 4),
            "ranked_support": round(ranked_support, 4),
            "disagreement_count": sum(1 for c in rows if c.get("disagreement")),
            "conflict_count": sum(1 for c in rows if c.get("rating_conflict")),
            # 既没被支持也没被反驳，说明这条假设根本没被检验，不能因此排前面
            "untested": ranked_support <= 0 and ranked_refutation <= 0,
            "status": "active",
        }

    def rank_key(item: dict) -> tuple:
        # 完全没有支持的假设不能压过有支持的假设；既无支持也无数反驳说明根本没被检验
        no_support = 0 if item["ranked_support"] > 0 else 1
        untested = 1 if item["untested"] else 0
        # 净诊断分 = 诊断性支持 - 诊断性反驳：避免支持分远低于领先者的低概率假设仅因少一条反驳排第一
        net = item["ranked_support"] - item["ranked_refutation"]
        return (no_support, untested, -net, -item["ranked_support"])

    ranked = sorted(hypothesis_stats.values(), key=rank_key)
    if ranked:
        ranked[0]["status"] = "leading"
    return {
        "hypotheses": hypothesis_stats,
        "diagnosticity": diagnosticity,
        "ranking": [h["id"] for h in ranked],
        "leading_hypothesis_id": ranked[0]["id"] if ranked else None,
        "cell_source": "synthetic" if cells and all(c.get("synthetic") for c in cells) else "evaluator",
        "method": "net_diagnostic_score",
    }
