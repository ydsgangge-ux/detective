from __future__ import annotations

import re
from typing import Any

CONFIDENCE_ORDER = ["insufficient", "low", "medium", "high"]

# 模型偶尔把字段换名、放进中文键、嵌套在包装对象里，或写进正文。
# 这里做“宽容归一化”：先按别名/嵌套/正文标签找回来，找不到再按不确定性推导安全层级，
# 仍缺的字段留给调用方做一次定向补写；只有内容确实缺失时才触发降级。
FIELD_ALIASES: dict[str, tuple[str, ...]] = {
    "conclusion_level": (
        "conclusion_level", "conclusionLevel", "conclusion", "level",
        "结论层级", "结论级别", "结论等级",
    ),
    "method_basis": (
        "method_basis", "methodBasis", "methodology", "method", "methods",
        "basis", "rationale", "reasoning",
        "方法依据", "方法基础", "方法路径", "依据",
    ),
    "limitations": (
        "limitations", "limitation", "limits", "caveats", "caveat",
        "uncertainty_notes", "uncertainty_note",
        "局限", "局限性", "限制", "不足",
    ),
    "alternative_explanations": (
        "alternative_explanations", "alternativeExplanations", "alternatives",
        "alternative_hypotheses", "other_explanations",
        "其他解释", "替代解释", "备选解释",
    ),
    "offender_profile": (
        "offender_profile", "offenderProfile", "profile", "suspect_profile",
        "unsub_profile", "画像", "作案人画像", "嫌犯画像",
    ),
}

WRAPPER_KEYS = ("opinion", "expert_opinion", "result", "payload", "data")

DEFAULT_LIMITATIONS = {
    "zh-CN": "现有材料不完整且部分来源未经独立验证，结论存在不确定性，需随新证据更新。",
    "en": "The available material is incomplete and some sources are unverified; conclusions are uncertain and must be updated as new evidence arrives.",
}
DEFAULT_ALTERNATIVES = {
    "zh-CN": "不排除其他解释（如第三方作案、证言误差或证据缺失），需通过假设检验与红队审查逐项排除。",
    "en": "Other explanations (third-party involvement, witness error or missing evidence) cannot be excluded and must be tested against competing hypotheses.",
}

LIMITATION_HINTS = (
    "局限", "限制", "不确定", "无法", "不能", "缺失", "缺口", "待查", "未经",
    "偏差", "误差", "仅能", "尚未", "风险", "无法评估", "不明",
    "limitation", "uncertain", "cannot", "missing", "unverified", "bias", "risk",
)
ALTERNATIVE_HINTS = (
    "替代", "其他解释", "其他可能", "其他假设", "另一种", "不排除", "可能另有",
    "第三方", "熟人", "归因偏差", "锚定",
    "alternative", "other possible", "competing",
)


