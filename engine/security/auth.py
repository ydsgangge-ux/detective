from __future__ import annotations

import os

from fastapi import Request

from ..errors import AppError


def require_api_key(request: Request) -> None:
    """Optional local API-key gate.

    When DETECTIVE_API_KEY is unset the app stays open for local development.
    When set, /api/* requests must send X-API-Key or Authorization: Bearer.
    """
    expected = os.getenv("DETECTIVE_API_KEY", "")
    if not expected:
        return
    if request.url.path in {"/api/health", "/docs", "/openapi.json"}:
        return
    supplied = request.headers.get("x-api-key", "")
    if not supplied:
        auth = request.headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            supplied = auth[7:]
    # 不再支持 ?api_key=，避免密钥随 URL 进入访问日志
    if supplied != expected:
        raise AppError("unauthorized", {"header": "X-API-Key"}, 401)
