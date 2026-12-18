from engine.db import PostgresConnection
from engine.i18n.translate import translate_text
from engine.runtime.roles import gateway
from engine.security.limits import budget_status, consume_tokens
from engine.security.redaction import redact_text, restore_text


def test_postgres_placeholder_adapter():
    assert PostgresConnection._translate("SELECT * FROM cases WHERE id=?") == "SELECT * FROM cases WHERE id=%s"


def test_redaction_masks_and_restores_identifiers():
    text = "联系人 13800138000，身份证 110101199001011234，邮箱 a@example.com，张某"
    redacted, mapping = redact_text(text, names=["张某"])
    assert "13800138000" not in redacted
    assert "110101199001011234" not in redacted
    assert "a@example.com" not in redacted
    assert "张某" not in redacted
    assert restore_text(redacted, mapping) == text


def test_translate_provider_not_allowlisted_is_blocked(isolated_db, monkeypatch):
    monkeypatch.setenv("DETECTIVE_TRANSLATE_PROVIDER", "evil_provider")
    result = translate_text("测试文本", "zh-CN", "en", case_id="case_security")
    assert result["method"] == "blocked"
    assert "provider_not_allowlisted" in result["notes"]


def test_model_provider_not_allowlisted_falls_back(isolated_db, monkeypatch):
    monkeypatch.setenv("DETECTIVE_MODEL_PROVIDER", "evil_provider")
    result = gateway.invoke("seat_strong_a", "prompt", case_id="case_security")
    assert result["mode"] == "heuristic"
    assert result["note"] == "provider_not_allowlisted"


def test_budget_consumption_and_exceeded(isolated_db):
    first = consume_tokens("case_security", 10)
    assert first["used"] == 10
    second = consume_tokens("case_security", 300000)
    assert second["allowed"] is False
    assert budget_status("case_security")["used"] == 10
