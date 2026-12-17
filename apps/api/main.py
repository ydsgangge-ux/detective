from __future__ import annotations

import asyncio
import json
import os
import re
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

import httpx

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from engine import db
from engine.audio import tts
from engine.config import ROOT, app_config, provider_catalog
from engine.errors import AppError, NOT_FOUND, INVALID_INPUT
from engine.i18n import translate_text
from engine.ingest.files import UnsupportedFileType, extract_text_from_bytes
from engine.ingest.parser import SOURCE_TYPES, create_source
from engine.legal import load_rules, validate_rule_refs
from engine.orchestrator import pipeline
from engine.orchestrator.squad import recommend_squad, recommend_roles
from engine.runtime.roles import (
    _all_role_structures, effective_seat, gateway, get_role, list_playbooks, list_roles,
    list_squads, localized_role, seat_records,
)
from engine.security.auth import require_api_key
from engine.security.limits import budget_status, check_rate_limit

WEB_DIST = ROOT / "apps" / "web" / "dist"


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    yield


app = FastAPI(title="Detective API", version="0.1.0", lifespan=lifespan)
# 跨域来源可配置；鉴权走请求头而不是 Cookie，所以不开放 credentials
_cors_origins = [item.strip() for item in os.getenv("DETECTIVE_CORS_ORIGINS", "*").split(",") if item.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins or ["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(AppError)
async def app_error_handler(request: Request, exc: AppError):
    return JSONResponse(status_code=exc.status, content=exc.as_dict())


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    errors = []
    for item in exc.errors():
        errors.append({
            "loc": [str(part) for part in item.get("loc", [])],
            "type": item.get("type", "validation_error"),
            "msg": item.get("msg", ""),
        })
    return JSONResponse(status_code=422, content={
        "error": {"code": "invalid_input", "params": {"errors": errors}}
    })


@app.middleware("http")
async def api_key_middleware(request: Request, call_next):
    if request.url.path.startswith("/api/"):
        try:
            require_api_key(request)
        except AppError as exc:
            return JSONResponse(status_code=exc.status, content=exc.as_dict())
    return await call_next(request)


# ---------------------------------------------------------------------------
# schemas
# ---------------------------------------------------------------------------


class CaseCreate(BaseModel):
    title: str = Field(min_length=1)
    question: str = ""
    jurisdiction: str = "generic"
    analysis_lang: str = "zh-CN"
    ui_locale: str = "zh-CN"
    perspective: str = "investigation"
    confidentiality: str = "internal"
    parties: list[str] = Field(default_factory=list)
    incident_date: str = "2026-01-01"
    timezone: str = "Asia/Shanghai"
    require_entity_confirmation: bool = False
    source_langs: list[str] = Field(default_factory=list)
    report_langs: list[str] = Field(default_factory=list)


class SourceCreate(BaseModel):
    title: str
    type: str = "document"
    lang: str = "zh-CN"
    content: str
    origin: str = "user_provided"
    custodian: str = ""
    reliability_grade: str = "C"
    obtained_at: str | None = None
    ocr_langs: list[str] = Field(default_factory=list)


class IssueCreate(BaseModel):
    type: Literal["admissibility", "element_of_offense", "procedure", "sentencing", "civil_liability"]
    question: str
    rule_refs: list[str] = Field(default_factory=list)
    related_evidence: list[str] = Field(default_factory=list)
    pro_arguments: list[str] = Field(default_factory=list)
    con_arguments: list[str] = Field(default_factory=list)
    risk_level: Literal["high", "medium", "low"] = "medium"
    lang: str = "zh-CN"


class IssueUpdate(BaseModel):
    status: Literal["open", "resolved", "rejected"] | None = None
    pro_arguments: list[str] | None = None
    con_arguments: list[str] | None = None
    risk_level: Literal["high", "medium", "low"] | None = None


class TranslationRequest(BaseModel):
    kind: Literal["evidence", "claim", "hypothesis", "opinion", "issue", "gap", "attack"]
    record_id: str
    field: str = "quote"
    to_lang: str = "en"


class RunCreate(BaseModel):
    mode: Literal["auto", "collab"] = "auto"
    role_ids: list[str] | None = None
    web_research: bool | None = None


class UserInput(BaseModel):
    kind: Literal["material", "assertion", "hypothesis", "question", "directive", "veto"]
    text: str = ""
    title: str | None = None
    target_id: str | None = None
    lang: str = "zh-CN"
    reliability_grade: str = "E"
    # @某人 时定向回答；没有 @ 时后端交给最后一位发言者
    target_role: str | None = None
    # 引用某条发言原文，便于追问时指代清楚
    reply_to: str | None = None


class RoleOverride(BaseModel):
    patch: dict[str, Any]


class SeatUpdate(BaseModel):
    provider: Literal["heuristic", "openai_compatible", "anthropic"] | None = None
    label: str | None = None
    model: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    temperature: float | None = Field(default=None, ge=0, le=2)
    max_tokens: int | None = Field(default=None, ge=16, le=32768)


# ---------------------------------------------------------------------------
# health and config
# ---------------------------------------------------------------------------


@app.get("/api/health")
def health():
    return {"status": "ok", "version": "0.1.0", "storage": db.backend_name()}


class TtsRequest(BaseModel):
    text: str
    voice: str | None = None
    style: str | None = None


@app.get("/api/tts/voices")
def tts_voices():
    return {"items": tts.VOICES, "sample_rate": tts.SAMPLE_RATE}


@app.post("/api/tts/stream")
def tts_stream(payload: TtsRequest):
    """按句返回 24kHz PCM16 流，前端用 AudioContext 边收边播。"""
    if not payload.text.strip():
        raise AppError(INVALID_INPUT, {"field": "text", "reason": "empty"}, 400)
    stream = tts.stream_pcm(payload.text, payload.voice, payload.style)
    try:
        first = next(stream)
    except StopIteration:
        return Response(status_code=204)
    except tts.TtsUnavailable as exc:
        raise AppError(INVALID_INPUT, {"reason": str(exc)}, 503)

    def body():
        yield first
        try:
            yield from stream
        except tts.TtsUnavailable:
            return

    return StreamingResponse(
        body(),
        media_type="audio/pcm",
        headers={"X-Sample-Rate": str(tts.SAMPLE_RATE), "Cache-Control": "no-store"},
    )


@app.get("/api/config")
def config():
    return {
        "supported_locales": app_config()["supported_locales"],
        "supported_jurisdictions": app_config()["supported_jurisdictions"],
        "source_types": SOURCE_TYPES,
        "model_mode": "llm_configured" if gateway.is_llm_configured() else "heuristic",
        "auth_required": bool(os.getenv("DETECTIVE_API_KEY")),
        "disclaimers": [
            "analysis_not_verdict", "human_review_required", "not_legal_advice",
        ],
        "budget": app_config().get("budget", {}),
        "report_confirmation_required": bool(
            app_config().get("security", {}).get("require_human_confirm_for_export", True)
        ),
    }


@app.get("/api/locales/{locale}")
def locale_bundle(locale: str):
    from engine.i18n import ui_locale
    bundle = ui_locale(locale)
    if not bundle:
        raise AppError(NOT_FOUND, {"resource": f"locale/{locale}"}, 404)
    return bundle


# ---------------------------------------------------------------------------
# cases and sources
# ---------------------------------------------------------------------------


@app.post("/api/cases")
def create_case(payload: CaseCreate):
    supported = payload.jurisdiction in app_config().get("supported_jurisdictions", [])
    data = payload.model_dump()
    data["source_langs"] = data.get("source_langs") or [payload.analysis_lang]
    data["report_langs"] = data.get("report_langs") or [payload.analysis_lang]
    data["jurisdiction_supported"] = supported
    data["fact_only"] = not supported
    case = {
        "id": "case_" + uuid.uuid4().hex[:10],
        **data,
        "created_at": db.utcnow(),
        "updated_at": db.utcnow(),
    }
    db.put_case(case)
    db.audit(case["id"], "user", "case_created", {
        "id": case["id"], "jurisdiction": case["jurisdiction"],
        "jurisdiction_supported": supported,
    })
    return case


@app.get("/api/cases")
def get_cases():
    return {"items": db.list_cases()}


@app.get("/api/cases/{case_id}")
def get_case(case_id: str):
    case = db.get_case(case_id)
    if not case:
        raise AppError(NOT_FOUND, {"resource": f"case/{case_id}"}, 404)
    return case


@app.post("/api/cases/{case_id}/sources")
def add_source(case_id: str, payload: SourceCreate):
    if not db.get_case(case_id):
        raise AppError(NOT_FOUND, {"resource": f"case/{case_id}"}, 404)
    source = create_source(
        case_id=case_id,
        title=payload.title,
        source_type=payload.type,
        lang=payload.lang,
        content=payload.content,
        origin=payload.origin,
        custodian=payload.custodian,
        reliability_grade=payload.reliability_grade,
        obtained_at=payload.obtained_at,
        ocr_langs=payload.ocr_langs or [payload.lang],
    )
    _record_source_lang(case_id, payload.lang, payload.ocr_langs)
    db.audit(case_id, "user", "source_added", {"source_id": source["id"], "hash": source["integrity"]["hash"]})
    return source


def _wants_report_refresh(text: str) -> bool:
    """判断这次追问是不是"结合我补充的内容重新出一份报告"。"""
    if "报告" not in text and "简报" not in text:
        return False
    return any(word in text for word in ("重新", "重出", "更新", "再出", "结合", "重写", "补充后"))


def _record_source_lang(case_id: str, lang: str, ocr_langs: list[str] | None = None) -> None:
    case = db.get_case(case_id)
    if not case:
        return
    langs = list(dict.fromkeys([*(case.get("source_langs") or []), lang]))
    ocr = list(dict.fromkeys([*(case.get("ocr_langs") or []), *(ocr_langs or [lang])]))
    case["source_langs"] = langs
    case["ocr_langs"] = ocr
    case["updated_at"] = db.utcnow()
    db.put_case(case)


@app.post("/api/cases/{case_id}/sources/upload")
async def upload_source(
    case_id: str,
    file: UploadFile = File(...),
    title: str = Form(""),
    type: str = Form("document"),
    lang: str = Form("zh-CN"),
    reliability_grade: str = Form("C"),
    origin: str = Form("user_provided"),
):
    if not db.get_case(case_id):
        raise AppError(NOT_FOUND, {"resource": f"case/{case_id}"}, 404)
    # 限制上传体积，避免公网部署时被大文件占满内存
    limit = int(os.getenv("DETECTIVE_MAX_UPLOAD_MB", "20")) * 1024 * 1024
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise AppError("payload_too_large", {"limit_mb": limit // 1024 // 1024}, 413)
    try:
        content = extract_text_from_bytes(file.filename or "", data)
    except UnsupportedFileType as exc:
        raise AppError("unsupported_file_type", {"filename": file.filename, "suffix": str(exc)}) from exc
    if not content.strip():
        raise AppError("empty_document", {"filename": file.filename})
    source = create_source(
        case_id=case_id,
        title=title or (file.filename or "uploaded_source"),
        source_type=type,
        lang=lang,
        content=content,
        origin=origin,
        reliability_grade=reliability_grade,
        ocr_langs=[lang],
    )
    _record_source_lang(case_id, lang, [lang])
    db.audit(case_id, "user", "source_uploaded", {
        "source_id": source["id"], "filename": file.filename,
        "hash": source["integrity"]["hash"],
    })
    return source


@app.get("/api/cases/{case_id}/sources")
def get_sources(case_id: str):
    return {"items": db.list_sources(case_id)}


@app.get("/api/cases/{case_id}/board")
def get_board(case_id: str):
    case = db.get_case(case_id)
    if not case:
        raise AppError(NOT_FOUND, {"resource": f"case/{case_id}"}, 404)
    records = db.list_board(case_id)
    grouped: dict[str, list[dict]] = {}
    for record in records:
        grouped.setdefault(record.get("kind", "misc"), []).append(record)
    return {
        "case": case,
        "sources": db.list_sources(case_id),
        "runs": db.list_runs(case_id),
        "board": grouped,
        "report_version": db.latest_report_version(case_id),
        "report_versions": db.list_report_versions(case_id),
        "budget": budget_status(case_id),
    }


@app.post("/api/cases/{case_id}/entities/merge")
def merge_entities(case_id: str, payload: dict):
    primary_id = payload.get("primary_id")
    duplicate_ids = payload.get("duplicate_ids", [])
    if not primary_id or not duplicate_ids:
        raise AppError(INVALID_INPUT, {"field": "primary_id/duplicate_ids"})
    primary = db.get_board_record(case_id, "entity", primary_id)
    if not primary:
        raise AppError(NOT_FOUND, {"resource": f"entity/{primary_id}"}, 404)
    for duplicate_id in duplicate_ids:
        duplicate = db.get_board_record(case_id, "entity", duplicate_id)
        if duplicate:
            for name in duplicate.get("names", []):
                if all(n.get("value") != name.get("value") for n in primary.get("names", [])):
                    primary.setdefault("aliases", []).append(name)
            primary["evidence_ids"] = list(dict.fromkeys(
                primary.get("evidence_ids", []) + duplicate.get("evidence_ids", [])
            ))
            db.upsert_board(case_id, "entity", {**duplicate, "status": "merged_into", "merged_into": primary_id})
    primary["status"] = "confirmed"
    stored = db.upsert_board(case_id, "entity", primary)
    db.audit(case_id, "user", "entity_merged", {"primary": primary_id, "duplicates": duplicate_ids})
    return stored


@app.post("/api/cases/{case_id}/notes")
def add_note(case_id: str, payload: UserInput):
    note = {
        "id": "note_" + uuid.uuid4().hex[:10],
        "text": payload.text,
        "kind": payload.kind,
        "source_code": "user_assertion" if payload.kind == "assertion" else payload.kind,
        "reliability_grade": payload.reliability_grade,
        "lang": payload.lang,
    }
    stored = db.upsert_board(case_id, "note", note)
    db.audit(case_id, "user", "note_added", {"id": stored["id"], "kind": payload.kind})
    return stored


# ---------------------------------------------------------------------------
# legal issues
# ---------------------------------------------------------------------------


@app.get("/api/cases/{case_id}/issues")
def get_issues(case_id: str):
    if not db.get_case(case_id):
        raise AppError(NOT_FOUND, {"resource": f"case/{case_id}"}, 404)
    return {"items": db.list_board(case_id, "issue")}


@app.post("/api/cases/{case_id}/issues")
def create_issue(case_id: str, payload: IssueCreate):
    case = db.get_case(case_id)
    if not case:
        raise AppError(NOT_FOUND, {"resource": f"case/{case_id}"}, 404)
    validation = validate_rule_refs(case.get("jurisdiction", "generic"), payload.rule_refs)
    issue = {
        "id": "iss_" + uuid.uuid4().hex[:10],
        **payload.model_dump(),
        "rule_refs": validation["found"],
        "rule_validation": validation,
        "needs_human_verification": not validation["valid"],
        "status": "open",
        "translations": {},
        "created_by": "user",
    }
    stored = db.upsert_board(case_id, "issue", issue)
    db.audit(case_id, "user", "issue_created", {"issue_id": stored["id"], "rule_refs": payload.rule_refs})
    return stored


@app.patch("/api/cases/{case_id}/issues/{issue_id}")
def update_issue(case_id: str, issue_id: str, payload: IssueUpdate):
    issue = db.get_board_record(case_id, "issue", issue_id)
    if not issue:
        raise AppError("issue_not_found", {"id": issue_id}, 404)
    patch = payload.model_dump(exclude_none=True)
    stored = db.upsert_board(case_id, "issue", {**issue, **patch})
    db.audit(case_id, "user", "issue_updated", {"issue_id": issue_id, "patch": patch})
    return stored


@app.get("/api/jurisdictions/{jurisdiction}/rules")
def get_jurisdiction_rules(jurisdiction: str):
    rules = load_rules(jurisdiction)
    if not rules:
        raise AppError(NOT_FOUND, {"resource": f"jurisdiction/{jurisdiction}"}, 404)
    return {"items": list(rules.values())}


# ---------------------------------------------------------------------------
# runs and events
# ---------------------------------------------------------------------------


@app.post("/api/cases/{case_id}/runs")
async def start_run(case_id: str, payload: RunCreate):
    if not db.get_case(case_id):
        raise AppError(NOT_FOUND, {"resource": f"case/{case_id}"}, 404)
    check_rate_limit(case_id)
    return pipeline.start_run(case_id, payload.mode, payload.role_ids, payload.web_research)


@app.get("/api/cases/{case_id}/squad")
def get_case_squad(case_id: str):
    """返回推荐上场专家与全部专家元数据，供分析前手动覆盖。"""
    case = db.get_case(case_id)
    if not case:
        raise AppError(NOT_FOUND, {"resource": f"case/{case_id}"}, 404)
    squad = recommend_squad(case, db.list_sources(case_id))
    recommended = squad.get("role_ids", [])
    locale = case.get("analysis_lang", "zh-CN")
    roles = []
    for role in list_roles():
        role_id = role["id"]
        if role_id not in pipeline.EXPERT_ROLES:
            continue
        localized = localized_role(role_id, locale)
        roles.append({
            "id": role_id,
            "name": localized.get("name", role_id),
            "seat": role.get("model", {}).get("seat", ""),
            "recommended": role_id in recommended,
        })
    from engine.tools import web_research

    return {
        "recommended": recommended,
        "reason": squad.get("reason", ""),
        "profile": squad.get("profile", "standard"),
        "lead_role_id": squad.get("lead_role_id", ""),
        "reasons": squad.get("reasons", {}),
        "web_research_available": web_research.web_available(),
        "roles": roles,
    }


@app.get("/api/cases/{case_id}/runs/{run_id}/events/snapshot")
def event_snapshot(case_id: str, run_id: str, after: int = 0):
    """一次取回事件快照，用于事件流断开后的补偿（如等待输入期间）。"""
    run = db.get_run(run_id)
    if not run or run["case_id"] != case_id:
        raise AppError(NOT_FOUND, {"resource": f"run/{run_id}"}, 404)
    return {"items": db.list_events(run_id, after)}


@app.get("/api/cases/{case_id}/runs")
def list_runs(case_id: str):
    return {"items": db.list_runs(case_id)}


@app.get("/api/cases/{case_id}/runs/latest")
def latest_run(case_id: str):
    runs = db.list_runs(case_id)
    return runs[0] if runs else None


@app.get("/api/cases/{case_id}/runs/{run_id}/events")
async def stream_events(case_id: str, run_id: str, after: int = 0):
    if run_id not in {r["id"] for r in db.list_runs(case_id)}:
        raise AppError(NOT_FOUND, {"resource": f"run/{run_id}"}, 404)

    async def generator():
        cursor = after
        idle = 0
        while True:
            events = db.list_events(run_id, cursor)
            if events:
                for event in events:
                    cursor = event["seq"]
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                idle = 0
            else:
                idle += 1
                await asyncio.sleep(0.15)
            run = db.get_run(run_id)
            if idle > 20 and run and run["status"] in ("done", "failed"):
                yield f"data: {json.dumps({'type': 'stream_end', 'status': run['status']}, ensure_ascii=False)}\n\n"
                break
            if idle > 400:
                break

    return StreamingResponse(generator(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache", "X-Accel-Buffering": "no",
    })


@app.post("/api/cases/{case_id}/runs/{run_id}/pause")
def pause_run(case_id: str, run_id: str):
    run = db.get_run(run_id)
    if not run or run["case_id"] != case_id:
        raise AppError(NOT_FOUND, {"resource": f"run/{run_id}"}, 404)
    if run["status"] not in {"running", "waiting"}:
        raise AppError("run_not_runnable", {"status": run["status"]})
    run["status"] = "paused"
    db.put_run(run)
    db.append_event(run_id, "pause_requested", {"at": run.get("phase")})
    db.append_event(run_id, "paused", {"at": "phase_boundary"})
    db.audit(case_id, "user", "run_paused", {"run_id": run_id, "phase": run.get("phase")})
    return run


@app.post("/api/cases/{case_id}/runs/{run_id}/resume")
async def resume_run(case_id: str, run_id: str):
    run = db.get_run(run_id)
    if not run or run["case_id"] != case_id:
        raise AppError(NOT_FOUND, {"resource": f"run/{run_id}"}, 404)
    result = pipeline.resume_run(run_id)
    if not result:
        raise AppError("run_not_runnable", {"status": run["status"]})
    return result


@app.post("/api/cases/{case_id}/runs/{run_id}/input")
def run_input(case_id: str, run_id: str, payload: UserInput):
    run = db.get_run(run_id)
    if not run or run["case_id"] != case_id:
        raise AppError(NOT_FOUND, {"resource": f"run/{run_id}"}, 404)

    db.append_event(run_id, "user_input", {"kind": payload.kind, "text": payload.text})
    # 用户作为圆桌参与者：发言进入讨论流，后续专家与主责都能看到
    run = pipeline.append_user_turn(run, payload.kind, payload.text)
    run_done = run.get("status") == "done"
    routed_to: list[str] = []
    effects: list[str] = []

    if payload.kind == "material":
        source = create_source(case_id, payload.title or f"user_material_{uuid.uuid4().hex[:6]}",
                               "document", payload.lang, payload.text, origin="user_provided")
        routed_to = ["evidence_analyst"]
        effects.append(f"source_added:{source['id']}")
        if run_done:
            # 新材料需要重新抽取与评分：走已有的增量重跑，只抽新增来源
            try:
                new_run = pipeline.start_run(case_id, run.get("mode", "auto"), run.get("role_ids"))
                effects.append(f"incremental_rerun:{new_run['id']}")
            except Exception:
                effects.append("incremental_rerun_failed")
    elif payload.kind == "assertion":
        note = db.upsert_board(case_id, "note", {
            "id": "note_" + uuid.uuid4().hex[:10], "text": payload.text, "source_code": "user_assertion",
            "reliability_grade": payload.reliability_grade, "lang": payload.lang,
            "effect": "not_fact_until_corroborated",
        })
        routed_to = ["evidence_analyst"]
        effects.append(f"note_added:{note['id']}")
        if run_done:
            routed_to = [pipeline._lead_role_id(run)]
            effects.append("lead_revision_scheduled")
            pipeline.schedule_user_revision(case_id, run_id, "assertion", payload.text)
    elif payload.kind == "hypothesis":
        hypothesis = {
            "id": "hyp_" + uuid.uuid4().hex[:10], "title": payload.text,
            "statement": payload.text, "origin": {"agent": "user"},
            "supporting": [], "contradicting": [], "untested_predictions": [],
            "status": "active", "lang": payload.lang, "translations": {},
        }
        stored = db.upsert_board(case_id, "hypothesis", hypothesis)
        routed_to = ["ach_evaluator", "red_team"]
        effects.append(f"matrix_stale:{stored['id']}")
        if run_done:
            routed_to = [pipeline._lead_role_id(run)]
            effects.append("lead_revision_scheduled")
            pipeline.schedule_user_revision(case_id, run_id, "hypothesis", payload.text)
    elif payload.kind == "question":
        # @某人 只由该角色回答；@all 由当前在场角色各答一句；没有 @ 交给主责
        lead_id = pipeline._lead_role_id(run)
        squad_ids = [role_id for role_id in (run.get("role_ids") or []) if get_role(role_id)] or [lead_id]
        target = payload.target_role
        if target == "*":
            routed_to = squad_ids
            effects.append("question_routed_all")
            pipeline.schedule_answer_all(case_id, run_id, payload.text, squad_ids, payload.reply_to)
        else:
            responder = target or lead_id
            if target and target not in squad_ids:
                # 用户 @ 了不在本场名单里的角色时交给主责，避免没人回应
                responder = lead_id
                effects.append("target_not_in_squad")
            routed_to = [responder]
            effects.append("question_routed")
            if run_done and responder == lead_id:
                # 跑完后点主责：修订研判稿并回应，同时刷新简报与报告
                effects.append("lead_revision_scheduled")
                pipeline.schedule_user_revision(case_id, run_id, "question", payload.text)
            else:
                pipeline.schedule_answer(case_id, run_id, payload.text, responder, payload.reply_to)
                if responder == lead_id and _wants_report_refresh(payload.text):
                    pipeline.schedule_report_refresh(case_id, run_id, payload.text)
                    effects.append("report_refresh_requested")
    elif payload.kind == "directive":
        run.setdefault("directives", []).append(payload.text)
        db.put_run(run)
        routed_to = [payload.target_role or "lead_investigator", "gap_analyst"]
        effects.append("priority_adjusted")
        if run_done:
            effects.append("lead_revision_scheduled")
            pipeline.schedule_user_revision(case_id, run_id, "directive", payload.text)
    elif payload.kind == "veto" and payload.target_id:
        record = None
        for kind in ("evidence", "claim", "hypothesis", "matrix_cell", "gap"):
            record = db.get_board_record(case_id, kind, payload.target_id)
            if record:
                db.upsert_board(case_id, kind, {**record, "rejected_by_user": True, "veto_reason": payload.text})
                break
        effects.append(f"rejected:{payload.target_id}" if record else "target_not_found")
        if run_done and record:
            routed_to = [pipeline._lead_role_id(run)]
            effects.append("lead_revision_scheduled")
            pipeline.schedule_user_revision(case_id, run_id, "veto", payload.text or f"否决 {payload.target_id}")

    db.append_event(run_id, "user_input_routed", {"to": routed_to, "effect": effects})
    db.audit(case_id, "user", "roundtable_input", {"kind": payload.kind, "run_id": run_id})
    return {"routed_to": routed_to, "effects": effects}


# ---------------------------------------------------------------------------
# translation
# ---------------------------------------------------------------------------


@app.post("/api/cases/{case_id}/translate")
def translate_record(case_id: str, payload: TranslationRequest):
    case = db.get_case(case_id)
    if not case:
        raise AppError(NOT_FOUND, {"resource": f"case/{case_id}"}, 404)
    record = db.get_board_record(case_id, payload.kind, payload.record_id)
    if not record:
        raise AppError(NOT_FOUND, {"resource": f"{payload.kind}/{payload.record_id}"}, 404)
    source_text = record.get(payload.field)
    if not isinstance(source_text, str) or not source_text:
        raise AppError(INVALID_INPUT, {"field": payload.field})
    source_lang = record.get("lang") or case.get("analysis_lang", "zh-CN")
    result = translate_text(source_text, source_lang, payload.to_lang, case_id=case_id)
    translations = dict(record.get("translations") or {})
    translations[payload.to_lang] = {
        "text": result["text"], "method": result["method"], "ts": db.utcnow(),
        "notes": result.get("notes", []),
    }
    stored = db.upsert_board(case_id, payload.kind, {**record, "translations": translations})
    db.audit(case_id, "user", "record_translated", {
        "kind": payload.kind, "id": payload.record_id, "to": payload.to_lang,
        "method": result["method"],
    })
    return {"record": stored, "translation": translations[payload.to_lang]}


# ---------------------------------------------------------------------------
# reports and presets
# ---------------------------------------------------------------------------


@app.post("/api/cases/{case_id}/report/confirm")
def confirm_report(case_id: str, version: int | None = None, actor: str = "user"):
    version = version or db.latest_report_version(case_id)
    if not db.get_report(case_id, version, "md"):
        raise AppError("report_not_found", {"version": version, "format": "md"}, 404)
    result = db.confirm_report(case_id, version, actor)
    db.audit(case_id, actor, "report_confirmed", {"version": version})
    return result


@app.post("/api/cases/{case_id}/report/regenerate")
def regenerate_report(case_id: str, payload: dict | None = None):
    if not db.get_case(case_id):
        raise AppError(NOT_FOUND, {"resource": f"case/{case_id}"}, 404)
    payload = payload or {}
    runs = db.list_runs(case_id)
    run_id = payload.get("run_id") or next(
        (r["id"] for r in runs if r.get("status") == "done"), runs[0]["id"] if runs else None
    )
    if not run_id:
        raise AppError("run_not_found", {"case_id": case_id}, 404)
    previous = db.latest_report_version(case_id)
    pipeline.schedule_report_regenerate(case_id, run_id, str(payload.get("note") or ""))
    db.audit(case_id, "user", "report_regenerate_requested",
             {"run_id": run_id, "from_version": previous})
    return {"run_id": run_id, "previous_version": previous, "status": "scheduled"}


@app.get("/api/cases/{case_id}/report")
def get_report(case_id: str, version: int | None = None, format: str = "md", confirm: bool = False):
    version = version or db.latest_report_version(case_id)
    if (app_config().get("security", {}).get("require_human_confirm_for_export", True)
            and format in {"pdf", "docx"}
            and not db.get_report_confirmation(case_id, version)):
        raise AppError("human_confirmation_required", {"version": version, "format": format}, 403)
    content = db.get_report(case_id, version, format)
    if content is None:
        raise AppError("report_not_found", {"version": version, "format": format}, 404)
    db.audit(case_id, "user", "report_exported", {"version": version, "format": format, "confirmed": confirm})
    media_types = {"md": "text/markdown", "pdf": "application/pdf", "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}
    return Response(content=content, media_type=media_types.get(format, "application/octet-stream"), headers={
        "Content-Disposition": f'attachment; filename="report_v{version}.{format}"',
    })


# ---------------------------------------------------------------------------
# model seats (每个席位可以接不同的模型 API)
# ---------------------------------------------------------------------------

SEAT_ID_RE = re.compile(r"^[a-z][a-z0-9_]{1,39}$")


def _mask_secret(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 10:
        return "*" * len(value)
    return f"{value[:4]}…{value[-4:]}"


def _seat_payload(seat_id: str, roles: list[dict]) -> dict:
    config = effective_seat(seat_id)
    return {
        "seat": seat_id,
        "provider": config["provider"],
        "model": config["model"],
        "base_url": config["base_url"],
        "api_key_masked": _mask_secret(config["api_key"]),
        "has_api_key": bool(config["api_key"]),
        "credential_source": config["credential_source"],
        "source": "runtime" if config["runtime_override"] else "file",
        "temperature": config["temperature"],
        "max_tokens": config["max_tokens"],
        "configured": config["configured"],
        "roles": [role["id"] for role in roles if role.get("model", {}).get("seat") == seat_id],
    }


@app.get("/api/seats")
def get_seats():
    roles = list_roles()
    return {
        "items": [_seat_payload(seat_id, roles) for seat_id in seat_records()],
        "providers": app_config().get("security", {}).get("model_provider_allowlist", []),
        "env_provider": (os.getenv("DETECTIVE_MODEL_PROVIDER", "") or "").lower(),
    }


@app.put("/api/seats/{seat_id}")
def update_seat(seat_id: str, payload: SeatUpdate):
    if not SEAT_ID_RE.match(seat_id):
        raise AppError(INVALID_INPUT, {"field": "seat_id"}, 400)
    allowlist = app_config().get("security", {}).get("model_provider_allowlist", [])
    patch = {key: value for key, value in payload.model_dump(exclude_unset=True).items()
             if value is not None}
    if not patch:
        raise AppError(INVALID_INPUT, {"field": "seat"}, 400)
    if "provider" in patch and patch["provider"] not in allowlist:
        raise AppError(INVALID_INPUT, {"field": "provider"}, 400)
    merged = {**(db.get_seat_setting(seat_id) or {}), **patch}
    db.put_seat_setting(seat_id, merged)
    db.audit(None, "user", "seat_update", {"seat": seat_id, "fields": sorted(patch)})
    item = _seat_payload(seat_id, list_roles())
    warnings = []
    if item["provider"] in ("openai_compatible", "anthropic"):
        if not item["base_url"]:
            warnings.append("missing_base_url")
        local = item["base_url"].startswith(("http://127.0.0.1", "http://localhost"))
        if not item["has_api_key"] and not local:
            warnings.append("missing_api_key")
        if not item["model"]:
            warnings.append("missing_model")
    item["warnings"] = warnings
    return item


@app.delete("/api/seats/{seat_id}")
def reset_seat(seat_id: str):
    if not SEAT_ID_RE.match(seat_id):
        raise AppError(INVALID_INPUT, {"field": "seat_id"}, 400)
    db.delete_seat_setting(seat_id)
    db.audit(None, "user", "seat_reset", {"seat": seat_id})
    return {"seat": seat_id, "reset": True, "exists": seat_id in seat_records()}


@app.post("/api/seats/{seat_id}/test")
def test_seat(seat_id: str):
    if seat_id not in seat_records():
        raise AppError(NOT_FOUND, {"resource": f"seat/{seat_id}"}, 404)
    return gateway.test(seat_id)


@app.get("/api/providers")
def get_providers():
    """服务商预设目录：用于设置页快速填充 base_url 与模型候选。"""
    return {"items": provider_catalog()}


class ModelProbe(BaseModel):
    base_url: str = ""
    api_key: str = ""


@app.post("/api/providers/models")
def probe_provider_models(payload: ModelProbe):
    """从 OpenAI 兼容端点拉取可用模型列表（Ollama/LM Studio/vLLM 等）。"""
    base = (payload.base_url or "").rstrip("/")
    if not base:
        raise AppError(INVALID_INPUT, {"field": "base_url"}, 400)
    headers = {"Authorization": f"Bearer {payload.api_key}"} if payload.api_key else {}
    try:
        with httpx.Client(timeout=15) as client:
            response = client.get(f"{base}/models", headers=headers)
            response.raise_for_status()
            data = response.json()
        models = sorted({
            str(item.get("id")) for item in data.get("data", [])
            if isinstance(item, dict) and item.get("id")
        })
        return {"ok": True, "models": models}
    except Exception as exc:
        return {"ok": False, "models": [], "error": str(exc)}


@app.get("/api/roles")
def get_roles(locale: str | None = None):
    if locale:
        return {"items": [localized_role(role["id"], locale) for role in list_roles()]}
    return {"items": list_roles()}


@app.get("/api/roles/{role_id}")
def get_role_detail(role_id: str, locale: str = "zh-CN"):
    role = localized_role(role_id, locale)
    if not role:
        raise AppError(NOT_FOUND, {"resource": f"role/{role_id}"}, 404)
    return role


@app.get("/api/roles/{role_id}/override")
def get_role_override(role_id: str):
    return {"id": role_id, "override": db.get_override(role_id) or {}}


def _validate_role_patch(patch: dict) -> None:
    """拦住会直接把方法门禁改坏的字段，其余交给深合并。"""
    if "id" in patch:
        raise AppError(INVALID_INPUT, {"field": "id", "reason": "immutable"}, 400)
    texts = patch.get("texts")
    if texts is not None:
        if not isinstance(texts, dict) or not all(isinstance(v, dict) for v in texts.values()):
            raise AppError(INVALID_INPUT, {"field": "texts", "reason": "expect locale -> {key: text}"}, 400)
        if not all(isinstance(item, str) for value in texts.values() for item in value.values()):
            raise AppError(INVALID_INPUT, {"field": "texts", "reason": "values must be strings"}, 400)
    spec = patch.get("method_spec")
    if spec is not None:
        if not isinstance(spec, dict):
            raise AppError(INVALID_INPUT, {"field": "method_spec", "reason": "expect object"}, 400)
        scale = spec.get("conclusion_scale")
        if not isinstance(scale, list) or not scale:
            raise AppError(INVALID_INPUT, {"field": "conclusion_scale", "reason": "non-empty list required"}, 400)
        ceiling = spec.get("confidence_ceiling")
        if ceiling is not None and ceiling not in {"high", "medium", "low", "insufficient"}:
            raise AppError(INVALID_INPUT, {"field": "confidence_ceiling", "reason": "invalid enum"}, 400)
        for key in ("forbidden_inferences", "required_fields", "steps"):
            if key in spec and not isinstance(spec[key], list):
                raise AppError(INVALID_INPUT, {"field": key, "reason": "list required"}, 400)
    for key in ("checklist", "output_rules", "constraints"):
        if key in patch and not isinstance(patch[key], list):
            raise AppError(INVALID_INPUT, {"field": key, "reason": "list required"}, 400)


@app.put("/api/roles/{role_id}/override")
def override_role(role_id: str, payload: RoleOverride):
    if not any(r["id"] == role_id for r in list_roles()):
        raise AppError(NOT_FOUND, {"resource": f"role/{role_id}"}, 404)
    _validate_role_patch(payload.patch)
    db.put_override(role_id, payload.patch)
    _all_role_structures.cache_clear()
    db.audit(None, "user", "role_override", {"role_id": role_id, "patch": payload.patch})
    return {"id": role_id, "override": payload.patch}


@app.delete("/api/roles/{role_id}/override")
def reset_role_override(role_id: str):
    if not any(r["id"] == role_id for r in list_roles()):
        raise AppError(NOT_FOUND, {"resource": f"role/{role_id}"}, 404)
    db.delete_override(role_id)
    _all_role_structures.cache_clear()
    db.audit(None, "user", "role_override_reset", {"role_id": role_id})
    return {"id": role_id, "override": None}


@app.get("/api/squads")
def get_squads():
    return {"items": list_squads()}


@app.get("/api/playbooks")
def get_playbooks():
    return {"items": list_playbooks()}


# ---------------------------------------------------------------------------
# built frontend (optional)
# ---------------------------------------------------------------------------

if (WEB_DIST / "index.html").exists():
    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str):
        candidate = WEB_DIST / full_path
        if candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(WEB_DIST / "index.html")
