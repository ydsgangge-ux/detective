from __future__ import annotations

from .. import db
from ..config import app_config
from ..errors import AppError


def estimate_tokens(text: str) -> int:
    # Conservative rough estimate; no tokenizer dependency.
    return max(1, len(text) // 2)


def check_rate_limit(case_id: str) -> None:
    limit = int(app_config().get("pipeline", {}).get("rate_limit_runs_per_minute", 10))
    used = db.count_recent_audit(case_id, "run_started", 60)
    if used >= limit:
        raise AppError("rate_limited", {"limit": limit, "window_seconds": 60}, 429)


def budget_status(case_id: str) -> dict:
    config = app_config().get("budget", {})
    maximum = int(config.get("max_tokens_per_case", 200000))
    used = db.get_budget(case_id)["tokens_used"]
    pct = round((used / maximum) * 100, 1) if maximum else 0.0
    return {
        "used": used,
        "max": maximum,
        "pct": pct,
        "warn_at_pct": int(config.get("warn_at_pct", 80)),
        "exceeded": used >= maximum,
    }


def consume_tokens(case_id: str, tokens: int) -> dict:
    status = budget_status(case_id)
    allowed = status["used"] + tokens <= status["max"]
    if allowed:
        db.add_tokens(case_id, tokens)
        status = budget_status(case_id)
    status["allowed"] = allowed
    status["requested"] = tokens
    return status
