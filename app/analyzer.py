from __future__ import annotations
from datetime import datetime, timedelta, time
from zoneinfo import ZoneInfo
from statistics import median
from typing import Any
import math
import re

# 参与异常样本判定的核心指标
CORE_METRICS = ("queue", "ttft_p95", "tpot_p95", "gpu_util_max", "kv_usage")

# 过滤类别：日期类排除优先归类，随后是三分类中的两个排除类
FILTER_CATEGORIES = ("current_day", "holidays", "anomalous", "high_pressure")

def percentile(values: list[float], p: float) -> float | None:
    vals = sorted(v for v in values if v is not None and math.isfinite(v))
    if not vals:
        return None
    if len(vals) == 1:
        return vals[0]
    pos = (len(vals) - 1) * p
    lo, hi = math.floor(pos), math.ceil(pos)
    if lo == hi:
        return vals[lo]
    return vals[lo] * (hi - pos) + vals[hi] * (pos - lo)

def sample_iso(ts: float, tz: ZoneInfo) -> str:
    return datetime.fromtimestamp(ts, tz).isoformat()

DURATION_TOKEN = re.compile(r"(\d+(?:\.\d+)?)(ms|s|m|h|d|w|y)")
DURATION_UNIT_SECONDS = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0,
                         "d": 86400.0, "w": 604800.0, "y": 31536000.0}

def duration_seconds(text: str) -> float:
    # Prometheus 风格时长（如 "5m"、"1h30m"）换算成秒，格式非法直接抛出
    total = 0.0
    pos = 0
    for match in DURATION_TOKEN.finditer(text):
        if match.start() != pos:
            raise ValueError(f"无法解析的时长格式：{text}")
        total += float(match.group(1)) * DURATION_UNIT_SECONDS[match.group(2)]
        pos = match.end()
    if pos == 0 or pos != len(text):
        raise ValueError(f"无法解析的时长格式：{text}")
    return total

def in_working_hours(dt: datetime, schedule: dict) -> bool:
    if dt.weekday() not in schedule["working_days"]:
        return False
    start = time.fromisoformat(schedule["start"])
    end = time.fromisoformat(schedule["end"])
    return start <= dt.timetz().replace(tzinfo=None) < end

def in_working_window(ts: float, schedule: dict, tz: ZoneInfo) -> bool:
    dt = datetime.fromtimestamp(ts, tz)
    if dt.date().isoformat() in set(schedule.get("holidays", [])):
        return False
    return in_working_hours(dt, schedule)

def weekly_slots(now: datetime, weeks: int) -> list[datetime]:
    # 历史同槽位取样窗口：从上周开始回溯，当前日期的槽位不取
    return [now - timedelta(weeks=offset) for offset in range(1, weeks + 1)]

def same_slot_candidates(points: list[tuple[float, float]], now: datetime,
                         schedule: dict, baseline_cfg: dict) -> list[tuple[float, float]]:
    # 同星期、同时间窗、工作时间内的候选样本；日期类排除由 date_exclusion 按开关处理
    tz = now.tzinfo
    window = int(baseline_cfg["match_window_minutes"])
    out = []
    for ts, value in points:
        dt = datetime.fromtimestamp(ts, tz)
        if dt.weekday() != now.weekday():
            continue
        if abs((dt.hour * 60 + dt.minute) -
               (now.hour * 60 + now.minute)) > window:
            continue
        if not in_working_hours(dt, schedule):
            continue
        out.append((ts, value))
    return out

def date_exclusion(dt: datetime, now: datetime, schedule: dict,
                   baseline_cfg: dict) -> str | None:
    # 日期类排除类别：当前日期优先，节假日其次，均由开关控制
    iso = dt.date().isoformat()
    if baseline_cfg["exclude_current_day"] and iso == now.date().isoformat():
        return "current_day"
    if baseline_cfg["exclude_holidays"] and iso in set(schedule.get("holidays", [])):
        return "holidays"
    return None

