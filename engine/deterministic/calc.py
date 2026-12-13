from __future__ import annotations

import math
import re
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from .quote import CN_DIGITS

CN_NUM = {**CN_DIGITS, "十": "10", "百": "100", "千": "1000", "半": "30"}


def _to_int(value: str | None) -> int | None:
    if not value:
        return None
    if value.isdigit():
        return int(value)
    if len(value) == 1 and value in CN_NUM:
        return int(CN_NUM[value])
    if value == "十":
        return 10
    if value.startswith("十") and len(value) == 2 and value[1] in CN_DIGITS:
        return 10 + int(CN_DIGITS[value[1]])
    if value.endswith("十") and len(value) == 2 and value[0] in CN_DIGITS:
        return int(CN_DIGITS[value[0]]) * 10
    return None


DATE_RE = re.compile(r"(?P<y>\d{4})\s*[-年/.]\s*(?P<m>\d{1,2})\s*[-月/.]\s*(?P<d>\d{1,2})\s*日?")
CLOCK_RE = re.compile(r"(?P<h>\d{1,2}|[零〇一二两三四五六七八九十]+)\s*[:：点时]\s*(?P<min>\d{1,2}|[零〇一二两三四五六七八九十]+)?\s*分?")
RANGE_RE = re.compile(r"(?P<start>\d{1,2}:\d{2}|\d{1,2}点(?:半|\d{1,2}分?)?|[零〇一二两三四五六七八九十]+点(?:半|[零〇一二两三四五六七八九十]+分?)?)\s*(?:—|-|~|至|到)\s*(?P<end>\d{1,2}:\d{2}|\d{1,2}点(?:半|\d{1,2}分?)?|[零〇一二两三四五六七八九十]+点(?:半|[零〇一二两三四五六七八九十]+分?)?)")


def _hour_minute(raw_hour: str, raw_minute: str | None) -> tuple[int, int] | None:
    hour = _to_int(raw_hour)
    if hour is None or hour > 23:
        return None
    if raw_minute == "半":
        minute = 30
    else:
        minute = _to_int(raw_minute) or 0
    if minute > 59:
        return None
    return hour, minute


def parse_time_interval(
    text: str,
    default_date: date | None = None,
    tz_name: str = "Asia/Shanghai",
    uncertainty_minutes: int = 15,
) -> dict[str, Any] | None:
    """Deterministically extract one time interval with an uncertainty window."""
    default_date = default_date or date(2026, 1, 1)
    tz = ZoneInfo(tz_name)
    date_match = DATE_RE.search(text)
    if date_match:
        y, m, d = (int(date_match.group(k)) for k in ("y", "m", "d"))
        base_date = date(y, m, d)
    else:
        base_date = default_date

    range_match = RANGE_RE.search(text)
    points: list[tuple[int, int]] = []
    if range_match:
        for key in ("start", "end"):
            hm = _hour_minute_from_compact(range_match.group(key))
            if hm:
                points.append(hm)
    else:
        for clock in CLOCK_RE.finditer(text):
            hm = _hour_minute(clock.group("h"), clock.group("min"))
            if hm:
                points.append(hm)

    if not points:
        return None
    start_hm = points[0]
    end_hm = points[-1] if len(points) > 1 else points[0]
    start = datetime.combine(base_date, time(start_hm[0], start_hm[1]), tzinfo=tz)
    end = datetime.combine(base_date, time(end_hm[0], end_hm[1]), tzinfo=tz)
    if end < start:
        end += timedelta(days=1)
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "uncertainty_min": uncertainty_minutes,
        "precision": "minute",
        "tz": tz_name,
    }


def _hour_minute_from_compact(raw: str) -> tuple[int, int] | None:
    if ":" in raw:
        hour, minute = raw.split(":", 1)
        return _hour_minute(hour, minute)
    return _hour_minute(raw, "半" if "半" in raw else None)


