from __future__ import annotations

import hashlib

from .rules import load_rules, validate_rule_refs


def _issue(
    case: dict,
    issue_type: str,
    question: str,
    rule_refs: list[str],
    evidence_ids: list[str],
    t: dict[str, str],
    risk: str,
    pro_key: str,
    con_key: str,
) -> dict:
    validation = validate_rule_refs(case.get("jurisdiction", "generic"), rule_refs)
    suffix = hashlib.sha1("|".join(evidence_ids).encode("utf-8")).hexdigest()[:8]
    return {
        "id": f"iss_{issue_type}_{suffix}",
        "type": issue_type,
        "question": question,
        "rule_refs": validation["found"],
        "rule_validation": validation,
        "related_evidence": evidence_ids[:6],
        "pro_arguments": [t.get(pro_key, "")],
        "con_arguments": [t.get(con_key, "")],
        "risk_level": risk,
        "status": "open",
        "lang": case.get("analysis_lang", "zh-CN"),
        "translations": {},
        "needs_human_verification": not validation["valid"],
    }


def build_issues(case: dict, board: dict[str, list[dict]], t: dict[str, str],
                 sources: list[dict] | None = None) -> list[dict]:
    if case.get("fact_only") or not load_rules(case.get("jurisdiction", "generic")):
        return []
    evidence_by_source: dict[str, list[str]] = {}
    for evidence in board.get("evidence", []):
        evidence_by_source.setdefault(evidence.get("source_id", ""), []).append(evidence["id"])
    issues: list[dict] = []
    sources = {s["id"]: s for s in (sources or [])}

    for source_id, evidence_ids in evidence_by_source.items():
        source = sources.get(source_id, {})
        source_type = source.get("type", "")
        if source_type in {"witness_statement", "suspect_interrogation"}:
            issues.append(_issue(
                case, "procedure", t.get("issue.q.interview_record", ""),
                ["rule_interview_record"], evidence_ids, t, "medium",
                "issue.pro.interview_record", "issue.con.interview_record",
            ))
        if source_type in {"scene_report", "lab_report", "digital_forensic_report", "phone_records", "financial_records"}:
            issues.append(_issue(
                case, "admissibility", t.get("issue.q.custody", ""),
                ["rule_custody_chain", "rule_authenticity"], evidence_ids, t, "high",
                "issue.pro.custody", "issue.con.custody",
            ))
        if source_type in {"cctv_log", "phone_records"}:
            issues.append(_issue(
                case, "element_of_offense", t.get("issue.q.element_timeline", ""),
                ["rule_relevance"], evidence_ids, t, "medium",
                "issue.pro.element_timeline", "issue.con.element_timeline",
            ))

    # Deduplicate by (type, first evidence) and keep deterministic order.
    seen: set[tuple[str, str]] = set()
    unique: list[dict] = []
    for issue in issues:
        key = (issue["type"], issue["related_evidence"][0] if issue["related_evidence"] else "")
        if key not in seen:
            seen.add(key)
            unique.append(issue)
    return unique
