from __future__ import annotations

import asyncio
import json
import logging
import re
import traceback

from .. import db
from ..deterministic.calc import confidence_from_counts, detect_time_conflicts
from ..ingest.parser import extract_from_sources
from ..i18n import ui_locale
from ..legal import build_issues
from ..qc.ach import compute_ach_stats, merge_evaluator_cells
from ..qc.gates import check_gate
from ..qc.method_gate import check_method_output, missing_field_names, normalize_method_output
from ..report.render import render_docx, render_markdown, render_pdf
from ..runtime.roles import build_prompt, gateway, get_role, list_roles, localized_role, looks_like_refusal
from .squad import recommend_squad, recommend_roles
from ..tools import web_research
from ..security.limits import budget_status

log = logging.getLogger("detective.pipeline")


def _chunks(text: str, size: int = 40) -> list[str]:
    return [text[i:i + size] for i in range(0, len(text), size)] or [""]


async def _speak(run_id: str, role_id: str, utt_id: str, text: str,
                 refs: list[str] | None = None) -> None:
    """把一位角色的发言按小块写进事件流，前端即可逐字显示。"""
    _emit(run_id, "floor_open", {"speaker": role_id, "reply_to": None})
    for piece in _chunks(text):
        _emit(run_id, "utterance_delta", {"role": role_id, "utt_id": utt_id, "text": piece})
        await asyncio.sleep(0.01)
    _emit(run_id, "utterance_end", {"role": role_id, "utt_id": utt_id,
                                    "refs": refs or [], "board_changes": [], "tokens": len(text)})
    _emit(run_id, "floor_closed", {"pending_user_input": False})


def _expert_task(discussion: list[dict], task: str | None = None) -> str:
    """第一轮只看材料独立发言；第二轮带上此前发言，允许补充或反驳。"""
    lines = [task or "expert_review：先独立复核材料，再回应此前专家的发言。",
             "结论必须区分已证实事实、推断与不能得出的内容。"]
    if discussion:
        lines.append("此前专家已按顺序发言：")
        for item in discussion[-6:]:
            lines.append(f"- {item['name']}：{item['text'][:400]}")
        lines.append("根据你的专业给出你的补充或反驳；不要简单复述别人的结论。")
        lines.append("本轮只写补充或反驳，400 字以内；不要重走方法步骤，也不要重写结论全文。")
    return "\n".join(lines)


def _second_round_task(draft: str, discussion: list[dict]) -> str:
    """第二轮：所有专家只针对主责研判初稿补充或反对，不各自另写一份总结。"""
    lines = []
    if draft:
        lines.append("expert_review 第二轮：以下是主责分析师当前的研判初稿（只供你对照，不要复述）：")
        lines.append(draft[:1200])
    else:
        lines.append("expert_review 第二轮：在独立复核基础上，回应此前专家发言。")
    if discussion:
        lines.append("此前已发言：")
        for item in discussion[-6:]:
            lines.append(f"- {item['name']}：{item['text'][:300]}")
    if draft:
        lines.append("只写你专业上能补充、纠正或反对主责初稿的点（例如主责漏掉的方向、你认为判断有误的地方）；"
                     "主责已经说过的不要重复；没有新的补充就返回空字符串（summary 为空），不要凑内容。")
    else:
        lines.append("根据你的专业给出你的补充或反驳；不要简单复述别人的结论。")
    lines.append("补充或反对 400 字以内，不要重走方法步骤，也不要重写结论全文。")
    return "\n".join(lines)


def _current_thesis(case_id: str) -> dict:
    return db.get_board_record(case_id, "lead_thesis", "thesis_001") or {}


_ADOPT_KEYS = ("adopted", "accepted", "accept", "accepts", "采纳",
               "adopted_points", "accepted_points", "adopt")
_REJECT_KEYS = ("rejected", "declined", "reject", "rejects", "未采纳", "不采纳",
                "rejected_points", "declined_points", "rejections")
_TEXT_KEYS = ("summary", "revised_thesis", "thesis", "statement", "text", "content", "修订后的主责研判稿")
_REPLY_KEYS = ("reply", "response", "answer", "回应")
_BRIEF_KEYS = ("summary", "briefing", "text", "content", "简报")


def _result_dict(invocation: dict) -> dict:
    """兼容模型把结果再包一层的情况（result/data/output）。"""
    result = invocation.get("result") if isinstance(invocation, dict) else None
    if not isinstance(result, dict):
        return {}
    for key in ("result", "data", "output"):
        nested = result.get(key)
        if isinstance(nested, dict) and len(result) <= 3:
            return nested
    return result


def _first_text(result: dict, keys: tuple[str, ...]) -> str:
    for key in keys:
        value = result.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _first_list(result: dict, keys: tuple[str, ...]) -> list:
    for key in keys:
        value = result.get(key)
        if isinstance(value, list) and value:
            return value
    return []


def _parse_revision_items(raw) -> list[dict]:
    items: list[dict] = []
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        return items
    for entry in raw:
        if isinstance(entry, dict):
            point = str(entry.get("point") or entry.get("summary") or entry.get("text")
                        or entry.get("claim") or entry.get("要点") or entry.get("内容") or "").strip()
            who = str(entry.get("from") or entry.get("role") or entry.get("from_role")
                      or entry.get("来源") or entry.get("提出者") or "").strip()
            reason = str(entry.get("reason") or entry.get("why") or entry.get("response")
                         or entry.get("理由") or "").strip()
        else:
            point, who, reason = str(entry).strip(), "", ""
        if point:
            items.append({"from": who[:40], "point": point[:260], "reason": reason[:260]})
    return items[:12]


def _revision_lists(result: dict) -> tuple[list[dict], list[dict]]:
    """兼容 adopted/rejected 各种别名，以及合并成 changes 列表带 decision 字段的写法。"""
    adopted = _parse_revision_items(_first_list(result, _ADOPT_KEYS))
    rejected = _parse_revision_items(_first_list(result, _REJECT_KEYS))
    if not adopted and not rejected:
        for entry in _first_list(result, ("changes", "revisions", "修改")):
            if not isinstance(entry, dict):
                continue
            decision = str(entry.get("decision") or entry.get("status")
                           or entry.get("action") or "").lower()
            parsed = _parse_revision_items([entry])
            if any(word in decision for word in ("reject", "decline", "未采纳", "不采纳", "拒绝", "驳回")):
                rejected.extend(parsed)
            elif any(word in decision for word in ("adopt", "accept", "采纳")):
                adopted.extend(parsed)
    return adopted[:12], rejected[:12]


def _save_thesis(case_id: str, run_id: str, role_id: str, locale: str, statement: str,
                 phase: str, adopted: list[dict], rejected: list[dict]) -> dict | None:
    """主责研判稿按版本累积：采纳与不采纳的都留痕，后续轮次在此基础上继续修订。"""
    statement = statement.strip()
    if not statement:
        return None
    existing = _current_thesis(case_id)
    version = int(existing.get("version") or 0) + 1
    changes = list(existing.get("changes") or [])
    for item in adopted[:10]:
        changes.append({"round": phase, "decision": "adopted", **item})
    for item in rejected[:10]:
        changes.append({"round": phase, "decision": "rejected", **item})
    role_name = localized_role(role_id, locale).get("name", role_id)
    record = {
        "id": "thesis_001",
        "role": role_id,
        "role_name": role_name,
        "statement": statement,
        "changes": changes[-60:],
        "version": version,
        "phase": phase,
        "updated_at": db.utcnow(),
    }
    stored = db.upsert_board(case_id, "lead_thesis", record)
    _emit(run_id, "thesis_updated", {"version": version, "phase": phase, "role": role_id,
                                     "adopted": len(adopted), "rejected": len(rejected)})
    return stored


def _revision_lines(draft: str, feedback: str, extra: str = "", with_reply: bool = False) -> str:
    lines = [
        "lead_revision：你是本案主责分析师，需要在现有研判稿基础上修订，而不是另起一份总结。",
        "你当前的研判稿：",
        draft[:2400] or "（暂无，先根据你的独立复核给出初稿）",
        feedback,
    ]
    if extra:
        lines.append(extra)
    lines += [
        "修订规则：",
        "1. 他人意见只是建议：你可以采纳，也可以不采纳；采纳要有证据支持，不采纳要写明理由，不得为了照顾情绪照单全收。",
        "2. 如果专家指出了你漏掉的问题、给出了你没发现的分析方向，应纳入研判或列为待查项；"
        "如果他人意见与证据或你的核心判断冲突，坚持你的判断并说明分歧。",
        "3. 修订后的研判要保留：核心判断与最可能的情形、关键依据（可带 evidence_id）、未解决的分歧、下一步排查方向。",
        "4. 用连贯自然段写，500 至 900 字，不要方法标签，不要出现“采纳/不采纳”式清单标题。",
    ]
    json_spec = ('{"summary": "修订后的主责研判稿", '
                 '"adopted": [{"from": "提出者角色", "point": "采纳的要点", "reason": "为什么采纳"}], '
                 '"rejected": [{"from": "提出者角色", "point": "不采纳的要点", "reason": "为什么不采纳"}]')
    if with_reply:
        json_spec += ', "reply": "对用户这次发言的直接回应，80 至 200 字，口语化，不堆证据编号"'
    lines.append("只输出 JSON：" + json_spec + "}")
    return "\n".join(lines)


def _revise_thesis_p5(case: dict, board: dict, run_id: str, lead_id: str,
                      discussion: list[dict]) -> str:
    """P5 第二轮收尾：主责综合其他专家的补充与反对，修订自己的研判稿。"""
    role = get_role(lead_id)
    if not role:
        return ""
    locale = case.get("analysis_lang", "zh-CN")
    draft = str((db.get_board_record(case["id"], "opinion", f"op_{lead_id}") or {}).get("summary") or "")
    feedback_lines = ["其他专家的意见（第一轮独立结论与第二轮回应）："]
    for item in discussion:
        if item.get("role") == lead_id:
            continue
        feedback_lines.append(f"- {item['name']}：{str(item['text'])[:350]}")
    task = _revision_lines(draft, "\n".join(feedback_lines))
    prompt = build_prompt(lead_id, case, locale, _board_summary(board),
                          _passages(board, _evidence_window(board)), task)
    try:
        invocation = gateway.invoke(role.get("model", {}).get("seat", "seat_strong_a"),
                                    prompt, case_id=case["id"])
    except Exception:
        log.exception("lead_revision_failed phase=P5")
        return ""
    result = _result_dict(invocation)
    statement = _first_text(result, _TEXT_KEYS)
    if not statement or looks_like_refusal(statement):
        return ""
    adopted, rejected = _revision_lists(result)
    _save_thesis(case["id"], run_id, lead_id, locale, statement, "P5", adopted, rejected)
    return statement


FIRST_ROUND_TASK = (
    "expert_review 第一轮：只依据材料与你自己的方法步骤给出结论，"
    "不要假设或推测其他专家会怎么说。结论 1200 字以内。"
)


def _invoke_concurrently(jobs: list[tuple[str, str, str]]) -> list[dict]:
    """并发调用模型，结果按传入顺序返回；限 6 个并发，与每分钟 10 次的运行限流留出余量。"""
    from concurrent.futures import ThreadPoolExecutor

    def run(job: tuple[str, str, str]) -> dict:
        seat, prompt, case_id = job
        try:
            return gateway.invoke(seat, prompt, case_id=case_id)
        except Exception as exc:  # 单个角色失败不应拖垮整轮
            log.exception("expert_invoke_failed %s", seat)
            return {"mode": "error", "result": None, "error": str(exc)}

    with ThreadPoolExecutor(max_workers=6) as pool:
        return list(pool.map(run, jobs))


