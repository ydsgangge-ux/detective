from engine.qc.method_gate import check_method_output

ROLE = {
    "id": "forensic_pathologist",
    "method_spec": {
        "conclusion_scale": ["cannot_conclude", "time_range", "cause_likely", "manner_likely"],
        "confidence_ceiling": "medium",
        "forbidden_inferences": ["person_identification", "exact_time_of_death"],
        "required_fields": ["method_basis", "conclusion_level", "limitations"],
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
