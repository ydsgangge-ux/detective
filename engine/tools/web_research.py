from __future__ import annotations

"""联网检索与抓取（DeepSeek Search / Fetch API）。

凭证解析优先级：
1. 环境变量 DEEPSEEK_SEARCH_API_KEY / DEEPSEEK_API_KEY；
2. 运行时设置里的 seat_web_search（base_url / api_key）；
3. 当前主模型席位若本身指向 api.deepseek.com，则复用它的 key。
"""

import logging
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

import httpx

from .. import db

log = logging.getLogger("detective.tools.web_research")

DEFAULT_BASE = "https://api.deepseek.com"
_RETRY_STATUS = {408, 429, 500, 502, 503, 504}


def _web_override() -> dict:
    return db.get_seat_setting("seat_web_search") or db.get_seat_setting("web_search") or {}


def web_config() -> dict:
    override = _web_override()
    base = (
        str(override.get("base_url") or "").strip()
        or os.getenv("DEEPSEEK_SEARCH_BASE_URL", "").strip()
        or os.getenv("DETECTIVE_WEB_SEARCH_BASE_URL", "").strip()
        or DEFAULT_BASE
    ).rstrip("/")
    key = (
        os.getenv("DEEPSEEK_SEARCH_API_KEY", "").strip()
        or os.getenv("DEEPSEEK_API_KEY", "").strip()
        or str(override.get("api_key") or "").strip()
    )
    if not key:
        try:
            from ..runtime.roles import effective_seat

            for seat_id in ("seat_web_search", "seat_strong_a", "seat_expert_mid", "seat_extract"):
                seat = effective_seat(seat_id)
                if "api.deepseek.com" in str(seat.get("base_url") or "") and seat.get("api_key"):
                    key = seat["api_key"]
                    base = str(seat.get("base_url") or base).rstrip("/")
                    break
        except Exception:
            pass
    return {"base_url": base, "api_key": key, "available": bool(base and key)}


def web_available() -> bool:
    return bool(web_config().get("available"))


def _endpoint(base: str, name: str) -> str:
    base = base.rstrip("/")
    if base.endswith("/v1"):
        return f"{base}/tools/{name}"
    return f"{base}/v1/tools/{name}"


def _post(url: str, api_key: str, payload: dict, timeout: float = 40.0) -> dict:
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            with httpx.Client(timeout=timeout) as client:
                response = client.post(url, headers=headers, json=payload)
            if response.status_code in _RETRY_STATUS and attempt < 2:
                time.sleep(1.0 * (attempt + 1))
                continue
            response.raise_for_status()
            return response.json()
        except Exception as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(1.0 * (attempt + 1))
                continue
    raise RuntimeError(f"web_tool_failed: {last_error}")


def search_web(query: str, count: int = 5, need_content: bool = False,
               ori_question: str | None = None, timeout: float = 40.0) -> list[dict]:
    cfg = web_config()
    if not cfg["available"]:
        raise RuntimeError("web_credentials_missing")
    payload = {"query": query, "count": max(1, min(50, int(count))), "need_content": bool(need_content)}
    if ori_question:
        payload["ori_question"] = ori_question[:10000]
    data = _post(_endpoint(cfg["base_url"], "search"), cfg["api_key"], payload, timeout=timeout)
    return data.get("results") or []


def fetch_page(url: str, timeout: float = 40.0) -> dict:
    cfg = web_config()
    if not cfg["available"]:
        raise RuntimeError("web_credentials_missing")
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("invalid_url")
    data = _post(_endpoint(cfg["base_url"], "fetch"), cfg["api_key"], {"url": url}, timeout=timeout)
    return {"title": data.get("title") or "", "content": data.get("content") or ""}


def _extract_entities(case: dict) -> str:
    text = f"{case.get('title') or ''} {case.get('question') or ''}"
    cities = re.findall(r"([\u4e00-\u9fff]{2,4}(?:市|省|区|县))", text)
    city = cities[0] if cities else ""
    return city


def plan_queries(case: dict, locale: str = "zh-CN", max_queries: int = 4) -> list[dict]:
    """让资料员先按“官方/政策、成本行情、市场与竞争、风险案例”拆检索面。"""
    question = str(case.get("question") or case.get("title") or "").strip()
    city = _extract_entities(case)
    try:
        from ..runtime.roles import build_prompt, gateway, get_role

        role = get_role("web_research_librarian") or {}
        task = (
            "联网检索计划：先不要下结论。把用户问题拆成 3 至 5 条检索查询，"
            "必须覆盖：①官方政策/监管/许可与统计（优先 site:gov.cn）；②本地成本与租金行情（带年份与城市）；"
            "③市场竞争与需求数据（行业报告/本地媒体）；④风险与失败案例。"
            "查询词要具体可搜，不要用整句长问句。"
            '只输出 JSON：{"queries": [{"query": "…", "purpose": "官方政策"}]}，不要其他文字。'
        )
        prompt = build_prompt(
            "web_research_librarian", case, locale,
            {"question": question, "today": time.strftime("%Y-%m-%d")}, [], task,
        )
        invocation = gateway.invoke(role.get("model", {}).get("seat", "seat_expert_mid"),
                                    prompt, case_id=case.get("id"))
        result = invocation.get("result") if isinstance(invocation.get("result"), dict) else {}
        raw = result.get("queries")
        queries: list[dict] = []
        if isinstance(raw, list):
            for item in raw:
                if isinstance(item, str) and item.strip():
                    queries.append({"query": item.strip(), "purpose": ""})
                elif isinstance(item, dict):
                    q = str(item.get("query") or item.get("q") or "").strip()
                    if q:
                        queries.append({"query": q, "purpose": str(item.get("purpose") or "")})
        if queries:
            return queries[:max_queries]
    except Exception:
        log.exception("web_research_plan_failed")
    # 后备查询：不依赖模型，保证无计划输出时也能按固定检索面收集资料
    anchor = f"{city} {question}".strip()
    fallback = [
        {"query": f"{anchor} 政策 许可 监管 site:gov.cn", "purpose": "官方政策与许可"},
        {"query": f"{anchor} 成本 租金 价格 2025", "purpose": "本地成本行情"},
        {"query": f"{question} 市场 需求 行业报告 2025", "purpose": "市场与需求"},
        {"query": f"{question} 风险 失败 经验", "purpose": "风险与失败案例"},
    ]
    return fallback[:max_queries]