# ---------------------------------------------------------------------------
# run lifecycle
# ---------------------------------------------------------------------------


def start_run(case_id: str, mode: str = "auto", role_ids: list[str] | None = None,
              web_research_enabled: bool | None = None) -> dict:
    # 有未抽取过的新材料时走增量：保留已抽出的证据与实体，只重算依赖结论的看板
    state = db.get_board_record(case_id, "intake", "intake_001") or {}
    done_sources = set(state.get("extracted_sources") or [])
    pending = [s["id"] for s in db.list_sources(case_id) if s["id"] not in done_sources]
    incremental = bool(done_sources and pending)
    if incremental:
        db.clear_board_kinds(case_id, ["hypothesis", "matrix_cell", "ach_stat", "attack", "opinion",
                                       "briefing", "gap", "contradiction", "issue", "research"])
    else:
        db.clear_case_analysis(case_id)
    # 预算按案件累计，重跑不清零的话第三次之后会静默降级成 heuristic
    db.reset_budget(case_id)
    case = db.get_case(case_id) or {}
    case_sources = db.list_sources(case_id)
    selected: list[str] | None = None
    squad_source = "auto"
    squad_reason = ""
    manual_roles: list[str] | None = None
    if role_ids:
        valid = {role["id"] for role in list_roles()}
        manual_roles = [role_id for role_id in role_ids if role_id in valid]
        if manual_roles:
            selected = manual_roles
            squad_source = "manual"
    squad = recommend_squad(case, case_sources, manual_roles if selected else None)
    if not selected:
        selected = squad["role_ids"]
        squad_source = "auto"
    squad_reason = squad.get("reason", "")
    profile = squad.get("profile", "standard")
    web_ok = web_research.web_available()
    # 日常咨询与风险识别默认先收集外部资料；刑事调查默认不联网，避免外部信息污染盲测
    web_on = bool(web_ok) if web_research_enabled is None else bool(web_research_enabled and web_ok)
    if web_research_enabled is None:
        web_on = web_ok and profile in ("light", "standard")
    lead_role_id = squad.get("lead_role_id") or (selected[0] if selected else "lead_investigator")
    # 用户手动选的名单里没有推荐主责时，用第一位当主责
    if manual_roles and manual_roles[0] != lead_role_id and lead_role_id not in manual_roles:
        lead_role_id = manual_roles[0]
    run = {
        "id": "run_" + __import__("uuid").uuid4().hex[:10],
        "case_id": case_id,
        "mode": mode if mode in ("auto", "collab") else "auto",
        "status": "running",
        "phase": "P0",
        "phase_index": 0,
        "cursor": 0,
        "roundtable_done": False,
        "tokens": 0,
        "created_at": db.utcnow(),
        "roundtable": [],
        "role_ids": selected,
        "lead_role_id": lead_role_id,
        "profile": profile,
        "squad_source": squad_source,
        "squad_reason": squad_reason,
        "squad_reasons": squad.get("reasons", {}),
        "web_research": web_on,
        "incremental": incremental,
        "new_sources": pending if incremental else [],
    }
    db.put_run(run)
    db.audit(case_id, "orchestrator", "run_started",
             {"run_id": run["id"], "mode": mode, "squad": squad_source, "roles": selected,
              "profile": profile, "lead_role_id": lead_role_id,
              "budget_reset": True, "incremental": incremental, "new_sources": run["new_sources"]})
    _emit(run["id"], "squad_selected",
          {"roles": selected, "source": squad_source, "reason": squad_reason,
           "profile": profile, "lead_role_id": lead_role_id, "web_research": web_on,
           "web_research_available": web_ok})
    if incremental:
        _emit(run["id"], "incremental_run", {"new_sources": run["new_sources"],
                                             "kept_evidence": len(db.list_board(case_id, "evidence"))})
    _schedule(run["id"])
    return run


def resume_run(run_id: str) -> dict | None:
    run = db.get_run(run_id)
    if not run or run["status"] not in ("waiting", "paused"):
        return None
    run["status"] = "running"
    db.put_run(run)
    _emit(run_id, "run_resumed", {"at": run.get("phase")})
    _schedule(run_id)
    return run


def _schedule(run_id: str) -> None:
    import asyncio
    import threading

    def _worker() -> None:
        try:
            asyncio.run(_drive(run_id))
        except Exception as exc:  # 线程内异常不会回到请求方，必须落到 run 状态上，否则永远停在 running
            detail = {"message": str(exc), "traceback": traceback.format_exc()}
            log.exception("run_drive_failed %s", run_id)
            run = db.get_run(run_id)
            if run:
                run["status"] = "failed"
                run["error"] = {"code": "internal_error", "params": detail}
                db.put_run(run)
            _emit(run_id, "run_failed", {"phase": (run or {}).get("phase"), "code": "internal_error", "params": detail})

    # 阶段内的模型调用是阻塞式的，放到独立线程的事件循环里跑，避免卡住 API 主循环
    thread = threading.Thread(target=_worker, daemon=True)
    thread.start()


_TASKS: set = set()


def _task_done(task) -> None:
    _TASKS.discard(task)


def _emit(run_id: str, event_type: str, payload: dict) -> dict:
    return db.append_event(run_id, event_type, payload)


async def _drive(run_id: str) -> None:
    import asyncio
    run = db.get_run(run_id)
    if not run:
        return
    case = db.get_case(run["case_id"])
    if not case:
        return
    t = ui_locale(case.get("analysis_lang", "zh-CN"))
    sources = db.list_sources(case["id"])

    while run["phase_index"] < len(PHASES) - 1:
        live = db.get_run(run_id)
        while live and live["status"] == "paused":
            await asyncio.sleep(0.1)
            live = db.get_run(run_id)
        if not live or live["status"] in ("failed", "waiting"):
            return
        run = live
        if run.get("profile") == "light" and PHASES[run["phase_index"]] in LIGHT_SKIP_PHASES:
            run["phase_index"] += 1
            run["phase"] = PHASES[run["phase_index"]]
            db.put_run(run)
            continue
        phase = PHASES[run["phase_index"]]
        run["phase"] = phase
        run["status"] = "running"
        db.put_run(run)
        _emit(run_id, "phase_start", {"phase": phase, "name": PHASE_NAMES.get(phase, phase)})

        board = _load_board(case["id"])
        try:
            outcome = await _execute_phase(phase, case, sources, board, run, t, run_id)
        except Exception as exc:  # keep failures visible on the board and event stream
            run = db.get_run(run_id) or run
            run["status"] = "failed"
            detail = {"message": str(exc), "traceback": traceback.format_exc()}
            run["error"] = {"code": "internal_error", "params": detail}
            db.put_run(run)
            _emit(run_id, "run_failed", {"phase": phase, "code": "internal_error", "params": detail})
            return
        run = db.get_run(run_id) or run
        if outcome == "WAIT":
            return

        board = _load_board(case["id"])
        gate = check_gate(phase, case, sources, board, profile=run.get("profile"))
        _emit(run_id, "gate", {"phase": phase, "passed": gate["passed"],
                               "code": gate["code"], "params": gate["params"]})
        if not gate["passed"]:
            run["status"] = "failed"
            run["error"] = gate
            db.put_run(run)
            _emit(run_id, "run_failed", {"phase": phase, "code": gate["code"], "params": gate["params"]})
            return

        budget = budget_status(case["id"])
        run["tokens"] = budget["used"]
        if budget["pct"] >= budget["warn_at_pct"] and not run.get("budget_warned"):
            run["budget_warned"] = True
            _emit(run_id, "budget_warning", {"used_pct": budget["pct"], "used": budget["used"], "max": budget["max"]})
        run["phase_index"] += 1
        run["phase"] = PHASES[run["phase_index"]]
        db.put_run(run)
        await asyncio.sleep(0)

    run["status"] = "done"
    run["finished_at"] = db.utcnow()
    db.put_run(run)
    _emit(run_id, "run_done", {"case_id": case["id"]})


def _load_board(case_id: str) -> dict[str, list[dict]]:
    board: dict[str, list[dict]] = {}
    for record in db.list_board(case_id):
        board.setdefault(record.get("kind", "misc"), []).append(record)
    return board


