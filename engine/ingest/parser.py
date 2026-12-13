from __future__ import annotations

import hashlib
import re
import uuid
from datetime import date
from pathlib import Path
from typing import Any

from ..config import ROOT, app_config
from ..db import put_source
from ..deterministic.calc import parse_time_interval
from ..deterministic.quote import normalize_text, verify_quote

SENTENCE_SPLIT = re.compile(r"(?<=[。！？!?；;])\s*|(?<=\.)\s+(?=[A-Z])")
TIME_HINT = re.compile(r"\d{1,4}[-年/:.]|点|时|分|秒|上午|下午|晚上|凌晨|左右|大约|大概")
PLACE_HINT = re.compile(r"在公司|在现场|在家|到公司|离开|到达|位于|前往|出现在| located at | at the ")
MODAL_HINT = re.compile(r"可能|也许|大概|似乎|应该|估计|might|may|probably|perhaps", re.I)
INFERENCE_HINT = re.compile(r"因此|所以|说明|表明|意味着|therefore|thus|implies", re.I)
CN_SURNAME = "张李王刘陈杨赵黄周吴徐孙胡朱高林何郭马罗梁宋郑谢韩唐冯于董萧程曹袁邓许傅沈曾彭吕苏卢蒋蔡贾丁魏薛叶阎余潘杜戴夏钟汪田任姜范方石姚谭廖邹熊金陆郝孔白崔康毛邱秦江史顾侯邵孟龙万段雷钱汤尹黎易常武乔贺赖龚文"
CN_NAME_RE = re.compile(rf"[{CN_SURNAME}][\u4e00-\u9fff]{{1,2}}")
EN_NAME_RE = re.compile(r"\b[A-Z][a-z]{2,}(?:\s+[A-Z][a-z]{2,})+\b")
LOCATION_RE = re.compile(r"在([\u4e00-\u9fff]{2,10})(?:加班|出现|见面|等候|停留|吃饭|住宿|工作)|(?:到|去|前往)([\u4e00-\u9fff]{2,10})(?:公司|现场|车站|家)")

SOURCE_TYPES = [
    "witness_statement", "suspect_interrogation", "scene_report", "autopsy", "lab_report",
    "digital_forensic_report", "phone_records", "financial_records", "cctv_log",
    "surveillance_log", "document", "email", "chat_log", "photo", "other",
]


