import io

from fastapi.testclient import TestClient
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from apps.api.main import app


def _create_case(client: TestClient, title: str = "扩展 API 案卷"):
    return client.post("/api/cases", json={
        "title": title,
        "question": "关键时段去向是否成立？",
        "jurisdiction": "generic",
        "analysis_lang": "zh-CN",
        "perspective": "investigation",
        "parties": ["张某"],
    }).json()


def _add_text_source(client: TestClient, case_id: str):
    return client.post(f"/api/cases/{case_id}/sources", json={
        "title": "询问笔录",
        "type": "witness_statement",
        "lang": "zh-CN",
        "content": "张某称：2026年3月1日21:00左右我在公司加班，大概22:30离开。李某说当晚22:00在现场见到张某。",
        "reliability_grade": "B",
    })


def _wait_done(client: TestClient, case_id: str):
    for _ in range(300):
        run = client.get(f"/api/cases/{case_id}/runs/latest").json()
        if run and run["status"] in ("done", "failed", "waiting"):
            return run
    return run


def test_validation_error_uses_code_and_params(isolated_db):
    with TestClient(app) as client:
        response = client.post("/api/cases", json={})
        assert response.status_code == 422
        body = response.json()
        assert body["error"]["code"] == "invalid_input"
        assert body["error"]["params"]["errors"]


def test_upload_text_and_pdf(isolated_db):
    with TestClient(app) as client:
        case = _create_case(client, "上传测试")
        text = client.post(
            f"/api/cases/{case['id']}/sources/upload",
            files={"file": ("statement.txt", "张某称2026年3月1日21:00在公司加班。".encode("utf-8"), "text/plain")},
            data={"title": "文本材料", "type": "witness_statement", "lang": "zh-CN", "reliability_grade": "B"},
        )
        assert text.status_code == 200, text.text
        assert "content" in text.json()

        buffer = io.BytesIO()
        pdf = canvas.Canvas(buffer, pagesize=A4)
        pdf.drawString(72, 720, "Zhang said he was at the office at 21:00 on 2026-03-01.")
        pdf.save()
        pdf_response = client.post(
            f"/api/cases/{case['id']}/sources/upload",
            files={"file": ("statement.pdf", buffer.getvalue(), "application/pdf")},
            data={"title": "PDF 材料", "type": "witness_statement", "lang": "en", "reliability_grade": "C"},
        )
        assert pdf_response.status_code == 200, pdf_response.text
        assert "office" in pdf_response.json()["content"]


def test_pause_rejects_finished_run(isolated_db):
    with TestClient(app) as client:
        case = _create_case(client, "暂停测试")
        _add_text_source(client, case["id"])
        run = client.post(f"/api/cases/{case['id']}/runs", json={"mode": "auto"}).json()
        done = _wait_done(client, case["id"])
        assert done["status"] == "done"
        response = client.post(f"/api/cases/{case['id']}/runs/{run['id']}/pause")
        assert response.status_code == 400
        assert response.json()["error"]["code"] == "run_not_runnable"


def test_report_requires_confirmation_then_exports(isolated_db):
    with TestClient(app) as client:
        case = _create_case(client, "报告确认测试")
        _add_text_source(client, case["id"])
        client.post(f"/api/cases/{case['id']}/runs", json={"mode": "auto"})
        done = _wait_done(client, case["id"])
        assert done["status"] == "done"
        board = client.get(f"/api/cases/{case['id']}/board").json()
        version = board["report_version"]
        denied = client.get(f"/api/cases/{case['id']}/report?format=pdf&version={version}")
        assert denied.status_code == 403
        assert denied.json()["error"]["code"] == "human_confirmation_required"
        confirmed = client.post(f"/api/cases/{case['id']}/report/confirm?version={version}")
        assert confirmed.status_code == 200
        exported = client.get(f"/api/cases/{case['id']}/report?format=pdf&version={version}")
        assert exported.status_code == 200
        assert exported.content.startswith(b"%PDF")


def test_issue_endpoints_and_rules(isolated_db):
    with TestClient(app) as client:
        case = _create_case(client, "争点测试")
        _add_text_source(client, case["id"])
        client.post(f"/api/cases/{case['id']}/runs", json={"mode": "auto"})
        _wait_done(client, case["id"])
        issues = client.get(f"/api/cases/{case['id']}/issues").json()["items"]
        assert issues
        created = client.post(f"/api/cases/{case['id']}/issues", json={
            "type": "admissibility",
            "question": "该证据的保管链是否完整？",
            "rule_refs": ["rule_custody_chain", "rule_not_exists"],
            "related_evidence": [issues[0]["related_evidence"][0]],
            "risk_level": "high",
            "lang": "zh-CN",
        })
        assert created.status_code == 200
        body = created.json()
        assert body["rule_refs"] == ["rule_custody_chain"]
        assert body["needs_human_verification"] is True
        patched = client.patch(f"/api/cases/{case['id']}/issues/{body['id']}", json={"status": "resolved"})
        assert patched.status_code == 200
        assert patched.json()["status"] == "resolved"
        rules = client.get("/api/jurisdictions/generic/rules")
        assert rules.status_code == 200
        assert any(rule["id"] == "rule_custody_chain" for rule in rules.json()["items"])


def test_unknown_jurisdiction_degrades_to_fact_only(isolated_db):
    with TestClient(app) as client:
        case = client.post("/api/cases", json={
            "title": "未知辖区", "jurisdiction": "xx_unknown",
            "analysis_lang": "zh-CN", "perspective": "investigation",
        }).json()
        assert case["jurisdiction_supported"] is False
        assert case["fact_only"] is True
        client.post(f"/api/cases/{case['id']}/sources", json={
            "title": "材料", "type": "witness_statement", "lang": "zh-CN",
            "content": "张某称2026年3月1日21:00在公司加班。",
        })
        client.post(f"/api/cases/{case['id']}/runs", json={"mode": "auto"})
        done = _wait_done(client, case["id"])
        assert done["status"] == "done"
        assert client.get(f"/api/cases/{case['id']}/issues").json()["items"] == []


def test_api_key_gate(isolated_db, monkeypatch):
    monkeypatch.setenv("DETECTIVE_API_KEY", "secret-test-key")
    with TestClient(app) as client:
        denied = client.get("/api/cases")
        assert denied.status_code == 401
        allowed = client.get("/api/cases", headers={"X-API-Key": "secret-test-key"})
        assert allowed.status_code == 200