async def _execute_phase(phase, case, sources, board, run, t, run_id):
    import asyncio
    if phase == "P1":
        for source in sources:
            _emit(run_id, "proposal", {"kind": "source", "id": source["id"], "status": "accepted"})
        return "CONTINUE"

    if phase == "P2":
        run_row = db.get_run(run_id) or {}
        pending = set(run_row.get("new_sources") or [])
        targets = [s for s in sources if s["id"] in pending] if run_row.get("incremental") else sources
        extracted = extract_from_sources(case, targets)
        for kind in ("evidence", "claims", "entities", "events", "relations"):
            board_kind = {"claims": "claim", "entities": "entity", "events": "event", "relations": "relation"}.get(kind, kind)
            for record in extracted[kind]:
                stored = db.upsert_board(case["id"], board_kind, record)
                if kind == "evidence":
                    _emit(run_id, "proposal", {"kind": "evidence", "id": stored["id"], "status": "verified"})
                else:
                    _emit(run_id, "board_update", {"entity": board_kind, "id": stored["id"], "change": "added"})
        # 记下已抽取过的来源，下次就能只抽新增的那几份
        state = db.get_board_record(case["id"], "intake", "intake_001") or {"id": "intake_001"}
        done = set(state.get("extracted_sources") or []) | {s["id"] for s in targets}
        db.upsert_board(case["id"], "intake", {**state, "extracted_sources": sorted(done)})
        if run_row.get("incremental"):
            _emit(run_id, "incremental_extracted",
                  {"sources": [s["id"] for s in targets], "evidence": len(extracted["evidence"])})
        return "CONTINUE"

    if phase == "P3":
        if run.get("web_research"):
            if not board.get("research"):
                locale = case.get("analysis_lang", "zh-CN")
                notes = web_research.collect_research(
                    case, locale,
                    emit=lambda event_type, payload: _emit(run_id, event_type, payload),
                )
                for note in notes:
                    stored = db.upsert_board(case["id"], "research", note)
                    _emit(run_id, "research_note_added", {
                        "id": stored["id"], "title": note.get("title", ""),
                        "url": note.get("url", ""), "confidence": note.get("confidence", ""),
                    })
        elif not web_research.web_available() and run.get("profile") in ("light", "standard"):
            _emit(run_id, "web_research_skipped", {"reason": "web_credentials_missing"})
        stats = {"entities": len(board.get("entity", [])), "events": len(board.get("event", []))}
        _emit(run_id, "board_update", {"entity": "graph", "change": "built", "stats": stats})
        return "CONTINUE"

    if phase == "P4":
        for conflict in detect_time_conflicts(board.get("event", [])):
            db.upsert_board(case["id"], "contradiction", conflict)
            _emit(run_id, "contradiction_found", {"id": conflict["id"], "between": conflict["between"], "type": conflict["type"]})
        return "CONTINUE"

    if phase == "P5":
        evidence_ids = _evidence_window(board)
        run_row = db.get_run(run_id) or {}
        role_ids = run_row.get("role_ids") or EXPERT_ROLES
        # 手动点了上场专家的，不再按材料类型过滤，否则选了却不发言
        manual = run_row.get("squad_source") == "manual"
        locale = case.get("analysis_lang", "zh-CN")
        seats: list[tuple[str, dict, dict]] = []
        for role_id in role_ids:
            role = get_role(role_id)
            if not role:
                continue
            if case.get("fact_only") and role_id in LEGAL_ROLES:
                continue
            accepts = role.get("scope", {}).get("accepts_sources", [])
            if not manual and "all" not in accepts and not any(s["type"] in accepts for s in sources):
                continue
            seats.append((role_id, role, localized_role(role_id, locale)))

        def record(role_id: str, role: dict, localized: dict, invocation: dict,
                   discussion: list[dict], utt_prefix: str) -> str:
            """把一次调用落成看板意见；返回可进入讨论流的发言文本。"""
            raw_result = invocation.get("result") if isinstance(invocation.get("result"), dict) else {}
            raw_citations = raw_result.get("citations", []) if isinstance(raw_result.get("citations"), list) else []
            citations = [cid for cid in raw_citations if cid in evidence_ids]
            existing = db.get_board_record(case["id"], "opinion", f"op_{role_id}") or {}
            summary = str(raw_result.get("summary") or "").strip()
            mission_fallback = localized.get("mission", "")
            if not summary and utt_prefix == "p5":
                # 模型把内容写在专科方法字段里而漏了 summary 时，不让意见退化成任务说明
                summary = str(raw_result.get("discussion_reply") or raw_result.get("method_basis") or "").strip()
            result = normalize_method_output(role, raw_result, citations=citations,
                                             locale=locale, summary=summary)
            violations = check_method_output(role, result)
            if violations and invocation.get("mode") == "llm":
                # 解析/命名容错后仍缺专科必填字段时，定向补写一次，而不是直接判降级
                missing = missing_field_names(violations)
                if missing:
                    try:
                        spec = role.get("method_spec") or {}
                        scale = spec.get("conclusion_scale") or []
                        repair_lines = [
                            "method_completion：你上一轮输出的 JSON 缺少专科方法必填字段：" + "、".join(missing) + "。",
                            "请依据你上一轮的结论与已给材料补齐这些字段，只输出包含 summary 与缺失字段的 JSON，不要写无关内容。",
                        ]
                        if scale:
                            repair_lines.append("conclusion_level 只能从以下值中选一个：" + ", ".join(scale) + "。")
                        repair_lines.append("上一轮输出：")
                        repair_lines.append(json.dumps(raw_result, ensure_ascii=False)[:5000])
                        prompt = build_prompt(role_id, case, locale, _board_summary(board),
                                              _passages(board, evidence_ids), "\n".join(repair_lines))
                        repaired_inv = gateway.invoke(role.get("model", {}).get("seat", "seat_expert_mid"),
                                                      prompt, case_id=case["id"])
                        repaired = repaired_inv.get("result") if isinstance(repaired_inv.get("result"), dict) else {}
                        if repaired_inv.get("mode") == "llm" and repaired:
                            merged = dict(result)
                            for key, value in repaired.items():
                                if key not in merged or merged.get(key) in (None, "", [], {}):
                                    merged[key] = value
                            result = normalize_method_output(role, merged, citations=citations,
                                                             locale=locale, summary=summary)
                            _emit(run_id, "method_repair", {"role": role_id, "missing": missing})
                    except Exception as exc:  # 补写失败不阻断流程，最终仍走降级
                        log.warning("method_repair_failed role=%s: %s", role_id, exc)
            if not summary:
                summary = str(result.get("summary") or result.get("discussion_reply") or result.get("method_basis") or "").strip()
            rescued_citations = result.get("citations")
            if isinstance(rescued_citations, list):
                filtered = [cid for cid in rescued_citations if cid in evidence_ids]
                if filtered:
                    citations = filtered
            uncertainty = result.get("uncertainty")
            if uncertainty not in {"high", "medium", "low", "insufficient"}:
                uncertainty = "insufficient"
            opinion = {
                "id": f"op_{role_id}",
                "role": role_id,
                "lang": locale,
                # 第二轮是补充，不覆盖第一轮的独立结论
                "summary": summary or existing.get("summary") or mission_fallback,
                "cannot_conclude": str(result.get("cannot_conclude") or t.get("opinion.cannot_conclude", "")),
                "uncertainty": uncertainty,
                "uncertainty_note": t.get("opinion.uncertainty", ""),
                "predictions": result.get("predictions", []) if isinstance(result.get("predictions"), list) else [],
                "citations": citations or evidence_ids[:3],
                "offender_profile": result.get("offender_profile") if isinstance(result.get("offender_profile"), dict) else {},
                "translations": {},
                "generated_by": "llm" if invocation.get("mode") == "llm" else "heuristic",
                "conclusion_level": result.get("conclusion_level"),
                "confidence": result.get("confidence"),
                "method_basis": result.get("method_basis"),
                "limitations": result.get("limitations"),
                "alternative_explanations": result.get("alternative_explanations"),
                "invocation": {k: v for k, v in invocation.items() if k != "result"},
            }
            if utt_prefix == "p5b":
                opinion["discussion_reply"] = summary
                existing_summary = str(existing.get("summary") or "").strip()
                if existing_summary and existing_summary != mission_fallback:
                    opinion["summary"] = existing_summary
            violations = check_method_output(role, result)
            if violations:
                opinion["method_audit"] = {"violations": violations, "downgraded": True}
                opinion["uncertainty"] = "insufficient"
                opinion["predictions"] = []
                _emit(run_id, "method_gate", {"role": role_id, "violations": violations})
            db.upsert_board(case["id"], "opinion", opinion)
            if not summary:
                return ""
            discussion.append({"role": role_id, "name": localized.get("name", role_id), "text": summary})
            return summary

        # 第一轮：并发。各角色只看材料和自己，不被别人的结论带偏
        first_jobs = [
            (role.get("model", {}).get("seat", "seat_expert_mid"),
             build_prompt(role_id, case, locale, _board_summary(board),
                          _passages(board, evidence_ids), _expert_task([], FIRST_ROUND_TASK)),
             case["id"])
            for role_id, role, _localized in seats
        ]
        first_results = _invoke_concurrently(first_jobs) if first_jobs else []
        discussion: list[dict] = []
        for (role_id, role, localized), invocation in zip(seats, first_results):
            spoken = record(role_id, role, localized, invocation, discussion, "p5")
            if spoken:
                await _speak(run_id, role_id, f"p5_{role_id}", spoken,
                             (db.get_board_record(case["id"], "opinion", f"op_{role_id}") or {}).get("citations"))

        # 第二轮：其他专家针对主责研判初稿补充或反对，主责最后统一修订（采纳或不采纳）
        lead_id = _lead_role_id(run_row)
        lead_opinion = db.get_board_record(case["id"], "opinion", f"op_{lead_id}") or {}
        draft = str(lead_opinion.get("summary") or "").strip()
        second_round = [s for s in seats if s[0] != lead_id] + [s for s in seats if s[0] == lead_id]
        for role_id, role, localized in second_round:
            if role_id == lead_id:
                statement = _revise_thesis_p5(case, board, run_id, lead_id, discussion)
                if statement:
                    discussion.append({"role": lead_id, "name": localized.get("name", lead_id),
                                       "text": statement[:600]})
                    await _speak(run_id, role_id, f"p5b_{role_id}", statement[:1400],
                                 (db.get_board_record(case["id"], "opinion", f"op_{role_id}") or {}).get("citations"))
                continue
            task = _second_round_task(draft, discussion)
            prompt = build_prompt(role_id, case, locale, _board_summary(board),
                                  _passages(board, evidence_ids), task)
            invocation = gateway.invoke(role.get("model", {}).get("seat", "seat_expert_mid"),
                                        prompt, case_id=case["id"])
            spoken = record(role_id, role, localized, invocation, discussion, "p5b")
            if spoken:
                await _speak(run_id, role_id, f"p5b_{role_id}", spoken,
                             (db.get_board_record(case["id"], "opinion", f"op_{role_id}") or {}).get("citations"))

        if not case.get("fact_only"):
            for issue in build_issues(case, {**board, "sources": sources}, t, sources):
                stored = db.upsert_board(case["id"], "issue", issue)
                _emit(run_id, "issue_added", {"id": stored["id"], "type": stored["type"]})
        return "CONTINUE"

    if phase == "P6":
        hypotheses = _hypotheses_with_llm(case, board, t)
        for hypothesis in hypotheses:
            db.upsert_board(case["id"], "hypothesis", hypothesis)
            _emit(run_id, "board_update", {"entity": "hypothesis", "id": hypothesis["id"], "change": "added"})
        return "CONTINUE"

    if phase == "P7":
        cells = _cells_with_llm(case, board, sources)
        stats = compute_ach_stats(cells, board.get("evidence", []), board.get("hypothesis", []), sources)
        for cell in cells:
            diag = stats["diagnosticity"].get(cell["evidence_id"], {})
            stored = {**cell, "diagnosticity": diag.get("grade", "low")}
            db.upsert_board(case["id"], "matrix_cell", stored)
            _emit(run_id, "matrix_update", {"cell": {"ev": cell["evidence_id"], "hyp": cell["hypothesis_id"], "rating": cell["rating"]}})
        db.upsert_board(case["id"], "ach_stat", {"id": "ach_stat_001", **stats})
        _emit(run_id, "board_update", {"entity": "ach_stat", "id": "ach_stat_001", "change": "added"})
        return "CONTINUE"

    if phase == "P8":
        locale = case.get("analysis_lang", "zh-CN")
        if run.get("profile") == "light":
            # 轻咨询不生成红队攻击与控辩意见，只保留质量管理评估师的质证与主责修订
            return await _roundtable(case, board, run, t, run_id)
        evidence_ids = _evidence_window(board)
        legal_ids = () if case.get("fact_only") else ("prosecutor_view", "defense_counsel")

        def legal_view(role_id: str) -> dict:
            role = get_role(role_id) or {}
            if not role:
                return {}
            prompt = build_prompt(role_id, case, locale, _board_summary(board),
                                  _passages(board, evidence_ids),
                                  "legal_review：观点式点评，1000 字以内，写清几个核心观点即可。")
            try:
                return gateway.invoke(role.get("model", {}).get("seat", "seat_expert_mid"),
                                      prompt, case_id=case["id"])
            except Exception:
                log.exception("legal_view_invoke_failed %s", role_id)
                return {"mode": "error", "result": None}

        from concurrent.futures import ThreadPoolExecutor

        # 红队与控辩互不依赖，三者并发；圆桌仍逐个发言，后面的要听到前面的
        with ThreadPoolExecutor(max_workers=3) as pool:
            attacks_future = pool.submit(_generate_attacks, case, board, t, run_id)
            legal_futures = {role_id: pool.submit(legal_view, role_id) for role_id in legal_ids}
            attacks = attacks_future.result()
            legal_invocations = {role_id: future.result() for role_id, future in legal_futures.items()}

        for attack in attacks:
            db.upsert_board(case["id"], "attack", attack)
            _emit(run_id, "contradiction_found", {"id": attack["id"], "type": "red_team_attack"})
        for role_id in legal_ids:
            localized = localized_role(role_id, locale)
            invocation = legal_invocations.get(role_id) or {}
            result = invocation.get("result") if isinstance(invocation.get("result"), dict) else {}
            citations = [cid for cid in result.get("citations", []) if cid in evidence_ids]
            uncertainty = result.get("uncertainty")
            if uncertainty not in {"high", "medium", "low", "insufficient"}:
                uncertainty = "insufficient"
            opinion = {
                "id": f"op_{role_id}", "role": role_id, "lang": locale,
                "summary": str(result.get("summary") or localized.get("mission", "")),
                "cannot_conclude": str(result.get("cannot_conclude") or t.get("opinion.cannot_conclude", "")),
                "uncertainty": uncertainty,
                "uncertainty_note": t.get("opinion.uncertainty", ""),
                "predictions": result.get("predictions", []) if isinstance(result.get("predictions"), list) else [],
                "citations": citations or evidence_ids[:3],
                "generated_by": "llm" if invocation.get("mode") == "llm" else "heuristic",
                "invocation": {k: v for k, v in invocation.items() if k != "result"},
            }
            db.upsert_board(case["id"], "opinion", opinion)
            _emit(run_id, "agent_turn", {"role": role_id, "summary": localized.get("name", role_id)})
        return await _roundtable(case, board, run, t, run_id)

    if phase == "P9":
        gaps = _generate_gaps(case, board, t, run_id)
        for gap in gaps:
            db.upsert_board(case["id"], "gap", gap)
            _emit(run_id, "gap_added", {"id": gap["id"], "priority": gap["priority"]})
        return "CONTINUE"

    if phase == "P10":
        board = _load_board(case["id"])
        run = db.get_run(run_id) or {}
        _generate_briefing(case, board, run, t, run_id)
        _generate_report(case, _load_board(case["id"]), t, run_id)
        return "CONTINUE"

    return "CONTINUE"


