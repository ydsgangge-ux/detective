from engine.deterministic.calc import (
    amount_total, detect_time_conflicts, intervals_overlap, parse_time_interval,
)


def test_parse_chinese_time_interval():
    interval = parse_time_interval("2026年3月1日21:00—22:30在公司")
    assert interval["start"] == "2026-03-01T21:00:00+08:00"
    assert interval["end"] == "2026-03-01T22:30:00+08:00"
    assert interval["uncertainty_min"] == 15


def test_interval_overlap_with_uncertainty():
    left = {"start": "2026-03-01T21:00:00+08:00", "end": "2026-03-01T22:00:00+08:00", "uncertainty_min": 15}
    right = {"start": "2026-03-01T22:10:00+08:00", "end": "2026-03-01T23:00:00+08:00", "uncertainty_min": 15}
    assert intervals_overlap(left, right) is True


def test_time_conflict_detects_same_actor_two_locations():
    events = [
        {"id": "evt_1", "actors": ["ent_p"], "location_text": "公司",
         "time": {"start": "2026-03-01T21:00:00+08:00", "end": "2026-03-01T22:30:00+08:00"},
         "time_source": ["ev_1"]},
        {"id": "evt_2", "actors": ["ent_p"], "location_text": "现场",
         "time": {"start": "2026-03-01T22:00:00+08:00", "end": "2026-03-01T23:00:00+08:00"},
         "time_source": ["ev_2"]},
    ]
    conflicts = detect_time_conflicts(events)
    assert len(conflicts) == 1
    assert conflicts[0]["type"] == "time_conflict"
    assert conflicts[0]["between"] == ["evt_1", "evt_2"]


def test_amount_total_is_decimal_and_currency_aware():
    result = amount_total(["1,200.50", "300.25"], "CNY")
    assert result["currency"] == "CNY"
    assert result["total"] == "1500.75"
