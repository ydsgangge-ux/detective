import asyncio

from engine import db
from engine.ingest.parser import create_source
from engine.orchestrator import pipeline


def test_llm_hypotheses_are_used_when_structured_output_is_valid(isolated_db, monkeypatch):
    case = {
        "id": "case_llm", "title": "LLM 案卷", "question": "q",
        "jurisdiction": "generic", "analysis_lang": "zh-CN",
        "perspective": "investigation", "parties": ["张某"],
        "incident_date": "2026-01-01", "timezone": "Asia/Shanghai",
    }
    db.put_case(case)
    create_source(case["id"], "询问笔录", "witness_statement", "zh-CN",
                  "张某称2026年3月1日21:00在公司加班。", reliability_grade="B")
    counter = {"n": 0}

    def fake_invoke(seat, prompt, schema=None, case_id=None):
        if "hypothesis_generation" in prompt:
            counter["n"] += 1
            return {"mode": "llm", "seat": seat, "result": {"hypotheses": [{
                "title": f"LLM H {counter['n']}",
                "statement": "A testable alternative.",
                "untested_predictions": ["prediction"],
            }]}}
        if "rate every" in prompt:
            return {"mode": "llm", "seat": seat, "result": {"cells": []}}
        return {"mode": "llm", "seat": seat, "result": {
            "summary": "LLM opinion", "citations": [], "uncertainty": "medium",
        }}

    monkeypatch.setattr(pipeline.gateway, "is_llm_configured", lambda: True)
    monkeypatch.setattr(pipeline.gateway, "invoke", fake_invoke)

    async def run():
        record = pipeline.start_run(case["id"], "auto")
        for _ in range(300):
            await asyncio.sleep(0.02)
            current = db.get_run(record["id"])
            if current["status"] in {"done", "failed", "waiting"}:
                return current
        raise TimeoutError

    result = asyncio.run(run())
    assert result["status"] == "done", result.get("error")
    hypotheses = db.list_board(case["id"], "hypothesis")
    assert len(hypotheses) >= 3
    assert all(h.get("generated_by") == "llm" for h in hypotheses)
    assert all(h["title"].startswith("LLM H") for h in hypotheses)
