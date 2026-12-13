from __future__ import annotations

CONFIDENCE_ORDER = ["insufficient", "low", "medium", "high"]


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
