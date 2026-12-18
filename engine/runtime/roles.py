from __future__ import annotations

import json
import logging
import os
import time
from functools import lru_cache
from pathlib import Path
from typing import Any

import httpx
import yaml

from .. import db
from ..config import ROOT, app_config, load_yaml
from ..i18n import load_role_locale, load_playbook_locale
from ..security.limits import budget_status, consume_tokens, estimate_tokens
from ..security.redaction import redact_text, restore_text

log = logging.getLogger("detective.runtime.roles")

PROMPT_TEMPLATE = """# Your identity
{identity}

# Mission
{mission}

# Case card
{case_card}

# Jurisdiction and rules (if applicable)
{jurisdiction_snippets}

# Board view visible to you
{board_view}

# Source passages you are permitted to see (each with source_id / locator)
{passages}

# Phase task
{phase_task}

# Methods and checklist
{playbook_steps}
{checklist}

# Specialty method (mandatory, machine-checked)
{method_spec}

# Output requirements
1. Output strictly according to this JSON Schema: {schema}
2. Every conclusion must cite an evidence_id; unsupported content must be marked speculation.
3. State: what you cannot conclude, your uncertainty, and where you are most likely wrong.
4. Hand off out-of-scope issues using `handoff`.
5. Do not emit self-reported probability percentages.
6. Output language = {analysis_lang}; quoted original passages remain in their original language; JSON keys and enum values stay in English codes.
7. The `summary` must answer every specialty-method step in order; compress wording when space is tight, but never omit a step's finding.
8. Put every field required by your specialty method (such as `conclusion_level`, `method_basis`, `limitations`, `alternative_explanations`, `offender_profile`) at the top level of the JSON, not only inside `summary`; pick `conclusion_level` from the allowed values listed above.
"""


def _deep_merge(base: dict, child: dict) -> dict:
    merged = dict(base)
    for key, value in child.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


@lru_cache(maxsize=1)
def _all_role_structures() -> dict[str, dict]:
    raw: dict[str, dict] = {}
    for path in sorted((ROOT / "packs" / "roles").glob("*/role.yaml")):
        data = load_yaml(path)
        override = db.get_override(data["id"])
        if override:
            data = _deep_merge(data, override)
        raw[data["id"]] = data

    resolved: dict[str, dict] = {}

    def resolve(role_id: str, seen: set[str]) -> dict:
        if role_id in resolved:
            return resolved[role_id]
        if role_id in seen:
            raise ValueError(f"role inheritance cycle: {role_id}")
        data = raw.get(role_id)
        if not data:
            return {}
        parent_id = data.get("extends")
        parent = resolve(parent_id, seen | {role_id}) if parent_id and parent_id in raw else {}
        merged = _deep_merge(parent, data)
        merged["id"] = role_id
        merged["abstract"] = bool(data.get("abstract", False))
        resolved[role_id] = merged
        return merged

    for role_id in raw:
        resolve(role_id, set())
    return resolved


def list_roles() -> list[dict]:
    return [role for role in _all_role_structures().values() if not role.get("abstract")]


def get_role(role_id: str) -> dict | None:
    return _all_role_structures().get(role_id)


def localized_role(role_id: str, locale: str) -> dict:
    role = get_role(role_id)
    if not role:
        return {}
    copy = load_role_locale(role_id, locale)
    # 用户在设置页改的名字/使命/方法步骤文案存在 override 的 texts 里，优先于包内文案
    texts = (role.get("texts") or {}).get(locale)
    if isinstance(texts, dict) and texts:
        copy = {**copy, **texts}
    key = role["display"]["name_key"]
    return {
        "id": role["id"],
        "version": role["version"],
        "name": copy.get(key, role_id),
        "mission": copy.get(role["mission_key"], ""),
        "style": copy.get(role["identity"].get("style_key", ""), ""),
        "checklist": [
            copy.get(item, item) for item in role.get("checklist", [])
        ],
        "seat": role.get("model", {}).get("seat", ""),
        "temperature": role.get("model", {}).get("temperature"),
        "method_steps": [
            copy.get(key, key) for key in role.get("method_spec", {}).get("steps", [])
        ],
        "raw": role,
    }