def classify_history(candidates: dict[str, list[tuple[float, float]]],
                     now: datetime, schedule: dict, cfg: dict) -> dict[str, Any]:
    # 两遍计算：第一遍用未判 anomalous 且未被日期类排除的样本算各指标中位数；
    # 第二遍用配置阈值与 outlier_factor 倍的第一遍中位数划分 high_pressure 与 normal，
    # 并按开关把日期类、anomalous、high_pressure 样本归入过滤类别
    tz = ZoneInfo(schedule["timezone"])
    base_cfg = cfg["baseline"]
    th = cfg["thresholds"]
    outlier_factor = float(base_cfg["outlier_factor"])
    sustained_seconds = int(cfg["decision"]["sustained_minutes"]) * 60

    samples_by_ts: dict[float, dict[str, float]] = {}
    for key, points in candidates.items():
        for ts, value in points:
            samples_by_ts.setdefault(ts, {})[key] = value
    all_ts = sorted(samples_by_ts)

    excluded_category: dict[float, str] = {}
    for ts in all_ts:
        category = date_exclusion(
            datetime.fromtimestamp(ts, tz), now, schedule, base_cfg)
        if category is not None:
            excluded_category[ts] = category

    judged_ts = [ts for ts in all_ts if ts not in excluded_category]
    by_date: dict[str, list[float]] = {}
    for ts in judged_ts:
        day = datetime.fromtimestamp(ts, tz).date().isoformat()
        by_date.setdefault(day, []).append(ts)

    # 三分类第一步：核心指标缺失或值非有限 → anomalous
    anomalous: set[float] = set()
    core_keys = [key for key in CORE_METRICS if key in candidates]
    for ts in judged_ts:
        row = samples_by_ts[ts]
        for key in core_keys:
            value = row.get(key)
            if value is None or not math.isfinite(value):
                anomalous.add(ts)
                break

    # 服务重启迹象：running 与 queue 同时从非零掉到 0
    if "running" in candidates and "queue" in candidates:
        for day_ts in by_date.values():
            for prev, cur in zip(day_ts, day_ts[1:]):
                prev_running = samples_by_ts[prev].get("running")
                prev_queue = samples_by_ts[prev].get("queue")
                cur_running = samples_by_ts[cur].get("running")
                cur_queue = samples_by_ts[cur].get("queue")
                if None in (prev_running, prev_queue, cur_running, cur_queue):
                    continue
                if (all(math.isfinite(v) for v in
                        (prev_running, prev_queue, cur_running, cur_queue))
                        and prev_running != 0 and prev_queue != 0
                        and cur_running == 0 and cur_queue == 0):
                    anomalous.add(cur)

    # 第一遍中位数：只用未判 anomalous 且未被日期类排除的样本，
    # 日期类排除样本同样不参与第一遍中位数，理由见 README 历史学习方式一节
    first_pass_medians: dict[str, float | None] = {}
    for key in candidates:
        values = []
        for ts in judged_ts:
            if ts in anomalous:
                continue
            value = samples_by_ts[ts].get(key)
            if value is not None and math.isfinite(value):
                values.append(value)
        first_pass_medians[key] = median(values) if values else None

    def is_high_pressure(ts: float) -> bool:
        row = samples_by_ts[ts]
        queue = row.get("queue")
        if queue is not None and queue >= th["queue"]["high"]:
            return True
        gpu_util_max = row.get("gpu_util_max")
        if gpu_util_max is not None and gpu_util_max >= th["gpu_util_percent"]["high"]:
            return True
        kv_usage = row.get("kv_usage")
        if kv_usage is not None and kv_usage >= th["kv_cache_fraction"]["high"]:
            return True
        ttft_p95 = row.get("ttft_p95")
        ttft_median = first_pass_medians.get("ttft_p95")
        if (ttft_p95 is not None and ttft_median is not None
                and ttft_p95 > outlier_factor * ttft_median):
            return True
        tpot_p95 = row.get("tpot_p95")
        tpot_median = first_pass_medians.get("tpot_p95")
        if (tpot_p95 is not None and tpot_median is not None
                and tpot_p95 > outlier_factor * tpot_median):
            return True
        return False

    # 第二遍：连续满足高压谓词的样本游程，跨度不少于 decision.sustained_minutes 判 high_pressure；
    # 游程内相邻样本时间间隔大于 2 倍 query_step 视为无样本缺口，断开游程重新计数，
    # 阈值从 baseline.query_step 推导
    gap_limit_seconds = 2 * duration_seconds(base_cfg["query_step"])
    high_pressure: set[float] = set()

    def flush_run(run: list[float]) -> None:
        if run and run[-1] - run[0] >= sustained_seconds:
            high_pressure.update(run)

    for day_ts in by_date.values():
        run: list[float] = []
        for ts in day_ts:
            if ts in anomalous:
                continue
            if is_high_pressure(ts):
                if run and ts - run[-1] > gap_limit_seconds:
                    flush_run(run)
                    run = []
                run.append(ts)
            else:
                flush_run(run)
                run = []
        flush_run(run)

    for ts in judged_ts:
        if ts in anomalous:
            if base_cfg["exclude_anomalous_periods"]:
                excluded_category[ts] = "anomalous"
        elif ts in high_pressure:
            if base_cfg["exclude_overloaded_periods"]:
                excluded_category[ts] = "high_pressure"

    return {
        "all_ts": all_ts,
        "samples_by_ts": samples_by_ts,
        "excluded_category": excluded_category,
        "first_pass_medians": first_pass_medians,
    }

