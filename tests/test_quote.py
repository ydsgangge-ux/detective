from engine.deterministic.quote import normalize_text, verify_quote


def test_exact_quote_verification():
    result = verify_quote("案发当晚我在公司加班", "张某称：案发当晚我在公司加班。", "zh-CN")
    assert result["verified"] is True
    assert result["method"] == "exact"


def test_normalized_quote_verification_ignores_width_punctuation_and_space():
    source = "张某称：２０２６年３月１日２１：００，在公司加班"
    quote = "2026年3月1日21:00 在公司加班"
    result = verify_quote(quote, source, "zh-CN")
    assert result["verified"] is True
    assert result["method"] in {"normalized", "fuzzy"}


def test_fuzzy_quote_uses_cjk_threshold():
    result = verify_quote("我在公司加班大概十点半离开", "我在公司加班大概十点离开", "zh-CN")
    assert result["verified"] is True
    assert result["method"] == "fuzzy"


def test_unrelated_quote_is_rejected():
    result = verify_quote("当天在车站见面", "张某称当晚一直在公司加班。", "zh-CN")
    assert result["verified"] is False


def test_normalization_preserves_original_semantics():
    assert normalize_text("，。！  ２０２６") == "2026"