def list_playbooks() -> list[dict]:
    result = []
    for path in sorted((ROOT / "packs" / "playbooks").glob("*/playbook.yaml")):
        result.append(load_yaml(path))
    return result


def localized_playbook(playbook_id: str, locale: str) -> dict:
    path = ROOT / "packs" / "playbooks" / playbook_id / "playbook.yaml"
    if not path.exists():
        log.warning("playbook_missing id=%s", playbook_id)
        return {"id": playbook_id, "name": playbook_id, "steps": [], "pitfalls": [], "assigned_roles": []}
    structure = load_yaml(path)
    copy = load_playbook_locale(playbook_id, locale)
    return {
        "id": structure["id"],
        "name": copy.get(structure["name_key"], playbook_id),
        "steps": [copy.get(s["text_key"], s["id"]) for s in structure.get("steps", [])],
        "pitfalls": [copy.get(p["text_key"], p["id"]) for p in structure.get("pitfalls", [])],
        "assigned_roles": structure.get("assigned_roles", []),
    }


def list_squads() -> list[dict]:
    return [load_yaml(p) for p in sorted((ROOT / "packs" / "squads").glob("*.yaml"))]


def _method_section(role: dict, localized: dict) -> str:
    """把角色的专科方法编译成提示词段落；没有绑定方法时要求收敛表述。"""
    spec = role.get("method_spec") or {}
    if not spec:
        return "No specialty method bound: keep conclusions conservative and state what cannot be concluded."
    steps = localized.get("method_steps") or []
    lines = [f"{index + 1}. {step}" for index, step in enumerate(steps)]
    return "\n".join([
        "Follow these steps in order:",
        *lines,
        "Allowed conclusion_level values: " + ", ".join(spec.get("conclusion_scale", [])) + ".",
        "confidence must not exceed: " + str(spec.get("confidence_ceiling", "low")) + ".",
        "Forbidden inferences (never suggest them, even indirectly): "
        + ", ".join(spec.get("forbidden_inferences", [])) + ".",
        "The JSON must include: " + ", ".join(spec.get("required_fields", [])) + ".",
    ])


def _fit_passages_json(passages: list[dict], limit: int = 18000) -> str:
    """把证据片段序列化成 JSON；超限时先压缩引文再截尾，保证 JSON 不会被切断。"""
    text = json.dumps(passages, ensure_ascii=False)
    if len(text) <= limit:
        return text
    trimmed = [{**item, "quote": str(item.get("quote", ""))[:240]} for item in passages]
    text = json.dumps(trimmed, ensure_ascii=False)
    while trimmed and len(text) > limit:
        trimmed.pop()
        text = json.dumps(trimmed, ensure_ascii=False)
    return text


def build_prompt(
    role_id: str,
    case: dict,
    locale: str,
    board_view: dict,
    passages: list[dict],
    phase_task: str,
    playbook_ids: list[str] | None = None,
) -> str:
    role = get_role(role_id) or {}
    localized = localized_role(role_id, locale)
    playbooks = [localized_playbook(pid, locale) for pid in (playbook_ids or role.get("methods", {}).get("playbooks", []))]
    schema_path = ROOT / "packs" / role.get("output_schema", "schemas/expert_opinion.json")
    schema = load_yaml(schema_path) if schema_path.exists() else {}
    return PROMPT_TEMPLATE.format(
        identity=localized.get("style", role_id),
        mission=localized.get("mission", ""),
        case_card=json.dumps({
            "id": case.get("id"), "title": case.get("title"), "question": case.get("question"),
            "jurisdiction": case.get("jurisdiction"), "analysis_lang": case.get("analysis_lang"),
            "source_langs": case.get("source_langs", []), "report_langs": case.get("report_langs", []),
            "perspective": case.get("perspective"), "fact_only": case.get("fact_only", False),
        }, ensure_ascii=False),
        jurisdiction_snippets=json.dumps({"jurisdiction": case.get("jurisdiction")}, ensure_ascii=False),
        board_view=json.dumps(board_view, ensure_ascii=False)[:8000],
        passages=_fit_passages_json(passages),
        phase_task=phase_task,
        playbook_steps="\n".join(f"- {p['name']}: " + "; ".join(p["steps"]) for p in playbooks),
        checklist="\n".join(f"- {item}" for item in localized.get("checklist", [])),
        method_spec=_method_section(role, localized),
        schema=json.dumps(schema, ensure_ascii=False),
        analysis_lang=locale,
    )


