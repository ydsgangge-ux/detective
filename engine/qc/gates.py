from __future__ import annotations

from typing import Any

from ..config import app_config


def check_gate(phase: str, case: dict, sources: list[dict], board: dict[str, list[dict]],
               profile: str | None = None) -> dict[str, Any]:
    """Exit gates from §5. Always return code + params, never UI sentences."""
    if phase == "P0":
        if not case.get("jurisdiction") or not case.get("perspective"):
            return _fail("case_card_incomplete", {"fields": ["jurisdiction", "perspective"]})
        return _ok()

    if phase == "P1":
        if not sources:
            if profile == "light":
                return _ok()
            return _fail("no_sources", {})
        missing = [s["id"] for s in sources if not s.get("type") or not s.get("reliability_grade")]
        if missing:
            return _fail("source_grade_missing", {"sources": missing})
        return _ok()

    if phase == "P2":
        evidence = board.get("evidence", [])
        if not evidence:
            if profile == "light":
                return _ok()
            return _fail("no_evidence", {})
        verified = sum(1 for e in evidence if e.get("verified"))
        rate = verified / len(evidence)
        threshold = float(app_config().get("pipeline", {}).get("quote_verification_threshold", 0.98))
        if rate < threshold:
            return _fail("quote_verification_rate_below_threshold", {"rate": round(rate, 4), "threshold": threshold})
        return _ok()

    if phase == "P3":
        ambiguous = [e for e in board.get("entities", []) if e.get("status") == "ambiguous"]
        if ambiguous and case.get("require_entity_confirmation"):
            return _fail("entity_merge_ambiguity", {"entities": [e["id"] for e in ambiguous]})
        return _ok()

    if phase == "P6":
        minimum = int(app_config().get("pipeline", {}).get("min_hypotheses", 3))
        if len(board.get("hypothesis", [])) < minimum:
            return _fail("insufficient_hypotheses", {"count": len(board.get("hypothesis", [])), "minimum": minimum})
        return _ok()

    if phase == "P7":
        disagreement = [c for c in board.get("matrix_cell", []) if c.get("disagreement")]
        if disagreement:
            return {"passed": True, "code": "disagreement_preserved", "params": {"cells": [c["id"] for c in disagreement]}}
        return _ok()

    if phase == "P8":
        # 轻咨询的 P8 是做通用质量管理评估师的质证与主责修订，不生成红队攻击条目
        if profile == "light":
            return _ok()
        attacks = board.get("attack", [])
        effective = [a for a in attacks if a.get("concrete_test")]
        if not effective:
            return _fail("no_concrete_red_team_attack", {})
        return _ok()

    if phase == "P10":
        unsupported = [
            c["id"] for c in board.get("claim", [])
            if c.get("kind") == "fact" and not c.get("supports")
        ]
        if unsupported:
            return _fail("uncited_conclusion", {"claims": unsupported})
        return _ok()

    return _ok()


def _ok() -> dict[str, Any]:
    return {"passed": True, "code": "ok", "params": {}}


def _fail(code: str, params: dict[str, Any]) -> dict[str, Any]:
    return {"passed": False, "code": code, "params": params}
