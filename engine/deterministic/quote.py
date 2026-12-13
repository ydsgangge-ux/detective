from __future__ import annotations

import difflib
import re
import unicodedata
from typing import Any

from ..config import app_config

# Matching-only simplifications. Original text is never rewritten in storage.
TRAD_TO_SIMP = {
    "發": "发", "現": "现", "場": "场", "時": "时", "間": "间", "關": "关",
    "證": "证", "據": "据", "調": "调", "錄": "录", "訊": "讯", "問": "问",
    "筆": "笔", "室": "室", "後": "后", "的前": "的前", "來": "来", "去": "去",
    "說": "说", "對": "对", "應": "应", "實際": "实际", "車": "车", "馬": "马",
    "會": "会", "員": "员", "個": "个", "為": "为", "與": "与", "從": "从",
}
CN_DIGITS = {
    "零": "0", "〇": "0", "一": "1", "二": "2", "两": "2", "三": "3", "四": "4",
    "五": "5", "六": "6", "七": "7", "八": "8", "九": "9",
    "壹": "1", "贰": "2", "貳": "2", "叁": "3", "參": "3", "肆": "4", "伍": "5",
    "陆": "6", "陸": "6", "柒": "7", "捌": "8", "玖": "9",
}
PUNCT_TO_SPACE = re.compile(r"[，。！？；：、,.!?;:：\u201c\u201d\u2018\u2019\"'（）()《》<>\[\]【】—\-–—_/\\|]+")


def normalize_text(text: str, lang: str = "") -> str:
    """Normalize for matching only; never used as stored evidence text."""
    if not text:
        return ""
    value = unicodedata.normalize("NFKC", text).lower()
    for trad, simp in TRAD_TO_SIMP.items():
        value = value.replace(trad, simp)
    # Normalize runs of Chinese numerals such as 二〇二六 -> 2026.
    value = re.sub(
        r"[零〇一二两三四五六七八九壹贰貳叁參肆伍陆陸柒捌玖]{2,8}",
        lambda m: "".join(CN_DIGITS.get(ch, ch) for ch in m.group(0)),
        value,
    )
    value = PUNCT_TO_SPACE.sub(" ", value)
    value = re.sub(r"\s+", "", value)
    return value


def _ratio(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def verify_quote(
    quote: str,
    source_text: str,
    quote_lang: str = "",
    policy: dict | None = None,
) -> dict[str, Any]:
    """Exact -> normalized -> fuzzy quote verification against the ORIGINAL text.

    Translations are deliberately not accepted as input; verification always
    happens on `Source` original text (§13.1 / §3A.6).
    """
    policy = policy or app_config().get("quote_verification", {})
    result: dict[str, Any] = {
        "verified": False, "method": "none", "score": 0.0,
        "matched_text": None, "normalized_quote": normalize_text(quote, quote_lang),
    }
    if not quote or not source_text:
        return result

    if policy.get("exact", True) and quote in source_text:
        return {**result, "verified": True, "method": "exact", "score": 1.0, "matched_text": quote}

    nq = result["normalized_quote"]
    ns = normalize_text(source_text, quote_lang)
    if policy.get("normalized", True) and nq and nq in ns:
        idx = ns.index(nq)
        return {**result, "verified": True, "method": "normalized", "score": 0.99,
                "matched_text": source_text[max(0, idx - len(quote)): idx + len(quote) + 1]}

    if policy.get("fuzzy", True) and nq:
        threshold = (
            policy.get("min_fuzzy_ratio_zh", 0.82)
            if _is_cjk(quote_lang) or _contains_cjk(quote)
            else policy.get("min_fuzzy_ratio_en", 0.86)
        )
        window = max(len(nq), 8)
        step = max(1, window // 2)
        best_score, best_pos = 0.0, 0
        for pos in range(0, max(1, len(ns) - window + 1), step):
            candidate = ns[pos:pos + window]
            score = _ratio(nq, candidate)
            if score > best_score:
                best_score, best_pos = score, pos
        if best_score >= threshold:
            return {**result, "verified": True, "method": "fuzzy", "score": round(best_score, 4),
                    "matched_text": ns[best_pos:best_pos + len(nq)]}
        result["score"] = round(best_score, 4)

    return result


def _contains_cjk(text: str) -> bool:
    return bool(re.search(r"[\u3400-\u9fff]", text))


def _is_cjk(lang: str) -> bool:
    return lang.lower().startswith("zh") or lang.lower().startswith("ja") or lang.lower().startswith("ko")