def _yaml_seats() -> dict[str, dict]:
    return load_yaml(ROOT / "config" / "seats.yaml").get("seats", {})


def seat_records() -> dict[str, dict]:
    """config/seats.yaml 中的席位，叠加设置页面保存的运行时配置。"""
    records = {seat_id: dict(config or {}) for seat_id, config in _yaml_seats().items()}
    for seat_id, override in db.list_seat_settings().items():
        records[seat_id] = {**records.get(seat_id, {}), **(override or {})}
    return records


def _pick_text(override: dict, yaml_config: dict, key: str, env_name: str) -> str:
    if key in override:
        return str(override.get(key) or "").strip()
    if yaml_config.get(key):
        return str(yaml_config[key]).strip()
    return (os.getenv(env_name, "") or "").strip()


def effective_seat(seat_id: str) -> dict:
    """解析某个席位最终生效的模型配置（运行时设置 > seats.yaml > 环境变量）。"""
    override = db.get_seat_setting(seat_id) or {}
    yaml_config = _yaml_seats().get(seat_id, {})
    env_provider = (os.getenv("DETECTIVE_MODEL_PROVIDER", "") or "").lower()
    provider = (env_provider
                or str(override.get("provider") or yaml_config.get("provider") or "heuristic")).lower()
    base_url = _pick_text(override, yaml_config, "base_url", "DETECTIVE_MODEL_BASE_URL")
    api_key = _pick_text(override, yaml_config, "api_key", "DETECTIVE_MODEL_API_KEY")
    model = (str(override.get("model") or "")
             or os.getenv("DETECTIVE_MODEL_NAME", "")
             or str(yaml_config.get("model") or ""))
    temperature = override.get("temperature")
    if temperature is None:
        temperature = yaml_config.get("temperature", 0.2)
    max_tokens = override.get("max_tokens")
    if max_tokens is None:
        max_tokens = yaml_config.get("max_tokens", 2000)
    if override.get("api_key"):
        credential_source = "runtime"
    elif os.getenv("DETECTIVE_MODEL_API_KEY"):
        credential_source = "env"
    else:
        credential_source = "none"
    return {
        "seat": seat_id,
        "provider": provider,
        "base_url": base_url,
        "api_key": api_key,
        "model": model,
        "temperature": float(temperature),
        "max_tokens": int(max_tokens),
        "runtime_override": bool(override),
        "credential_source": credential_source,
        "configured": provider in ("openai_compatible", "anthropic") and bool(
            base_url and model and (api_key or (base_url or "").startswith(("http://127.0.0.1", "http://localhost")))
        ),
    }


import re

_REFUSAL_TEXT = re.compile(
    r"request was rejected|considered high risk|content[_ ]?(policy|filter|moderation)|"
    r"as an ai\b|i can(?:'|no)t assist|i'm sorry,? (?:but )?i can(?:'|no)t|"
    r"抱歉[，,]?\s*我无法|无法完成(?:该|这个)?请求|内容安全|内容审核|违反.{0,8}(?:政策|规定)",
    re.IGNORECASE,
)


def looks_like_refusal(text: str) -> bool:
    """识别模型/服务商返回的拒答或风控提示，避免把它当正文写进报告。"""
    sample = str(text or "").strip()
    return bool(sample) and len(sample) <= 800 and bool(_REFUSAL_TEXT.search(sample))


