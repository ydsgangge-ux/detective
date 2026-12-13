from __future__ import annotations

import hashlib
import os
from typing import Any

import httpx

from .. import db
from ..config import app_config
from ..security.redaction import redact_text, restore_text


def _cache_key(text: str, from_lang: str, to_lang: str, glossary: list[dict] | None) -> str:
    raw = f"{from_lang}|{to_lang}|{text}|{glossary or []}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def translate_text(
    text: str,
    from_lang: str,
    to_lang: str,
    case_id: str | None = None,
    glossary: list[dict] | None = None,
) -> dict[str, Any]:
    """Translate reading-only copy. Never use the result for citation verification."""
    if from_lang == to_lang:
        return {"text": text, "method": "identity", "cached": False, "notes": []}

    key = _cache_key(text, from_lang, to_lang, glossary)
    cached = db.get_translation(key)
    if cached:
        return {
            "text": cached["translated_text"],
            "method": cached["method"],
            "cached": True,
            "notes": ["machine_translated"],
        }

    provider = os.getenv("DETECTIVE_TRANSLATE_PROVIDER", "").lower()
    api_key = os.getenv("DETECTIVE_TRANSLATE_API_KEY", "")
    base_url = os.getenv("DETECTIVE_TRANSLATE_BASE_URL", "")
    model = os.getenv("DETECTIVE_TRANSLATE_MODEL", "")
    allowlist = app_config().get("security", {}).get("translate_provider_allowlist", [])
    if provider and provider not in allowlist:
        db.audit(case_id, "translation_service", "provider_blocked", {"provider": provider})
        return {
            "text": text,
            "method": "blocked",
            "cached": False,
            "notes": ["provider_not_allowlisted", "showing_original"],
        }

    if provider == "openai_compatible" and api_key and base_url and model:
        glossary_text = "\n".join(
            f"{t['source']} = {t['target']} ({t.get('equivalence', 'approximate')})"
            for t in (glossary or [])
        )
        case = db.get_case(case_id) if case_id else None
        safe_text, mapping = redact_text(text, names=(case or {}).get("parties", []))
        prompt = (
            f"Translate the following text from {from_lang} to {to_lang}. "
            "Keep legal terms aligned with this glossary. "
            "Mark unofficial translations. Return only the translation.\n\n"
            f"GLOSSARY:\n{glossary_text}\n\nTEXT:\n{safe_text}"
        )
        with httpx.Client(timeout=30) as client:
            response = client.post(
                f"{base_url.rstrip('/')}/chat/completions",
                headers={"Authorization": f"Bearer {api_key}"},
                json={"model": model, "messages": [{"role": "user", "content": prompt}], "temperature": 0},
            )
            response.raise_for_status()
            translated = response.json()["choices"][0]["message"]["content"].strip()
        translated = restore_text(translated, mapping)
        method = "machine"
        notes = ["machine_translated", "unofficial_translation"]
    else:
        # No external translation provider: keep the original visible instead of
        # inventing a translation. Citation verification is unaffected.
        translated = text
        method = "unavailable"
        notes = ["translation_unavailable", "showing_original"]

    record = {
        "cache_key": key,
        "source_lang": from_lang,
        "target_lang": to_lang,
        "source_text": text,
        "translated_text": translated,
        "method": method,
    }
    db.put_translation(record)
    db.audit(case_id, "translation_service", "translate", record)
    return {"text": translated, "method": method, "cached": False, "notes": notes}
