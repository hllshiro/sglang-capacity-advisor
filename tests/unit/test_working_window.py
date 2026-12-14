from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from sglang_capacity_advisor.analysis.analyzer import in_working_window

TZ = ZoneInfo("Asia/Shanghai")


def make_ts(month, day, hour, minute, second=0, tz=TZ) -> float:
    # 2026-01-04 是星期日、2026-01-05 星期一、2026-01-06 星期二、2026-01-10 星期六
    return datetime(2026, month, day, hour, minute, second, tzinfo=tz).timestamp()


def test_working_day_hit(config):
    # 周二上午 10:00 同时命中工作日与工作时间
    assert in_working_window(make_ts(1, 6, 10, 0), config["schedule"], TZ) is True


def test_non_working_day(config):
    # 周六与周日都不在 working_days 里
    schedule = config["schedule"]
    assert in_working_window(make_ts(1, 10, 10, 0), schedule, TZ) is False
    assert in_working_window(make_ts(1, 4, 10, 0), schedule, TZ) is False


def test_holiday_excluded(config):
    # 把周一 2026-01-05 登记为节假日后，该日工作时间内的时刻也判定为非工作
    schedule = config["schedule"]
    assert in_working_window(make_ts(1, 5, 10, 0), schedule, TZ) is True
    schedule["holidays"] = ["2026-01-05"]
    assert in_working_window(make_ts(1, 5, 10, 0), schedule, TZ) is False


def test_outside_time_window(config):
    # 工作时间 09:00-18:00 之外的时刻不命中；09:00 含、18:00 不含
    schedule = config["schedule"]
    assert in_working_window(make_ts(1, 6, 8, 59, 59), schedule, TZ) is False
    assert in_working_window(make_ts(1, 6, 9, 0, 0), schedule, TZ) is True
    assert in_working_window(make_ts(1, 6, 17, 59, 59), schedule, TZ) is True
    assert in_working_window(make_ts(1, 6, 18, 0, 0), schedule, TZ) is False


def test_timezone_boundary(config):
    # 同一时刻 2026-01-05 01:00 UTC 在上海是周一 09:00（工作时间内），在 UTC 下是周一 01:00（时间窗外）
    instant = datetime(2026, 1, 5, 1, 0, tzinfo=timezone.utc).timestamp()
    assert in_working_window(instant, config["schedule"], TZ) is True
    assert in_working_window(instant, config["schedule"], timezone.utc) is False
