from fastapi.testclient import TestClient

from apps.api.main import app


def test_api_case_source_run_report(isolated_db):
    with TestClient(app) as client:
        assert client.get("/api/health").json()["status"] == "ok"

        case = client.post("/api/cases", json={
            "title": "API 案卷",
            "question": "证据是否足以区分假设？",
            "jurisdiction": "generic",
            "analysis_lang": "zh-CN",
            "perspective": "investigation",
            "parties": ["张某"],
        }).json()
        case_id = case["id"]

        source = client.post(f"/api/cases/{case_id}/sources", json={
            "title": "询问笔录",
            "type": "witness_statement",
            "lang": "zh-CN",
            "content": "张某称：2026年3月1日21:00左右我在公司加班，大概22:30离开。",
            "reliability_grade": "B",
        }).json()
        assert source["integrity"]["hash"].startswith("sha256:")

        run = client.post(f"/api/cases/{case_id}/runs", json={"mode": "auto"}).json()
        assert run["status"] == "running"

        for _ in range(200):
            latest = client.get(f"/api/cases/{case_id}/runs/latest").json()
            if latest["status"] in ("done", "failed"):
                break
        assert latest["status"] == "done", latest.get("error")

        board = client.get(f"/api/cases/{case_id}/board").json()
        assert board["report_version"] == 1
        assert len(board["board"]["evidence"]) >= 1

        events = client.get(f"/api/cases/{case_id}/runs/{run['id']}/events").text
        assert "phase_start" in events
        assert "gate" in events

        response = client.get(f"/api/cases/{case_id}/report?format=md")
        assert response.status_code == 200
        assert "案件分析报告" in response.text