def _clean_excerpt(text: str, limit: int = 1200) -> str:
    compact = re.sub(r"\s+", " ", str(text or "")).strip()
    return compact[:limit]


def collect_research(case: dict, locale: str = "zh-CN", emit=None,
                     max_queries: int = 4, max_fetch: int = 3) -> list[dict]:
    """执行检索、抓取关键页面、生成可追溯的联网资料条目；失败时返回空列表。"""
    cfg = web_config()
    if not cfg["available"]:
        if emit:
            emit("web_research_skipped", {"reason": "web_credentials_missing"})
        return []
    question = str(case.get("question") or case.get("title") or "").strip()
    queries = plan_queries(case, locale, max_queries=max_queries)
    if emit:
        emit("web_research_started", {"queries": [q["query"] for q in queries]})

    def run_query(item: dict) -> list[dict]:
        try:
            results = search_web(item["query"], count=5, need_content=False, ori_question=question)
        except Exception as exc:
            log.warning("web_search_failed query=%s: %s", item["query"], exc)
            return []
        kept = []
        for rank, row in enumerate(results):
            score = float(row.get("rerank_score") or 0)
            authority = int(row.get("authority") if row.get("authority") is not None else -1)
            # 优先保留排序质量较高或权威性较高的结果，过滤低质噪声
            if score < 1.0 and authority < 2:
                continue
            kept.append({
                "query": item["query"],
                "purpose": item.get("purpose", ""),
                "rank": rank + 1,
                "title": str(row.get("title") or ""),
                "url": str(row.get("url") or ""),
                "summary": str(row.get("summary") or row.get("snippet") or ""),
                "snippet": str(row.get("snippet") or ""),
                "site_name": row.get("site_name"),
                "date": row.get("date"),
                "authority": authority,
                "rerank_score": score,
                "content": str(row.get("content") or ""),
            })
        return kept

    with ThreadPoolExecutor(max_workers=min(4, max(1, len(queries)))) as pool:
        batches = list(pool.map(run_query, queries))

    candidates: list[dict] = []
    seen: set[str] = set()
    for batch in batches:
        for row in sorted(batch, key=lambda r: (-(r.get("rerank_score") or 0), -(r.get("authority") or 0))):
            url = row.get("url") or ""
            if not url or url in seen:
                continue
            seen.add(url)
            candidates.append(row)

    # 抓取前几个最值得读的页面（权威性高/排序高/有官方域名字段）
    def is_official(url: str) -> bool:
        host = urlparse(url).hostname or ""
        return host.endswith(".gov.cn") or ".gov." in host or host.endswith(".edu.cn")

    fetch_targets = sorted(
        candidates,
        key=lambda r: (not is_official(r["url"]), -(r.get("authority") or 0), -(r.get("rerank_score") or 0)),
    )[:max_fetch]
    fetched: dict[str, dict] = {}
    for row in fetch_targets:
        try:
            page = fetch_page(row["url"])
            fetched[row["url"]] = page
        except Exception as exc:
            log.info("web_fetch_failed url=%s: %s", row["url"], exc)

    notes: list[dict] = []
    for row in candidates[:8]:
        page = fetched.get(row["url"]) or {}
        content = row.get("content") or page.get("content") or ""
        excerpt = _clean_excerpt(content or row.get("summary"), 1200)
        authority = row.get("authority")
        if is_official(row["url"]) or (authority is not None and authority >= 3) or row.get("rerank_score", 0) >= 1.5:
            confidence = "high"
        elif authority is not None and authority >= 2 or row.get("rerank_score", 0) >= 1.0:
            confidence = "medium"
        else:
            confidence = "low"
        notes.append({
            "id": f"web_{len(notes) + 1:02d}",
            "source_type": "web",
            "title": str(row.get("title") or page.get("title") or "")[:200],
            "url": row["url"],
            "site_name": row.get("site_name"),
            "date": row.get("date"),
            "authority": authority,
            "rerank_score": row.get("rerank_score"),
            "query": row.get("query", ""),
            "purpose": row.get("purpose", ""),
            "snippet": _clean_excerpt(row.get("snippet") or row.get("summary"), 300),
            "summary": _clean_excerpt(row.get("summary"), 600),
            "excerpt": excerpt,
            "fetched": row["url"] in fetched,
            "confidence": confidence,
            "is_official": is_official(row["url"]),
        })
    if emit:
        emit("web_research_done", {"notes": len(notes), "fetched": len(fetched)})
    return notes


def format_research_for_prompt(notes: list[dict], limit: int = 6) -> str:
    lines = []
    for note in notes[:limit]:
        date = f" {note.get('date')}" if note.get("date") else ""
        lines.append(
            f"- [{note.get('id')}] {note.get('title')} | {note.get('url')} | "
            f"权威:{note.get('authority')} 置信:{note.get('confidence')}{date}\n"
            f"  {_clean_excerpt(note.get('excerpt') or note.get('summary'), 400)}"
        )
    return "\n".join(lines)
