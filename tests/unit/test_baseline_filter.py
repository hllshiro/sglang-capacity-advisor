from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from sglang_capacity_advisor.analysis.analyzer import analyze

TZ = ZoneInfo("Asia/Shanghai")
NOW = datetime(2026, 1, 5, 10, 0, tzinfo=TZ)  # 周一 10:00，落在工作日工作时间内


def day_points(weeks_ago: int, metric_values: dict[str, list[float]],
               start_minute: int = 0) -> dict[str, list[tuple[float, float]]]:
    # 一个历史日的逐指标样本序列：从 10:00+start_minute 起每 5 分钟一个时间点，
    # 所有时间点必须落在 match_window_minutes（±30 分钟）窗口内
    base = NOW - timedelta(weeks=weeks_ago)
    out = {key: [] for key in metric_values}
    count = len(next(iter(metric_values.values())))
    for offset in range(count):
        dt = base + timedelta(minutes=start_minute + 5 * offset)
        for key, values in metric_values.items():
            out[key].append((dt.timestamp(), values[offset]))
    return out


def spaced_day_points(weeks_ago: int, minutes: list[int],
                      metric_values: dict[str, list[float]]
                      ) -> dict[str, list[tuple[float, float]]]:
    # 一个历史日按指定分钟偏移放置的逐指标样本序列，偏移可以不连续，用于构造无样本缺口
    base = NOW - timedelta(weeks=weeks_ago)
    out = {key: [] for key in metric_values}
    for index, minute in enumerate(minutes):
        dt = base + timedelta(minutes=minute)
        for key, values in metric_values.items():
            out[key].append((dt.timestamp(), values[index]))
    return out


def make_current(queue=0.0, ttft=1.0, tpot=0.1, gpu_util=45.0, kv_usage=0.40):
    # 五个核心指标全部显式给出，避免误触 INSUFFICIENT_METRICS 分支
    return {
        "queue": queue,
        "ttft_p95": ttft,
        "tpot_p95": tpot,
        "gpu_util_max": gpu_util,
        "kv_usage": kv_usage,
    }


def test_normal_samples_enter_baseline(config):
    # 正常样本：核心指标齐全且值有限、无重启迹象、无持续高压 → 全部进基线，无过滤
    histories = day_points(1, {"ttft_p95": [1.0, 1.0, 1.0],
                               "tpot_p95": [0.1, 0.1, 0.1]})
    result = analyze(make_current(), histories, config, NOW)
    assert result["baseline"]["ttft_p95"]["count"] == 3
    assert result["baseline"]["ttft_p95"]["filtered_anomalous"] == 0
    assert result["baseline"]["ttft_p95"]["filtered_high_pressure"] == 0
    assert result["baseline"]["ttft_p95"]["valid"] is False  # 只有 1 个日期，覆盖不足
    summary = result["baseline_filter_summary"]
    assert summary["total_samples"] == 3
    assert summary["normal_samples"] == 3
    assert summary["filtered_counts"]["anomalous"] == 0
    assert summary["filtered_counts"]["high_pressure"] == 0


def test_missing_core_metric_marks_anomalous(config):
    # 核心指标缺失的时间点判 anomalous，该点所有指标样本被排除，且不给 high_pressure 计数
    histories = day_points(1, {"queue": [1.0, 1.0, 1.0],
                               "ttft_p95": [1.0, 1.0, 1.0],
                               "tpot_p95": [0.1, 0.1, 0.1]})
    del histories["ttft_p95"][1]  # 10:05 时间点缺失 ttft_p95 样本
    result = analyze(make_current(), histories, config, NOW)
    assert result["baseline"]["ttft_p95"]["count"] == 2
    assert result["baseline"]["ttft_p95"]["filtered_anomalous"] == 0
    assert result["baseline"]["queue"]["count"] == 2
    assert result["baseline"]["queue"]["filtered_anomalous"] == 1
    assert result["baseline"]["tpot_p95"]["filtered_anomalous"] == 1
    summary = result["baseline_filter_summary"]
    assert summary["filtered_counts"]["anomalous"] == 1
    assert (summary["excluded_ranges"]["anomalous"]["earliest_sample"]
            == "2025-12-29T10:05:00+08:00")
    assert (summary["excluded_ranges"]["anomalous"]["latest_sample"]
            == "2025-12-29T10:05:00+08:00")


