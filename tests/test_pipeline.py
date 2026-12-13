import asyncio

from engine import db
from engine.ingest.parser import create_source
from engine.orchestrator import pipeline


CASE = {
    "id": "case_test_001",
    "title": "模拟案卷",
    "question": "关键时段去向是否成立？",
    "jurisdiction": "generic",
    "analysis_lang": "zh-CN",
    "perspective": "investigation",
    "parties": ["张某"],
    "incident_date": "2026-01-01",
    "timezone": "Asia/Shanghai",
}

SOURCE_TEXT = (
    "张某称：2026年3月1日21:00左右我在公司加班，大概22:30离开。"
    "李某说当晚22:00在现场见到张某。"
)


def test_pipeline_produces_board_and_reports(isolated_db):
    db.put_case(CASE)
    create_source(CASE["id"], "询问笔录", "witness_statement", "zh-CN", SOURCE_TEXT, reliability_grade="B")

    async def run():
        run_record = pipeline.start_run(CASE["id"], "auto")
        for _ in range(200):
            await asyncio.sleep(0.02)
            current = db.get_run(run_record["id"])
            if current["status"] in ("done", "failed", "waiting"):
                return current
        raise AssertionError("pipeline did not finish")

    result = asyncio.run(run())
    assert result["status"] == "done", result.get("error")
    board = {}
    for record in db.list_board(CASE["id"]):
        board.setdefault(record["kind"], []).append(record)

    assert len(board["evidence"]) >= 1
    assert all(item["verified"] for item in board["evidence"])
    assert len(board["hypothesis"]) >= 3
    assert board["ach_stat"][0]["leading_hypothesis_id"]
    assert len(board["matrix_cell"]) >= 3
    assert len(board["gap"]) >= 1
    assert db.latest_report_version(CASE["id"]) == 1
    for fmt in ("md", "pdf", "docx"):
        content = db.get_report(CASE["id"], 1, fmt)
        assert content and len(content) > 100
