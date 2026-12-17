from __future__ import annotations

"""角色推荐：先给问题分诊，再按问题类型和材料类型推荐配置。

- light：日常决策/咨询，只上通用风险建议师与通用质量管理评估师，走轻量流程；
- standard：纠纷/风险识别/民事/诈骗等，通用角色 + 领域专家，最多 5 人；
- deep：命案/失踪等刑事调查，沿用侦查/法医/证据等配置，最多 8 人。
"""

LIGHT_LEAD = "general_risk_advisor"
LIGHT_REVIEWER = "general_qms_assessor"

# 关键词按“命案/刑事 > 纠纷/风险 > 日常咨询”的优先级匹配
DEEP_KEYWORDS = (
    "命案", "尸体", "尸检", "凶杀", "谋杀", "凶手", "抛尸", "分尸", "绑架", "失踪",
    "死亡", "身亡", "嫌疑人", "作案", "连环", "法医", "毒物", "枪击", "现场",
    "犯罪心理", "刑警", "专案", "侦查", "案件", "案卷", "案发", "案情", "勘查",
)
STANDARD_KEYWORDS = (
    "诈骗", "骗婚", "被骗", "彩礼", "合同", "违约", "纠纷", "诉讼", "起诉", "立案",
    "报警", "维权", "侵权", "工伤", "劳动仲裁", "离婚", "抚养", "继承", "欠款",
    "借款", "投资风险", "资金", "洗钱", "非法集资", "盗窃", "侵占", "伪造",
    "威胁", "骚扰", "泄露", "事故责任", "赔偿", "风险识别", "取证",
    "有没有风险", "会不会被骗", "该不该给钱", "交钱",
)
QUALITY_KEYWORDS = (
    "流程", "质量", "管理体系", "管理问题", "改进", "复盘", "评估方案", "方案评估",
    "制度", "标准", "工艺", "服务问题", "投诉", "效率", "质量评估",
)

KEYWORD_ROLE_MAP = (
    (("诈骗", "骗婚", "被骗", "交钱", "风险识别", "该不该给钱"), "general_risk_advisor"),
    (("骗婚", "彩礼", "婚恋"), "counterparty_incentive_analyst"),
    (("诈骗", "洗钱", "资金", "借款", "欠款", "投资风险", "非法集资"), "financial_forensics_analyst"),
    (("合同", "违约", "诉讼", "起诉", "立案", "维权", "侵权", "工伤", "劳动仲裁",
      "离婚", "抚养", "继承"), "issue_spotter"),
    (("未成年", "儿童", "青少年", "学生"), "child_witness_analyst"),
    (("精神", "抑郁", "心理危机"), "forensic_psychiatrist"),
    (("失踪", "连环", "作案手法", "犯罪心理", "凶手"), "behavioral_profiler"),
    (("录音", "通话", "聊天记录", "短信"), "statement_emotion_analyst"),
    (("位置", "轨迹", "监控", "地图"), "geo_analyst"),
    (("手机", "通信", "基站"), "telecom_analyst"),
)

SOURCE_ROLE_MAP = {
    "autopsy": "forensic_pathologist",
    "lab_report": "forensic_pathologist",
    "scene_report": "forensic_evidence_analyst",
    "photo": "forensic_evidence_analyst",
    "financial_records": "financial_forensics_analyst",
    "cctv_log": "statement_emotion_analyst",
}

# 兼容旧代码：EXPERT_ROLES 等仍使用这些角色
CORE_ROLES = ["evidence_analyst", "timeline_analyst", "link_analyst", "logic_auditor"]
MAX_ROLES = 10


def _text_of(case: dict) -> str:
    return f"{case.get('title') or ''} {case.get('question') or ''}"


def classify_profile(case: dict, sources: list[dict], user_selected: list[str] | None = None) -> str:
    """给问题分档：deep 刑事调查、standard 纠纷/风险识别、light 日常咨询。"""
    text = _text_of(case)
    types = {str(s.get("type") or "") for s in (sources or [])}
    selected = set(user_selected or ())
    if selected and selected <= {LIGHT_LEAD, LIGHT_REVIEWER}:
        return "light"
    if any(k in text for k in DEEP_KEYWORDS) or types & {"autopsy", "lab_report", "scene_report"}:
        return "deep"
    if any(k in text for k in STANDARD_KEYWORDS) or types & {"financial_records", "cctv_log"}:
        return "standard"
    # 用户手动加了很多角色，说明不是简单咨询，但仍不升级为 deep
    if selected and len(selected) > 2:
        return "standard"
    return "light"


def _light_config(case: dict) -> dict:
    text = _text_of(case)
    quality_lead = any(k in text for k in QUALITY_KEYWORDS)
    lead = LIGHT_REVIEWER if quality_lead else LIGHT_LEAD
    reviewer = LIGHT_LEAD if quality_lead else LIGHT_REVIEWER
    return {
        "profile": "light",
        "lead_role_id": lead,
        "role_ids": [lead, reviewer],
        "reasons": {
            lead: "轻咨询主责：通用质量管理评估师，按目标/过程/根因/指标/闭环审查方案"
            if lead == LIGHT_REVIEWER
            else "轻咨询主责：综合风险建议师，做取舍、风险与止损建议",
            reviewer: "轻咨询复核：补充另一视角，避免单角色盲点",
        },
        "reason": "日常咨询/决策题：仅上通用风险建议师与通用质量管理评估师，跳过 ACH 与控辩流程",
    }