def test_non_finite_value_marks_anomalous(config):
    # 核心指标值非有限（NaN）的时间点同样判 anomalous
    histories = day_points(1, {"queue": [1.0, 1.0, 1.0],
                               "ttft_p95": [1.0, 1.0, 1.0],
                               "tpot_p95": [0.1, 0.1, 0.1]})
    ts, _ = histories["ttft_p95"][1]
    histories["ttft_p95"][1] = (ts, float("nan"))
    result = analyze(make_current(), histories, config, NOW)
    assert result["baseline"]["ttft_p95"]["count"] == 2
    assert result["baseline"]["ttft_p95"]["filtered_anomalous"] == 1
    assert result["baseline_filter_summary"]["filtered_counts"]["anomalous"] == 1


def test_restart_drop_marks_anomalous(config):
    # 服务重启迹象：running 与 queue 同时从非零掉到 0，掉零的时间点判 anomalous
    histories = day_points(1, {"queue": [2.0, 2.0, 0.0],
                               "running": [5.0, 5.0, 0.0],
                               "ttft_p95": [1.0, 1.0, 1.0],
                               "tpot_p95": [0.1, 0.1, 0.1]})
    result = analyze(make_current(), histories, config, NOW)
    assert result["baseline"]["queue"]["count"] == 2
    assert result["baseline"]["ttft_p95"]["count"] == 2
    summary = result["baseline_filter_summary"]
    assert summary["filtered_counts"]["anomalous"] == 1
    assert (summary["excluded_ranges"]["anomalous"]["earliest_sample"]
            == "2025-12-29T10:10:00+08:00")
    assert (summary["excluded_ranges"]["anomalous"]["latest_sample"]
            == "2025-12-29T10:10:00+08:00")


def test_single_metric_drop_is_not_restart(config):
    # 只有 queue 掉零而 running 不掉零不算服务重启迹象，样本照常进基线
    histories = day_points(1, {"queue": [2.0, 2.0, 0.0],
                               "running": [5.0, 5.0, 5.0],
                               "ttft_p95": [1.0, 1.0, 1.0],
                               "tpot_p95": [0.1, 0.1, 0.1]})
    result = analyze(make_current(), histories, config, NOW)
    assert result["baseline"]["queue"]["count"] == 3
    assert result["baseline_filter_summary"]["filtered_counts"]["anomalous"] == 0


def test_sustained_high_pressure_excluded(config):
    # queue 连续 3 个时间点 ≥ high，游程跨度 10 分钟 = decision.sustained_minutes → high_pressure
    histories = day_points(1, {"queue": [3.0, 3.0, 3.0, 1.0, 1.0],
                               "ttft_p95": [1.0, 1.0, 1.0, 1.0, 1.0],
                               "tpot_p95": [0.1, 0.1, 0.1, 0.1, 0.1]})
    result = analyze(make_current(), histories, config, NOW)
    assert result["baseline"]["queue"]["count"] == 2
    assert result["baseline"]["queue"]["filtered_high_pressure"] == 3
    assert result["baseline"]["ttft_p95"]["filtered_high_pressure"] == 3
    summary = result["baseline_filter_summary"]
    assert summary["filtered_counts"]["high_pressure"] == 3
    assert (summary["excluded_ranges"]["high_pressure"]["earliest_sample"]
            == "2025-12-29T10:00:00+08:00")
    assert (summary["excluded_ranges"]["high_pressure"]["latest_sample"]
            == "2025-12-29T10:10:00+08:00")


