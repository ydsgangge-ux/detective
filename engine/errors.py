from __future__ import annotations

from typing import Any


class AppError(Exception):
    def __init__(self, code: str, params: dict[str, Any] | None = None, status: int = 400):
        super().__init__(code)
        self.code = code
        self.params = params or {}
        self.status = status

    def as_dict(self) -> dict[str, Any]:
        return {"error": {"code": self.code, "params": self.params}}


NOT_FOUND = "not_found"
INVALID_INPUT = "invalid_input"
QUOTE_NOT_FOUND = "quote_not_found"
GATE_FAILED = "gate_failed"
RUN_NOT_RUNNABLE = "run_not_runnable"
LOCALE_MISSING = "locale_missing"
JURISDICTION_UNSUPPORTED = "jurisdiction_unsupported"
REPORT_NOT_FOUND = "report_not_found"