def _hash(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def create_source(
    case_id: str,
    title: str,
    source_type: str,
    lang: str,
    content: str,
    origin: str = "user_provided",
    custodian: str = "",
    reliability_grade: str = "C",
    obtained_at: str | None = None,
    ocr_langs: list[str] | None = None,
) -> dict:
    if source_type not in SOURCE_TYPES:
        source_type = "other"
    source_id = "src_" + uuid.uuid4().hex[:10]
    source = {
        "id": source_id,
        "case_id": case_id,
        "type": source_type,
        "title": title,
        "lang": lang,
        "script": "Hans" if lang.startswith("zh") else "Latn",
        "ocr_langs": ocr_langs or [lang],
        "origin": origin,
        "obtained_at": obtained_at or date.today().isoformat(),
        "custodian": custodian,
        "integrity": {"hash": _hash(content), "chain_of_custody_complete": "unknown"},
        "reliability_grade": reliability_grade,
        "content": content,
        "text": content,
    }
    object_dir = ROOT / app_config().get("storage", {}).get("object_dir", "storage/objects")
    object_dir.mkdir(parents=True, exist_ok=True)
    (object_dir / f"{source_id}.txt").write_text(content, encoding="utf-8")
    put_source(source)
    return source


def sentence_spans(text: str) -> list[tuple[int, int, str]]:
    spans: list[tuple[int, int, str]] = []
    start = 0
    for match in SENTENCE_SPLIT.finditer(text):
        end = match.end()
        piece = text[start:end].strip()
        if piece:
            spans.append((start + len(text[start:end]) - len(text[start:end].lstrip()), end, piece))
        start = end
    tail = text[start:].strip()
    if tail:
        spans.append((start + len(text[start:]) - len(text[start:].lstrip()), len(text), tail))
    return spans


def paragraphs(text: str) -> list[dict]:
    result = []
    cursor = 0
    for index, para in enumerate(re.split(r"\n\s*\n", text)):
        if not para.strip():
            cursor += len(para) + 2
            continue
        start = text.find(para, cursor)
        if start < 0:
            start = cursor
        result.append({"para": index + 1, "char_start": start, "char_end": start + len(para), "text": para})
        cursor = start + len(para) + 2
    return result


def _short_id(prefix: str, value: str) -> str:
    return f"{prefix}_{hashlib.sha1(value.encode('utf-8')).hexdigest()[:10]}"


def _entity_candidates(text: str, lang: str, parties: list[str]) -> list[dict[str, str]]:
    candidates: list[dict[str, str]] = []
    for party in parties or []:
        if party:
            candidates.append({"value": party.strip(), "kind": "primary", "type": "person", "lang": lang})
    for match in CN_NAME_RE.finditer(text):
        value = match.group(0)
        # Strip common verbs that the greedy name pattern can swallow: 张某称 -> 张某.
        value = re.sub(r"[称说当表认供道问答示]+$", "", value)
        if len(value) >= 2 and not re.search(
            r"时间|地点|公司|现场|情况|人员|影像|记录|监控|硬盘|相关|时段", value
        ):
            candidates.append({"value": value, "kind": "primary", "type": "person", "lang": "zh-CN"})
    for match in EN_NAME_RE.finditer(text):
        candidates.append({"value": match.group(0), "kind": "primary", "type": "person", "lang": "en"})
    for match in LOCATION_RE.finditer(text):
        value = match.group(1) or match.group(2)
        if value:
            candidates.append({"value": value, "kind": "primary", "type": "location", "lang": lang})
    for keyword in ("公司", "现场", "家", "车站"):
        if keyword in text:
            candidates.append({"value": keyword, "kind": "primary", "type": "location", "lang": lang})
    seen: set[str] = set()
    unique = []
    for candidate in candidates:
        key = normalize_text(candidate["value"])
        if key and key not in seen:
            seen.add(key)
            unique.append(candidate)
    return unique


def _tags_for(sentence: str) -> list[str]:
    tags = []
    if re.search(r"不在|在公司|离开|到达|在场|加班", sentence):
        tags.append("alibi")
    if re.search(r"位置|地点|公司|现场|车站|家", sentence):
        tags.append("location")
    if TIME_HINT.search(sentence):
        tags.append("time")
    if re.search(r"\d|元|万|转账|支付", sentence):
        tags.append("amount")
    if re.search(r"电话|通话|短信|微信|邮件", sentence):
        tags.append("communication")
    return tags


def extract_from_sources(case: dict, sources: list[dict]) -> dict[str, list[dict]]:
    """Deterministic first-pass extraction anchored in original text."""
    evidence: list[dict] = []
    claims: list[dict] = []
    entities: dict[str, dict] = {}
    events: list[dict] = []
    relations: list[dict] = []
    parties = list(case.get("parties") or [])
    default_date = date.fromisoformat(case.get("incident_date", "2026-01-01"))
    tz_name = case.get("timezone", "Asia/Shanghai")
    max_per_source = int(app_config().get("pipeline", {}).get("max_evidence_per_source", 30))

    for source in sources:
        text = source.get("content") or source.get("text") or ""
        source_date = default_date
        date_match = re.search(r"(\d{4})\s*[年/-]\s*(\d{1,2})\s*[月/-]\s*(\d{1,2})", text)
        if date_match:
            try:
                source_date = date(int(date_match.group(1)), int(date_match.group(2)), int(date_match.group(3)))
            except ValueError:
                source_date = default_date
        spans = sentence_spans(text)
        pending_facts: list[str] = []
        for start, end, sentence in spans:
            if sum(1 for e in evidence if e["source_id"] == source["id"]) >= max_per_source:
                break
            if not (TIME_HINT.search(sentence) or PLACE_HINT.search(sentence) or INFERENCE_HINT.search(sentence)):
                continue
            quote = sentence.strip()
            if len(quote) < 4:
                continue
            verification = verify_quote(quote, text, source.get("lang", ""))
            if not verification["verified"]:
                continue
            evidence_id = _short_id("ev", source["id"] + str(start) + quote)
            locator = {"char_start": start, "char_end": end, "para": 1}
            for para in paragraphs(text):
                if para["char_start"] <= start < para["char_end"]:
                    locator["page"] = para["para"]
                    locator["para"] = para["para"]
                    break
            grade = source.get("reliability_grade", "C")
            credibility = {"A": 2, "B": 2, "C": 3, "D": 4, "E": 5, "F": 6}.get(grade, 3)
            if MODAL_HINT.search(quote):
                credibility = max(credibility, 4)
            record = {
                "id": evidence_id,
                "source_id": source["id"],
                "locator": locator,
                "quote": quote,
                "quote_lang": source.get("lang", "zh-CN"),
                "translations": [],
                "extracted_at": "deterministic_pass",
                "credibility": credibility,
                "tags": _tags_for(quote),
                "verified": True,
                "verification": verification,
            }
            evidence.append(record)

            if INFERENCE_HINT.search(quote) and pending_facts:
                claim = {
                    "id": _short_id("cl", quote),
                    "kind": "inference",
                    "statement": quote,
                    "supports": [],
                    "derived_from": pending_facts[-2:],
                    "confidence_basis": "derived_from_extracted_facts",
                    "lang": source.get("lang", "zh-CN"),
                    "translations": {},
                }
            elif MODAL_HINT.search(quote):
                claim = {
                    "id": _short_id("cl", quote),
                    "kind": "speculation",
                    "statement": quote,
                    "supports": [evidence_id],
                    "derived_from": [],
                    "confidence_basis": "modal_language_detected",
                    "lang": source.get("lang", "zh-CN"),
                    "translations": {},
                }
            else:
                claim = {
                    "id": _short_id("cl", quote),
                    "kind": "fact",
                    "statement": quote,
                    "supports": [evidence_id],
                    "derived_from": [],
                    "confidence_basis": f"single_source_{source['type']}",
                    "lang": source.get("lang", "zh-CN"),
                    "translations": {},
                }
                pending_facts.append(claim["id"])
            claims.append(claim)

            for candidate in _entity_candidates(quote, source.get("lang", "zh-CN"), parties):
                eid = _short_id("ent", candidate["type"] + normalize_text(candidate["value"]))
                if eid not in entities:
                    entities[eid] = {
                        "id": eid,
                        "type": candidate["type"],
                        "names": [{"value": candidate["value"], "lang": candidate["lang"], "kind": "primary"}],
                        "aliases": [],
                        "status": "proposed",
                        "evidence_ids": [evidence_id],
                    }
                elif evidence_id not in entities[eid]["evidence_ids"]:
                    entities[eid]["evidence_ids"].append(evidence_id)

            interval = parse_time_interval(quote, default_date=source_date, tz_name=tz_name)
            if interval:
                local_entities = _entity_candidates(quote, source.get("lang", "zh-CN"), parties)
                actors = [e["id"] for e in entities.values() if e["type"] == "person" and any(
                    n["value"] in quote for n in e["names"]
                )]
                locations = [e for e in entities.values() if e["type"] == "location" and any(
                    n["value"] in quote for n in e["names"]
                )]
                event = {
                    "id": _short_id("evt", source["id"] + quote + interval["start"]),
                    "what": quote[:120],
                    "time": interval,
                    "time_source": [evidence_id],
                    "location_id": locations[0]["id"] if locations else None,
                    "location_text": locations[0]["names"][0]["value"] if locations else None,
                    "actors": actors,
                    "status": "asserted",
                    "lang": source.get("lang", "zh-CN"),
                }
                events.append(event)

    # Simple co-occurrence relations for the link graph.
    person_entities = [e for e in entities.values() if e["type"] == "person"]
    for i, first in enumerate(person_entities):
        for second in person_entities[i + 1:]:
            shared = set(first["evidence_ids"]) & set(second["evidence_ids"])
            if shared:
                relations.append({
                    "id": _short_id("rel", first["id"] + second["id"]),
                    "source": first["id"], "target": second["id"],
                    "type": "co_mention", "weight": len(shared),
                    "evidence_ids": sorted(shared)[:5], "status": "proposed",
                })

    return {
        "evidence": evidence,
        "claims": claims,
        "entities": list(entities.values()),
        "events": events,
        "relations": relations,
    }
