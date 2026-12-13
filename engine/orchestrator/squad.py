from __future__ import annotations

CORE_ROLES = ["evidence_analyst", "timeline_analyst", "link_analyst", "logic_auditor"]

SOURCE_ROLE_MAP = {
    "autopsy": "forensic_pathologist",
    "lab_report": "forensic_pathologist",
    "scene_report": "forensic_evidence_analyst",
    "photo": "forensic_evidence_analyst",
    "financial_records": "financial_forensics_analyst",
    "cctv_log": "statement_emotion_analyst",
}

KEYWORD_ROLE_MAP = [
    ("诈骗", "financial_forensics_analyst"),
    ("洗钱", "financial_forensics_analyst"),
    ("资金", "financial_forensics_analyst"),
    ("非法集资", "financial_forensics_analyst"),
    ("儿童", "child_witness_analyst"),
    ("未成年", "child_witness_analyst"),
    ("青少年", "adolescent_risk_analyst"),
    ("学生", "adolescent_risk_analyst"),
    ("精神", "forensic_psychiatrist"),
    ("抑郁", "forensic_psychiatrist"),
    ("失踪", "behavioral_profiler"),
    ("连环", "behavioral_profiler"),
    ("作案手法", "behavioral_profiler"),
]

MAX_ROLES = 10


def recommend_roles(case: dict, sources: list[dict]) -> tuple[list[str], str]:
    """按案件材料类型与标题关键词给出默认上场名单，用于 P5 专家审查。"""
    types = {str(source.get("type") or "") for source in sources}
    text = f"{case.get('title') or ''} {case.get('question') or ''}"
    selected: list[str] = list(CORE_ROLES)
    reasons = ["core"]

    for source_type, role_id in SOURCE_ROLE_MAP.items():
        if source_type in types and role_id not in selected:
            selected.append(role_id)
            reasons.append(f"source:{source_type}")

    if "witness_statement" in types:
        for role_id in ("interview_analyst", "witness_assessor"):
            if role_id not in selected:
                selected.append(role_id)
                reasons.append("source:witness_statement")

    if "document" in types and "issue_spotter" not in selected:
        selected.append("issue_spotter")
        reasons.append("source:document")

    for keyword, role_id in KEYWORD_ROLE_MAP:
        if keyword in text and role_id not in selected:
            selected.append(role_id)
            reasons.append(f"keyword:{keyword}")

    return selected[:MAX_ROLES], ", ".join(reasons)
