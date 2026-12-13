from engine.i18n import ui_locale
from engine.legal import build_issues, load_rules, validate_rule_refs


def test_jurisdiction_rules_are_loaded():
    rules = load_rules("cn_criminal")
    assert "rule_interview_record" in rules
    assert rules["rule_interview_record"]["review_status"] if "review_status" in rules["rule_interview_record"] else True


def test_rule_validation_flags_missing_rule():
    result = validate_rule_refs("generic", ["rule_relevance", "rule_not_exists"])
    assert result["valid"] is False
    assert result["found"] == ["rule_relevance"]
    assert result["missing"] == ["rule_not_exists"]


def test_witness_source_generates_procedure_issue():
    case = {"jurisdiction": "generic", "analysis_lang": "zh-CN", "fact_only": False}
    board = {"evidence": [{"id": "ev_1", "source_id": "src_1"}]}
    sources = [{"id": "src_1", "type": "witness_statement"}]
    issues = build_issues(case, board, ui_locale("zh-CN"), sources)
    assert issues
    assert issues[0]["type"] == "procedure"
    assert issues[0]["rule_refs"] == ["rule_interview_record"]
    assert issues[0]["needs_human_verification"] is False


def test_fact_only_case_has_no_legal_issues():
    case = {"jurisdiction": "xx_unknown", "analysis_lang": "zh-CN", "fact_only": True}
    assert build_issues(case, {"evidence": []}, ui_locale("zh-CN"), []) == []
