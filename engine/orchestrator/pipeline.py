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
from ..qc.method_gate import check_method_output
from ..report.render import render_docx, render_markdown, render_pdf
from ..runtime.roles import build_prompt, gateway, get_role, list_roles, localized_role
from .squad import recommend_roles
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


def start_run(case_id: str, mode: str = "auto", role_ids: list[str] | None = None) -> dict:
    # 有未抽取过的新材料时走增量：保留已抽出的证据与实体，只重算依赖结论的看板
    state = db.get_board_record(case_id, "intake", "intake_001") or {}
    done_sources = set(state.get("extracted_sources") or [])
    pending = [s["id"] for s in db.list_sources(case_id) if s["id"] not in done_sources]
    incremental = bool(done_sources and pending)
    if incremental:
        db.clear_board_kinds(case_id, ["hypothesis", "matrix_cell", "ach_stat", "attack", "opinion",
                                       "briefing", "gap", "contradiction", "issue"])
    else:
        db.clear_case_analysis(case_id)
    # 预算按案件累计，重跑不清零的话第三次之后会静默降级成 heuristic
    db.reset_budget(case_id)
    case = db.get_case(case_id) or {}
    selected: list[str] | None = None
    squad_source = "auto"
    squad_reason = ""
    if role_ids:
        valid = {role["id"] for role in list_roles()}
        selected = [role_id for role_id in role_ids if role_id in valid]
        if selected:
            squad_source = "manual"
    if not selected:
        selected, squad_reason = recommend_roles(case, db.list_sources(case_id))
        squad_source = "auto"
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
        "squad_source": squad_source,
        "squad_reason": squad_reason,
        "incremental": incremental,
        "new_sources": pending if incremental else [],
    }
    db.put_run(run)
    db.audit(case_id, "orchestrator", "run_started",
             {"run_id": run["id"], "mode": mode, "squad": squad_source, "roles": selected,
              "budget_reset": True, "incremental": incremental, "new_sources": run["new_sources"]})
    _emit(run["id"], "squad_selected",
          {"roles": selected, "source": squad_source, "reason": squad_reason})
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
        gate = check_gate(phase, case, sources, board)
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
            result = invocation.get("result") if isinstance(invocation.get("result"), dict) else {}
            citations = [cid for cid in result.get("citations", []) if cid in evidence_ids]
            uncertainty = result.get("uncertainty")
            if uncertainty not in {"high", "medium", "low", "insufficient"}:
                uncertainty = "insufficient"
            existing = db.get_board_record(case["id"], "opinion", f"op_{role_id}") or {}
            summary = str(result.get("summary") or "").strip()
            opinion = {
                "id": f"op_{role_id}",
                "role": role_id,
                "lang": locale,
                # 第二轮是补充，不覆盖第一轮的独立结论
                "summary": summary or existing.get("summary") or localized.get("mission", ""),
                "cannot_conclude": str(result.get("cannot_conclude") or t.get("opinion.cannot_conclude", "")),
                "uncertainty": uncertainty,
                "uncertainty_note": t.get("opinion.uncertainty", ""),
                "predictions": result.get("predictions", []) if isinstance(result.get("predictions"), list) else [],
                "citations": citations or evidence_ids[:3],
                "translations": {},
                "generated_by": "llm" if invocation.get("mode") == "llm" else "heuristic",
                "conclusion_level": result.get("conclusion_level"),
                "confidence": result.get("confidence"),
                "method_basis": result.get("method_basis"),
                "limitations": result.get("limitations"),
                "invocation": {k: v for k, v in invocation.items() if k != "result"},
            }
            if utt_prefix == "p5b":
                opinion["discussion_reply"] = summary
                if existing.get("summary"):
                    opinion["summary"] = existing["summary"]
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

        # 第二轮：逐个讨论，每人能看到此前所有人（含第一轮结论与本轮回应）
        for role_id, role, localized in seats:
            prompt = build_prompt(role_id, case, locale, _board_summary(board),
                                  _passages(board, evidence_ids), _expert_task(discussion))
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
        attacks = _generate_attacks(case, board, t, run_id)
        for attack in attacks:
            db.upsert_board(case["id"], "attack", attack)
            _emit(run_id, "contradiction_found", {"id": attack["id"], "type": "red_team_attack"})
        locale = case.get("analysis_lang", "zh-CN")
        evidence_ids = _evidence_window(board)
        for role_id in (() if case.get("fact_only") else ("prosecutor_view", "defense_counsel")):
            role = get_role(role_id) or {}
            localized = localized_role(role_id, locale)
            invocation: dict = {}
            result: dict = {}
            if role:
                prompt = build_prompt(role_id, case, locale, _board_summary(board),
                                      _passages(board, evidence_ids), "legal_review")
                invocation = gateway.invoke(role.get("model", {}).get("seat", "seat_expert_mid"),
                                            prompt, case_id=case["id"])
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
                "counterparty_incentive_analyst"]