def metric_baseline(key: str, samples_by_ts: dict[float, dict[str, float]],
                    excluded_category: dict[float, str], base_cfg: dict,
                    tz: ZoneInfo) -> tuple[dict, list[str]]:
    # 单指标基线：只用未被排除且值有限的样本，过滤数量按类别统计自身样本
    used_ts: list[float] = []
    values: list[float] = []
    filtered_anomalous = 0
    filtered_high_pressure = 0
    for ts in sorted(samples_by_ts):
        if key not in samples_by_ts[ts]:
            continue
        category = excluded_category.get(ts)
        if category == "anomalous":
            filtered_anomalous += 1
            continue
        if category == "high_pressure":
            filtered_high_pressure += 1
            continue
        if category is not None:
            # 日期类排除（当前日期/节假日）在汇总层统计，这里直接不进基线
            continue
        value = samples_by_ts[ts][key]
        if value is None or not math.isfinite(value):
            continue
        used_ts.append(ts)
        values.append(value)
    days = sorted({datetime.fromtimestamp(ts, tz).date().isoformat()
                   for ts in used_ts})
    row = {
        "count": len(values),
        "distinct_days": len(days),
        "p50": percentile(values, 0.50),
        "p90": percentile(values, 0.90),
        "p95": percentile(values, 0.95),
        "filtered_anomalous": filtered_anomalous,
        "filtered_high_pressure": filtered_high_pressure,
        "earliest_sample": sample_iso(used_ts[0], tz) if used_ts else None,
        "latest_sample": sample_iso(used_ts[-1], tz) if used_ts else None,
        "valid": (len(values) >= base_cfg["min_samples"]
                  and len(days) >= base_cfg["min_distinct_days"]),
    }
    return row, days

def filter_summary(all_ts: list[float], excluded_category: dict[float, str],
                   tz: ZoneInfo) -> dict:
    # 过滤统计（时间点粒度）：总样本数、各过滤类别数量与排除的时间范围
    filtered_counts = {}
    excluded_ranges = {}
    for category in FILTER_CATEGORIES:
        category_ts = [ts for ts in all_ts
                       if excluded_category.get(ts) == category]
        filtered_counts[category] = len(category_ts)
        excluded_ranges[category] = {
            "earliest_sample": (sample_iso(category_ts[0], tz)
                                if category_ts else None),
            "latest_sample": (sample_iso(category_ts[-1], tz)
                              if category_ts else None),
        }
    return {
        "total_samples": len(all_ts),
        "normal_samples": len(all_ts) - sum(filtered_counts.values()),
        "filtered_counts": filtered_counts,
        "excluded_ranges": excluded_ranges,
    }

def metric_score(value: float | None, watch: float, high: float,
                 critical: float) -> float | None:
    if value is None:
        return None
    if value <= watch:
        return 0.0
    if value <= high:
        return 35.0 * (value - watch) / max(high - watch, 1e-9)
    if value <= critical:
        return 35.0 + 40.0 * (value - high) / max(critical - high, 1e-9)
    return min(100.0, 75.0 + 25.0 * (value - critical) / max(critical, 1e-9))

def ratio_score(value: float | None, target: float | None) -> float | None:
    if value is None or target is None or target <= 0:
        return None
    ratio = value / target
    return metric_score(ratio, 1.0, 1.3, 2.0)

