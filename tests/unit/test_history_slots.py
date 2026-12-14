from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sglang_capacity_advisor.analysis.analyzer import weekly_slots

TZ = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 1, 5, 10, 0, tzinfo=TZ)  # 周一 10:00


def test_weekly_slots_start_from_last_week():
    slots = weekly_slots(NOW, 6)
    assert len(slots) == 6
    assert slots[0] == NOW - timedelta(weeks=1)
    assert slots[-1] == NOW - timedelta(weeks=6)


def test_weekly_slots_exclude_current_date():
    # 当前日期的槽位不取：history_metrics 的取样窗口从上周开始，今天的数据不进基线
    slots = weekly_slots(NOW, 6)
    assert NOW not in slots
    assert all(slot < NOW for slot in slots)
    assert [slot.date().isoformat() for slot in slots] == [
        "2025-12-29", "2025-12-22", "2025-12-15",
        "2025-12-08", "2025-12-01", "2025-11-24",
    ]


def test_weekly_slots_keep_same_weekday_time():
    # 每个槽位都保持与当前时刻相同的星期与时刻
    slots = weekly_slots(NOW, 3)
    for slot in slots:
        assert slot.weekday() == NOW.weekday()
        assert (slot.hour, slot.minute) == (NOW.hour, NOW.minute)