LEGAL_ROLES = {"evidence_law_officer", "defense_counsel", "prosecutor_view", "issue_spotter"}


def _evidence_window(board: dict, limit: int = 28) -> list[str]:
    """按来源轮转取样，保证每份材料都有代表，避免专家只看到某一卷的开头几句。"""
    grouped: dict[str, list[str]] = {}
    for item in board.get("evidence", []):
        grouped.setdefault(item.get("source_id", ""), []).append(item["id"])
    picked: list[str] = []
    depth = 0
    while len(picked) < limit:
        added = False
        for ids in grouped.values():
            if depth < len(ids) and len(picked) < limit:
                picked.append(ids[depth])
                added = True
        if not added:
            break
        depth += 1
    return picked


def _board_summary(board: dict) -> dict:
    return {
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
    titles = {h["id"]: _norm_title(str(h.get("title") or "")) for h in board.get("hypothesis", [])}
    window = _evidence_window(board, 10)
    locale = case.get("analysis_lang", "zh-CN")
    collected: list[dict] = []
    for evaluator in ("ach_evaluator#1", "ach_evaluator#2"):
        prompt = build_prompt(
            "ach_evaluator", case, locale, _board_summary(board),
            _passages(board, window),
            "逐格评估：这条证据对该假设是 supports / neutral / refutes，强度 strong 或 weak。"
            "rating 必须由 direction+strength 推出：supports+strong=CC，supports+weak=C，neutral=N，"
            "refutes+weak=I，refutes+strong=II。"
            "hypothesis_title 必须照抄 board_view 里该 hypothesis_id 的标题，不要自己改写。"
            "只输出 direction 不是 neutral 的格子，每个假设最多 6 格；rationale 不超过 30 字。",
        )
        invocation = gateway.invoke("seat_strong_a", prompt, case_id=case["id"])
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
    if len(collected) >= max(3, len(hypothesis_ids) * 2):
        return merge_evaluator_cells(collected)
    return fallback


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

    task = "\n".join([
        "gap_planning：列出本案还要补哪些材料才能真正区分下列假设。",
        "每条缺口必须写明具体材料名称（例如尸检报告、银行卡逐笔流水、微信登录设备与 IP、冰柜购置发票），"
        "不要写 case_search 这类内部工具名。",
        "helps_discriminate 只能填下面出现过的假设 id；priority 只能是 high/medium/low。",
        "事项控制在 3 到 6 条，按能否推翻领先假设排序。",
        "各专家结论：\n" + ("\n".join(opinions) or "（无）"),
        "待区分假设：\n" + ("\n".join(hypotheses) or "（无）"),
        "红队已提出的检验：\n" + ("\n".join(attacks) or "（无）"),
        '只输出 JSON：{"gaps": [{"question": "…", "helps_discriminate": ["…"], "suggested_sources": ["…"], "priority": "high"}]}',
    ])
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


async def _answer(case_id: str, run_id: str, text: str, role_id: str,
                  reply_to: str | None, token: str) -> None:
    case = db.get_case(case_id)
    run = db.get_run(run_id)
    role = get_role(role_id)
    if not case or not run or not role:
        return
    board = _load_board(case_id)
    locale = case.get("analysis_lang", "zh-CN")
    mine = next((item for item in board.get("opinion", []) if item.get("role") == role_id), {})
    lines = [f"user_question：{text[:800]}"]
    if reply_to:
        lines.append("用户引用了这句话：" + reply_to[:300])
    if mine.get("summary"):
        lines.append("你此前的结论摘要（回答不要与它自相矛盾）：" + str(mine["summary"])[:500])
    lines.append("直接回答用户，200 至 350 字；有把握才下结论，材料不足就说清楚缺哪一份材料。")
    prompt = build_prompt(role_id, case, locale, _board_summary(board),
                          _passages(board, _evidence_window(board, 16)), "\n".join(lines))
    invocation = gateway.invoke(role.get("model", {}).get("seat", "seat_expert_mid"),
                                prompt, case_id=case_id)
    result = invocation.get("result") if isinstance(invocation.get("result"), dict) else {}
    answer = str(result.get("summary") or "").strip() or str(mine.get("summary") or "")[:600]
    if not answer:
        return
    refs = [cid for cid in result.get("citations", []) if isinstance(cid, str)][:4]
    await _speak(run_id, role_id, f"ans_{token}", answer, refs)


async def _roundtable(case: dict, board: dict, run: dict, t: dict, run_id: str) -> str:
    role_ids = [role_id for role_id in (run.get("role_ids") or []) if get_role(role_id)]
    if not role_ids:
        role_ids = ["lead_investigator"]
    while run.get("cursor", 0) < len(role_ids):
        index = run["cursor"]
        role_id = role_ids[index]
        transcript = run.get("roundtable") or []
        text, refs = _roundtable_speech(case, board, role_id, transcript, t)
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


def _roundtable_speech(case: dict, board: dict, role_id: str,
                       transcript: list[dict], t: dict) -> tuple[str, list[str]]:
    """圆桌发言：把前面已发言的内容喂给模型，让它回应或质疑，而不是念模板。"""
    role = get_role(role_id) or {}
    locale = case.get("analysis_lang", "zh-CN")
    mine = next((item for item in board.get("opinion", []) if item.get("role") == role_id), {})
    base = str(mine.get("summary") or "")
    lines = ["roundtable：用口语化中文说 120 至 200 字。",
             "结合你自己的复核结论，明确回应或质疑此前至少一位发言人的判断；不要罗列证据编号，不要整段复述自己的报告。"]
    if transcript:
        lines.append("此前发言：")
        for item in transcript[-5:]:
            name = localized_role(item["role"], locale).get("name", item["role"])
            lines.append(f"- {name}：{str(item['text'])[:300]}")
    else:
        lines.append("你是第一位发言人，请先给出你对全案的核心判断。")
    if base:
        lines.append("你的复核结论摘要（仅供你自己参考）：" + base[:600])
    prompt = build_prompt(role_id, case, locale, _board_summary(board),
                          _passages(board, _evidence_window(board, 12)), "\n".join(lines))
    invocation = gateway.invoke(role.get("model", {}).get("seat", "seat_expert_mid"),
                                prompt, case_id=case["id"])
    result = invocation.get("result") if isinstance(invocation.get("result"), dict) else {}
    text = str(result.get("summary") or "").strip()
    if not text:
        text = base or t.get("utterance.roundtable.intro", "")
    refs = [cid for cid in result.get("citations", []) if isinstance(cid, str)][:5] or list(mine.get("citations") or [])[:3]
    return text[:1200], refs


def _lead_role_id(run: dict) -> str:
    """主责角色：优先 lead_investigator，否则取选角顺序里的第一位。"""
    ids = [role_id for role_id in (run.get("role_ids") or []) if get_role(role_id)]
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
    role_name = localized_role(role_id, locale).get("name", role_id)
    stats_records = board.get("ach_stat", [])
    stats = stats_records[0] if stats_records else {}
    leading = next((h for h in board.get("hypothesis", [])
                    if h.get("id") == stats.get("leading_hypothesis_id")), None)
    facts = [str(e.get("what") or e.get("statement") or "")[:120]
             for e in (board.get("evidence") or [])[:12]]
    opinions_text = []
    for item in (board.get("opinion") or [])[:8]:
        name = localized_role(item.get("role", ""), locale).get("name", item.get("role", ""))
        opinions_text.append(f"- {name}：{str(item.get('summary') or '')[:350]}")
    blocks = [
        f"你是本案主责分析师（{role_name}）。风格要求：{localized_role(role_id, locale).get('style', '')}",
        f"案件问题：{case.get('question', '')}",
        "已核实事实（不要引用编号）：\n" + "\n".join(f"- {f}" for f in facts if f),
    ]
    if extra:
        blocks.append(
            "用户追加的内容（尚未核实、未进入证据池，只能作为待核线索，不得当作已证实事实）：" + extra[:800]
        )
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
    blocks.append(
        "请以案情室口头简报的方式写四段自然段，段与段之间空一行：\n"
        "第一段：发生了什么，两三句讲清已核实的核心事实。\n"
        "第二段：最可能的情形，一到两个，说明理由，每条带置信词（很可能/可能/无法判断）。\n"
        "第三段：下一步查什么，按优先级给三到五条具体动作，写清查谁、查什么、查哪份记录。\n"
        "第四段：边界，现在不能说什么（不得指认个人、不做人格诊断），以及什么新证据会推翻上述判断。"
    )
    blocks.append(
        "硬性要求：不要写小标题、不要分点编号、不要出现“步骤”“现场完整性”“MO”“签名”等方法标签，"
        "不要出现任何证据或假设编号；总长600至900字；"
        '只输出 JSON：{"summary": "简报正文，四段之间空一行"}，不要输出其它解释。'
    )
    prompt = "\n\n".join(blocks)
    invocation = gateway.invoke(role.get("model", {}).get("seat", "seat_strong_a"),
                                prompt, case_id=case["id"])
    result = invocation.get("result") if isinstance(invocation.get("result"), dict) else {}
    text = str(result.get("summary") or result.get("raw") or "").strip()
    if not text:
        longer = [v for v in result.values() if isinstance(v, str) and len(v) > 60]
        text = max(longer, key=len) if longer else ""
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
    by_id = {e["id"]: e for e in evidence}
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
        if rating in support_rank:
            support.append((support_rank[rating], item))
        elif rating in refute_rank:
            refute.append((refute_rank[rating], item))
    # 依据要来自对这条假设打支持分的格子，而不是证据窗口里的前几条
    leading_support = [item for _, item in sorted(support, key=lambda x: x[0])][:5]
    leading_refute = [item for _, item in sorted(refute, key=lambda x: x[0])][:5]
    leading_evidence = leading_support or evidence[:5]
    independent = len({e["source_id"] for e in leading_evidence})
    refuted = sum(1 for c in cells if c.get("hypothesis_id") == leading_id and c.get("rating") in ("I", "II"))
    confidence = confidence_from_counts(independent, refuted, 1 if leading else 3)
    payload = {
        "t": t,
        "case": case,
        "briefing": (board.get("briefing") or [None])[0],
        "sources": db.list_sources(case["id"]),
        "evidence": evidence,
        "events": board.get("event", []),
        "hypotheses": board.get("hypothesis", []),
        "stats": stats,
        "cells": cells,
        "attacks": board.get("attack", []),
        "gaps": board.get("gap", []),
        "contradictions": board.get("contradiction", []),
        "issues": board.get("issue", []),
        "fact_only": bool(case.get("fact_only")),
        "leading": leading,
        "leading_evidence": leading_evidence,
        "leading_refute": leading_refute,
        "confidence": confidence,
        "confidence_basis": t.get("confidence.basis", ""),
        "change_items": [t.get("change.1", ""), t.get("change.2", "")],
        "generated_at": db.utcnow(),
    }
    markdown = render_markdown(payload)
    version = db.latest_report_version(case["id"]) + 1
    db.put_report(case["id"], version, "md", markdown.encode("utf-8"))
    db.put_report(case["id"], version, "pdf", render_pdf(markdown))
    db.put_report(case["id"], version, "docx", render_docx(markdown))
    _emit(run_id, "report_ready", {"version": version, "formats": ["md", "pdf", "docx"]})