def test_short_high_pressure_spike_stays_in_baseline(config):
    # 高压游程只有 2 个时间点、跨度 5 分钟 < 10 分钟，属于短暂尖峰，判 normal 保留在基线
    histories = day_points(1, {"queue": [3.0, 3.0, 1.0],
                               "ttft_p95": [1.0, 1.0, 1.0],
                               "tpot_p95": [0.1, 0.1, 0.1]})
    result = analyze(make_current(), histories, config, NOW)
    assert result["baseline"]["queue"]["count"] == 3
    assert result["baseline"]["queue"]["filtered_high_pressure"] == 0
    assert result["baseline_filter_summary"]["filtered_counts"]["high_pressure"] == 0


def test_gap_of_two_query_steps_from_anomalous_keeps_run(config):
    # 单个 anomalous 时间点被跳过造成的 2 倍 query_step 间隔（10 分钟）不打断游程：
    # 10:05 判 anomalous 后，10:00 与 10:10 的间隔恰为 600 秒，游程连续到 10:25，
    # 5 个时间点跨度 25 分钟判 high_pressure
    histories = day_points(1, {"queue": [3.0, 3.0, 3.0, 3.0, 3.0, 3.0],
                               "ttft_p95": [1.0, 1.0, 1.0, 1.0, 1.0, 1.0],
                               "tpot_p95": [0.1, 0.1, 0.1, 0.1, 0.1, 0.1]})
    del histories["ttft_p95"][1]  # 10:05 时间点缺失 ttft_p95，判 anomalous
    result = analyze(make_current(), histories, config, NOW)
    assert result["baseline"]["queue"]["filtered_high_pressure"] == 5
    assert result["baseline"]["queue"]["filtered_anomalous"] == 1
    summary = result["baseline_filter_summary"]
    assert summary["filtered_counts"]["high_pressure"] == 5
    assert (summary["excluded_ranges"]["high_pressure"]["earliest_sample"]
            == "2025-12-29T10:00:00+08:00")
    assert (summary["excluded_ranges"]["high_pressure"]["latest_sample"]
            == "2025-12-29T10:25:00+08:00")


def test_gap_beyond_two_query_steps_breaks_run(config):
    # 无样本缺口超过 2 倍 query_step 就断开游程：10:10 到 10:25 间隔 15 分钟，
    # 10:25 的孤立高压样本只构成 5 分钟游程，判 normal 保留在基线；
    # 断开后的 10:00-10:10 三个时间点自身跨度 10 分钟，判 high_pressure
    histories = spaced_day_points(
        1, [0, 5, 10, 25, 30],
        {"queue": [3.0, 3.0, 3.0, 3.0, 1.0],
         "ttft_p95": [1.0, 1.0, 1.0, 1.0, 1.0],
         "tpot_p95": [0.1, 0.1, 0.1, 0.1, 0.1]})
    result = analyze(make_current(), histories, config, NOW)
    assert result["baseline"]["queue"]["count"] == 2
    assert result["baseline"]["queue"]["filtered_high_pressure"] == 3
    summary = result["baseline_filter_summary"]
    assert summary["filtered_counts"]["high_pressure"] == 3
    assert (summary["excluded_ranges"]["high_pressure"]["earliest_sample"]
            == "2025-12-29T10:00:00+08:00")
    assert (summary["excluded_ranges"]["high_pressure"]["latest_sample"]
            == "2025-12-29T10:10:00+08:00")