def analyze(current: dict[str, float | None], histories: dict[str, list[tuple[float, float]]],
            cfg: dict, now: datetime) -> dict[str, Any]:
    schedule = cfg["schedule"]
    tz = ZoneInfo(schedule["timezone"])
    base_cfg = cfg["baseline"]
    candidates = {
        key: same_slot_candidates(points, now, schedule, base_cfg)
        for key, points in histories.items()
    }
    classified = classify_history(candidates, now, schedule, cfg)
    samples_by_ts = classified["samples_by_ts"]
    excluded_category = classified["excluded_category"]

    baseline = {}
    baseline_days = {}
    for key in candidates:
        row, days = metric_baseline(key, samples_by_ts, excluded_category,
                                    base_cfg, tz)
        baseline[key] = row
        baseline_days[key] = days

    baseline_valid = (baseline.get("ttft_p95", {}).get("valid", False)
                      and baseline.get("tpot_p95", {}).get("valid", False))

    multiplier = float(base_cfg["learned_slo_multiplier"])
    ttft_p90 = baseline.get("ttft_p95", {}).get("p90")
    tpot_p90 = baseline.get("tpot_p95", {}).get("p90")
    learned_ttft = (ttft_p90 * multiplier
                    if baseline_valid and ttft_p90 is not None else None)
    learned_tpot = (tpot_p90 * multiplier
                    if baseline_valid and tpot_p90 is not None else None)

    th = cfg["thresholds"]
    component_scores = {
        "queue": metric_score(current.get("queue"), th["queue"]["watch"],
                              th["queue"]["high"], th["queue"]["critical"]),
        "ttft": ratio_score(current.get("ttft_p95"), learned_ttft),
        "tpot": ratio_score(current.get("tpot_p95"), learned_tpot),
        "gpu": metric_score(current.get("gpu_util_max"),
                            th["gpu_util_percent"]["watch"],
                            th["gpu_util_percent"]["high"],
                            th["gpu_util_percent"]["critical"]),
        "kv": metric_score(current.get("kv_usage"),
                           th["kv_cache_fraction"]["watch"],
                           th["kv_cache_fraction"]["high"],
                           th["kv_cache_fraction"]["critical"]),
        "throughput": None,
        "running": None,
    }

    queue = current.get("queue")

    # Running concurrency is contextual, not intrinsically bad. It receives
    # points only when the queue is non-zero.
    if queue is not None and queue > 0 and current.get("running") is not None:
        component_scores["running"] = min(100.0, current["running"] * 5.0)

    # Throughput saturation signal: queue exists, but current throughput is
    # below 80% of same-slot historical median.
    btp = baseline.get("generation_throughput", {}).get("p50")
    gt = current.get("generation_throughput")
    if queue is not None and queue > 0 and btp and btp > 0 and gt is not None:
        component_scores["throughput"] = metric_score(
            max(0.0, 1.0 - gt / btp), 0.0, 0.2, 0.5
        )

    weights = cfg["weights"]
    available = [(weights[k], v) for k, v in component_scores.items()
                 if v is not None and weights.get(k, 0) > 0]
    score = (sum(w * v for w, v in available) / sum(w for w, _ in available)
             if available else None)

    reasons = []
    if queue is not None and queue >= th["queue"]["high"]:
        reasons.append(f"等待队列为 {queue:.0f}，达到高压阈值")
    if queue is not None and queue >= th["emergency_queue"]:
        reasons.append("等待队列达到紧急阈值")
    if (learned_ttft is not None and current.get("ttft_p95") is not None
            and current["ttft_p95"] > learned_ttft):
        reasons.append("TTFT P95 超过历史同期学习阈值")
    if (learned_tpot is not None and current.get("tpot_p95") is not None
            and current["tpot_p95"] > learned_tpot):
        reasons.append("TPOT P95 超过历史同期学习阈值")
    if current.get("gpu_util_max") is not None and current["gpu_util_max"] >= th["gpu_util_percent"]["high"]:
        reasons.append("至少一张 GPU 的 SM 利用率达到高压阈值")
    if current.get("kv_usage") is not None and current["kv_usage"] >= th["kv_cache_fraction"]["high"]:
        reasons.append("KV/token 使用率达到高压阈值")
    if current.get("gpu_mem_used_bytes_max") and current.get("gpu_mem_total_bytes_max"):
        mem_ratio = current["gpu_mem_used_bytes_max"] / current["gpu_mem_total_bytes_max"]
        if mem_ratio >= 0.90:
            reasons.append(f"单卡显存使用率约 {mem_ratio:.0%}")

    # Fail closed on missing telemetry.
    core_missing = [k for k in ("queue", "ttft_p95", "tpot_p95", "gpu_util_max", "kv_usage")
                    if current.get(k) is None]
    if core_missing:
        status = "INSUFFICIENT_METRICS"
    elif score is None:
        status = "INSUFFICIENT_DATA"
    elif queue is not None and queue >= th["emergency_queue"] and (
        (learned_ttft is not None and current.get("ttft_p95") is not None
         and current["ttft_p95"] > 2 * learned_ttft)
        or (current.get("gpu_util_max") is not None
            and current["gpu_util_max"] >= th["gpu_util_percent"]["critical"])
    ):
        status = "EMERGENCY"
    elif score >= 75:
        status = "SCALE_OUT_RECOMMENDED"
    elif score >= 50:
        status = "HIGH_PRESSURE"
    elif score >= 30:
        status = "WATCH"
    else:
        status = "NORMAL"

    if not baseline_valid:
        reasons.append("历史基线不足：暂不启用学习型 TTFT/TPOT 阈值，改用配置阈值判断，置信度降级")
    if not reasons:
        reasons.append("当前未发现明确的容量瓶颈信号")

    return {
        "status": status,
        "pressure_score": round(score, 1) if score is not None else None,
        "current_metrics": current,
        "baseline": baseline,
        "learned_provisional_targets": {
            "ttft_p95_seconds": learned_ttft,
            "tpot_p95_seconds": learned_tpot,
            "is_business_slo": False
        },
        "baseline_valid": baseline_valid,
        "component_scores": component_scores,
        "reasons": reasons,
        "baseline_sample_days": baseline_days,
        "baseline_filter_summary": filter_summary(
            classified["all_ts"], excluded_category, tz),
    }