def _standard_config(case: dict, sources: list[dict]) -> dict:
    text = _text_of(case)
    types = {str(s.get("type") or "") for s in (sources or [])}
    reasons: dict[str, str] = {}
    ordered: list[str] = []

    def add(role_id: str, why: str) -> None:
        if role_id not in ordered:
            ordered.append(role_id)
            reasons[role_id] = why

    add(LIGHT_LEAD, "标准风险/决策题：综合风险建议师作为主责，给出风险与行动建议")
    add("evidence_analyst", "核对材料与证据可采性，区分已证实事实与推断")
    for keywords, role_id in KEYWORD_ROLE_MAP:
        if any(k in text for k in keywords) and len(ordered) < 5:
            add(role_id, "问题关键词命中")
    for source_type, role_id in SOURCE_ROLE_MAP.items():
        if source_type in types and len(ordered) < 5:
            add(role_id, f"材料类型：{source_type}")
    if "witness_statement" in types and len(ordered) < 5:
        add("interview_analyst", "存在证人/当事人陈述，需审查陈述可靠性")
    if "chat_log" in types and len(ordered) < 5:
        add("statement_emotion_analyst", "存在聊天/通话记录")
    if any(k in text for k in QUALITY_KEYWORDS) and len(ordered) < 5:
        add(LIGHT_REVIEWER, "问题涉及流程/质量/管理评估")
    if any(k in text for k in ("方案", "选择", "建议", "怎么办")) and LIGHT_REVIEWER not in ordered and len(ordered) < 5:
        add(LIGHT_REVIEWER, "需要评估方案的闭环与可验证性")

    # 若没有命中任何领域专家，至少保留逻辑审计，避免只剩通用角色和证据角色
    if len(ordered) == 2:
        add("logic_auditor", "信息不足时的通用逻辑复核")
    lead = LIGHT_LEAD
    if len(ordered) > 5:
        ordered = ordered[:5]
    return {
        "profile": "standard",
        "lead_role_id": lead,
        "role_ids": ordered,
        "reasons": reasons,
        "reason": "纠纷/风险识别题：主责通用风险建议师 + 领域专家与证据分析师，保留轻量核查",
    }


def _deep_config(case: dict, sources: list[dict]) -> dict:
    text = _text_of(case)
    types = {str(s.get("type") or "") for s in (sources or [])}
    reasons: dict[str, str] = {}
    ordered: list[str] = []

    def add(role_id: str, why: str) -> None:
        if role_id not in ordered:
            ordered.append(role_id)
            reasons[role_id] = why

    add("lead_investigator", "刑事/调查类问题：主办侦查官为固定主责")
    add("evidence_analyst", "核心证据审查")
    if any(k in text for k in ("连环", "失踪", "行为", "心理", "作案", "犯罪心理", "凶手")):
        add("behavioral_profiler", "行为/心理分析")
    if types & {"autopsy", "lab_report"} or any(k in text for k in ("尸体", "尸检", "死亡", "身亡", "毒物")):
        add("forensic_pathologist", "存在尸体/法医材料")
    if types & {"scene_report", "photo"}:
        add("forensic_evidence_analyst", "存在现场/物证材料")
    if any(k in text for k in ("诈骗", "资金", "洗钱", "借款", "欠款", "账")):
        add("financial_forensics_analyst", "涉及资金/财务")
    if any(k in text for k in ("失踪", "位置", "轨迹", "地理")):
        add("geo_analyst", "涉及位置/轨迹")
    if any(k in text for k in ("手机", "通信", "基站", "通话")):
        add("telecom_analyst", "涉及通信/轨迹")
    if "witness_statement" in types:
        add("interview_analyst", "存在证人/当事人陈述")
    add("timeline_analyst", "时间线核对")
    add("logic_auditor", "逻辑与偏误复核")
    lead = "lead_investigator"
    role_ids = ordered[:8]
    return {
        "profile": "deep",
        "lead_role_id": lead,
        "role_ids": role_ids,
        "reasons": reasons,
        "reason": "刑事/调查类问题：主办侦查官主责 + 证据、时间线与领域专家（最多 8 人）",
    }


def recommend_squad(case: dict, sources: list[dict],
                    user_selected: list[str] | None = None) -> dict:
    """返回推荐配置；用户手动选角由调用方保留，尤其尊重用户对主责与人数上限的选择。"""
    sources = sources or []
    profile = classify_profile(case, sources, user_selected)
    if profile == "deep":
        config = _deep_config(case, sources)
    elif profile == "standard":
        config = _standard_config(case, sources)
    else:
        config = _light_config(case)
    if user_selected:
        selected = list(dict.fromkeys(user_selected))
        if selected:
            lead = config["lead_role_id"] if config["lead_role_id"] in selected else selected[0]
            config.update({"role_ids": selected, "lead_role_id": lead, "reason": config["reason"] + "；用户手动覆盖"})
    return config


def recommend_roles(case: dict, sources: list[dict]) -> tuple[list[str], str]:
    """兼容旧接口：返回 (角色列表, 推荐理由)。"""
    config = recommend_squad(case, sources)
    return config["role_ids"], config["reason"]