def to_datetime(value: str) -> datetime:
    return datetime.fromisoformat(value)


def intervals_overlap(a: dict[str, str], b: dict[str, str]) -> bool:
    try:
        a_start, a_end = to_datetime(a["start"]), to_datetime(a["end"])
        b_start, b_end = to_datetime(b["start"]), to_datetime(b["end"])
        pad_a = timedelta(minutes=a.get("uncertainty_min", 0) or 0)
        pad_b = timedelta(minutes=b.get("uncertainty_min", 0) or 0)
        return (a_start - pad_a) <= (b_end + pad_b) and (b_start - pad_b) <= (a_end + pad_a)
    except (KeyError, ValueError, TypeError):
        return False


def detect_time_conflicts(events: list[dict]) -> list[dict[str, Any]]:
    """Same actor, overlapping intervals, different locations."""
    conflicts: list[dict[str, Any]] = []
    for i, first in enumerate(events):
        for second in events[i + 1:]:
            if first.get("status") == "refuted" or second.get("status") == "refuted":
                continue
            actors_a = set(first.get("actors") or [])
            actors_b = set(second.get("actors") or [])
            if not actors_a & actors_b:
                continue
            loc_a = first.get("location_id") or first.get("location_text")
            loc_b = second.get("location_id") or second.get("location_text")
            if not loc_a or not loc_b or loc_a == loc_b:
                continue
            if intervals_overlap(first.get("time") or {}, second.get("time") or {}):
                conflicts.append({
                    "id": f"ct_{len(conflicts)+1:03d}",
                    "type": "time_conflict",
                    "between": [first["id"], second["id"]],
                    "actors": sorted(actors_a & actors_b),
                    "status": "open",
                    "evidence_ids": list(dict.fromkeys((first.get("time_source") or []) + (second.get("time_source") or []))),
                })
    return conflicts


def amount_total(values: Iterable[str], currency: str = "CNY") -> dict[str, Any]:
    total = Decimal("0")
    parsed: list[str] = []
    for value in values:
        try:
            total += Decimal(str(value).replace(",", ""))
            parsed.append(str(value))
        except (InvalidOperation, ValueError):
            continue
    return {"currency": currency, "total": str(total), "parsed": parsed}


KNOWN_LOCATIONS = {
    "公司": (31.2304, 121.4737), "现场": (31.2200, 121.4500),
    "家": (31.2400, 121.4800), "车站": (31.2500, 121.4600),
}


def _coords(location: str) -> tuple[float, float] | None:
    for key, value in KNOWN_LOCATIONS.items():
        if key in location:
            return value
    return None


def travel_feasible(origin: str, destination: str, start: str, end: str, speed_kmh: float = 60.0) -> dict[str, Any] | None:
    a, b = _coords(origin or ""), _coords(destination or "")
    if not a or not b:
        return None
    distance_km = 2 * 6371 * math.asin(math.sqrt(
        math.sin(math.radians(b[0] - a[0]) / 2) ** 2
        + math.cos(math.radians(a[0])) * math.cos(math.radians(b[0]))
        * math.sin(math.radians(b[1] - a[1]) / 2) ** 2
    ))
    available_hours = (to_datetime(end) - to_datetime(start)).total_seconds() / 3600
    required_hours = distance_km / speed_kmh
    return {
        "distance_km": round(distance_km, 2),
        "available_hours": round(available_hours, 2),
        "required_hours": round(required_hours, 2),
        "feasible": available_hours >= required_hours,
        "method": "haversine_assumed_speed",
    }


def confidence_from_counts(independent_sources: int, refuted_points: int, unverified_predictions: int) -> str:
    if independent_sources == 0 or unverified_predictions >= 3:
        return "insufficient"
    if refuted_points >= 2:
        return "low"
    if independent_sources >= 2 and refuted_points == 0 and unverified_predictions <= 1:
        return "high"
    return "medium"