PHASES = ["P0", "P1", "P2", "P3", "P4", "P5", "P6", "P7", "P8", "P9", "P10", "P11"]
# 轻咨询不走假设/ACH/缺口清单；保留 P5 讨论、P8 轻量质证与 P10 建议输出
LIGHT_SKIP_PHASES = {"P4", "P6", "P7", "P9"}
PHASE_NAMES = {
    "P0": "scoping", "P1": "intake", "P2": "extraction", "P3": "structuring",
    "P4": "checking", "P5": "expert_review", "P6": "hypothesizing",
    "P7": "evaluating", "P8": "challenging", "P9": "gap_planning",
    "P10": "reporting", "P11": "iteration",
}
EXPERT_ROLES = ["evidence_analyst", "timeline_analyst", "link_analyst",
                "interview_analyst", "logic_auditor", "telecom_analyst",
                "geo_analyst", "witness_assessor", "issue_spotter",
                "evidence_law_officer", "forensic_pathologist",
                "forensic_evidence_analyst", "financial_forensics_analyst",
                "behavioral_profiler", "child_witness_analyst",
                "adolescent_risk_analyst", "forensic_psychiatrist",
                "statement_emotion_analyst", "relational_communication_analyst",
                "counterparty_incentive_analyst",
                "general_risk_advisor", "general_qms_assessor",
                "web_research_librarian"]
LEGAL_ROLES = {"evidence_law_officer", "defense_counsel", "prosecutor_view", "issue_spotter"}


def _evidence_window(board: dict, limit: int | None = None) -> list[str]:
    """按来源轮转取样，保证每份材料都有代表；默认返回全部证据，避免截断关键条目。"""
    grouped: dict[str, list[str]] = {}
    for item in board.get("evidence", []):
        grouped.setdefault(item.get("source_id", ""), []).append(item["id"])
    picked: list[str] = []
    depth = 0
    total = sum(len(ids) for ids in grouped.values())
    cap = total if limit is None else min(limit, total)
    while len(picked) < cap:
        added = False
        for ids in grouped.values():
            if depth < len(ids) and len(picked) < cap:
                picked.append(ids[depth])
                added = True
        if not added:
            break
        depth += 1
    return picked


def _board_summary(board: dict) -> dict:
    research = [
        {
            "id": r.get("id"),
            "title": str(r.get("title") or "")[:120],
            "url": r.get("url"),
            "date": r.get("date"),
            "authority": r.get("authority"),
            "confidence": r.get("confidence"),
            "excerpt": str(r.get("excerpt") or r.get("summary") or "")[:500],
        }
        for r in (board.get("research") or [])[:6]
    ]
    return {
        "web_research": research,
        "fact_count": len([c for c in board.get("claim", []) if c.get("kind") == "fact"]),        "evidence_count": len(board.get("evidence", [])),
        "event_count": len(board.get("event", [])),
        "contradictions": [c["id"] for c in board.get("contradiction", [])],
        # 只给 id 会让评估器自己编假设，把理由记到别的假设名下，必须带上标题与一句话陈述
        "hypotheses": [
            {"id": h["id"], "title": h.get("title", ""), "statement": str(h.get("statement") or "")[:120]}
            for h in board.get("hypothesis", [])
        ],
    }


def _passages(board: dict, evidence_ids: list[str]) -> list[dict]:
    by_id = {e["id"]: e for e in board.get("evidence", [])}
    return [{"evidence_id": eid, "quote": by_id[eid]["quote"], "source_id": by_id[eid]["source_id"]}
            for eid in evidence_ids if eid in by_id]


def _build_hypotheses(case: dict, board: dict, t: dict) -> list[dict]:
    evidence_ids = [e["id"] for e in board.get("evidence", [])[:5]]
    lang = case.get("analysis_lang", "zh-CN")
    items = [
        ("hyp_001", "hypothesis.h1.title", "hypothesis.h1.statement"),
        ("hyp_002", "hypothesis.h2.title", "hypothesis.h2.statement"),
        ("hyp_003", "hypothesis.h3.title", "hypothesis.h3.statement"),
        ("hyp_004", "hypothesis.h4.title", "hypothesis.h4.statement"),
    ]
    predictions = [t.get(f"hypothesis.prediction.{i}", "") for i in (1, 2, 3)]
    return [
        {
            "id": hid,
            "title": t.get(title_key, title_key),
            "statement": t.get(statement_key, statement_key),
            "origin": {"agent": f"hypothesis_generator#{(i % 3) + 1}", "model_seat": f"seat_strong_{'abc'[i % 3]}"},
            "supporting": evidence_ids[: 3 - (i % 2)],
            "contradicting": [],
            "untested_predictions": predictions,
            "status": "active",
            "lang": lang,
            "translations": {},
            "generated_by": "heuristic",
        }
        for i, (hid, title_key, statement_key) in enumerate(items)
    ]


def _hypotheses_with_llm(case: dict, board: dict, t: dict) -> list[dict]:
    fallback = _build_hypotheses(case, board, t)
    if not gateway.is_llm_configured():
        return fallback
    evidence_ids = _evidence_window(board)
    locale = case.get("analysis_lang", "zh-CN")
    llm_hypotheses: list[dict] = []
    for index in range(3):
        prompt = build_prompt(
            "hypothesis_generator", case, locale, _board_summary(board),
            _passages(board, evidence_ids),
            f"hypothesis_generation_{index + 1}: propose one falsifiable hypothesis with If-Then predictions",
        )
        invocation = gateway.invoke(f"seat_strong_{'abc'[index]}", prompt, case_id=case["id"])
        result = invocation.get("result") if isinstance(invocation.get("result"), dict) else {}
        candidates = result.get("hypotheses", [])
        if not isinstance(candidates, list):
            continue
        for candidate in candidates:
            if not isinstance(candidate, dict):
                continue
            title = str(candidate.get("title") or "").strip()
            statement = str(candidate.get("statement") or "").strip()
            if not title or not statement:
                continue
            hid = f"hyp_llm_{len(llm_hypotheses) + 1:03d}"
            predictions = candidate.get("untested_predictions")
            llm_hypotheses.append({
                "id": hid,
                "title": title,
                "statement": statement,
                "origin": {"agent": f"hypothesis_generator#{index + 1}", "model_seat": f"seat_strong_{'abc'[index]}"},
                "supporting": [cid for cid in candidate.get("supporting", []) if cid in evidence_ids],
                "contradicting": [],
                "untested_predictions": predictions if isinstance(predictions, list) else [],
                "status": "active",
                "lang": locale,
                "translations": {},
                "generated_by": "llm",
            })
            if len(llm_hypotheses) >= 6:
                break
        if len(llm_hypotheses) >= 3:
            break
    return llm_hypotheses if len(llm_hypotheses) >= 3 else fallback


_CELL_OBJECT = re.compile(r"\{[^{}]*\}")


def _salvage_cells(raw: str) -> list[dict]:
    """模型输出被截断时把已写完整的格子捞出来，避免整批退回合成矩阵。"""
    cells: list[dict] = []
    for chunk in _CELL_OBJECT.findall(raw or ""):
        try:
            cell = json.loads(chunk)
        except json.JSONDecodeError:
            continue
        if isinstance(cell, dict) and cell.get("evidence_id") and cell.get("hypothesis_id"):
            cells.append(cell)
    return cells


def _norm_title(text: str) -> str:    return re.sub(r"[\s\"'“”‘’（）()《》\[\]【】,，。.;；:：]", "", text or "").lower()


_JUDGEMENT_RATING = {
    ("supports", "strong"): "CC",
    ("supports", "weak"): "C",
    ("refutes", "strong"): "II",
    ("refutes", "weak"): "I",
}


def _rating_from_judgement(cell: dict) -> str | None:
    """先让评估器判方向与强度，再由二者推出档位，避免“理由说反驳、档位给中性”。"""
    direction = str(cell.get("direction") or "").strip().lower()
    if direction == "neutral":
        return "N"
    if direction not in ("supports", "refutes"):
        return None
    strength = str(cell.get("strength") or "").strip().lower()
    if strength not in ("strong", "weak"):
        strength = "weak"  # 没写强度时按弱档处理，不放大任何一侧
    return _JUDGEMENT_RATING[(direction, strength)]