def _normalize_json_text(text: str) -> str:
    cleaned = str(text or "").strip().lstrip("\ufeff")
    cleaned = re.sub(r"```(?:json|JSON)?\s*", "", cleaned)
    return cleaned.replace("```", "").strip()


def _balanced_json_candidates(text: str) -> list[str]:
    """扫描出所有顶层配对的 {...} 片段，忽略字符串内的花括号。"""
    candidates: list[str] = []
    depth = 0
    start = -1
    in_str = False
    esc = False
    for index, ch in enumerate(text):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            if depth == 0:
                start = index
            depth += 1
        elif ch == "}":
            if depth > 0:
                depth -= 1
                if depth == 0 and start != -1:
                    candidates.append(text[start:index + 1])
                    start = -1
    return candidates


def _close_open_json(text: str) -> str:
    """尽量把被截断的 JSON 补齐：闭合未结束的字符串与括号，并去掉尾随逗号。"""
    in_str = False
    esc = False
    stack: list[str] = []
    for ch in text:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == "{":
            stack.append("}")
        elif ch == "[":
            stack.append("]")
        elif ch in "}]":
            if stack:
                stack.pop()
    fixed = text
    if in_str:
        fixed += '"'
    fixed = re.sub(r"[,:]\s*$", "", fixed)
    fixed = re.sub(r",\s*([}\]])", r"\1", fixed)
    return fixed + "".join(reversed(stack))


def _loads_json_candidate(candidate: str) -> Any:
    """加载候选 JSON：容忍尾随逗号、截断与多包一层文本的情况。"""
    attempts = [candidate]
    trimmed = re.sub(r",\s*([}\]])", r"\1", candidate)
    if trimmed != candidate:
        attempts.append(trimmed)
    for attempt in attempts:
        try:
            return json.loads(attempt)
        except (json.JSONDecodeError, ValueError):
            pass
    # 截断修复：先补全未闭合部分，再从后往前砍掉不完整的尾部元素
    repaired = _close_open_json(trimmed)
    try:
        return json.loads(repaired)
    except (json.JSONDecodeError, ValueError):
        pass
    index = trimmed.rfind(",")
    while index > 0:
        try:
            return json.loads(_close_open_json(trimmed[:index]))
        except (json.JSONDecodeError, ValueError):
            index = trimmed.rfind(",", 0, index)
    return None


def _parse_json_content(content: str) -> dict:
    """容错解析模型输出：去围栏、从散文里挑 JSON、修尾随逗号与截断、兼容裸数组。"""
    text = _normalize_json_text(content)
    if not text:
        return {"raw": content}
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
        if isinstance(parsed, list):
            return {"cells": parsed}
    except (json.JSONDecodeError, ValueError):
        pass
    candidates = _balanced_json_candidates(text)
    for candidate in sorted(candidates, key=len, reverse=True):
        parsed = _loads_json_candidate(candidate)
        if isinstance(parsed, dict):
            return parsed
        if isinstance(parsed, list):
            return {"cells": parsed}
    # 没有完整配对括号时，按截断 JSON 再试一次
    start = text.find("{")
    if start != -1:
        parsed = _loads_json_candidate(text[start:])
        if isinstance(parsed, dict):
            return parsed
        if isinstance(parsed, list):
            return {"cells": parsed}
    return {"raw": content}


def _refusal_reason(parsed: Any) -> str | None:
    """只有在解析结果就是拒答文本时才判为拒答，不误伤正常内容。"""
    if not isinstance(parsed, dict):
        return None
    keys = set(parsed.keys())
    if keys <= {"raw", "error"}:
        text = str(parsed.get("raw") or parsed.get("error") or "")
        return text if looks_like_refusal(text) else None
    if keys <= {"summary", "raw"}:
        text = str(parsed.get("summary") or "")
        return text if looks_like_refusal(text) else None
    return None


