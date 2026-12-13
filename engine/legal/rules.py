from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from ..config import ROOT, app_config, load_yaml


@lru_cache(maxsize=None)
def load_rules(jurisdiction: str) -> dict[str, dict]:
    path = ROOT / "packs" / "jurisdictions" / jurisdiction / "legal_corpus" / "rules.yaml"
    if not path.exists():
        path = ROOT / "packs" / "jurisdictions" / "generic" / "legal_corpus" / "rules.yaml"
    if not path.exists():
        return {}
    data = load_yaml(path)
    return {rule["id"]: rule for rule in data.get("rules", [])}


def get_rule(jurisdiction: str, rule_id: str) -> dict | None:
    return load_rules(jurisdiction).get(rule_id)


def validate_rule_refs(jurisdiction: str, rule_ids: list[str]) -> dict:
    rules = load_rules(jurisdiction)
    found = [rid for rid in rule_ids if rid in rules]
    missing = [rid for rid in rule_ids if rid not in rules]
    return {"valid": not missing, "found": found, "missing": missing}


def supported_jurisdiction(jurisdiction: str) -> bool:
    return jurisdiction in app_config().get("supported_jurisdictions", [])