def _cells_with_llm(case: dict, board: dict, sources: list[dict]) -> list[dict]:
    fallback = _build_matrix(board)
    if not gateway.is_llm_configured():
        return fallback
    evidence_ids = {e["id"] for e in board.get("evidence", [])}
    hypothesis_ids = {h["id"] for h in board.get("hypothesis", [])}
    if not evidence_ids or not hypothesis_ids:
        return fallback
    titles = {h["id"]: _norm_title(str(h.get("title") or "")) for h in board.get("hypothesis", [])}
    # 全部证据都要评，不再只取前 10 条；分批送，避免单次 JSON 过长被截断
    all_ids = [e["id"] for e in board.get("evidence", [])]
    window = _evidence_window(board, len(all_ids))
    per_batch = max(4, 36 // max(1, len(hypothesis_ids)))
    batches = [window[i:i + per_batch] for i in range(0, len(window), per_batch)]
    locale = case.get("analysis_lang", "zh-CN")
    jobs: list[tuple[str, str, str]] = []
    evaluators: list[str] = []
    for batch in batches:
        for evaluator in ("ach_evaluator#1", "ach_evaluator#2"):
            prompt = build_prompt(
                "ach_evaluator", case, locale, _board_summary(board),
                _passages(board, batch),
                "本次只评估下面这批证据（" + "、".join(batch) + "），逐条对照全部假设给分。"
                "逐格评估：这条证据对该假设是 supports / neutral / refutes，强度 strong 或 weak。"
                "rating 必须由 direction+strength 推出：supports+strong=CC，supports+weak=C，neutral=N，"
                "refutes+weak=I，refutes+strong=II。"
                "hypothesis_title 必须照抄 board_view 里该 hypothesis_id 的标题，不要自己改写。"
                "矩阵必须完整：这批每条证据都要对**全部假设**各给一格，不得省略；"
                "与该证据无关的假设也要显式给 neutral，漏掉一格等于默认它没被反驳。每格 rationale 不超过 30 字。",
            )
            jobs.append(("seat_strong_a", prompt, case["id"]))
            evaluators.append(evaluator)
    invocations = _invoke_concurrently(jobs) if jobs else []
    collected: list[dict] = []
    for evaluator, invocation in zip(evaluators, invocations):
        result = invocation.get("result") if isinstance(invocation.get("result"), dict) else {}
        cells = result.get("cells", [])
        if not isinstance(cells, list) or not cells:
            cells = _salvage_cells(str(result.get("raw") or ""))
        if not isinstance(cells, list):
            continue
        for cell in cells:
            if not isinstance(cell, dict):
                continue
            if cell.get("evidence_id") not in evidence_ids or cell.get("hypothesis_id") not in hypothesis_ids:
                continue
            # 标题对不上说明这格评的是另一个假设，整格作废
            claimed = _norm_title(str(cell.get("hypothesis_title") or ""))
            own = titles.get(cell["hypothesis_id"], "")
            if claimed and own and claimed not in own and own not in claimed:
                continue
            rating = _rating_from_judgement(cell) or cell.get("rating")
            if rating not in {"CC", "C", "N", "I", "II"}:
                continue
            collected.append({
                "evidence_id": cell["evidence_id"],
                "hypothesis_id": cell["hypothesis_id"],
                "rating": rating,
                "rationale": str(cell.get("rationale") or ""),
                "rated_by": [evaluator],
            })
    if collected:
        merged = merge_evaluator_cells(collected)
        return _complete_matrix(merged, window, sorted(hypothesis_ids))
    return fallback


def _complete_matrix(cells: list[dict], evidence_ids: list[str], hypothesis_ids: list[str]) -> list[dict]:
    """漏评的格子按中性补齐：不补的话，假设会靠“没被打分”白拿零反驳分。"""
    rated = {(c.get("evidence_id"), c.get("hypothesis_id")) for c in cells}
    completed = list(cells)
    for eid in evidence_ids:
        for hid in hypothesis_ids:
            if (eid, hid) in rated:
                continue
            completed.append({
                "id": f"mx_{eid}_{hid}",
                "evidence_id": eid,
                "hypothesis_id": hid,
                "rating": "N",
                "alternative_ratings": ["N"],
                "disagreement": False,
                "rating_conflict": False,
                "synthetic": False,
                "rationale": "评估器未对此组合打分，按中性计",
                "rated_by": ["backfill"],
                "backfilled": True,
            })
    return completed


def _build_matrix(board: dict) -> list[dict]:
    cells: list[dict] = []
    evidence = board.get("evidence", [])
    hypotheses = [h["id"] for h in board.get("hypothesis", [])] or ["hyp_001", "hyp_002", "hyp_003", "hyp_004"]
    for index, ev in enumerate(evidence[:12]):
        tags = set(ev.get("tags", []))
        cred = ev.get("credibility", 3)
        for j, hyp_id in enumerate(hypotheses):
            if "alibi" in tags or "location" in tags or "time" in tags:
                first = "CC" if cred <= 2 else "C"
                ratings = [first, "I", "N", "N"]
            elif "amount" in tags or "communication" in tags:
                ratings = ["N", "N", "N", "C"]
            else:
                ratings = ["N", "N", "C", "N"]
            rating = ratings[j % len(ratings)]
            if index % 5 == 2 and j == 2:
                rating = "I"  # preserve a genuine evaluator disagreement
            cells.append({
                "id": f"mx_{ev['id']}_{hyp_id}",
                "evidence_id": ev["id"],
                "hypothesis_id": hyp_id,
                "rating": rating,
                "rationale": f"rating={rating}; tags={','.join(sorted(tags)) or 'none'}",
                "rated_by": ["synthetic"],
                # 模型没给出可用评分时按标签合成的占位矩阵，不能当真实评估结果
                "synthetic": True,
            })
    return merge_evaluator_cells(cells)


def _build_attacks(board: dict, t: dict, lang: str = "zh-CN") -> list[dict]:
    stats_records = board.get("ach_stat", [])
    leading = stats_records[0]["leading_hypothesis_id"] if stats_records else "hyp_001"
    contradictions = board.get("contradiction", [])
    attacks = [
        {
            "id": "atk_001", "targets": [leading], "attack_type": t.get("attack.type.1", "independent_corroboration_missing"),
            "concrete_test": t.get("attack.test.1", ""), "expected_if_attack_valid": t.get("attack.expected.1", ""),
            "strength": "specific", "citations": [c["id"] for c in contradictions[:2]],
            "lang": lang, "translations": {},
        },
        {
            "id": "atk_002", "targets": [leading], "attack_type": t.get("attack.type.2", "alternative_explanation_ignored"),
            "concrete_test": t.get("attack.test.2", ""), "expected_if_attack_valid": t.get("attack.expected.2", ""),
            "strength": "specific", "citations": [e["id"] for e in board.get("evidence", [])[:2]],
            "lang": lang, "translations": {},
        },
    ]
    return attacks


def _generate_attacks(case: dict, board: dict, t: dict, run_id: str) -> list[dict]:
    """P8 由 red_team 真正提出攻击；它不参与 P5 发言，但这条流程固定归它。"""
    lang = case.get("analysis_lang", "zh-CN")
    fallback = _build_attacks(board, t, lang)
    role = get_role("red_team")
    if not role or not gateway.is_llm_configured():
        return fallback

    evidence_ids = [e["id"] for e in board.get("evidence", [])]
    by_id = {e["id"]: e for e in board.get("evidence", [])}
    hyp_ids = [h["id"] for h in board.get("hypothesis", [])]
    stats = (board.get("ach_stat") or [{}])[0]
    leading_id = stats.get("leading_hypothesis_id") or (hyp_ids[0] if hyp_ids else "")
    ranking = stats.get("ranking") or hyp_ids
    hypotheses = "\n".join(
        f"- {hid}：{next((h.get('title', '') for h in board.get('hypothesis', []) if h['id'] == hid), '')}"
        + f"（反驳分 {((stats.get('hypotheses') or {}).get(hid) or {}).get('refutation_score', '?')}）"
        for hid in ranking
    )
    support = []
    for cell in board.get("matrix_cell", []):
        if cell.get("hypothesis_id") != leading_id or cell.get("rating") not in ("CC", "C"):
            continue
        item = by_id.get(cell.get("evidence_id"))
        if item:
            support.append(f"- {item['id']}：{str(item.get('quote'))[:160]}")
    contradictions = "\n".join(
        f"- {c.get('id')}：{c.get('type')}（{', '.join(str(x) for x in (c.get('between') or []))}）"
        for c in board.get("contradiction", [])[:6]
    )

    task = "\n".join([
        f"red_team：针对当前领先假设 {leading_id} 构造可执行的反驳检验。",
        "每条攻击必须是一次真实可查的检验（写明查什么、结果如何就说明假设有问题），"
        "不要写“提请进一步核实”这类空话。",
        "targets 只能填下面出现过的假设 id；citation 只能填下面出现过的证据 id。",
        "事项 2 到 4 条，越具体越好。",
        "假设排序：\n" + (hypotheses or "（无）"),
        "领先假设所依据的证据：\n" + ("\n".join(support) or "（无）"),
        "已发现的时间冲突：\n" + (contradictions or "（无）"),
        '只输出 JSON：{"attacks": [{"targets": ["…"], "attack_type": "…", "concrete_test": "…", '
        '"expected_if_attack_valid": "…", "citations": ["…"], "strength": "specific"}]}',
    ])
    prompt = build_prompt("red_team", case, lang, _board_summary(board),
                          _passages(board, evidence_ids), task)
    try:
        invocation = gateway.invoke(role.get("model", {}).get("seat", "seat_strong_b"),
                                    prompt, case_id=case["id"])
    except Exception as exc:
        log.exception("red_team_invoke_failed")
        _emit(run_id, "attack_fallback", {"reason": str(exc)[:200]})
        return fallback

    result = invocation.get("result") if isinstance(invocation.get("result"), dict) else {}
    raw = result.get("attacks")
    if not isinstance(raw, list) or not raw:
        _emit(run_id, "attack_fallback", {"reason": "empty_result", "mode": invocation.get("mode")})
        return fallback

    attacks: list[dict] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        test = str(item.get("concrete_test") or "").strip()
        expected = str(item.get("expected_if_attack_valid") or "").strip()
        if len(test) < 10 or len(expected) < 6:
            continue
        targets = [hid for hid in (item.get("targets") or []) if hid in hyp_ids] or ([leading_id] if leading_id else [])
        citations = [cid for cid in (item.get("citations") or []) if cid in evidence_ids]
        attacks.append({
            "id": f"atk_{len(attacks) + 1:03d}",
            "targets": targets,
            "attack_type": str(item.get("attack_type") or "unspecified")[:60],
            "concrete_test": test[:400],
            "expected_if_attack_valid": expected[:300],
            "strength": "specific",
            "citations": citations[:4],
            "generated_by": "llm",
            "lang": lang,
            "translations": {},
        })
        if len(attacks) >= 4:
            break
    if not attacks:
        _emit(run_id, "attack_fallback", {"reason": "no_valid_item"})
        return fallback
    return attacks


def _build_gaps(board: dict, t: dict, lang: str = "zh-CN") -> list[dict]:
    """模板兜底：模型不可用或返回为空时，至少保证这一节有结构。"""
    stats = board.get("ach_stat", [{}])[0] if board.get("ach_stat") else {}
    hyp_ids = list((stats.get("hypotheses") or {}).keys())[:3] or ["hyp_001", "hyp_002", "hyp_003"]
    high_diagnosticity = any(
        item.get("grade") == "high" for item in (stats.get("diagnosticity") or {}).values()
    )
    priority = ["high" if high_diagnosticity else "medium", "medium", "low"]
    gaps = []
    for i in (1, 2, 3):
        gaps.append({
            "id": f"gap_{i:03d}",
            "question": t.get(f"gap.q{i}", ""),
            "helps_discriminate": hyp_ids[:2] if i == 1 else hyp_ids,
            "suggested_sources": [t.get("change.1", "")] if i == 1 else ["case_search", "timeline_query"],
            "priority": priority[i - 1],
            "legal_note_code": "collection_requires_jurisdictional_procedure",
            "legal_note_params": {"text_key": "legal_note.collection"},
            "lang": lang,
            "translations": {},
        })
    return gaps


def _generate_gaps(case: dict, board: dict, t: dict, run_id: str) -> list[dict]:
    """P9 由 gap_analyst 真正提出缺口；它不参与 P5 发言，但这条流程固定归它。"""
    lang = case.get("analysis_lang", "zh-CN")
    fallback = _build_gaps(board, t, lang)
    role = get_role("gap_analyst")
    if not role or not gateway.is_llm_configured():
        return fallback

    evidence_ids = [e["id"] for e in board.get("evidence", [])]
    hyp_ids = [h["id"] for h in board.get("hypothesis", [])]
    opinions = []
    for op in board.get("opinion", []):
        name = op.get("role_name") or op.get("role") or ""
        summary = str(op.get("summary") or "")[:300]
        cannot = str(op.get("cannot_conclude") or "")[:200]
        opinions.append(f"- {name}：结论要点 {summary}；尚不能得出 {cannot}")
    hypotheses = [f"- {h['id']}：{h.get('title', '')}（{str(h.get('statement') or '')[:120]}）"
                  for h in board.get("hypothesis", [])]
    attacks = [f"- {a.get('attack_type')}：{a.get('concrete_test', '')}" for a in board.get("attack", [])]
    thesis_text = str(_current_thesis(case["id"]).get("statement") or "")

    task_lines = [
        "gap_planning：列出本案还要补哪些材料才能真正区分下列假设。",
        "每条缺口必须写明具体材料名称（例如尸检报告、银行卡逐笔流水、微信登录设备与 IP、冰柜购置发票），"
        "不要写 case_search 这类内部工具名。",
        "helps_discriminate 只能填下面出现过的假设 id；priority 只能是 high/medium/low。",
        "事项控制在 3 到 6 条，按能否推翻领先假设排序。",
    ]
    if thesis_text:
        task_lines += [
            "主责分析师当前研判稿（缺口要服务于它：优先列出能推翻或坐实它当前判断、"
            "或能解开它列出的未决问题与下一步方向的具体材料；不要提与研判稿无关的泛泛缺口）：",
            thesis_text[:2200],
        ]
    task_lines += [
        "各专家结论：\n" + ("\n".join(opinions) or "（无）"),
        "待区分假设：\n" + ("\n".join(hypotheses) or "（无）"),
        "红队已提出的检验：\n" + ("\n".join(attacks) or "（无）"),
        '只输出 JSON：{"gaps": [{"question": "…", "helps_discriminate": ["…"], "suggested_sources": ["…"], "priority": "high"}]}',
    ]
    task = "\n".join(task_lines)
    prompt = build_prompt("gap_analyst", case, lang, _board_summary(board),
                          _passages(board, evidence_ids), task)
    try:
        invocation = gateway.invoke(role.get("model", {}).get("seat", "seat_expert_mid"),
                                    prompt, case_id=case["id"])
    except Exception as exc:
        log.exception("gap_invoke_failed")
        _emit(run_id, "gap_fallback", {"reason": str(exc)[:200]})
        return fallback

    result = invocation.get("result") if isinstance(invocation.get("result"), dict) else {}
    raw = result.get("gaps")
    if not isinstance(raw, list) or not raw:
        _emit(run_id, "gap_fallback", {"reason": "empty_result", "mode": invocation.get("mode")})
        return fallback

    gaps: list[dict] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            continue
        question = str(item.get("question") or "").strip()
        if len(question) < 8 or question in seen:
            continue
        seen.add(question)
        discriminate = [hid for hid in (item.get("helps_discriminate") or []) if hid in hyp_ids]
        sources = [str(s).strip() for s in (item.get("suggested_sources") or []) if str(s).strip()]
        priority = item.get("priority") if item.get("priority") in {"high", "medium", "low"} else "medium"
        gaps.append({
            "id": f"gap_{len(gaps) + 1:03d}",
            "question": question[:300],
            "helps_discriminate": discriminate or hyp_ids[:2],
            "suggested_sources": sources[:4],
            "priority": priority,
            "generated_by": "llm",
            "legal_note_code": "collection_requires_jurisdictional_procedure",
            "legal_note_params": {"text_key": "legal_note.collection"},
            "lang": lang,
            "translations": {},
        })
        if len(gaps) >= 6:
            break
    if not gaps:
        _emit(run_id, "gap_fallback", {"reason": "no_valid_item"})
        return fallback
    order = {"high": 0, "medium": 1, "low": 2}
    return sorted(gaps, key=lambda g: order.get(g["priority"], 1))


def schedule_answer(case_id: str, run_id: str, text: str, role_id: str,
                    reply_to: str | None = None) -> None:
    """聊天里 @ 某位专家时，让该专家在后台回答，不阻塞请求。"""
    import threading
    import uuid

    token = uuid.uuid4().hex[:8]

    def _worker() -> None:
        try:
            asyncio.run(_answer(case_id, run_id, text, role_id, reply_to, token))
        except Exception as exc:  # 回答失败不应影响会话
            log.exception("answer_failed %s", run_id)
            _emit(run_id, "answer_failed", {"role": role_id, "message": str(exc)})

    threading.Thread(target=_worker, daemon=True).start()


def schedule_answer_all(case_id: str, run_id: str, text: str, role_ids: list[str],
                        reply_to: str | None = None) -> None:
    """@all：按座位上顺序让每位专家各答一句，串行执行避免并发限流。"""
    import threading
    import uuid

    token = uuid.uuid4().hex[:8]

    def _worker() -> None:
        for index, role_id in enumerate(role_ids):
            try:
                asyncio.run(_answer(case_id, run_id, text, role_id, reply_to, f"{token}{index:02d}"))
            except Exception:
                log.exception("answer_failed %s %s", run_id, role_id)

    threading.Thread(target=_worker, daemon=True).start()


def schedule_report_refresh(case_id: str, run_id: str, note: str = "") -> None:
    """@主责角色 要求重新出报告时，用当前看板加用户追加内容重发简报并重渲染报告。"""
    import threading

    def _worker() -> None:
        try:
            case = db.get_case(case_id) or {}
            run = db.get_run(run_id) or {}
            locale = case.get("analysis_lang", "zh-CN")
            t = ui_locale(locale)
            _generate_briefing(case, _load_board(case_id), run, t, run_id, extra=note)
            _generate_report(case, _load_board(case_id), t, run_id)
            _emit(run_id, "report_refreshed", {"note": note[:120]})
        except Exception as exc:
            log.exception("report_refresh_failed %s", run_id)
            _emit(run_id, "report_refresh_failed", {"message": str(exc)})

    threading.Thread(target=_worker, daemon=True).start()


def schedule_report_regenerate(case_id: str, run_id: str, note: str = "") -> None:
    """结合分析结束后的用户追问，修订主责研判稿并生成新版本报告；旧版本保留。"""
    import threading

    def _worker() -> None:
        try:
            asyncio.run(_regenerate_report_with_followups(case_id, run_id, note))
        except Exception as exc:
            log.exception("report_regenerate_failed %s", run_id)
            _emit(run_id, "report_refresh_failed", {"message": str(exc)})

    threading.Thread(target=_worker, daemon=True).start()


async def _regenerate_report_with_followups(case_id: str, run_id: str, note: str = "") -> None:
    case = db.get_case(case_id)
    run = db.get_run(run_id)
    if not case or not run:
        return
    locale = case.get("analysis_lang", "zh-CN")
    t = ui_locale(locale)
    board = _load_board(case_id)
    lead_id = _lead_role_id(run)
    role = get_role(lead_id)
    turns = list(run.get("roundtable") or [])
    user_turns = [item for item in turns if item.get("role") == "user" and str(item.get("text") or "").strip()]
    if user_turns and role:
        thesis = _current_thesis(case_id)
        draft = str(thesis.get("statement") or "")
        if not draft:
            mine = next((item for item in board.get("opinion", []) if item.get("role") == lead_id), {})
            draft = str(mine.get("summary") or "")
        labels = {"question": "追问", "assertion": "线索陈述（未核实）", "hypothesis": "新假设",
                  "directive": "指令", "veto": "否决意见", "material": "补充材料"}
        lines = ["分析结束后用户又发来了以下追问或补充（按时间顺序）："]
        for index, item in enumerate(user_turns[-12:], 1):
            label = labels.get(str(item.get("kind") or "question"), "发言")
            lines.append(f"{index}. [{label}] {str(item.get('text') or '')[:500]}")
        answers = [item for item in turns if item.get("role") not in ("user", lead_id)
                   and str(item.get("text") or "").strip()][-6:]
        if answers:
            lines.append("专家即时回答摘录（供吸收，不要照抄）：")
            for item in answers:
                name = item.get("name") or localized_role(str(item.get("role") or ""), locale).get(
                    "name", str(item.get("role") or ""))
                lines.append(f"- {name}：{str(item.get('text') or '')[:260]}")
        extra = ("这是把用户后续追问整合进总结报告：吸收追问里提出的新角度、修正条件、用户约束和待查线索；"
                 "不要编造新证据；与既有证据冲突的内容不采纳；未被追问推翻的核心判断保持；"
                 "保留核心判断、关键依据、未决分歧和下一步方向。")
        prompt = build_prompt(
            lead_id, case, locale, _board_summary(board),
            _passages(board, _evidence_window(board)),
            _revision_lines(draft, "\n".join(lines), extra, with_reply=False),
        )
        invocation = gateway.invoke(role.get("model", {}).get("seat", "seat_strong_a"),
                                    prompt, case_id=case_id)
        result = _result_dict(invocation)
        statement = _first_text(result, _TEXT_KEYS)
        if statement and not looks_like_refusal(statement):
            adopted, rejected = _revision_lists(result)
            _save_thesis(case_id, run_id, lead_id, locale, statement, "结合追问重出报告", adopted, rejected)
    board = _load_board(case_id)
    _generate_briefing(case, board, run, t, run_id, extra=note or "结合分析结束后的用户追问重新出总结报告")
    _generate_report(case, _load_board(case_id), t, run_id)
    _emit(run_id, "report_refreshed", {"note": note[:120] or "结合追问重出报告"})


def append_user_turn(run: dict, kind: str, text: str) -> dict:
    """把用户发言作为圆桌里的一位参与者记入讨论流（无模型席位，但主责必须回应）。"""
    turns = list(run.get("roundtable") or [])
    turn = {"role": "user", "name": "用户", "kind": kind, "text": str(text or "").strip()[:1200],
            "ts": db.utcnow()}
    if not turn["text"]:
        return run
    run["roundtable"] = turns + [turn]
    db.put_run(run)
    return run


def schedule_user_revision(case_id: str, run_id: str, kind: str, text: str) -> None:
    """分析结束后用户再发言：主责按用户输入修订研判稿，并刷新简报与报告。"""
    import threading
    import uuid

    token = uuid.uuid4().hex[:8]

    def _worker() -> None:
        try:
            asyncio.run(_revise_thesis_after_user(case_id, run_id, kind, text, token))
        except Exception as exc:
            log.exception("user_revision_failed %s", run_id)
            _emit(run_id, "answer_failed", {"role": "user_revision", "message": str(exc)})

    threading.Thread(target=_worker, daemon=True).start()


async def _revise_thesis_after_user(case_id: str, run_id: str, kind: str, text: str,
                                    token: str) -> None:
    case = db.get_case(case_id)
    run = db.get_run(run_id)
    if not case or not run:
        return
    locale = case.get("analysis_lang", "zh-CN")
    t = ui_locale(locale)
    board = _load_board(case_id)
    lead_id = _lead_role_id(run)
    role = get_role(lead_id)
    if not role:
        return
    thesis = _current_thesis(case_id)
    draft = str(thesis.get("statement") or "")
    if not draft:
        mine = next((item for item in board.get("opinion", []) if item.get("role") == lead_id), {})
        draft = str(mine.get("summary") or "")
    labels = {"question": "追问", "assertion": "线索陈述（尚未核实）", "hypothesis": "新假设",
              "directive": "指令", "veto": "否决意见"}
    label = labels.get(kind, "发言")
    extra = ""
    if kind == "assertion":
        extra = "用户说的是尚未核实的线索，只能记为待核线索或列入待查项，不得写成已证实事实，除非有证据支持。"
    elif kind == "directive":
        extra = "用户是本案委托方/决策者，其指令必须体现在修订稿的下一步排查方向或优先级中。"
    elif kind == "hypothesis":
        extra = "用户提出了新假设；判断它是否已被现有材料覆盖、或需要什么检验，不必直接当成领先假设。"
    elif kind == "veto":
        extra = "用户否决了此前依赖的对象，修订稿不得再把它当作依据。"
    feedback = f"用户在分析结束后发来{label}：{text[:800]}"
    if kind == "question":
        feedback += "\n请直接回应用户的问题，并在必要时修订研判稿。"
    task = _revision_lines(draft, feedback, extra, with_reply=True)
    prompt = build_prompt(lead_id, case, locale, _board_summary(board),
                          _passages(board, _evidence_window(board)), task)
    invocation = gateway.invoke(role.get("model", {}).get("seat", "seat_strong_a"),
                                prompt, case_id=case_id)
    result = _result_dict(invocation)
    statement = _first_text(result, _TEXT_KEYS)
    if not statement or looks_like_refusal(statement):
        return
    adopted, rejected = _revision_lists(result)
    _save_thesis(case_id, run_id, lead_id, locale, statement, "用户发言", adopted, rejected)
    reply = _first_text(result, _REPLY_KEYS) or statement[:200]
    citations = result.get("citations") if isinstance(result.get("citations"), list) else []
    refs = [cid for cid in citations if isinstance(cid, str)][:5]
    run = db.get_run(run_id) or run
    turns = list(run.get("roundtable") or [])
    run["roundtable"] = turns + [{"role": lead_id, "text": reply[:900], "refs": refs}]
    db.put_run(run)
    await _speak(run_id, lead_id, f"user_{token}", reply[:900], refs)
    board = _load_board(case_id)
    _generate_briefing(case, board, run, t, run_id)
    _generate_report(case, _load_board(case_id), t, run_id)
    _emit(run_id, "report_refreshed", {"note": text[:120]})


async def _answer(case_id: str, run_id: str, text: str, role_id: str,
                  reply_to: str | None, token: str) -> None:
    """圆桌追问的即时回答：直接回应这句话，不复述方法模板，也不重贴整份结论。"""
    case = db.get_case(case_id)
    run = db.get_run(run_id)
    role = get_role(role_id)
    if not case or not run or not role:
        return
    board = _load_board(case_id)
    locale = case.get("analysis_lang", "zh-CN")
    localized = localized_role(role_id, locale)
    mine = next((item for item in board.get("opinion", []) if item.get("role") == role_id), {})
    question = re.sub(r"@\S+\s*", "", str(text or "")).strip() or str(text or "").strip()
    thesis = _current_thesis(case_id)
    lines = [
        f"你是{localized.get('name', role_id)}。风格：{localized.get('style', '')}",
        f"用户在圆桌里的当前追问：{question[:800]}",
        "这是即时对话追问，不是重新做一次完整分析。必须直接回答用户这句话在问什么，"
        "第一句先正面表态（是/不是/部分成立/取决于什么），随后用 2 到 3 句给出理由、条件或反例。",
        "不要重复你此前的整段结论，不要套用‘步骤1/2/3’或方法标签，不要写六段模板；"
        "如果用户用了类比，要点明类比成立和不成立的地方；总长不超过 220 字。",
        '只输出 JSON：{"summary": "回答正文"}，不要输出其他字段。',
    ]
    if mine.get("summary"):
        lines.append("你此前的核心立场（只作背景，不要整段抄）：" + str(mine["summary"])[:400])
    if thesis.get("statement"):
        lines.append("主责当前研判结论（供参考，不要整段复述）：" + str(thesis["statement"])[:500])
    if reply_to:
        lines.append("用户引用了这句话：" + reply_to[:300])
    recent = []
    for item in (run.get("roundtable") or [])[-6:]:
        name = item.get("name") or localized_role(item.get("role", ""), locale).get("name", item.get("role", ""))
        snippet = str(item.get("text") or "").strip()
        if snippet and item.get("role") != "user":
            recent.append(f"- {name}：{snippet[:260]}")
    if recent:
        lines.append("最近其他发言（避免重复别人刚说过的角度，有补充直接说补充）：\n" + "\n".join(recent[-4:]))
    prompt = "\n\n".join(lines)
    invocation = gateway.invoke(role.get("model", {}).get("seat", "seat_expert_mid"),
                                prompt, case_id=case_id)
    result = _result_dict(invocation)
    answer = _first_text(result, _BRIEF_KEYS + _REPLY_KEYS + _TEXT_KEYS)
    if not answer or looks_like_refusal(answer):
        return
    refs = [cid for cid in result.get("citations", []) if isinstance(cid, str)][:4]
    # 把即时回答写回圆桌，后续被 @ 的角色能看到刚才已经有人说过什么
    run = db.get_run(run_id) or run
    turns = list(run.get("roundtable") or [])
    run["roundtable"] = turns + [{
        "role": role_id, "name": localized.get("name", role_id),
        "text": answer[:900], "refs": refs,
    }]
    db.put_run(run)
    await _speak(run_id, role_id, f"ans_{token}", answer[:900], refs)


async def _roundtable(case: dict, board: dict, run: dict, t: dict, run_id: str) -> str:
    role_ids = [role_id for role_id in (run.get("role_ids") or []) if get_role(role_id)]
    if not role_ids:
        role_ids = ["lead_investigator"]
    lead_id = _lead_role_id(run)
    # 其他专家先发言，主责最后听完全部补充与质证再修订研判稿
    ordered = [role_id for role_id in role_ids if role_id != lead_id]
    if lead_id in role_ids:
        ordered.append(lead_id)
    role_ids = ordered
    while run.get("cursor", 0) < len(role_ids):
        index = run["cursor"]
        role_id = role_ids[index]
        must_speak = role_id == lead_id
        transcript = run.get("roundtable") or []
        if role_id == lead_id:
            text, refs = _lead_roundtable_speech(case, t, run, transcript, run_id)
        else:
            text, refs = _roundtable_speech(case, board, role_id, transcript, t, must_speak=must_speak)
        if not text and not must_speak:
            run["cursor"] = index + 1
            db.put_run(run)
            continue
        run["roundtable"] = transcript + [{"role": role_id, "text": text, "refs": refs}]
        run["cursor"] = index + 1
        db.put_run(run)
        await _speak(run_id, role_id, f"rt_{index:03d}", text, refs)
        if run["mode"] == "collab":
            run["status"] = "waiting"
            db.put_run(run)
            return "WAIT"
    run["roundtable_done"] = True
    db.put_run(run)
    return "CONTINUE"


def _is_no_comment(text: str) -> bool:
    stripped = text.strip().strip("。.！!~、,， \t\n")
    return not stripped or stripped in {"无补充", "无", "无意见", "没有补充", "无补充意见",
                                        "跳过", "暂不发言", "不发言", "不予补充"}


def _roundtable_speech(case: dict, board: dict, role_id: str,
                       transcript: list[dict], t: dict, must_speak: bool = False) -> tuple[str, list[str]]:
    """专家圆桌发言：对照主责研判稿，只提专业上能补充、纠正或反对的点；没补充可不说。"""
    role = get_role(role_id) or {}
    locale = case.get("analysis_lang", "zh-CN")
    mine = next((item for item in board.get("opinion", []) if item.get("role") == role_id), {})
    base = str(mine.get("summary") or "")
    thesis = str(_current_thesis(case["id"]).get("statement") or "")
    lines = ["roundtable：用口语化中文说 120 至 200 字。",
             "所有人的发言都是在完善主责分析师的研判，不是各自再写一份总结；不要罗列证据编号，不要整段复述自己的报告。"]
    if thesis:
        lines.append("主责分析师当前研判稿（供你对照，不要复述）：" + thesis[:1400])
        lines.append("只提你专业上能补充、纠正或反对主责研判的点；主责已经说过的不要重复。")
    else:
        lines.append("结合你自己的复核结论，提出你能补充或纠正本案判断的专业要点。")
    lines.append("没有新的补充就直接返回空字符串（summary 为空），不要为了发言而复述别人的结论。")
    if must_speak:
        lines.append("你是本案主责分析师，必须发言。")
    if transcript:
        lines.append("此前发言：")
        for item in transcript[-5:]:
            name = item.get("name") or localized_role(item["role"], locale).get("name", item["role"])
            lines.append(f"- {name}：{str(item['text'])[:300]}")
    if base:
        lines.append("你的复核结论摘要（仅供你自己参考）：" + base[:600])
    prompt = build_prompt(role_id, case, locale, _board_summary(board),
                          _passages(board, _evidence_window(board)), "\n".join(lines))
    invocation = gateway.invoke(role.get("model", {}).get("seat", "seat_expert_mid"),
                                prompt, case_id=case["id"])
    result = invocation.get("result") if isinstance(invocation.get("result"), dict) else {}
    text = str(result.get("summary") or "").strip()
    if _is_no_comment(text):
        if not must_speak:
            return "", []
        text = base or t.get("utterance.roundtable.intro", "")
    refs = [cid for cid in result.get("citations", []) if isinstance(cid, str)][:5] or list(mine.get("citations") or [])[:3]
    return text[:1200], refs


def _lead_roundtable_speech(case: dict, t: dict, run: dict, transcript: list[dict],
                            run_id: str) -> tuple[str, list[str]]:
    """主责在圆桌最后发言：听完专家补充/质证、红队攻击与控辩观点后修订研判稿。"""
    role_id = _lead_role_id(run)
    role = get_role(role_id) or {}
    locale = case.get("analysis_lang", "zh-CN")
    board = _load_board(case["id"])
    thesis = _current_thesis(case["id"])
    draft = str(thesis.get("statement") or "")
    mine = next((item for item in board.get("opinion", []) if item.get("role") == role_id), {})
    if not draft:
        draft = str(mine.get("summary") or "")
    feedback = ["圆桌发言与质证意见："]
    for item in transcript[-8:]:
        name = item.get("name") or localized_role(item["role"], locale).get("name", item["role"])
        feedback.append(f"- {name}：{str(item['text'])[:350]}")
    attacks = board.get("attack") or []
    if attacks:
        feedback.append("红队攻击与检验：")
        for attack in attacks[:4]:
            feedback.append(f"- {str(attack.get('attack_type') or '')[:80]}："
                            f"{str(attack.get('concrete_test') or '')[:220]}")
    legal = [o for o in (board.get("opinion") or [])
             if o.get("role") in ("prosecutor_view", "defense_counsel")]
    if legal:
        feedback.append("控辩双方观点：")
        for op in legal:
            name = localized_role(op.get("role", ""), locale).get("name", op.get("role", ""))
            feedback.append(f"- {name}：{str(op.get('summary') or '')[:450]}")
    task = _revision_lines(draft, "\n".join(feedback))
    prompt = build_prompt(role_id, case, locale, _board_summary(board),
                          _passages(board, _evidence_window(board)), task)
    try:
        invocation = gateway.invoke(role.get("model", {}).get("seat", "seat_strong_a"),
                                    prompt, case_id=case["id"])
    except Exception:
        log.exception("lead_roundtable_revision_failed")
        invocation = {}
    result = _result_dict(invocation)
    statement = _first_text(result, _TEXT_KEYS)
    if statement and not looks_like_refusal(statement):
        adopted, rejected = _revision_lists(result)
        _save_thesis(case["id"], run_id, role_id, locale, statement, "P8", adopted, rejected)
        citations = result.get("citations") if isinstance(result.get("citations"), list) else []
        refs = [cid for cid in citations if isinstance(cid, str)][:5] or list(mine.get("citations") or [])[:3]
        return statement[:1800], refs
    return _roundtable_speech(case, board, role_id, transcript, t, must_speak=True)


def _lead_role_id(run: dict) -> str:
    """主责角色：优先推荐配置指定的主责，其次 lead_investigator，最后取选角顺序第一位。"""
    ids = [role_id for role_id in (run.get("role_ids") or []) if get_role(role_id)]
    declared = run.get("lead_role_id")
    if declared and declared in ids:
        return declared
    if "lead_investigator" in ids:
        return "lead_investigator"
    return ids[0] if ids else "lead_investigator"


def _generate_briefing(case: dict, board: dict, run: dict, t: dict, run_id: str,
                       extra: str = "") -> None:
    """由主责角色对外发布侧写简报：四段叙事，正文不出现证据编号。"""
    if not gateway.is_llm_configured():
        return
    role_id = _lead_role_id(run)
    role = get_role(role_id)
    if not role:
        return
    locale = case.get("analysis_lang", "zh-CN")
    light = (run or {}).get("profile") == "light"
    role_name = localized_role(role_id, locale).get("name", role_id)
    stats_records = board.get("ach_stat", [])
    stats = stats_records[0] if stats_records else {}
    leading = next((h for h in board.get("hypothesis", [])
                    if h.get("id") == stats.get("leading_hypothesis_id")), None)
    facts = [str(e.get("what") or e.get("statement") or "")[:120]
             for e in (board.get("evidence") or [])[:12]]
    thesis = _current_thesis(case["id"])
    thesis_text = str(thesis.get("statement") or "")
    opinions_text = []
    if not thesis_text:
        for item in (board.get("opinion") or [])[:8]:
            name = localized_role(item.get("role", ""), locale).get("name", item.get("role", ""))
            opinions_text.append(f"- {name}：{str(item.get('summary') or '')[:350]}")
    blocks = [
        f"你是本次咨询的主责分析师（{role_name}）。风格要求：{localized_role(role_id, locale).get('style', '')}",
        f"用户问题：{case.get('question', '')}",
        "材料要点（不要引用编号）：\n" + "\n".join(f"- {f}" for f in facts if f),
    ]
    research_notes = board.get("research") or []
    if research_notes:
        blocks.append(
            "联网资料（外部公开信息，仅作背景参考；引用时写明来源站点或日期，不要编造链接）：\n"
            + web_research.format_research_for_prompt(research_notes, limit=6)
        )
    if extra:
        blocks.append(
            "用户追加的内容（尚未核实、未进入证据池，只能作为待核线索，不得当作已证实事实）：" + extra[:800]
        )
    if thesis_text:
        blocks.append("你的最终研判稿（已由你综合各轮专家补充与质证修订形成，简报必须以它为准，不要另起结论）：\n"
                      + thesis_text[:4000])
    if leading:
        blocks.append("当前评估最高的情形（供你判断，不要照搬措辞）：" + str(leading.get("statement") or "")[:400])
    if opinions_text:
        blocks.append("各专家结论：\n" + "\n".join(opinions_text))
    attacks = board.get("attack") or []
    if attacks:
        blocks.append("未解决的分歧：" + "；".join(str(a.get("test") or a.get("type"))[:120] for a in attacks[:4]))
    gaps = sorted(board.get("gap") or [], key=lambda g: g.get("priority", 3))[:5]
    if gaps:
        blocks.append("待补材料：" + "；".join(str(g.get("what") or g.get("mission") or "")[:100] for g in gaps))
    if light:
        blocks.append(
            "请直接回答用户的问题，分成四段自然段，段与段之间空一行：\n"
            "第一段：用两三句复述你的处境判断与核心结论（推荐怎么做、不建议怎么做）。\n"
            "第二段：给出推荐方案和理由，写清选项之间的取舍，不要只罗列两方观点。\n"
            "第三段：说明主要风险信号、止损线，以及接下来最值得做的 2 到 4 个可执行动作（含核实什么、观察多久）。\n"
            "第四段：边界与推翻条件，说明哪些是推断、哪些信息还缺，什么新情况会改变建议。"
        )
        blocks.append(
            "硬性要求：不要写小标题、不要分点编号、不要出现证据或假设编号、不要堆方法标签；"
            "不要写“调取卷宗、保管链、构成要件”这类办案用语；不要引入研判稿之外的新结论；总长450至800字；"
            "如有联网资料，可引用其中的关键数字并说明来源，但不得把它当成已核实事实；"
            '只输出 JSON：{"summary": "建议正文，四段之间空一行"}，不要输出其它解释。'
        )
    else:
        blocks.append(
            "请以案情室口头简报的方式写四段自然段，段与段之间空一行：\n"
            "第一段：发生了什么，两三句讲清已核实的核心事实。\n"
            "第二段：最可能的情形，一到两个，说明理由，每条带置信词（很可能/可能/无法判断）。\n"
            "第三段：下一步查什么，按优先级给三到五条具体动作，写清查谁、查什么、查哪份记录。\n"
            "第四段：边界，现在不能说什么（不得指认个人、不做人格诊断），以及什么新证据会推翻上述判断。"
        )
        blocks.append(
            "硬性要求：不要写小标题、不要分点编号、不要出现“步骤”“现场完整性”“MO”“签名”等方法标签，"
            "不要出现任何证据或假设编号；不要引入研判稿之外的新结论；总长600至900字；"
            '只输出 JSON：{"summary": "简报正文，四段之间空一行"}，不要输出其它解释。'
        )
    prompt = "\n\n".join(blocks)
    invocation = gateway.invoke(role.get("model", {}).get("seat", "seat_strong_a"),
                                prompt, case_id=case["id"])
    result = _result_dict(invocation)
    text = _first_text(result, _BRIEF_KEYS)
    if not text or looks_like_refusal(text):
        text = ""
    if not text:
        longer = [v for v in result.values()
                  if isinstance(v, str) and len(v) > 60 and not looks_like_refusal(v)]
        text = max(longer, key=len) if longer else ""
    if not text and thesis_text:
        text = thesis_text
    if not text:
        return
    text = re.sub(r"[(（\[【]?\s*(?:ev|hyp|mx|att|gap|iss|src)_[0-9a-zA-Z_]+[)）\]】]?", "", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    text = re.sub(r"，\s*，", "，", text).strip()
    run["briefing"] = {"role": role_id, "role_name": role_name, "text": text[:2400]}
    db.put_run(run)
    db.upsert_board(case["id"], "briefing", {
        "id": "briefing_001",
        "role": role_id,
        "role_name": role_name,
        "text": text[:2400],
    })
    _emit(run_id, "briefing_ready", {"role": role_id, "role_name": role_name})


def _generate_report(case: dict, board: dict, t: dict, run_id: str) -> None:
    stats_records = board.get("ach_stat", [])
    stats = stats_records[0] if stats_records else {
        "ranking": [], "hypotheses": {}, "diagnosticity": {}, "leading_hypothesis_id": None,
    }
    leading_id = stats.get("leading_hypothesis_id")
    leading = next((h for h in board.get("hypothesis", []) if h["id"] == leading_id), None)
    evidence = board.get("evidence", [])
    cells = board.get("matrix_cell", [])
    # 画像跨角色合并：同一维度只取第一个给出内容的角色，避免互相矛盾
    profile_dims = ["sex_age", "relationship_to_victims", "access_and_cover", "lifestyle_routine",
                    "social_and_risk", "residence_transport", "likely_prior", "why_now"]
    profile_rows: list[dict] = []
    seen_dims: set[str] = set()
    evidence_id_set = {e["id"] for e in evidence}
    for op in board.get("opinion", []):
        profile = op.get("offender_profile") if isinstance(op.get("offender_profile"), dict) else {}
        for dim in profile_dims:
            if dim in seen_dims:
                continue
            item = profile.get(dim)
            if not isinstance(item, dict):
                continue
            value = str(item.get("value") or "").strip()
            if not value:
                continue
            seen_dims.add(dim)
            profile_rows.append({
                "dimension": t.get(f"profile.{dim}", dim),
                "value": value[:220],
                "basis": [b for b in (item.get("basis") or []) if b in evidence_id_set][:3],
                "falsifier": str(item.get("falsifier") or "").strip()[:180],
                "role": op.get("role_name") or op.get("role") or "",
            })
    by_id = {e["id"]: e for e in evidence}
    hyp_titles = {h["id"]: str(h.get("title") or h["id"]) for h in board.get("hypothesis", [])}
    support_rank = {"CC": 0, "C": 1}
    refute_rank = {"II": 0, "I": 1}
    support: list[tuple[int, dict]] = []
    refute: list[tuple[int, dict]] = []
    for cell in cells:
        if cell.get("hypothesis_id") != leading_id:
            continue
        item = by_id.get(cell.get("evidence_id"))
        if not item:
            continue
        rating = cell.get("rating")
        entry = {
            "id": item["id"],
            "source_id": item.get("source_id", ""),
            "rating": rating,
            "rationale": str(cell.get("rationale") or "").strip(),
            "quote": str(item.get("quote") or "").strip()[:220],
        }
        if rating in support_rank:
            support.append((support_rank[rating], entry))
        elif rating in refute_rank:
            refute.append((refute_rank[rating], entry))
    # 依据要来自对这条假设打支持分的格子，而不是证据窗口里的前几条
    leading_support = [entry for _, entry in sorted(support, key=lambda x: x[0])][:6]
    leading_refute = [entry for _, entry in sorted(refute, key=lambda x: x[0])][:6]
    independent = len({entry["source_id"] for entry in leading_support})
    refuted = sum(1 for c in cells if c.get("hypothesis_id") == leading_id and c.get("rating") in ("I", "II"))
    confidence = confidence_from_counts(independent, refuted, 1 if leading else 3)
    locale = case.get("analysis_lang", "zh-CN")
    legal_role_ids = {"prosecutor_view", "defense_counsel"}
    expert_opinions: list[dict] = []
    legal_opinions: list[dict] = []
    for op in board.get("opinion", []):
        role_id = op.get("role") or ""
        summary = str(op.get("summary") or "").strip()
        if not summary:
            continue
        role = localized_role(role_id, locale) if get_role(role_id) else {}
        item = {
            "role": role_id,
            "role_name": role.get("name") or op.get("role_name") or role_id,
            "summary": summary,
        }
        if role_id in legal_role_ids:
            legal_opinions.append(item)
        else:
            expert_opinions.append(item)
    thesis = _current_thesis(case["id"])
    thesis_changes = thesis.get("changes") or []
    run_meta = db.get_run(run_id) or {}
    change_items: list[str] = []
    if leading:
        for pred in (leading.get("untested_predictions") or []):
            text = str(pred).strip()
            if text:
                change_items.append(text[:320])
    for attack in (board.get("attack") or []):
        expected = str(attack.get("expected_if_attack_valid") or "").strip()
        if expected:
            change_items.append(t.get("report.change.redteam", "红队检验") + "：" + expected[:280])
        if len(change_items) >= 6:
            break
    if not change_items:
        change_items = [t.get("change.1", ""), t.get("change.2", "")]
    change_items = change_items[:6]
    llm_used = any(op.get("generated_by") == "llm" for op in board.get("opinion", []))
    machine_translation = bool(
        set(case.get("source_langs") or [])
        - set(case.get("report_langs") or [case.get("analysis_lang", "zh-CN")])
    )
    payload = {
        "t": t,
        "case": case,
        "light": run_meta.get("profile") == "light",
        "briefing": (board.get("briefing") or [None])[0],
        "thesis": thesis or None,
        "thesis_adopted": [c for c in thesis_changes if c.get("decision") == "adopted"],
        "thesis_rejected": [c for c in thesis_changes if c.get("decision") == "rejected"],
        "sources": db.list_sources(case["id"]),
        "research_notes": board.get("research", []),
        "evidence": evidence,
        "events": board.get("event", []),
        "hypotheses": board.get("hypothesis", []),
        "hyp_titles": hyp_titles,
        "stats": stats,
        "cells": cells,
        "attacks": board.get("attack", []),
        "gaps": board.get("gap", []),
        "contradictions": board.get("contradiction", []),
        "issues": board.get("issue", []),
        "fact_only": bool(case.get("fact_only")),
        "leading": leading,
        "leading_support": leading_support,
        "leading_refute": leading_refute,
        "expert_opinions": expert_opinions,
        "legal_opinions": legal_opinions,
        "profile_rows": profile_rows,
        "confidence": confidence,
        "confidence_basis": t.get("confidence.basis", ""),
        "change_items": change_items,
        "llm_used": llm_used,
        "machine_translation": machine_translation,
        "generated_at": db.utcnow(),
    }
    markdown = render_markdown(payload)
    version = db.latest_report_version(case["id"]) + 1
    db.put_report(case["id"], version, "md", markdown.encode("utf-8"))
    db.put_report(case["id"], version, "pdf", render_pdf(markdown))
    db.put_report(case["id"], version, "docx", render_docx(markdown))
    _emit(run_id, "report_ready", {"version": version, "formats": ["md", "pdf", "docx"]})