class ModelGateway:
    """Seat-based model adapter. Each seat may point at its own OpenAI-compatible API."""

    def is_llm_configured(self) -> bool:
        allowlist = app_config().get("security", {}).get("model_provider_allowlist", [])
        for seat_id in seat_records():
            config = effective_seat(seat_id)
            if config["provider"] in allowlist and config["configured"]:
                return True
        return False

    def invoke(self, seat: str, prompt: str, schema: dict | None = None,
               case_id: str | None = None) -> dict:
        config = effective_seat(seat)
        allowlist = app_config().get("security", {}).get("model_provider_allowlist", [])
        if config["provider"] not in allowlist:
            if case_id:
                db.audit(case_id, "model_gateway", "provider_blocked",
                         {"provider": config["provider"], "seat": seat})
            return {
                "mode": "heuristic", "seat": seat, "provider": config["provider"],
                "model": config["model"], "result": None,
                "note": "provider_not_allowlisted",
            }
        if config["provider"] not in ("openai_compatible", "anthropic"):
            return {
                "mode": "heuristic", "seat": seat, "provider": config["provider"],
                "model": config["model"], "result": None,
                "note": "Deterministic local analyzer used; configure a model seat for LLM.",
            }

        estimated = estimate_tokens(prompt)
        budget = consume_tokens(case_id, estimated) if case_id else {
            "allowed": True, "used": 0, "max": 0, "pct": 0.0, "exceeded": False,
        }
        if case_id and not budget["allowed"]:
            db.audit(case_id, "model_gateway", "budget_exceeded", {"seat": seat, "estimated": estimated})
            return {
                "mode": "heuristic", "seat": seat, "provider": config["provider"],
                "model": config["model"], "result": None,
                "budget": budget, "note": "budget_exceeded",
            }
        if config["provider"] == "anthropic":
            return self._call_anthropic(config, prompt, case_id=case_id, budget=budget)
        return self._call_openai(config, prompt, case_id=case_id, budget=budget)

    def test(self, seat_id: str) -> dict:
        """Send a tiny request so the settings page can verify one seat."""
        started = time.perf_counter()
        config = effective_seat(seat_id)
        allowlist = app_config().get("security", {}).get("model_provider_allowlist", [])
        base = {"seat": seat_id, "provider": config["provider"], "model": config["model"]}
        if config["provider"] not in allowlist:
            return {**base, "ok": False, "latency_ms": 0, "note": "provider_not_allowlisted"}
        if config["provider"] not in ("openai_compatible", "anthropic"):
            return {**base, "ok": True, "latency_ms": 0, "note": "local_heuristic"}
        if not config["configured"]:
            return {**base, "ok": False, "latency_ms": 0, "note": "model_provider_misconfigured"}
        result = self._call_openai(config, 'Reply with strict JSON: {"ok": true}', budget=None)
        latency = int((time.perf_counter() - started) * 1000)
        ok = result.get("mode") == "llm"
        return {
            **base, "ok": ok, "latency_ms": latency,
            "model": result.get("model") or config["model"],
            "note": result.get("note"), "error": result.get("error"),
        }

    def _call_openai(self, config: dict, prompt: str,
                     case_id: str | None = None, budget: dict | None = None) -> dict:
        api_key = config.get("api_key", "")
        base_url = config.get("base_url", "")
        seat = config.get("seat")
        if not base_url or (not api_key and not base_url.startswith(("http://127.0.0.1", "http://localhost"))):
            log.warning("model_provider_misconfigured, falling back to heuristic")
            return {"mode": "heuristic", "seat": seat, "result": None,
                    "note": "model_provider_misconfigured", "budget": budget}
        model = config.get("model", "")
        case = db.get_case(case_id) if case_id else None
        safe_prompt, mapping = redact_text(prompt, names=(case or {}).get("parties", []))
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        content = ""
        error: Exception | None = None
        # 解析失败、连接被重置、DNS 抖动多为瞬时故障，直接降级会让专家静默失语，因此重试两次
        for attempt in range(3):
            try:
                with httpx.Client(timeout=60) as client:
                    response = client.post(
                        f"{base_url.rstrip('/')}/chat/completions",
                        headers=headers,
                        json={
                            "model": model,
                            "messages": [
                                {"role": "system", "content": "You output strict JSON only."},
                                {"role": "user", "content": safe_prompt},
                            ],
                            "temperature": config.get("temperature", 0.2),
                            "max_tokens": config.get("max_tokens", 2000),
                            "response_format": {"type": "json_object"},
                        },
                    )
                    response.raise_for_status()
                    content = response.json()["choices"][0]["message"]["content"]
                error = None
                break
            except Exception as exc:  # network/model failures must not break the pipeline
                error = exc
                log.warning("model_call_failed attempt=%s: %s", attempt + 1, exc)
                if attempt < 2:
                    time.sleep(0.8 * (attempt + 1))
        if error is not None:
            return {"mode": "heuristic", "seat": seat, "result": None,
                    "note": "model_call_failed", "error": str(error), "budget": budget}
        content = restore_text(content, mapping)
        parsed = _parse_json_content(content)
        if case_id:
            db.audit(case_id, "model_gateway", "model_called",
                     {"seat": seat, "model": model,
                      "redacted": bool(mapping), "tokens_estimated": estimate_tokens(prompt)})
        refusal = _refusal_reason(parsed)
        if refusal:
            return {"mode": "error", "seat": seat, "model": model, "result": None,
                    "note": "model_refused", "error": refusal[:300], "budget": budget}
        return {"mode": "llm", "seat": seat, "model": model,
                "result": parsed, "budget": budget, "redacted": bool(mapping)}

    def _call_anthropic(self, config: dict, prompt: str,
                        case_id: str | None = None, budget: dict | None = None) -> dict:
        """Anthropic Messages API（非 OpenAI 兼容协议）。"""
        api_key = config.get("api_key", "")
        base_url = config.get("base_url", "")
        seat = config.get("seat")
        model = config.get("model", "")
        if not (api_key and base_url and model):
            return {"mode": "heuristic", "seat": seat, "result": None,
                    "note": "model_provider_misconfigured", "budget": budget}
        case = db.get_case(case_id) if case_id else None
        safe_prompt, mapping = redact_text(prompt, names=(case or {}).get("parties", []))
        try:
            with httpx.Client(timeout=60) as client:
                response = client.post(
                    f"{base_url.rstrip('/')}/messages",
                    headers={
                        "x-api-key": api_key,
                        "anthropic-version": "2023-06-01",
                        "content-type": "application/json",
                    },
                    json={
                        "model": model,
                        "max_tokens": config.get("max_tokens", 2000),
                        "temperature": config.get("temperature", 0.2),
                        "system": "You output strict JSON only.",
                        "messages": [{"role": "user", "content": safe_prompt}],
                    },
                )
                response.raise_for_status()
                blocks = response.json().get("content", [])
                content = "".join(block.get("text", "") for block in blocks if isinstance(block, dict))
        except Exception as exc:
            log.warning("model_call_failed: %s", exc)
            return {"mode": "heuristic", "seat": seat, "result": None,
                    "note": "model_call_failed", "error": str(exc), "budget": budget}
        content = restore_text(content, mapping)
        parsed = _parse_json_content(content)
        if case_id:
            db.audit(case_id, "model_gateway", "model_called",
                     {"seat": seat, "model": model,
                      "redacted": bool(mapping), "tokens_estimated": estimate_tokens(prompt)})
        refusal = _refusal_reason(parsed)
        if refusal:
            return {"mode": "error", "seat": seat, "model": model, "result": None,
                    "note": "model_refused", "error": refusal[:300], "budget": budget}
        return {"mode": "llm", "seat": seat, "model": model,
                "result": parsed, "budget": budget, "redacted": bool(mapping)}


gateway = ModelGateway()
