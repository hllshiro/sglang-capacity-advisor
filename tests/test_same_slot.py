from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from app.analyzer import collect_same_slot

TZ = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 1, 5, 10, 0, tzinfo=TZ)  # 周一 10:00，作为"当前时刻"


def pt(year, month, day, hour, minute, value):
    # 历史样本点：(unix 时间戳, 指标值)
    dt = datetime(year, month, day, hour, minute, tzinfo=TZ)
    return (dt.timestamp(), value)


def test_same_weekday_collected(config):
    # 三个历史周一的同槽样本全部收集，样本值与日期都被记录
    schedule = config["schedule"]
    points = [
        pt(2025, 12, 29, 10, 0, 1.0),
        pt(2025, 12, 22, 10, 5, 2.0),
        pt(2025, 12, 15, 9, 55, 3.0),
    ]
    values, days = collect_same_slot(points, NOW, schedule, config["baseline"])
    assert sorted(values) == [1.0, 2.0, 3.0]
    assert days == {"2025-12-15", "2025-12-22", "2025-12-29"}


def test_other_weekday_not_collected(config):
    # 周日与周二的样本跟当前时刻不是同一个星期，全部排除
    schedule = config["schedule"]
    points = [pt(2026, 1, 4, 10, 0, 1.0), pt(2026, 1, 6, 10, 0, 2.0)]
    values, days = collect_same_slot(points, NOW, schedule, config["baseline"])
    assert values == []
    assert days == set()


def test_holiday_sample_excluded(config):
    # 2025-12-22 登记为节假日后，当天同槽样本排除，其他周一样本保留
    schedule = config["schedule"]
    schedule["holidays"] = ["2025-12-22"]
    points = [pt(2025, 12, 22, 10, 0, 1.0), pt(2025, 12, 29, 10, 0, 2.0)]
    values, days = collect_same_slot(points, NOW, schedule, config["baseline"])
    assert values == [2.0]
    assert days == {"2025-12-29"}


def test_match_window_minutes_boundary(config):
    # match_window_minutes=30：与当前时刻时分差恰好 30 分钟的样本保留，31 分钟的排除
    schedule = config["schedule"]
    points = [
        pt(2025, 12, 29, 10, 30, 1.0),  # 差 30 分钟，保留
        pt(2025, 12, 22, 10, 31, 2.0),  # 差 31 分钟，排除
        pt(2025, 12, 15, 9, 30, 3.0),   # 差 30 分钟，保留
        pt(2025, 12, 8, 9, 29, 4.0),    # 差 31 分钟，排除
    ]
    values, days = collect_same_slot(points, NOW, schedule, config["baseline"])
    assert sorted(values) == [1.0, 3.0]


def test_outside_working_window_excluded(config):
    # 当前时刻 09:10，样本 08:50 与它只差 20 分钟但落在工作时间之外，应排除；09:05 保留
    now = datetime(2026, 1, 5, 9, 10, tzinfo=TZ)
    schedule = config["schedule"]
    points = [pt(2025, 12, 29, 8, 50, 1.0), pt(2025, 12, 29, 9, 5, 2.0)]
    values, days = collect_same_slot(points, now, schedule, config["baseline"])
    assert values == [2.0]


def test_weeks_lookback_range(config):
    # 回溯周数由调用方 history_metrics 的 baseline.weeks 决定（app/main.py 里按 week_offset 逐周查询）；
    # collect_same_slot 自身不设周数上限，8 周前的同槽样本同样被收集
    schedule = config["schedule"]
    points = []
    for week in range(1, 9):
        day = NOW - timedelta(weeks=week)
        points.append((day.timestamp(), float(week)))
    values, days = collect_same_slot(points, NOW, schedule, config["baseline"])
    assert sorted(values) == [1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0]
    assert len(days) == 8