def test_run_gap_limit_derived_from_query_step(config):
    # 游程断开阈值取 2 倍 baseline.query_step：query_step 放宽到 10 分钟后，
    # 同一份数据里 10:10 到 10:25 的 15 分钟缺口不再断开游程，10:25 并入前段，
    # 10:00-10:25 四个时间点整段判 high_pressure
    config["baseline"]["query_step"] = "10m"
    histories = spaced_day_points(
        1, [0, 5, 10, 25, 30],
        {"queue": [3.0, 3.0, 3.0, 3.0, 1.0],
         "ttft_p95": [1.0, 1.0, 1.0, 1.0, 1.0],
         "tpot_p95": [0.1, 0.1, 0.1, 0.1, 0.1]})
    result = analyze(make_current(), histories, config, NOW)
    assert result["baseline"]["queue"]["filtered_high_pressure"] == 4
    assert result["baseline"]["queue"]["count"] == 1
    assert result["baseline_filter_summary"]["filtered_counts"]["high_pressure"] == 4


def test_sustained_latency_outlier_excluded(config):
    # 两遍计算第二遍：ttft 大于 3 倍第一遍中位数（1.0）且持续 10 分钟 → high_pressure
    histories = day_points(1, {"ttft_p95": [1.0, 1.0, 1.0, 1.0, 3.1, 3.1, 3.1],
                               "tpot_p95": [0.1] * 7})
    result = analyze(make_current(), histories, config, NOW)
    assert result["baseline"]["ttft_p95"]["count"] == 4
    assert result["baseline"]["ttft_p95"]["filtered_high_pressure"] == 3
    assert result["baseline"]["ttft_p95"]["p50"] == 1.0
    assert result["baseline_filter_summary"]["filtered_counts"]["high_pressure"] == 3


def test_latency_sample_below_outlier_factor_kept(config):
    # 两遍计算消除自指：判样不进基线用的是 3 倍第一遍中位数（3.0），
    # 1.6 超过学习阈值（P90 1.18 x 1.30 = 1.534）但不超过 3 倍中位数，必须保留在基线内
    histories = day_points(1, {"ttft_p95": [1.0] * 10 + [1.2, 1.6],
                               "tpot_p95": [0.1] * 12},
                           start_minute=-25)
    result = analyze(make_current(), histories, config, NOW)
    assert result["baseline"]["ttft_p95"]["count"] == 12
    assert result["baseline"]["ttft_p95"]["filtered_high_pressure"] == 0
    assert result["baseline"]["ttft_p95"]["p90"] == pytest.approx(1.18)
    assert result["baseline"]["ttft_p95"]["p95"] == pytest.approx(1.38)
    assert result["baseline_filter_summary"]["filtered_counts"]["high_pressure"] == 0


def test_outlier_factor_read_from_config(config):
    # outlier_factor 来自配置：调到 1.5 后 1.6 > 1.5 倍第一遍中位数（1.0）且持续 10 分钟 → high_pressure
    config["baseline"]["outlier_factor"] = 1.5
    histories = day_points(1, {"ttft_p95": [1.0, 1.0, 1.0, 1.0, 1.6, 1.6, 1.6],
                               "tpot_p95": [0.1] * 7})
    result = analyze(make_current(), histories, config, NOW)
    assert result["baseline"]["ttft_p95"]["count"] == 4
    assert result["baseline"]["ttft_p95"]["filtered_high_pressure"] == 3


def test_holiday_samples_excluded(config):
    # schedule.holidays 里的日期样本按 exclude_holidays 开关（默认开）排除
    config["schedule"]["holidays"] = ["2025-12-22"]
    histories = day_points(1, {"ttft_p95": [1.0, 1.0, 1.0]})
    holiday = day_points(2, {"ttft_p95": [2.0, 2.0, 2.0]})
    histories["ttft_p95"].extend(holiday["ttft_p95"])
    result = analyze(make_current(), histories, config, NOW)
    assert result["baseline"]["ttft_p95"]["count"] == 3
    summary = result["baseline_filter_summary"]
    assert summary["filtered_counts"]["holidays"] == 3
    assert (summary["excluded_ranges"]["holidays"]["earliest_sample"]
            == "2025-12-22T10:00:00+08:00")
    assert (summary["excluded_ranges"]["holidays"]["latest_sample"]
            == "2025-12-22T10:10:00+08:00")


