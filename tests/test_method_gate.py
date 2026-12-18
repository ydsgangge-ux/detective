from engine.qc.method_gate import (
    check_method_output,
    missing_field_names,
    normalize_method_output,
)

ROLE = {
    "id": "forensic_pathologist",
    "method_spec": {
        "conclusion_scale": ["cannot_conclude", "time_range", "cause_likely", "manner_likely"],
        "confidence_ceiling": "medium",
        "forbidden_inferences": ["person_identification", "exact_time_of_death"],
        "required_fields": ["method_basis", "conclusion_level", "limitations"],
    },
}

PROFILER = {
    "id": "behavioral_profiler",
    "method_spec": {
        "conclusion_scale": ["cannot_profile", "trait_lead", "pattern_lead", "comparability_lead"],
        "confidence_ceiling": "low",
        "required_fields": [
            "method_basis", "conclusion_level", "limitations",
            "alternative_explanations", "offender_profile",
        ],
    },
}


def test_accepts_output_within_scale_and_ceiling():
    result = {
        "conclusion_level": "time_range", "confidence": "medium",
        "method_basis": "尸僵与尸斑记录", "limitations": "缺少体温记录",
    }
    assert check_method_output(ROLE, result) == []


def test_rejects_conclusion_level_outside_scale():
    result = {
        "conclusion_level": "identification", "confidence": "low",
        "method_basis": "x", "limitations": "y",
    }
    assert "conclusion_level_not_allowed" in check_method_output(ROLE, result)


def test_rejects_confidence_above_ceiling():
    result = {
        "conclusion_level": "time_range", "confidence": "high",
        "method_basis": "x", "limitations": "y",
    }
    assert "confidence_exceeds_ceiling" in check_method_output(ROLE, result)


def test_reports_missing_required_fields():
    issues = check_method_output(ROLE, {"conclusion_level": "time_range", "confidence": "low"})
    assert "missing_method_basis" in issues
    assert "missing_limitations" in issues


def test_role_without_method_spec_is_not_checked():
    assert check_method_output({"id": "lead_investigator"}, {"confidence": "high"}) == []


def test_normalize_recovers_aliases_chinese_keys_and_nested_wrappers():
    raw = {
        "opinion": {
            "结论层级": "time_range",
            "方法依据": "现场迹象与行为模式比对",
            "局限": "缺少目击证言",
            "其他解释": "可能是意外",
        },
        "summary": "行为模式分析",
    }
    fixed = normalize_method_output(ROLE, raw)
    assert fixed["conclusion_level"] == "time_range"
    assert fixed["method_basis"] == "现场迹象与行为模式比对"
    assert fixed["limitations"] == "缺少目击证言"
    assert fixed["alternative_explanations"] == "可能是意外"
    assert check_method_output(ROLE, fixed) == []
    # 不修改原始结果
    assert "conclusion_level" not in raw


def test_normalize_infers_safe_level_and_derives_fields_from_summary():
    raw = {
        "summary": "目击描述指向一名熟悉社区的成年男子；现有材料无法确认其身份，部分证言未经核实，不排除熟人作案。",
        "uncertainty": "insufficient",
    }
    fixed = normalize_method_output(PROFILER, raw, citations=["ev_1", "ev_2"], locale="zh-CN")
    assert fixed["conclusion_level"] == "cannot_profile"
    assert fixed["method_basis"] == raw["summary"]
    assert "未" in fixed["limitations"] or "无法" in fixed["limitations"]
    assert fixed["alternative_explanations"]
    assert check_method_output(PROFILER, fixed) == ["missing_offender_profile"]
    assert missing_field_names(["missing_offender_profile", "conclusion_level_not_allowed"]) == ["offender_profile"]


def test_normalize_offender_profile_accepts_flat_strings_and_fills_basis():
    raw = {
        "summary": "画像线索",
        "uncertainty": "low",
        "conclusion_level": "无法画像",
        "offender_profile": {
            "sex_age": "成年男性，约 30—50 岁",
            "residence_transport": {
                "value": "熟悉社区，可能使用绿色 SUV",
                "basis": ["ev_9"],
                "falsifier": "车辆登记为他人",
            },
        },
    }
    fixed = normalize_method_output(PROFILER, raw, citations=["ev_1", "ev_2", "ev_3"])
    # 中文“无法画像”映射到 cannot_profile，而不是按低置信度抬成 trait_lead
    assert fixed["conclusion_level"] == "cannot_profile"
    profile = fixed["offender_profile"]
    assert profile["sex_age"]["value"].startswith("成年男性")
    assert profile["sex_age"]["basis"] == ["ev_1", "ev_2", "ev_3"]
    assert profile["residence_transport"]["basis"] == ["ev_9"]
    assert fixed["limitations"] and fixed["alternative_explanations"]
    assert check_method_output(PROFILER, fixed) == []