def _to_text(value: Any, depth: int = 0) -> str:
    """把字符串、列表、字典或数字统一压成可读文本。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, (int, float, bool)):
        return str(value)
    if depth > 3:
        return ""
    if isinstance(value, list):
        parts = [_to_text(item, depth + 1) for item in value]
        return "；".join(p for p in parts if p)
    if isinstance(value, dict):
        for key in ("value", "text", "content", "summary", "description"):
            if key in value:
                text = _to_text(value[key], depth + 1)
                if text:
                    return text
        parts = [f"{k}: {_to_text(v, depth + 1)}" for k, v in value.items() if _to_text(v, depth + 1)]
        return "；".join(parts)
    return str(value).strip()


def _lookup(result: dict, field: str) -> Any:
    """按别名大小写不敏感地取值，并递归一层包装对象。"""
    aliases = FIELD_ALIASES.get(field, (field,))
    lowered = {str(k).lower(): v for k, v in result.items()}
    for alias in aliases:
        if alias in result and result[alias] not in (None, "", [], {}):
            return result[alias]
        if alias.lower() in lowered and lowered[alias.lower()] not in (None, "", [], {}):
            return lowered[alias.lower()]
    for wrapper in WRAPPER_KEYS:
        sub = result.get(wrapper)
        if isinstance(sub, dict):
            found = _lookup(sub, field)
            if found not in (None, "", [], {}):
                return found
    return None


def _extract_labeled(text: str, labels: tuple[str, ...]) -> str:
    """从正文里找“字段名：值”形式的内容。"""
    if not text:
        return ""
    for label in labels:
        pattern = re.compile(re.escape(label) + r"\s*[:：]\s*([^\n]+)", re.IGNORECASE)
        match = pattern.search(text)
        if match:
            value = match.group(1).strip(" 。；;")
            if value:
                return value
    return ""


def _sentences(text: str) -> list[str]:
    if not text:
        return []
    parts = re.split(r"(?<=[。！？!?；;\n])", text)
    return [p.strip(" \t\r\n。；;") for p in parts if p and p.strip(" \t\r\n。；;")]


def _pick_sentences(text: str, hints: tuple[str, ...], limit: int = 2, max_len: int = 320) -> str:
    picked: list[str] = []
    for sentence in _sentences(text):
        lower = sentence.lower()
        if any(hint.lower() in lower for hint in hints):
            if sentence not in picked:
                picked.append(sentence)
        if len(picked) >= limit:
            break
    return "；".join(picked)[:max_len]


def _match_conclusion_level(spec: dict, value: Any, uncertainty: Any, confidence: Any) -> str:
    scale = [str(item) for item in (spec.get("conclusion_scale") or [])]
    if not scale:
        return _to_text(value)
    raw = _to_text(value)
    if raw:
        norm = re.sub(r"[\s\-]+", "_", raw.strip().lower())
        for item in scale:
            if norm == item.lower() or raw.strip() == item:
                return item
        for item in scale:
            if item.lower() in norm:
                return item
        keyword_map = (
            (("cannot", "insufficient", "none", "无法", "不能", "不足", "无法得出"), "cannot"),
            (("trait", "特征", "性格", "倾向", "线索"), "trait"),
            (("pattern", "模式", "规律", "行为"), "pattern"),
            (("comparability", "可比", "相似"), "comparability"),
            (("time_range", "时间范围", "时间区间"), "time_range"),
            (("cause", "原因", "死因"), "cause"),
            (("manner", "方式", "性质"), "manner"),
        )
        for keys, token in keyword_map:
            if any(k == token or k in raw.lower() for k in keys):
                for item in scale:
                    if token in item.lower():
                        return item
    # 没写或写法无法识别时，按不确定性/置信度映射到最保守的可允许层级
    level = uncertainty if uncertainty in CONFIDENCE_ORDER else (
        confidence if confidence in CONFIDENCE_ORDER else "low"
    )
    index = {"insufficient": 0, "low": 1, "medium": 2, "high": 3}[level]
    return scale[min(index, len(scale) - 1)]


def _normalize_profile(value: Any, citations: list[str]) -> dict:
    """把画像统一成 {dimension: {value, basis, falsifier}}，兼容平铺字符串。"""
    if isinstance(value, str):
        text = value.strip()
        return {"summary": {"value": text[:600], "basis": citations[:3], "falsifier": ""}} if text else {}
    if not isinstance(value, dict):
        return {}
    profile: dict[str, Any] = {}
    for key, item in value.items():
        if isinstance(item, str) and item.strip():
            profile[key] = {"value": item.strip(), "basis": citations[:3], "falsifier": ""}
        elif isinstance(item, dict):
            entry = dict(item)
            entry["value"] = _to_text(entry.get("value") or entry.get("description") or entry.get("summary"))
            basis = entry.get("basis") or entry.get("evidence") or []
            entry["basis"] = basis if isinstance(basis, list) else [str(basis)]
            if not entry["basis"] and citations:
                entry["basis"] = citations[:3]
            entry["falsifier"] = _to_text(entry.get("falsifier"))
            if entry["value"]:
                profile[key] = entry
        elif isinstance(item, list) and item:
            text = _to_text(item)
            if text:
                profile[key] = {"value": text, "basis": citations[:3], "falsifier": ""}
    return profile


def normalize_method_output(role: dict, result: dict, *, citations: list[str] | None = None,
                            locale: str = "zh-CN", summary: str = "") -> dict:
    """对专科方法输出做容错归一化，返回补齐后的新结果（不修改原对象）。

    修复策略：
    1. 字段别名 / 中文字段名 / 嵌套包装对象；
    2. 从正文的“字段名：值”标签与相关句子里提取；
    3. conclusion_level 无法识别时按不确定性映射到可允许的最保守层级；
    4. method_basis 缺失时退回复盘摘要；limitations/alternative 缺失时退回复盘相关句或通用说明；
    5. offender_profile 缺失不凭空编造，留给补写重试或最终降级。
    """
    if not isinstance(result, dict):
        return {}
    out = dict(result)
    spec = (role or {}).get("method_spec") or {}
    scale = spec.get("conclusion_scale") or []
    required = spec.get("required_fields") or []
    citations = citations or []
    pool = " ".join(filter(None, [
        summary,
        _to_text(out.get("summary")),
        _to_text(out.get("discussion_reply")),
        _to_text(out.get("method_basis")),
        _to_text(out.get("reasoning")),
    ]))

    uncertainty = out.get("uncertainty") if out.get("uncertainty") in CONFIDENCE_ORDER else ""
    confidence = out.get("confidence") if out.get("confidence") in CONFIDENCE_ORDER else ""

    fields = set(required) | {"conclusion_level", "method_basis", "limitations", "alternative_explanations"}

    if "conclusion_level" in fields and scale:
        existing = out.get("conclusion_level")
        if not (isinstance(existing, str) and existing.strip() in scale):
            value = _lookup(out, "conclusion_level")
            if not value:
                value = _extract_labeled(pool, FIELD_ALIASES["conclusion_level"])
            out["conclusion_level"] = _match_conclusion_level(
                spec, value, uncertainty, confidence
            )

    if "method_basis" in fields:
        text = _to_text(_lookup(out, "method_basis"))
        if not text:
            text = _extract_labeled(pool, FIELD_ALIASES["method_basis"]) or _pick_sentences(pool, ("依据", "方法", "步骤", "因为", "因此")) or pool
        if text:
            out["method_basis"] = text[:1800]

    if "limitations" in fields:
        text = _to_text(_lookup(out, "limitations"))
        if not text:
            text = _pick_sentences(pool, LIMITATION_HINTS) or _extract_labeled(pool, FIELD_ALIASES["limitations"])
        if not text:
            text = DEFAULT_LIMITATIONS.get(locale, DEFAULT_LIMITATIONS["en"])
        out["limitations"] = text[:900]

    if "alternative_explanations" in fields:
        text = _to_text(_lookup(out, "alternative_explanations"))
        if not text:
            text = _pick_sentences(pool, ALTERNATIVE_HINTS) or _extract_labeled(pool, FIELD_ALIASES["alternative_explanations"])
        if not text:
            text = DEFAULT_ALTERNATIVES.get(locale, DEFAULT_ALTERNATIVES["en"])
        out["alternative_explanations"] = text[:900]

    if "offender_profile" in fields:
        raw_profile = _lookup(out, "offender_profile")
        profile = _normalize_profile(raw_profile, citations)
        if not profile and isinstance(out.get("offender_profile"), dict):
            profile = _normalize_profile(out.get("offender_profile"), citations)
        out["offender_profile"] = profile

    return out


def missing_field_names(violations: list[str]) -> list[str]:
    """把 missing_xxx 违规码还原成字段名列表，用于定向补写。"""
    return [v[len("missing_"):] for v in violations if v.startswith("missing_")]


def check_method_output(role: dict, result: dict) -> list[str]:
    """按角色的 method_spec 校验模型输出：结论层级、置信度上限、必填字段。

    返回违规代码列表；空列表表示通过。不修改 result，由调用方决定降级方式。
    """
    spec = (role or {}).get("method_spec") or {}
    if not spec or not isinstance(result, dict):
        return []
    issues: list[str] = []
    scale = spec.get("conclusion_scale") or []
    level = result.get("conclusion_level")
    if scale:
        if not level:
            issues.append("missing_conclusion_level")
        elif level not in scale:
            issues.append("conclusion_level_not_allowed")
    ceiling = spec.get("confidence_ceiling")
    confidence = result.get("confidence")
    if confidence in CONFIDENCE_ORDER and ceiling in CONFIDENCE_ORDER:
        if CONFIDENCE_ORDER.index(confidence) > CONFIDENCE_ORDER.index(ceiling):
            issues.append("confidence_exceeds_ceiling")
    for field in spec.get("required_fields") or []:
        if field == "conclusion_level":
            continue
        if not result.get(field):
            issues.append(f"missing_{field}")
    return issues