def test_holiday_samples_kept_when_switch_off(config):
    # exclude_holidays 关闭后节假日样本不被日期类排除，正常样本照常进基线
    config["schedule"]["holidays"] = ["2025-12-22"]
    config["baseline"]["exclude_holidays"] = False
    histories = day_points(1, {"ttft_p95": [1.0, 1.0, 1.0]})
    holiday = day_points(2, {"ttft_p95": [2.0, 2.0, 2.0]})
    histories["ttft_p95"].extend(holiday["ttft_p95"])
    result = analyze(make_current(), histories, config, NOW)
    assert result["baseline"]["ttft_p95"]["count"] == 6
    assert result["baseline_filter_summary"]["filtered_counts"]["holidays"] == 0


def test_current_day_samples_excluded(config):
    # 当前日期的样本按 exclude_current_day 开关（默认开）排除，不进基线
    histories = day_points(1, {"ttft_p95": [1.0, 1.0, 1.0]})
    today = day_points(0, {"ttft_p95": [2.0, 2.0, 2.0]})
    histories["ttft_p95"].extend(today["ttft_p95"])
    result = analyze(make_current(), histories, config, NOW)
    assert result["baseline"]["ttft_p95"]["count"] == 3
    summary = result["baseline_filter_summary"]
    assert summary["filtered_counts"]["current_day"] == 3
    assert (summary["excluded_ranges"]["current_day"]["earliest_sample"]
            == "2026-01-05T10:00:00+08:00")
    assert (summary["excluded_ranges"]["current_day"]["latest_sample"]
            == "2026-01-05T10:10:00+08:00")


def test_current_day_samples_kept_when_switch_off(config):
    # exclude_current_day 关闭后当前日期样本不被日期类排除，正常样本照常进基线
    config["baseline"]["exclude_current_day"] = False
    histories = day_points(1, {"ttft_p95": [1.0, 1.0, 1.0]})
    today = day_points(0, {"ttft_p95": [2.0, 2.0, 2.0]})
    histories["ttft_p95"].extend(today["ttft_p95"])
    result = analyze(make_current(), histories, config, NOW)
    assert result["baseline"]["ttft_p95"]["count"] == 6
    assert result["baseline_filter_summary"]["filtered_counts"]["current_day"] == 0


def test_overloaded_exclusion_switch_off(config):
    # exclude_overloaded_periods 关闭后高压样本不再被排除，但仍单独判定类别
    config["baseline"]["exclude_overloaded_periods"] = False
    histories = day_points(1, {"queue": [3.0, 3.0, 3.0, 1.0, 1.0],
                               "ttft_p95": [1.0, 1.0, 1.0, 1.0, 1.0],
                               "tpot_p95": [0.1, 0.1, 0.1, 0.1, 0.1]})
    result = analyze(make_current(), histories, config, NOW)
    assert result["baseline"]["queue"]["count"] == 5
    assert result["baseline"]["queue"]["filtered_high_pressure"] == 0
    assert result["baseline_filter_summary"]["filtered_counts"]["high_pressure"] == 0


def test_anomalous_exclusion_switch_off(config):
    # exclude_anomalous_periods 关闭后异常时间点不再被排除，其余样本照常进基线
    config["baseline"]["exclude_anomalous_periods"] = False
    histories = day_points(1, {"queue": [1.0, 1.0, 1.0],
                               "ttft_p95": [1.0, 1.0, 1.0],
                               "tpot_p95": [0.1, 0.1, 0.1]})
    del histories["ttft_p95"][1]
    result = analyze(make_current(), histories, config, NOW)
    assert result["baseline"]["queue"]["count"] == 3
    assert result["baseline"]["ttft_p95"]["count"] == 2
    assert result["baseline_filter_summary"]["filtered_counts"]["anomalous"] == 0
