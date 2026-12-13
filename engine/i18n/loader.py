from __future__ import annotations

import logging
from functools import lru_cache
from pathlib import Path
from typing import Any

from ..config import ROOT, load_yaml

log = logging.getLogger("detective.i18n")


@lru_cache(maxsize=None)
def load_pack_locale(kind: str, pack_id: str, locale: str) -> dict[str, Any]:
    """Load config copy by stable id, with analysis_lang -> en fallback.

    kind is one of roles, playbooks, jurisdictions. A fallback is logged and is
    treated as a defect by scripts/check_locales.py.
    """
    base = ROOT / "packs" / kind / pack_id / "locales" / f"{locale}.yaml"
    if not base.exists() and locale != "en":
        log.warning("locale_fallback kind=%s id=%s requested=%s fallback=en", kind, pack_id, locale)
        base = ROOT / "packs" / kind / pack_id / "locales" / "en.yaml"
    if not base.exists():
        return {}
    return load_yaml(base)


def load_role_locale(role_id: str, locale: str) -> dict[str, Any]:
    return load_pack_locale("roles", role_id, locale)


def load_playbook_locale(playbook_id: str, locale: str) -> dict[str, Any]:
    return load_pack_locale("playbooks", playbook_id, locale)


@lru_cache(maxsize=None)
def ui_locale(locale: str) -> dict[str, str]:
    path = ROOT / "apps" / "web" / "src" / "locales" / f"{locale}.json"
    if not path.exists():
        return {}
    import json
    # 前端语言文件可能被编辑器写成带 BOM 的 UTF-8，直接 utf-8 解析会抛 JSONDecodeError
    return json.loads(path.read_text(encoding="utf-8-sig"))
