from __future__ import annotations

import re
from typing import Iterable

from ..config import app_config

PHONE_CN = re.compile(r"(?<!\d)(?:\+?86[- ]?)?1[3-9]\d{9}(?!\d)")
ID_CN = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")
EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
BANK_CARD = re.compile(r"(?<!\d)\d{16,19}(?!\d)")


def _mask(pattern: re.Pattern, text: str, prefix: str, mapping: dict[str, str]) -> str:
    counter = {"n": 0}

    def replace(match: re.Match) -> str:
        counter["n"] += 1
        token = f"[[{prefix}_{counter['n']}]]"
        mapping[token] = match.group(0)
        return token

    return pattern.sub(replace, text)


def redact_text(
    text: str,
    names: Iterable[str] | None = None,
    enabled: bool | None = None,
) -> tuple[str, dict[str, str]]:
    """Mask high-sensitivity identifiers before an external model/translation call.

    The mapping is returned so the caller can restore the model output. Original
    stored material is never modified.
    """
    config = app_config().get("security", {}).get("redaction", {})
    if enabled is None:
        enabled = bool(config.get("enabled", True))
    if not enabled or not text:
        return text, {}

    mapping: dict[str, str] = {}
    redacted = text
    if config.get("mask_phone", True):
        redacted = _mask(PHONE_CN, redacted, "PHONE", mapping)
    if config.get("mask_id_number", True):
        redacted = _mask(ID_CN, redacted, "ID", mapping)
    if config.get("mask_email", True):
        redacted = _mask(EMAIL, redacted, "EMAIL", mapping)
    if config.get("mask_bank_card", True):
        redacted = _mask(BANK_CARD, redacted, "CARD", mapping)

    # Party names are replaced last so shorter identifiers are not disturbed.
    for index, name in enumerate([n for n in (names or []) if n and len(n.strip()) >= 2], start=1):
        value = name.strip()
        if value in redacted:
            token = f"[[PERSON_{index}]]"
            mapping[token] = value
            redacted = redacted.replace(value, token)
    return redacted, mapping


def restore_text(text: str, mapping: dict[str, str]) -> str:
    restored = text
    for token, value in mapping.items():
        restored = restored.replace(token, value)
    return restored
